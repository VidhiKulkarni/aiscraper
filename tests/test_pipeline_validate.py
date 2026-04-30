"""Skeleton for manual precision checks (spec Phase 1 week 3)."""


def validate_phase1_placeholder():
    """
    Wire-up: load high-score domains from DB and compare to manual_labels.
    Run manually after you have labeled data.
    """
    manual_labels: dict[str, bool] = {}
    high_score_domains: list[str] = []
    if not high_score_domains or not manual_labels:
        return None
    correct = sum(
        1
        for d in high_score_domains
        if d in manual_labels and manual_labels[d] is True
    )
    return correct / len(high_score_domains)
