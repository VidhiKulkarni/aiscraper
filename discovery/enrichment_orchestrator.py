"""Phase 2: coordinate external APIs and persist enrichment rows."""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any

import requests
from bs4 import BeautifulSoup

from discovery.advanced_scorer import AdvancedStartupScorer
from discovery.config import (
    DEFAULT_DB_PATH,
    GITHUB_TOKEN,
    LINKEDIN_ACCESS_TOKEN,
    TWITTER_BEARER_TOKEN,
)
from discovery.database import db_session, domain_id_for, json_dumps_safe
from discovery.github_enricher import GitHubEnricher
from discovery.hiring_enricher import HiringEnricher
from discovery.linkedin_enricher import LinkedInAPIEnricher
from discovery.social_enricher import SocialEnricher


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_emails(html: str, limit: int = 5) -> list[str]:
    found = re.findall(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", html)
    out: list[str] = []
    seen: set[str] = set()
    for e in found:
        low = e.lower()
        if low in seen or "example.com" in low or "sentry.io" in low:
            continue
        seen.add(low)
        out.append(low)
        if len(out) >= limit:
            break
    return out


class EnrichmentOrchestrator:
    def __init__(
        self,
        db_path: str = DEFAULT_DB_PATH,
        api_tokens: dict[str, str] | None = None,
    ):
        tokens = api_tokens or {}
        self.db_path = db_path
        self.github = GitHubEnricher(tokens.get("github") or GITHUB_TOKEN)
        self.linkedin_api = LinkedInAPIEnricher(tokens.get("linkedin") or LINKEDIN_ACCESS_TOKEN)
        self.twitter = SocialEnricher(tokens.get("twitter") or TWITTER_BEARER_TOKEN)
        self.hiring = HiringEnricher()

    def _fetch_html(self, domain: str) -> tuple[str | None, int | None]:
        try:
            r = requests.get(
                f"https://{domain}",
                timeout=10,
                headers={"User-Agent": "Mozilla/5.0 (compatible; DiscoveryBot/1.0)"},
            )
            return r.text, r.status_code
        except requests.RequestException:
            return None, None

    def enrich_domain_fully(self, domain: str, html_content: str | None = None) -> dict[str, Any]:
        enriched: dict[str, Any] = {"domain": domain, "tld": "ai"}
        if html_content is None:
            html_content, _ = self._fetch_html(domain)
        if html_content is None:
            html_content = ""

        brand = domain.replace(".ai", "").replace("-", " ").title()

        enriched["linkedin"] = self.linkedin_api.search_company_by_domain(domain)

        gh_org = self.github.search_company_org(brand, domain)
        emails = _extract_emails(html_content)
        gh_people = self.github.search_founder_by_email(emails) if emails else {"found_accounts": []}
        accounts = gh_people.get("found_accounts") or []
        enriched["github"] = {
            **gh_org,
            "found": bool(gh_org.get("found")) or bool(accounts),
            "found_accounts": accounts,
            "total_public_repos": int(gh_people.get("total_public_repos") or 0)
            + len(gh_org.get("repos") or []),
            "total_followers": int(gh_people.get("total_followers") or 0),
        }
        if gh_org.get("org_name"):
            act = self.github.check_org_activity(gh_org["org_name"])
            enriched["github"]["org_activity"] = act
            enriched["github"]["has_active_development"] = act.get("has_active_development")
            enriched["github"]["org_total_stars"] = act.get("total_stars")
            enriched["github"]["last_commit_days_ago"] = act.get("last_commit_days_ago")

        enriched["hiring"] = self.hiring.check_for_hiring_page(domain, html_content)

        enriched["twitter"] = self.twitter.search_twitter_account(brand, domain)
        enriched["product_hunt"] = self.twitter.check_product_hunt(brand, domain)
        enriched["social_links"] = self.twitter.extract_social_links_from_page(html_content)
        enriched["founder_emails"] = emails

        return enriched

    def build_domain_data_for_scorer(
        self,
        conn,
        domain: str,
        enriched: dict[str, Any],
        html_content: str,
    ) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT domain, tld, website_status, html_title, meta_description, text_excerpt,
                   has_about_page, has_hiring_page
            FROM domains WHERE domain = ?
            """,
            (domain,),
        ).fetchone()
        base = dict(row) if row else {}
        data: dict[str, Any] = {
            **base,
            "domain": domain,
            "tld": (base.get("tld") or "ai"),
            "html_title": base.get("html_title") or "",
            "meta_description": base.get("meta_description") or "",
            "text_excerpt": base.get("text_excerpt") or "",
            "has_about_page": bool(base.get("has_about_page")),
            "has_hiring_page": bool(base.get("has_hiring_page")),
            **enriched,
        }
        if not data.get("text_excerpt") and html_content:
            body = BeautifulSoup(html_content, "html.parser").find("body")
            if body:
                data["text_excerpt"] = body.get_text(separator=" ", strip=True)[:500]
        return data

    def _save_enrichment_to_db(self, domain: str, enriched: dict[str, Any], domain_data: dict[str, Any]) -> None:
        score, breakdown = AdvancedStartupScorer.score_startup(domain_data)
        category = AdvancedStartupScorer.get_category(score)
        breakdown_json = AdvancedStartupScorer.breakdown_json(breakdown)
        now = _utc_now()

        with db_session(self.db_path) as conn:
            did = domain_id_for(conn, domain)
            if did is None:
                return

            conn.execute(
                """
                UPDATE domains SET
                    score_overall = ?,
                    score_breakdown = ?,
                    category = ?,
                    last_enriched = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (score, breakdown_json, category, now, did),
            )

            li = enriched.get("linkedin") or {}
            if li.get("found"):
                conn.execute(
                    """
                    INSERT INTO domain_linkedin
                    (domain_id, company_name, linkedin_url, founded_year, employee_count, description, last_updated)
                    VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(domain_id) DO UPDATE SET
                        company_name = excluded.company_name,
                        linkedin_url = excluded.linkedin_url,
                        founded_year = excluded.founded_year,
                        employee_count = excluded.employee_count,
                        description = excluded.description,
                        last_updated = CURRENT_TIMESTAMP
                    """,
                    (
                        did,
                        li.get("name"),
                        li.get("linkedin_url"),
                        li.get("founded_year"),
                        li.get("employee_count"),
                        li.get("description"),
                    ),
                )

            gh = enriched.get("github") or {}
            org_name = gh.get("org_name")
            lcd = gh.get("last_commit_days_ago")
            lcd_sql = int(lcd) if isinstance(lcd, (int, float)) else None
            conn.execute(
                """
                INSERT INTO domain_github
                (domain_id, org_found, org_name, org_url, public_repos, org_members, top_repos, founder_accounts,
                 org_activity_json, last_commit_days_ago, has_active_development, last_updated)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(domain_id) DO UPDATE SET
                    org_found = excluded.org_found,
                    org_name = excluded.org_name,
                    org_url = excluded.org_url,
                    public_repos = excluded.public_repos,
                    org_members = excluded.org_members,
                    top_repos = excluded.top_repos,
                    founder_accounts = excluded.founder_accounts,
                    org_activity_json = excluded.org_activity_json,
                    last_commit_days_ago = excluded.last_commit_days_ago,
                    has_active_development = excluded.has_active_development,
                    last_updated = CURRENT_TIMESTAMP
                """,
                (
                    did,
                    1 if gh.get("found") else 0,
                    org_name,
                    f"https://github.com/{org_name}" if org_name else None,
                    len(gh.get("repos") or []),
                    int(gh.get("members") or 0),
                    json_dumps_safe(gh.get("repos")),
                    json_dumps_safe(gh.get("found_accounts")),
                    json_dumps_safe(gh.get("org_activity")),
                    lcd_sql,
                    1 if gh.get("has_active_development") else 0,
                ),
            )

            hi = enriched.get("hiring") or {}
            conn.execute(
                """
                INSERT INTO domain_hiring
                (domain_id, is_hiring, hiring_platform, careers_url, job_count, jobs, last_updated)
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(domain_id) DO UPDATE SET
                    is_hiring = excluded.is_hiring,
                    hiring_platform = excluded.hiring_platform,
                    careers_url = excluded.careers_url,
                    job_count = excluded.job_count,
                    jobs = excluded.jobs,
                    last_updated = CURRENT_TIMESTAMP
                """,
                (
                    did,
                    1 if hi.get("is_hiring") else 0,
                    hi.get("hiring_platform"),
                    hi.get("careers_url"),
                    int(hi.get("job_count") or 0),
                    json_dumps_safe(hi.get("jobs")),
                ),
            )

            tw = enriched.get("twitter") or {}
            ph = enriched.get("product_hunt") or {}
            sl = enriched.get("social_links") or {}
            conn.execute(
                """
                INSERT INTO domain_social
                (domain_id, twitter_handle, twitter_followers, twitter_verified, recent_tweets,
                 product_hunt_found, product_hunt_votes, social_links, last_updated)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(domain_id) DO UPDATE SET
                    twitter_handle = excluded.twitter_handle,
                    twitter_followers = excluded.twitter_followers,
                    twitter_verified = excluded.twitter_verified,
                    recent_tweets = excluded.recent_tweets,
                    product_hunt_found = excluded.product_hunt_found,
                    product_hunt_votes = excluded.product_hunt_votes,
                    social_links = excluded.social_links,
                    last_updated = CURRENT_TIMESTAMP
                """,
                (
                    did,
                    tw.get("handle"),
                    int(tw.get("followers") or 0),
                    1 if tw.get("verified") else 0,
                    json_dumps_safe(tw.get("recent_activity")),
                    1 if ph.get("found") else 0,
                    int(ph.get("votes") or 0),
                    json_dumps_safe(sl),
                ),
            )

            conn.commit()

    def batch_enrich(self, domains: list[str], batch_size: int = 5, pause_s: float = 1.0) -> int:
        done = 0
        for i in range(0, len(domains), batch_size):
            batch = domains[i : i + batch_size]
            for domain in batch:
                html, _ = self._fetch_html(domain)
                html = html or ""
                enriched = self.enrich_domain_fully(domain, html)
                with db_session(self.db_path) as conn:
                    domain_data = self.build_domain_data_for_scorer(conn, domain, enriched, html)
                self._save_enrichment_to_db(domain, enriched, domain_data)
                done += 1
                time.sleep(pause_s)
            time.sleep(min(30, 5 * batch_size))
        return done

    def enrich_new_domains_batch(self, limit: int = 50, min_phase1_score: int = 40) -> int:
        with db_session(self.db_path) as conn:
            rows = conn.execute(
                """
                SELECT domain FROM domains
                WHERE (last_enriched IS NULL OR last_enriched = '')
                AND website_status = 'alive'
                AND COALESCE(score, 0) >= ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (min_phase1_score, limit),
            ).fetchall()
            domains = [r["domain"] for r in rows]
        if not domains:
            return 0
        return self.batch_enrich(domains)
