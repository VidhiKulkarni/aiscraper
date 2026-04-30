"""Heuristic spam / parked-domain filtering."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_PARKED_FILE = _PROJECT_ROOT / "data" / "parked_domains.txt"


@lru_cache(maxsize=4)
def load_known_parked_hosts(parked_file: str | None = None) -> frozenset[str]:
    path = Path(parked_file) if (parked_file and str(parked_file).strip()) else _DEFAULT_PARKED_FILE
    hosts: list[str] = []
    if not path.is_file():
        return frozenset(
            {
                "sedo.com",
                "afternic.com",
                "godaddy.com",
                "parkingcrew.net",
                "bodis.com",
                "flippa.com",
            }
        )
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        hosts.append(line.lower())
    return frozenset(hosts)


class SpamFilter:
    PARKED_KEYWORDS = [
        "parked",
        "forsale",
        "coming soon",
        "placeholder",
        "under construction",
        "this domain",
        "registrar",
        "domain is for sale",
        "buy this domain",
    ]

    SPAM_PATTERNS = [
        (r"^\d+$", "all numbers"),
        (r"^[a-z]{20,}$", "long random string"),
        (r"^[a-z]\d{10,}$", "letter + long number"),
        (r"(test|demo|temp|tmp|xxx|yyy)", "test/temp marker"),
    ]

    GENERIC_DOMAINS = {
        "ai.ai",
        "new.ai",
        "app.ai",
        "test.ai",
        "api.ai",
        "next.ai",
        "my.ai",
        "the.ai",
        "web.ai",
        "tool.ai",
        "aiai.ai",
        "ailab.ai",
    }

    @staticmethod
    def is_likely_spam(domain: str, html_title: str = "", meta_desc: str = "") -> tuple[bool, str]:
        d = domain.lower().strip()
        if d in SpamFilter.GENERIC_DOMAINS:
            return True, "Generic/reserved name"

        domain_name = d.rsplit(".", 1)[0] if "." in d else d

        for pattern, label in SpamFilter.SPAM_PATTERNS:
            if re.search(pattern, domain_name, re.I):
                return True, f"Matches spam pattern: {label}"

        text_to_check = f"{html_title} {meta_desc}".lower()
        for keyword in SpamFilter.PARKED_KEYWORDS:
            if keyword in text_to_check:
                return True, f"Parked keyword: {keyword}"

        if len(set(domain_name)) <= 3 and len(domain_name) > 10:
            return True, "Repetitive/spam-like pattern"

        if any(x in domain_name for x in ["sedo", "godaddy", "flippa"]):
            return True, "Reseller domain"

        return False, "Passes spam check"

    @staticmethod
    def get_filter_score(
        domain: str,
        http_status: int | None,
        html_title: str,
        meta_desc: str,
        has_content: bool,
    ) -> int:
        score = 0
        if http_status == 200:
            score += 25
        elif http_status in (301, 302, 303, 307, 308):
            score -= 20
        elif http_status is not None:
            score -= 30

        if has_content and html_title:
            score += 30

        if html_title and len(html_title) > 5 and html_title.lower() != domain.lower():
            score += 15

        if meta_desc and len(meta_desc) > 10:
            score += 15

        domain_name = domain.lower().replace(".ai", "").split(".")[0]
        if 3 <= len(domain_name) <= 15:
            score += 10

        return min(100, max(0, score))

    @staticmethod
    def is_parked_redirect(redirect_urls: list[str], html_title: str = "") -> tuple[bool, str]:
        try:
            from discovery.config import PARKED_HOSTS_FILE
        except ImportError:
            PARKED_HOSTS_FILE = ""
        hosts = load_known_parked_hosts(PARKED_HOSTS_FILE or None)
        for url in redirect_urls:
            low = url.lower()
            if any(h in low for h in hosts):
                return True, f"Redirect to known parking host: {url[:80]}"
        t = (html_title or "").lower()
        if t and any(x in t for x in ["parked", "for sale", "coming soon", "domain is for sale"]):
            return True, "Parked title signal"
        return False, ""

