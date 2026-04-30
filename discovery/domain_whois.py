"""Optional WHOIS metadata (domain age). Slow / rate-limited — use sparingly."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def lookup_whois(domain: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "registered_date": None,
        "domain_age_days": -1,
        "is_brand_new": False,
        "registrant_name": None,
        "registrant_org": None,
        "error": None,
    }
    try:
        import whois
    except ImportError:
        out["error"] = "python-whois not installed"
        return out

    try:
        w = whois.whois(domain)
        created = w.creation_date
        if isinstance(created, list):
            created = created[0]
        if created is None:
            return out
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        age_days = max(0, (now - created).days)
        out["registered_date"] = created.isoformat()
        out["domain_age_days"] = age_days
        out["is_brand_new"] = age_days < 90
        out["registrant_name"] = getattr(w, "name", None) or getattr(w, "registrant_name", None)
        out["registrant_org"] = getattr(w, "org", None) or getattr(w, "registrant_organization", None)
    except Exception as e:
        out["error"] = str(e)[:200]
    return out
