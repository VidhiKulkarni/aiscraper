"""Hiring signals from homepage HTML and public ATS APIs."""

from __future__ import annotations

import re
from typing import Any

import requests
from bs4 import BeautifulSoup


class HiringEnricher:
    HIRING_PLATFORMS = {
        "lever.co": "Lever",
        "greenhouse.io": "Greenhouse",
        "smartrecruiters.com": "SmartRecruiters",
        "workable.com": "Workable",
        "bamboohr.com": "BambooHR",
        "breezy.hr": "Breezy",
        "jobvite.com": "Jobvite",
        "ashbyhq.com": "Ashby",
    }

    @classmethod
    def check_for_hiring_page(cls, domain: str, html_content: str) -> dict[str, Any]:
        result: dict[str, Any] = {
            "is_hiring": False,
            "hiring_platform": None,
            "careers_url": None,
            "job_count": 0,
            "jobs": [],
        }
        soup = BeautifulSoup(html_content, "html.parser")
        all_links = [a.get("href", "") for a in soup.find_all("a", href=True)]

        for link in all_links:
            low = link.lower()
            for platform, name in cls.HIRING_PLATFORMS.items():
                if platform in low:
                    result["is_hiring"] = True
                    result["hiring_platform"] = name
                    break
            if result["is_hiring"]:
                break

        for link in all_links:
            low = link.lower()
            if any(k in low for k in ("career", "job", "hiring", "join-us", "join_us")):
                result["careers_url"] = link
                result["is_hiring"] = True
                break

        if any("linkedin.com/jobs" in link.lower() for link in all_links):
            result["is_hiring"] = True
            if not result["hiring_platform"]:
                result["hiring_platform"] = "LinkedIn"

        lever_match = None
        for link in all_links:
            m = re.search(r"https?://([a-z0-9-]+)\.lever\.co", link, re.I)
            if m:
                lever_match = m.group(1)
                break
        if lever_match:
            jobs = cls.scrape_lever_jobs(lever_match)
            result["jobs"] = jobs
            result["job_count"] = len(jobs)
            result["is_hiring"] = result["is_hiring"] or bool(jobs)

        return result

    @staticmethod
    def scrape_lever_jobs(company_subdomain: str) -> list[dict[str, Any]]:
        try:
            url = f"https://api.lever.co/v0/postings/{company_subdomain}"
            resp = requests.get(url, timeout=8)
            if resp.status_code != 200:
                return []
            jobs = resp.json()
            if not isinstance(jobs, list):
                return []
            return [
                {
                    "title": j.get("text") or j.get("title"),
                    "department": (j.get("categories") or {}).get("team"),
                    "location": (j.get("categories") or {}).get("location"),
                    "posted_date": j.get("createdAt"),
                }
                for j in jobs
            ]
        except (requests.RequestException, ValueError, TypeError):
            return []

    @staticmethod
    def check_linkedin_jobs(company_name: str) -> dict[str, Any]:
        return {"job_count": 0, "recent_postings": []}
