"""Run ingest → filter → website enrich → phase-1 score for pending domains."""

from __future__ import annotations

from typing import Any

from discovery.database import db_session, init_db, json_dumps_safe, migrate_domains_columns
from discovery.filter_junk import SpamFilter
from discovery.ml_scorer import get_predictor
from discovery.scorer import StartupScorer
from discovery.website_enricher import WebsiteEnricher


def _bool_int(v: bool) -> int:
    return 1 if v else 0


def _is_postgres_conn(conn) -> bool:
    return conn.__class__.__module__.startswith("psycopg")


def _normalize_domains(domains: list[str] | None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for domain in domains or []:
        d = str(domain or "").lower().strip()
        if d and d not in seen:
            seen.add(d)
            out.append(d)
    return out


def _fetch_rows_for_domains(conn, domains: list[str], limit: int):
    domains = _normalize_domains(domains)
    if not domains:
        return []
    is_pg = _is_postgres_conn(conn)
    ph = "%s" if is_pg else "?"
    placeholders = ", ".join(ph for _ in domains)
    return conn.execute(
        f"""
        SELECT id, domain, html_title, meta_description
        FROM domains
        WHERE domain IN ({placeholders})
          AND {'COALESCE(BTRIM(website_status), \'\')' if is_pg else 'TRIM(COALESCE(website_status, \'\'))'} = ''
        ORDER BY created_at DESC
        LIMIT {ph}
        """,
        (*domains, limit),
    ).fetchall()


def _persist_row(
    conn,
    d: str,
    item: dict[str, Any],
    *,
    website_status: str,
    filter_passed: int,
    spam_reason: str | None,
    score: int,
    rationale: str,
    title: str,
    meta: str,
) -> None:
    whois = item.get("whois") or {}
    age = whois.get("domain_age_days")
    age_sql = int(age) if isinstance(age, (int, float)) and age >= 0 else None
    ph = "%s" if _is_postgres_conn(conn) else "?"

    conn.execute(
        f"""
        UPDATE domains SET
            website_status = {ph},
            html_title = {ph},
            meta_description = {ph},
            text_excerpt = {ph},
            has_about_page = {ph},
            has_hiring_page = {ph},
            has_github_link = {ph},
            has_email_contact = {ph},
            has_mx_valid_email = {ph},
            filter_passed = {ph},
            spam_reason = {ph},
            score = {ph},
            score_rationale = {ph},
            ai_keyword_score = {ph},
            ai_keywords_json = {ph},
            content_quality_score = {ph},
            email_validation_json = {ph},
            redirect_chain_json = {ph},
            js_rendered = {ph},
            whois_json = {ph},
            domain_age_days = {ph},
            updated_at = CURRENT_TIMESTAMP
        WHERE domain = {ph}
        """,
        (
            website_status,
            title,
            meta,
            item.get("text_excerpt") or "",
            _bool_int(item.get("has_about_page", False)),
            _bool_int(item.get("has_hiring_page", False)),
            _bool_int(item.get("has_github_link", False)),
            _bool_int(item.get("has_email_contact", False)),
            _bool_int(item.get("has_mx_valid_email", False)),
            filter_passed,
            spam_reason,
            score,
            rationale,
            int(item.get("ai_keyword_score") or 0),
            json_dumps_safe((item.get("ai_signals") or {}).get("ai_keywords_found")),
            int(item.get("content_quality_score") or 0),
            json_dumps_safe(item.get("email_validation")),
            json_dumps_safe(item.get("redirect_urls")),
            _bool_int(item.get("js_rendered", False)),
            json_dumps_safe(whois) if whois else None,
            age_sql,
            d,
        ),
    )


def run_phase1_enrichment(
    db_path: str,
    limit: int = 100,
    filter_score_threshold: int = 40,
    recheck_after_days: int | None = None,
    domains: list[str] | None = None,
) -> int:
    enricher = WebsiteEnricher()
    updated = 0
    ml = get_predictor(db_path)

    with db_session(db_path) as conn:
        init_db(conn)
        migrate_domains_columns(conn)
        is_pg = _is_postgres_conn(conn)
        if domains:
            rows = _fetch_rows_for_domains(conn, domains, limit)
        elif recheck_after_days is None:
            rows = conn.execute(
                f"""
                SELECT id, domain, html_title, meta_description
                FROM domains
                WHERE website_status IS NULL
                ORDER BY created_at DESC
                LIMIT {"%s" if is_pg else "?"}
                """,
                (limit,),
            ).fetchall()
        else:
            days = max(1, int(recheck_after_days))
            if is_pg:
                rows = conn.execute(
                    """
                    SELECT id, domain, html_title, meta_description
                    FROM domains
                    WHERE
                        NOT (
                            COALESCE(website_status, '') = 'alive'
                            AND COALESCE(filter_passed, 0) = 1
                        )
                        AND (
                            website_status IS NULL
                            OR website_status = 'dead'
                            OR website_status = 'filtered_out'
                            OR COALESCE(BTRIM(text_excerpt), '') = ''
                        )
                        AND updated_at <= (NOW() - (%s * INTERVAL '1 day'))
                    ORDER BY updated_at ASC
                    LIMIT %s
                    """,
                    (days, limit),
                ).fetchall()
            else:
                modifier = f"-{days} days"
                rows = conn.execute(
                    """
                    SELECT id, domain, html_title, meta_description
                    FROM domains
                    WHERE
                        NOT (
                            TRIM(COALESCE(website_status, '')) = 'alive'
                            AND COALESCE(filter_passed, 0) = 1
                        )
                        AND (
                            website_status IS NULL
                            OR website_status = 'dead'
                            OR website_status = 'filtered_out'
                            OR TRIM(COALESCE(text_excerpt, '')) = ''
                        )
                        AND datetime(updated_at) <= datetime('now', ?)
                    ORDER BY updated_at ASC
                    LIMIT ?
                    """,
                    (modifier, limit),
                ).fetchall()

        domains = [r["domain"] for r in rows]
        by_domain = {r["domain"]: dict(r) for r in rows}

        if not domains:
            return 0

        conn.commit()

        batch = enricher.enrich_batch(domains)

        for item in batch:
            d = item["domain"]
            title = item.get("title") or ""
            meta = item.get("meta_description") or ""
            has_content = bool(item.get("text_excerpt"))
            redirects = item.get("redirect_urls") or []

            parked_r, parked_msg = SpamFilter.is_parked_redirect(redirects, title)
            if parked_r:
                _persist_row(
                    conn,
                    d,
                    item,
                    website_status="parked",
                    filter_passed=0,
                    spam_reason=parked_msg,
                    score=0,
                    rationale=parked_msg,
                    title=title,
                    meta=meta,
                )
                updated += 1
                conn.commit()
                continue

            is_spam, reason = SpamFilter.is_likely_spam(d, title, meta)
            http_status = item.get("status")
            filter_score = SpamFilter.get_filter_score(
                d, http_status, title, meta, has_content
            )

            if is_spam or filter_score < filter_score_threshold:
                website_status = "parked" if is_spam else "filtered_out"
                spam_reason = reason if is_spam else f"Low filter score ({filter_score})"
                _persist_row(
                    conn,
                    d,
                    item,
                    website_status=website_status,
                    filter_passed=0,
                    spam_reason=spam_reason,
                    score=filter_score,
                    rationale=spam_reason,
                    title=title,
                    meta=meta,
                )
                updated += 1
                conn.commit()
                continue

            website_status = "alive" if item.get("is_alive") else "dead"
            whois = item.get("whois") or {}
            age = whois.get("domain_age_days")
            if not isinstance(age, (int, float)) or age < 0:
                age = None

            domain_row: dict[str, Any] = {
                "domain": d,
                "website_status": website_status,
                "html_title": title,
                "meta_description": meta,
                "text_excerpt": item.get("text_excerpt") or "",
                "has_about_page": item.get("has_about_page"),
                "has_product_page": item.get("has_product_page"),
                "has_contact_page": item.get("has_contact_page"),
                "has_hiring_page": item.get("has_hiring_page"),
                "has_github_link": item.get("has_github_link"),
                "has_linkedin_link": item.get("has_linkedin_link"),
                "has_twitter_link": item.get("has_twitter_link"),
                "has_email_contact": item.get("has_email_contact"),
                "has_mx_valid_email": item.get("has_mx_valid_email"),
                "ai_signals": item.get("ai_signals") or {},
                "ai_keyword_score": item.get("ai_keyword_score"),
                "content_quality_score": item.get("content_quality_score"),
                "content_word_count": item.get("content_word_count"),
                "content_unique_word_count": item.get("content_unique_word_count"),
                "domain_age_days": age,
                "whois": whois,
            }
            p_ml = ml.predict_real_proba(domain_row)
            if p_ml is not None:
                domain_row["ml_real_prob"] = p_ml
            score, rationale = StartupScorer.score_domain(domain_row)

            _persist_row(
                conn,
                d,
                item,
                website_status=website_status,
                filter_passed=1,
                spam_reason=None,
                score=score,
                rationale=rationale,
                title=title,
                meta=meta,
            )
            if p_ml is not None:
                conn.execute(
                    f"UPDATE domains SET ml_real_prob = {'%s' if is_pg else '?'} WHERE domain = {'%s' if is_pg else '?'}",
                    (p_ml, d),
                )
            updated += 1
            conn.commit()

        conn.commit()

    return updated


def save_human_feedback(db_path: str, domain: str, label: str) -> bool:
    with db_session(db_path) as conn:
        ph = "%s" if _is_postgres_conn(conn) else "?"
        cur = conn.execute(
            f"UPDATE domains SET human_label = {ph}, updated_at = CURRENT_TIMESTAMP WHERE domain = {ph}",
            (label, domain.lower().strip()),
        )
        conn.commit()
        return cur.rowcount > 0


def save_human_feedback_bulk(db_path: str, domains: list[str], label: str) -> int:
    """Apply the same label to many domains."""
    n = 0
    with db_session(db_path) as conn:
        ph = "%s" if _is_postgres_conn(conn) else "?"
        for d in domains:
            cur = conn.execute(
                f"UPDATE domains SET human_label = {ph}, updated_at = CURRENT_TIMESTAMP WHERE domain = {ph}",
                (label, d.lower().strip()),
            )
            n += cur.rowcount
        conn.commit()
    return n
