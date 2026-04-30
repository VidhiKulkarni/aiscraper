"""Phase 1: score from website signals + landing validation."""

from __future__ import annotations

from typing import Any


class StartupScorer:
    @staticmethod
    def score_domain(domain_data: dict[str, Any]) -> tuple[int, str]:
        score = 0
        reasons: list[str] = []

        ws = domain_data.get("website_status")
        age = domain_data.get("domain_age_days")
        is_new_domain = isinstance(age, (int, float)) and 0 <= age <= 21

        # 1) Functional / technical validity
        if ws == "alive":
            score += 22
            reasons.append("Website alive")
        else:
            if is_new_domain:
                # New domains can be pre-launch; avoid hard-failing too early.
                reasons.append("Website not live yet (new domain, watchlist)")
                return 20, " | ".join(reasons)
            reasons.append("No live website")
            return 0, " | ".join(reasons)

        # 2) Presence of key pages/content (semantic equivalents)
        structure_points = 0
        if domain_data.get("has_about_page"):
            structure_points += 8
        if domain_data.get("has_product_page"):
            structure_points += 10
        if domain_data.get("has_contact_page"):
            structure_points += 8
        if domain_data.get("has_hiring_page"):
            structure_points += 6
        if structure_points:
            score += structure_points
            reasons.append(f"Site structure signals (+{structure_points})")

        # 3) Content amount + depth
        cq = int(domain_data.get("content_quality_score") or 0)
        word_count = int(domain_data.get("content_word_count") or 0)
        unique_words = int(domain_data.get("content_unique_word_count") or 0)
        if word_count >= 140 and unique_words >= 80:
            score += 20
            reasons.append("Substantial website content")
        elif word_count >= 70 and unique_words >= 40:
            score += 12
            reasons.append("Moderate website content")
        elif cq >= 10:
            score += 8
            reasons.append("Some meaningful copy")
        else:
            if is_new_domain:
                score += 4
                reasons.append("Thin content but likely early-stage")
            else:
                score -= 8
                reasons.append("Thin/placeholder-like content")

        title = (domain_data.get("html_title") or "").strip()
        if title and len(title) > 10:
            score += 6
            reasons.append("Non-placeholder title")

        # 4) Social / external presence
        social_points = 0
        if domain_data.get("has_github_link") in (1, True):
            social_points += 6
        if domain_data.get("has_linkedin_link") in (1, True):
            social_points += 6
        if domain_data.get("has_twitter_link") in (1, True):
            social_points += 4
        if social_points:
            score += social_points
            reasons.append(f"External footprint (+{social_points})")

        # 5) Founder/contact signals
        if domain_data.get("has_mx_valid_email") in (1, True):
            score += 10
            reasons.append("Verified contact email")
        elif domain_data.get("has_email_contact") in (1, True):
            score += 5
            reasons.append("Contact email present")

        # 6) Customer/traction hints (best-effort from text)
        text = (domain_data.get("text_excerpt") or "").lower()
        traction_terms = ("customers", "trusted by", "case study", "partners", "clients")
        if any(t in text for t in traction_terms):
            score += 8
            reasons.append("Traction/customer signal")

        # 7) Time-aware signal: don't punish fresh domains too hard
        if age is not None and isinstance(age, (int, float)) and age >= 0:
            if age <= 7:
                score += 6
                reasons.append("Very recent registration")
            elif age <= 45:
                score += 4
                reasons.append("Recent registration")
            elif age > 3650:
                score -= 6
                reasons.append("Very old domain")

        # Preserve optional AI/ML components as supporting signals (non-binary).
        ai_sig = domain_data.get("ai_signals") or {}
        ai_pts = int(ai_sig.get("ai_score") or domain_data.get("ai_keyword_score") or 0)
        if ai_pts > 20:
            score += 4
            reasons.append("AI-term relevance")
        w = domain_data.get("whois") or {}
        if w.get("is_brand_new"):
            score += 4
            reasons.append("WHOIS: brand new")

        ml_p = domain_data.get("ml_real_prob")
        if ml_p is not None and isinstance(ml_p, (int, float)):
            if ml_p >= 0.7:
                score += int(min(10, (ml_p - 0.5) * 30))
                reasons.append("ML: likely real")
            elif ml_p <= 0.35:
                score -= int(min(10, (0.5 - ml_p) * 30))
                reasons.append("ML: likely spam")

        return min(100, max(0, score)), " | ".join(reasons)
