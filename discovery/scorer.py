"""Phase 1: VC-oriented domain scoring from website + basic enrichments."""

from __future__ import annotations

from typing import Any


class StartupScorer:
    VERTICAL_WEIGHT = 0.30
    COMMERCIAL_WEIGHT = 0.25
    PRODUCT_WEIGHT = 0.20
    FOUNDER_WEIGHT = 0.15
    MOMENTUM_WEIGHT = 0.10

    @staticmethod
    def _text_blob(domain_data: dict[str, Any]) -> str:
        parts = [
            domain_data.get("html_title") or "",
            domain_data.get("meta_description") or "",
            domain_data.get("text_excerpt") or "",
        ]
        return " ".join(str(p) for p in parts).lower()

    @staticmethod
    def _count_terms(text: str, terms: tuple[str, ...]) -> int:
        return sum(1 for term in terms if term in text)

    @staticmethod
    def _clip_0_5(value: float) -> float:
        return max(0.0, min(5.0, value))

    @staticmethod
    def _recommendation(overall: int, risk: str) -> str:
        if overall >= 85 and risk != "High":
            return "Reach Out Immediately"
        if overall >= 65:
            return "Review"
        if overall >= 45:
            return "Monitor"
        return "Ignore"

    @staticmethod
    def score_domain(domain_data: dict[str, Any]) -> tuple[int, str]:
        score = 0.0
        reasons: list[str] = []

        ws = domain_data.get("website_status")
        age = domain_data.get("domain_age_days")
        is_new_domain = isinstance(age, (int, float)) and 0 <= age <= 21
        text = StartupScorer._text_blob(domain_data)

        if ws != "alive":
            if is_new_domain:
                return 20, "site=not_live_new_domain | risk=Medium | action=Monitor"
            return 0, "site=not_live | risk=High | action=Ignore"

        score += 10
        reasons.append("Website alive")

        structure_points = 0.0
        if domain_data.get("has_about_page"):
            structure_points += 1.0
        if domain_data.get("has_product_page"):
            structure_points += 1.4
        if domain_data.get("has_contact_page"):
            structure_points += 1.0
        if domain_data.get("has_hiring_page"):
            structure_points += 0.8

        cq = int(domain_data.get("content_quality_score") or 0)
        word_count = int(domain_data.get("content_word_count") or 0)
        unique_words = int(domain_data.get("content_unique_word_count") or 0)
        content_depth = 0.0
        if word_count >= 140 and unique_words >= 80:
            content_depth = 5.0
        elif word_count >= 70 and unique_words >= 40:
            content_depth = 3.5
        elif cq >= 10:
            content_depth = 2.5
        elif is_new_domain:
            content_depth = 1.5

        title = (domain_data.get("html_title") or "").strip()
        if title and len(title) > 10:
            score += 1.0

        social_points = 0.0
        if domain_data.get("has_linkedin_link") in (1, True):
            social_points += 1.4
        if domain_data.get("has_twitter_link") in (1, True):
            social_points += 0.8

        vertical_terms = (
            "claims adjudication",
            "radiology workflow",
            "cpq automation",
            "legal discovery",
            "underwriting",
            "prior authorization",
            "rfp generation",
            "procurement compliance",
            "tax reconciliation",
            "freight dispatch",
            "healthcare",
            "insurance",
            "legal",
            "construction",
            "logistics",
            "government",
            "defense",
            "accounting",
            "clinic",
            "claims",
            "ehr",
            "epic",
            "guidewire",
            "quickbooks",
            "servicetitan",
            "hubspot",
            "salesforce",
            "compliance",
        )
        role_terms = (
            "adjuster",
            "radiologist",
            "attorney",
            "paralegal",
            "broker",
            "underwriter",
            "revenue cycle",
            "procurement team",
            "tax preparer",
            "dispatcher",
            "field ops",
        )
        horizontal_penalty_terms = (
            "for everyone",
            "general purpose",
            "all-in-one ai platform",
            "build any ai workflow",
            "foundation model",
            "developer infrastructure",
            "llm platform",
        )
        vertical_hits = StartupScorer._count_terms(text, vertical_terms)
        role_hits = StartupScorer._count_terms(text, role_terms)
        horizontal_hits = StartupScorer._count_terms(text, horizontal_penalty_terms)

        workflow_terms = (
            "workflow",
            "submission",
            "review",
            "triage",
            "intake",
            "reconciliation",
            "denials",
            "documentation",
            "billing",
            "claims processing",
            "prior auth",
            "collections",
            "dispatch",
        )
        specificity_score = StartupScorer._clip_0_5(
            (vertical_hits * 0.45) + (role_hits * 0.45) + (StartupScorer._count_terms(text, workflow_terms) * 0.25)
        )
        vertical_ai = StartupScorer._clip_0_5(0.6 + vertical_hits * 0.35 + role_hits * 0.45 + specificity_score * 0.3 - horizontal_hits * 0.9)

        roi_terms = (
            "reduce",
            "save hours",
            "increase collections",
            "reduce denials",
            "improve utilization",
            "automate documentation",
            "automate claims",
            "roi",
            "cost savings",
        )
        spend_vertical_terms = (
            "legal",
            "finance",
            "consulting",
            "healthcare",
            "insurance",
            "government",
            "payments",
            "e-commerce",
            "customer support",
            "tax",
            "real estate",
            "home services",
        )
        compliance_terms = ("hipaa", "soc 2", "soc2", "finra", "fedramp", "gdpr", "pci")
        pricing_terms = ("pricing", "/pricing", "per seat", "/month", "/year", "enterprise plan", "request quote")
        commercial_viability = StartupScorer._clip_0_5(
            0.5
            + StartupScorer._count_terms(text, spend_vertical_terms) * 0.35
            + StartupScorer._count_terms(text, roi_terms) * 0.45
            + StartupScorer._count_terms(text, compliance_terms) * 0.45
            + StartupScorer._count_terms(text, pricing_terms) * 0.30
        )

        maturity_terms = (
            "case study",
            "customer story",
            "integrations",
            "api",
            "docs",
            "documentation",
            "tutorial",
            "changelog",
            "product video",
            "dashboard",
            "sign in",
            "login",
            "book demo",
            "customer logos",
            "trusted by",
        )
        weak_maturity_terms = ("coming soon", "waitlist only", "join waitlist", "stealth", "under construction")
        product_maturity = StartupScorer._clip_0_5(
            0.4
            + content_depth * 0.25
            + structure_points * 0.45
            + StartupScorer._count_terms(text, maturity_terms) * 0.30
            - StartupScorer._count_terms(text, weak_maturity_terms) * 0.8
        )

        founder_terms = (
            "founder",
            "co-founder",
            "team",
            "our team",
            "former",
            "ex-google",
            "ex-openai",
            "ex-anthropic",
            "ex-meta",
            "ex-microsoft",
            "ex-nvidia",
            "ex-palantir",
            "ex-databricks",
            "stanford",
            "mit",
            "berkeley",
            "cmu",
            "phd",
            "operator",
            "built at",
        )
        founder_hits = StartupScorer._count_terms(text, founder_terms)
        founder_execution = 0.0
        if founder_hits >= 6:
            founder_execution = 4.6
        elif founder_hits >= 4:
            founder_execution = 3.4
        elif founder_hits >= 2:
            founder_execution = 2.4
        elif domain_data.get("has_about_page"):
            founder_execution = 1.4
        if specificity_score >= 2.0:
            founder_execution += 0.4
        if social_points >= 2.2:
            founder_execution += 0.4
        founder_execution = StartupScorer._clip_0_5(founder_execution)

        momentum_terms = (
            "customers",
            "trusted by",
            "testimonials",
            "pilot",
            "private beta",
            "early access",
            "hiring",
            "careers",
            "product hunt",
            "waitlist",
        )
        momentum = StartupScorer._clip_0_5(
            0.3 + StartupScorer._count_terms(text, momentum_terms) * 0.35 + (1.0 if domain_data.get("has_hiring_page") else 0.0)
        )

        weighted = (
            vertical_ai * StartupScorer.VERTICAL_WEIGHT
            + commercial_viability * StartupScorer.COMMERCIAL_WEIGHT
            + product_maturity * StartupScorer.PRODUCT_WEIGHT
            + founder_execution * StartupScorer.FOUNDER_WEIGHT
            + momentum * StartupScorer.MOMENTUM_WEIGHT
        )
        score += weighted * 18.0

        if isinstance(age, (int, float)) and age >= 0:
            if age <= 7:
                score += 5
            elif age <= 45:
                score += 3
            elif age > 3650:
                score -= 4

        ai_sig = domain_data.get("ai_signals") or {}
        ai_pts = int(ai_sig.get("ai_score") or domain_data.get("ai_keyword_score") or 0)
        if ai_pts > 20:
            score += 2
        w = domain_data.get("whois") or {}
        if w.get("is_brand_new"):
            score += 2

        ml_p = domain_data.get("ml_real_prob")
        if ml_p is not None and isinstance(ml_p, (int, float)):
            if ml_p >= 0.7:
                score += float(min(10, (ml_p - 0.5) * 30))
            elif ml_p <= 0.35:
                score -= float(min(10, (0.5 - ml_p) * 30))

        red_flags = 0
        if vertical_ai <= 1.5:
            red_flags += 1
        if specificity_score <= 1.0:
            red_flags += 1
        if commercial_viability <= 1.5:
            red_flags += 1
        if product_maturity <= 1.5 and not is_new_domain:
            red_flags += 1
        if founder_execution <= 1.0:
            red_flags += 1
        if "waitlist" in text and product_maturity <= 2.0:
            red_flags += 1
        if horizontal_hits >= 2:
            red_flags += 1

        if red_flags >= 4:
            risk = "High"
        elif red_flags >= 2:
            risk = "Medium"
        else:
            risk = "Low"

        final_score = min(100, max(0, int(round(score))))
        action = StartupScorer._recommendation(final_score, risk)

        reasons.append(
            "dims="
            f"vertical:{vertical_ai:.1f},"
            f"commercial:{commercial_viability:.1f},"
            f"maturity:{product_maturity:.1f},"
            f"founder:{founder_execution:.1f},"
            f"momentum:{momentum:.1f},"
            f"specificity:{specificity_score:.1f}"
        )
        reasons.append(f"risk={risk}")
        reasons.append(f"action={action}")
        return final_score, " | ".join(reasons)
