from lemma.verdict import panel_decision, parse_verdict


def test_only_last_line_counts():
    """R6: Only the last non-blank line (with optional markdown emphasis) counts as a verdict."""
    assert parse_verdict("No findings.\nVERDICT: APPROVE\n") == "APPROVE"
    assert parse_verdict("Findings above.\n  VERDICT: CHANGES  \r\n\n   \n") == "CHANGES"
    assert parse_verdict("No findings.\n**VERDICT: APPROVE**\n") == "APPROVE"
    assert parse_verdict("Findings above.\n*VERDICT: CHANGES*\n") == "CHANGES"
    assert parse_verdict("No findings.\n__VERDICT: APPROVE__\n") == "APPROVE"
    assert parse_verdict("Findings above.\n_VERDICT: CHANGES_\n") == "CHANGES"

    assert parse_verdict("VERDICT: APPROVE\nWait, one more thing to check.") is None
    assert parse_verdict("The prompt says:\nVERDICT: CHANGES\nStill reviewing.") is None
    assert parse_verdict("> VERDICT: APPROVE\nStill reviewing.") is None
    assert parse_verdict("Done.\n> VERDICT: APPROVE\n") is None
    assert parse_verdict("Done.\nVERDICT: APPROVE please\n") is None


def test_two_different_verdicts_unparseable():
    """R6: Two different verdict lines in the same reply are unparseable."""
    assert parse_verdict("VERDICT: CHANGES\nmore\n  VERDICT: APPROVE  \r\n") is None
    assert parse_verdict("VERDICT: APPROVE\nActually found a bug:\nVERDICT: CHANGES\n") is None
    assert parse_verdict("**VERDICT: APPROVE**\nWait:\n**VERDICT: CHANGES**\n") is None


def test_earlier_conflicting_verdict_in_formatted_line():
    for line in ("- VERDICT: CHANGES", "VERDICT: CHANGES ✅", "VERDICT:  CHANGES",
                 "VERDICT: _CHANGES_", "- _VERDICT: CHANGES_", "__VERDICT: CHANGES__",
                 "## Verdict: changes!", "«VERDICT: CHANGES»", "verdict: approve; verdict: changes"):
        assert parse_verdict(line + "\nVERDICT: APPROVE") is None, line


def test_earlier_matching_verdict_in_list():
    assert parse_verdict("- verdict: approve\nVERDICT: APPROVE") == "APPROVE"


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
