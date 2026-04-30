"""LinkedIn signals: official API when token is set; otherwise empty stub."""

from __future__ import annotations

from typing import Any

import requests

from discovery.config import LINKEDIN_ACCESS_TOKEN


class LinkedInAPIEnricher:
    """
    LinkedIn Marketing / Partner APIs require approved apps.
    organizationLookupByWebsite is not generally available on consumer keys;
    this class calls it when LINKEDIN_ACCESS_TOKEN is set and returns
    structured empty results otherwise.
    """

    def __init__(self, access_token: str | None = None):
        self.token = (access_token or LINKEDIN_ACCESS_TOKEN or "").strip()
        self.headers = (
            {"Authorization": f"Bearer {self.token}", "X-Restli-Protocol-Version": "2.0.0"}
            if self.token
            else {}
        )

    def search_company_by_domain(self, domain: str) -> dict[str, Any]:
        result: dict[str, Any] = {
            "found": False,
            "is_verified": False,
            "company_id": None,
            "name": None,
            "employee_count": None,
            "founded_year": None,
            "description": None,
            "linkedin_url": None,
        }
        if not self.token:
            return result

        try:
            url = "https://api.linkedin.com/v2/organizationLookup"
            params = {"domains": f"https://{domain}"}
            resp = requests.get(url, headers=self.headers, params=params, timeout=10)
            if resp.status_code != 200:
                return result
            data = resp.json()
            elements = data.get("elements") or data.get("results") or []
            if not elements:
                return result
            first = elements[0]
            org_id = first.get("organization") or first.get("id")
            if org_id is None:
                return result
            result["found"] = True
            result["is_verified"] = True
            result["company_id"] = str(org_id)
            result["linkedin_url"] = f"https://www.linkedin.com/company/{org_id}/"
            details = self._get_org_details(str(org_id))
            result.update({k: v for k, v in details.items() if v is not None})
        except (requests.RequestException, ValueError, KeyError):
            pass

        return result

    def _get_org_details(self, company_id: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        try:
            url = f"https://api.linkedin.com/v2/organizations/{company_id}"
            resp = requests.get(url, headers=self.headers, timeout=10)
            if resp.status_code != 200:
                return out
            data = resp.json()
            out["name"] = data.get("localizedName") or data.get("name")
            out["employee_count"] = data.get("staffCountRange") or data.get("employeeCount")
            out["founded_year"] = data.get("foundedOn", {}).get("year") if isinstance(data.get("foundedOn"), dict) else data.get("foundedYear")
            out["description"] = data.get("localizedDescription") or data.get("description")
        except (requests.RequestException, ValueError, KeyError):
            pass
        return out
