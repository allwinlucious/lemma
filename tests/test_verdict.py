from lemma.verdict import panel_decision, parse_verdict


def test_parses_last_verdict_line():
    t = "VERDICT: CHANGES\nmore\n  VERDICT: APPROVE  \r\n"
    assert parse_verdict(t) == "APPROVE"


def test_lowercase_or_inline_mentions_are_ignored():
    assert parse_verdict("say VERDICT: APPROVE if ok") is None
    assert parse_verdict("verdict: approve") is None
    assert parse_verdict("") is None


def test_panel_unanimous_approve():
    assert panel_decision({"a": "APPROVE", "b": "APPROVE"}) == "approve"


def test_panel_any_changes():
    assert panel_decision({"a": "APPROVE", "b": "CHANGES"}) == "changes"


def test_panel_missing_is_incomplete():
    assert panel_decision({"a": "CHANGES", "b": None}) == "incomplete"
    assert panel_decision({}) == "incomplete"
