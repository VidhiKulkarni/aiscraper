from discovery.filter_junk import SpamFilter


def test_generic_domain_spam():
    is_spam, _ = SpamFilter.is_likely_spam("test.ai")
    assert is_spam


def test_brandable_passes():
    is_spam, _ = SpamFilter.is_likely_spam("acmecorp.ai", "Acme — AI for teams", "We build agents.")
    assert not is_spam


def test_filter_score_http200():
    s = SpamFilter.get_filter_score(
        "acme.ai",
        200,
        "Acme AI",
        "Short desc here",
        True,
    )
    assert s >= 40
