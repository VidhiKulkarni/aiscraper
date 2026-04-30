from discovery.landing_validation import check_ai_keywords, score_content_quality


def test_ai_keywords_detects_llm():
    html = "<html><body>We build LLM agents and use transformers for NLP.</body></html>"
    r = check_ai_keywords(html)
    assert r["ai_score"] > 0
    assert r["keyword_diversity"] >= 2


def test_content_quality_long_text():
    words = " ".join([f"word{i}" for i in range(250)])
    html = f"<html><body><p>{words}</p></body></html>"
    s = score_content_quality(html)
    assert s >= 10
