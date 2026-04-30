"""GitHub REST API: org lookup, activity, and lightweight search."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import requests

from discovery.config import GITHUB_TOKEN


class GitHubEnricher:
    def __init__(self, github_token: str | None = None):
        self.token = (github_token or GITHUB_TOKEN or "").strip()
        self.headers: dict[str, str] = {}
        if self.token:
            self.headers["Authorization"] = f"Bearer {self.token}"
        self.base_url = "https://api.github.com"

    def _get(self, path: str, params: dict | None = None) -> requests.Response | None:
        try:
            r = requests.get(
                f"{self.base_url}{path}",
                headers=self.headers,
                params=params or {},
                timeout=12,
            )
            return r
        except requests.RequestException:
            return None

    def search_users_by_query(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        r = self._get("/search/users", {"q": query, "per_page": limit})
        if not r or r.status_code != 200:
            return []
        items = r.json().get("items") or []
        found: list[dict[str, Any]] = []
        for u in items[:limit]:
            login = u.get("login")
            if not login:
                continue
            detail = self._get(f"/users/{login}")
            pub_repos = 0
            followers = 0
            if detail and detail.status_code == 200:
                dj = detail.json()
                pub_repos = int(dj.get("public_repos") or 0)
                followers = int(dj.get("followers") or 0)
            found.append(
                {
                    "username": login,
                    "url": u.get("html_url"),
                    "public_repos": pub_repos,
                    "followers": followers,
                }
            )
        return found

    def search_founder_by_email(self, emails: list[str]) -> dict[str, Any]:
        result: dict[str, Any] = {
            "found_accounts": [],
            "total_public_repos": 0,
            "total_followers": 0,
            "organizations": [],
        }
        if not self.token:
            return result

        seen: set[str] = set()
        for email in emails:
            local = email.split("@", 1)[0].strip()
            if len(local) < 2:
                continue
            for user in self.search_users_by_query(f"{local} in:email type:user", limit=3):
                login = user["username"]
                if login in seen:
                    continue
                seen.add(login)
                result["found_accounts"].append(user)
                result["total_public_repos"] += int(user.get("public_repos") or 0)
                result["total_followers"] += int(user.get("followers") or 0)
                orgs = self._get_user_orgs(login)
                result["organizations"].extend(orgs)

        return result

    def _get_user_orgs(self, username: str) -> list[str]:
        r = self._get(f"/users/{username}/orgs")
        if not r or r.status_code != 200:
            return []
        return [o.get("login") for o in r.json() if o.get("login")]

    def search_company_org(self, company_name: str, domain: str) -> dict[str, Any]:
        result: dict[str, Any] = {
            "found": False,
            "org_name": None,
            "repos": [],
            "members": 0,
            "created_at": None,
        }
        slug = domain.lower().replace(".ai", "").replace(".", "-")
        candidates = list(
            dict.fromkeys(
                [
                    slug,
                    company_name.lower().replace(" ", "-"),
                    company_name.lower().replace(" ", ""),
                    "".join(c for c in company_name.lower() if c.isalnum() or c == "-"),
                ]
            )
        )
        for term in candidates:
            if not term:
                continue
            r = self._get(f"/orgs/{term}")
            if r and r.status_code == 200:
                org = r.json()
                result["found"] = True
                result["org_name"] = org.get("login")
                result["members"] = int(org.get("public_members_count") or 0)
                result["created_at"] = org.get("created_at")
                result["repos"] = self._get_org_repos(term)
                break

        return result

    def _get_org_repos(self, org_name: str, limit: int = 10) -> list[dict[str, Any]]:
        r = self._get(f"/orgs/{org_name}/repos", {"sort": "stars", "per_page": limit})
        if not r or r.status_code != 200:
            return []
        return [
            {
                "name": x.get("name"),
                "stars": x.get("stargazers_count"),
                "url": x.get("html_url"),
                "language": x.get("language"),
            }
            for x in r.json()[:limit]
        ]

    def _last_commit_days_ago(self, org: str, repo: str) -> int | None:
        r = self._get(f"/repos/{org}/{repo}/commits", {"per_page": 1})
        if not r or r.status_code != 200:
            return None
        data = r.json()
        if not isinstance(data, list) or not data:
            return None
        raw = (data[0].get("commit") or {}).get("committer", {}).get("date")
        if not raw:
            return None
        try:
            ts = raw.replace("Z", "+00:00")
            dt = datetime.fromisoformat(ts)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            return max(0, (now - dt).days)
        except (ValueError, TypeError):
            return None

    def check_org_activity(self, org_name: str, max_repos: int = 8) -> dict[str, Any]:
        stats: dict[str, Any] = {
            "total_stars": 0,
            "avg_stars": 0.0,
            "repos_with_activity": 0,
            "last_commit_days_ago": 999,
            "has_active_development": False,
        }
        repos = self._get_org_repos(org_name, limit=max_repos)
        if not repos:
            return stats
        min_days = 999
        for r in repos:
            name = r.get("name")
            if not name:
                continue
            stats["total_stars"] += int(r.get("stars") or 0)
            days = self._last_commit_days_ago(org_name, name)
            if days is not None:
                min_days = min(min_days, days)
                if days < 30:
                    stats["repos_with_activity"] += 1
        stats["avg_stars"] = stats["total_stars"] / max(len(repos), 1)
        stats["last_commit_days_ago"] = min_days if min_days < 999 else 999
        stats["has_active_development"] = min_days < 60
        return stats
