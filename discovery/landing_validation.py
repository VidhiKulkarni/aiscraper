"""AI keyword density, content quality, email MX checks, redirect chain helpers."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

_AI_KEYWORDS: dict[str, int] = {
    "ai": 10,
    "artificial intelligence": 15,
    "machine learning": 12,
    "ml": 8,
    "model": 8,
    "llm": 10,
    "gpt": 10,
    "neural": 10,
    "deep learning": 12,
    "algorithm": 6,
    "automation": 5,
    "nlp": 10,
    "vision": 8,
    "embeddings": 10,
    "transformer": 10,
    "prompt": 8,
}


def check_ai_keywords(html_content: str) -> dict[str, Any]:
    text = html_content.lower()
    score = 0
    mentions: dict[str, int] = {}
    for keyword, weight in _AI_KEYWORDS.items():
        count = text.count(keyword)
        if count > 0:
            mentions[keyword] = count
            score += min(count, 3) * weight
    return {
        "ai_score": min(50, score),
        "ai_keywords_found": mentions,
        "keyword_diversity": len(mentions),
    }


def score_content_quality(html_content: str) -> int:
    soup = BeautifulSoup(html_content, "html.parser")
    for tag in soup.find_all(["script", "style", "meta", "noscript"]):
        tag.decompose()
    text = soup.get_text(separator=" ")
    words = text.split()
    n_words = len(words)
    score = 0
    if n_words > 500:
        score += 20
    elif n_words > 200:
        score += 10
    elif n_words > 100:
        score += 5
    lower_tokens = [w.lower() for w in words if w.strip()]
    unique_words = len(set(lower_tokens))
    uniqueness = unique_words / max(n_words, 1)
    if uniqueness > 0.7:
        score += 15
    elif uniqueness > 0.5:
        score += 8
    sentences = text.count(".")
    sentence_ratio = sentences / max(n_words / 100, 1)
    if 0.5 < sentence_ratio < 2.0:
        score += 10
    return min(50, score)


def _mx_exists(mail_host: str) -> bool:
    try:
        import dns.resolver

        res = dns.resolver.Resolver()
        res.timeout = 2.0
        res.lifetime = 3.0
        ans = res.resolve(mail_host, "MX")
        return len(ans) > 0
    except Exception:
        return False


def validate_emails(html_content: str, site_domain: str) -> dict[str, Any]:
    pattern = r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}"
    raw = list(set(re.findall(pattern, html_content)))
    skip_suffix = (
        "example.com",
        "test.com",
        "localhost",
        "sentry.io",
        "wixpress.com",
        "schema.org",
    )
    emails_found: list[str] = []
    valid_emails: list[str] = []
    for email in raw:
        low = email.lower()
        if any(low.endswith("@" + s) or s in low for s in skip_suffix):
            continue
        if ".." in low:
            continue
        emails_found.append(email)
        dom = low.split("@", 1)[-1]
        if dom and _mx_exists(dom):
            valid_emails.append(email)
    return {
        "emails_found": emails_found[:20],
        "valid_emails": valid_emails[:10],
        "has_contact_email": len(emails_found) > 0,
        "has_mx_valid_email": len(valid_emails) > 0,
    }


def redirect_chain_urls(response: Any) -> list[str]:
    """Collect redirect + final URLs from a requests Response."""
    urls: list[str] = []
    try:
        for h in response.history:
            urls.append(h.url)
        urls.append(response.url)
    except Exception:
        pass
    return urls


def looks_like_spa_shell(html: str) -> bool:
    h = html[:8000].lower()
    return any(
        x in h
        for x in (
            "id=\"root\"",
            "id='root'",
            "__next",
            "data-reactroot",
            "ng-app",
            "nuxt",
            "vite",
        )
    )


def fetch_html_playwright(url: str, timeout_ms: int = 15000) -> str | None:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
                page.wait_for_timeout(800)
                return page.content()
            finally:
                browser.close()
    except Exception:
        return None
