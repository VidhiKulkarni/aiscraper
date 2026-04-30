"""Phase 2: multi-signal confidence score."""

from __future__ import annotations

import json
from typing import Any


class AdvancedStartupScorer:
    @staticmethod
    def score_startup(domain_data: dict[str, Any]) -> tuple[int, dict[str, int]]:
        breakdown: dict[str, int] = {}
        breakdown["product"] = AdvancedStartupScorer._score_product(domain_data)
        breakdown["team"] = AdvancedStartupScorer._score_team(domain_data)
        breakdown["company"] = AdvancedStartupScorer._score_company(domain_data)
        breakdown["market"] = AdvancedStartupScorer._score_market(domain_data)
        breakdown["momentum"] = AdvancedStartupScorer._score_momentum(domain_data)
        total = sum(breakdown.values())
        return min(100, total), breakdown

    @staticmethod
    def _score_product(data: dict[str, Any]) -> int:
        score = 0
        title = (data.get("html_title") or "").strip()
        if title and len(title) > 10:
            score += 5

        meta_desc = (data.get("meta_description") or "").strip()
        if meta_desc and len(meta_desc) > 30:
            score += 5

        if data.get("has_about_page"):
            score += 5

        text = (data.get("text_excerpt") or "").lower()
        technical = ("model", "api", "algorithm", "neural", "llm", "ml", "inference", "gpt")
        if any(t in text for t in technical):
            score += 5

        ph = data.get("product_hunt") or {}
        if isinstance(ph, dict) and (ph.get("found") or ph.get("on_product_hunt")):
            score += 5
            if int(ph.get("votes") or 0) > 20:
                score += 8

        return min(25, score)

    @staticmethod
    def _score_team(data: dict[str, Any]) -> int:
        score = 0
        github_data = data.get("github") or {}
        accounts = github_data.get("found_accounts") or []
        if accounts:
            score += min(10, len(accounts) * 3)

        if (github_data.get("total_public_repos") or 0) > 5:
            score += 5

        if github_data.get("has_active_development"):
            score += 10
        if int(github_data.get("org_total_stars") or 0) > 50:
            score += 8

        linkedin_data = data.get("linkedin") or {}
        if linkedin_data.get("found"):
            score += 5
        if linkedin_data.get("is_verified"):
            score += 10
            ec = linkedin_data.get("employee_count")
            try:
                if ec is not None and int(ec) > 1:
                    score += 5
            except (TypeError, ValueError):
                pass

        hiring = data.get("hiring") or {}
        if hiring.get("is_hiring"):
            score += 5

        if data.get("founder_emails"):
            score += 5

        return min(30, score)

    @staticmethod
    def _score_company(data: dict[str, Any]) -> int:
        score = 0
        linkedin = data.get("linkedin") or {}
        if linkedin.get("found"):
            score += 5
        if linkedin.get("founded_year"):
            score += 5

        gh = data.get("github") or {}
        if gh.get("found"):
            score += 5

        socials = data.get("social_links") or {}
        if isinstance(socials, dict):
            social_count = sum(1 for v in socials.values() if v)
            score += min(5, social_count)

        return min(20, score)

    @staticmethod
    def _score_market(data: dict[str, Any]) -> int:
        score = 0
        if (data.get("tld") or "").lower() == "ai":
            score += 5

        blob = (
            (data.get("text_excerpt") or "")
            + " "
            + (data.get("html_title") or "")
        ).lower()
        ai_kw = [
            "ai",
            "artificial intelligence",
            "machine learning",
            "llm",
            "gpt",
            "neural",
            "model",
            "automation",
        ]
        mentions = sum(1 for kw in ai_kw if kw in blob)
        score += min(5, mentions)

        jobs = (data.get("hiring") or {}).get("jobs") or []
        extra = 0
        for job in jobs:
            if not isinstance(job, dict):
                continue
            jt = f"{job.get('title', '')} {job.get('department', '')}".lower()
            if any(kw in jt for kw in ai_kw):
                extra += 3
        score += min(5, extra)

        return min(15, score)

    @staticmethod
    def _score_momentum(data: dict[str, Any]) -> int:
        score = 0
        twitter = data.get("twitter") or {}
        if twitter.get("found"):
            score += 3
            try:
                if int(twitter.get("followers") or 0) > 100:
                    score += 3
            except (TypeError, ValueError):
                pass
        if twitter.get("recent_activity"):
            score += 2

        if (data.get("hiring") or {}).get("is_hiring"):
            score += 2

        return min(10, score)

    @staticmethod
    def get_category(score: int) -> str:
        if score >= 80:
            return "Highly Likely"
        if score >= 60:
            return "Likely"
        if score >= 40:
            return "Maybe"
        return "Unlikely"

    @staticmethod
    def breakdown_json(breakdown: dict[str, int]) -> str:
        return json.dumps(breakdown)
