"""Fetch homepages and extract lightweight + validation signals."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from discovery.config import ENABLE_WHOIS_ENRICH, USE_PLAYWRIGHT
from discovery.domain_whois import lookup_whois
from discovery.landing_validation import (
    check_ai_keywords,
    fetch_html_playwright,
    looks_like_spa_shell,
    redirect_chain_urls,
    score_content_quality,
    validate_emails,
)


class WebsiteEnricher:
    def __init__(self, timeout: int = 8, max_workers: int = 8):
        self.timeout = timeout
        self.max_workers = max_workers
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (compatible; StartupDiscoveryBot/1.0; +https://example.com/bot)",
                "Accept": "text/html,application/xhtml+xml",
            }
        )

    def _parse_html(
        self,
        html: str,
        base_url: str,
        email_info: dict[str, Any],
    ) -> dict[str, Any]:
        soup = BeautifulSoup(html, "html.parser")
        title = ""
        title_tag = soup.find("title")
        if title_tag:
            title = title_tag.get_text(strip=True)[:200]

        meta_desc = ""
        meta = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
        if meta and meta.get("content"):
            meta_desc = meta["content"].strip()[:500]

        body = soup.find("body")
        text_excerpt = ""
        if body:
            text_excerpt = body.get_text(separator=" ", strip=True)[:500]

        all_links: list[str] = []
        for a in soup.find_all("a", href=True):
            href = a["href"].strip()
            joined = urljoin(base_url, href)
            all_links.append(joined.lower())

        link_blob = " ".join(all_links)
        has_about = any(x in link_blob for x in ["/about", "about-us", "about_us", "/company"])
        has_product = any(
            x in link_blob
            for x in ["/product", "/products", "/platform", "/solution", "/solutions", "/service", "/services"]
        )
        has_contact = any(
            x in link_blob
            for x in ["/contact", "mailto:", "/book-demo", "/demo", "/schedule", "/talk-to-sales"]
        )
        has_hiring = any(
            x in link_blob
            for x in ["careers", "/jobs", "/job/", "hiring", "greenhouse.io", "lever.co"]
        )
        has_github = any("github.com" in link for link in all_links)
        has_linkedin = any("linkedin.com" in link for link in all_links)
        has_twitter = any(("twitter.com" in link) or ("x.com/" in link) for link in all_links)

        ai_signals = check_ai_keywords(html)
        content_quality = score_content_quality(html)
        word_tokens = re.findall(r"\b[a-zA-Z0-9]{2,}\b", text_excerpt.lower())
        content_word_count = len(word_tokens)
        unique_word_count = len(set(word_tokens))

        return {
            "title": title,
            "meta_description": meta_desc,
            "text_excerpt": text_excerpt,
            "has_about_page": has_about,
            "has_product_page": has_product,
            "has_contact_page": has_contact,
            "has_hiring_page": has_hiring,
            "has_github_link": has_github,
            "has_linkedin_link": has_linkedin,
            "has_twitter_link": has_twitter,
            "has_email_contact": bool(email_info.get("has_contact_email")),
            "has_mx_valid_email": bool(email_info.get("has_mx_valid_email")),
            "ai_signals": ai_signals,
            "ai_keyword_score": ai_signals.get("ai_score", 0),
            "content_quality_score": content_quality,
            "content_word_count": content_word_count,
            "content_unique_word_count": unique_word_count,
            "email_validation": email_info,
        }

    def enrich_domain(self, domain: str) -> dict[str, Any]:
        result: dict[str, Any] = {
            "domain": domain,
            "status": None,
            "title": "",
            "meta_description": "",
            "has_about_page": False,
            "has_product_page": False,
            "has_contact_page": False,
            "has_hiring_page": False,
            "text_excerpt": "",
            "has_github_link": False,
            "has_linkedin_link": False,
            "has_twitter_link": False,
            "has_email_contact": False,
            "has_mx_valid_email": False,
            "is_alive": False,
            "final_url": None,
            "redirect_urls": [],
            "error": None,
            "ai_signals": {},
            "ai_keyword_score": 0,
            "content_quality_score": 0,
            "email_validation": {},
            "whois": {},
            "js_rendered": False,
        }

        url = f"https://{domain}"
        try:
            resp = self.session.get(url, timeout=self.timeout, allow_redirects=True)
            result["status"] = resp.status_code
            result["final_url"] = resp.url
            result["redirect_urls"] = redirect_chain_urls(resp)

            if resp.status_code != 200:
                result["error"] = f"HTTP {resp.status_code}"
                return result

            html = resp.text
            email_info = validate_emails(html, domain)
            parsed = self._parse_html(html, resp.url, email_info)
            result.update(parsed)
            result["is_alive"] = True

            cq = result.get("content_quality_score") or 0
            if USE_PLAYWRIGHT and cq < 8 and looks_like_spa_shell(html):
                js_html = fetch_html_playwright(url)
                if js_html:
                    email_js = validate_emails(js_html, domain)
                    reparsed = self._parse_html(js_html, resp.url, email_js)
                    if (reparsed.get("content_quality_score") or 0) > cq:
                        result.update(reparsed)
                        result["js_rendered"] = True
                        result["email_validation"] = email_js
                        result["has_email_contact"] = bool(email_js.get("has_contact_email"))
                        result["has_mx_valid_email"] = bool(email_js.get("has_mx_valid_email"))

            if ENABLE_WHOIS_ENRICH:
                result["whois"] = lookup_whois(domain)

        except requests.Timeout:
            result["error"] = "Timeout"
        except requests.ConnectionError:
            result["error"] = "Connection error"
        except Exception as e:
            result["error"] = str(e)

        return result

    def enrich_batch(self, domains: list[str]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {executor.submit(self.enrich_domain, d): d for d in domains}
            for future in as_completed(futures):
                results.append(future.result())
                time.sleep(0.05)
        return results
