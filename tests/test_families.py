from __future__ import annotations

from lemma.families import classify, independent, load_families


def test_classify_examples():
    t = load_families()
    assert classify("claude-opus-5-5-high", t) == ("claude", "strong")
    assert classify("gemini-4-neon-high", t) == ("gemini", "strong")
    assert classify("gpt-6.2-sol", t) == ("gpt", "mid")
    assert classify("sonnet", t) == ("claude", "mid")


def test_unknown_model_returns_none():
    assert classify("llama-9", load_families()) is None


def test_first_match_wins():
    t = [
        {"pattern": "x-*-fast", "family": "x", "tier": "fast"},
        {"pattern": "x-*", "family": "x", "tier": "mid"},
    ]
    assert classify("x-1-fast", t) == ("x", "fast")
    assert classify("x-1", t) == ("x", "mid")


def test_independent():
    assert independent({"family": "a"}, {"family": "b"})
    assert not independent({"family": "a"}, {"family": "a"})


def test_fable_alias_and_ids_are_claude_strong():
    t = load_families()
    assert classify("fable", t) == ("claude", "strong")
    assert classify("claude-fable-5-2", t) == ("claude", "strong")


def test_argon_is_gemini_strong():
    t = load_families()
    assert classify("gemini-4-argon", t) == ("gemini", "strong")
    assert classify("gemini-pro-orchestrator-argon", t) == ("gemini", "strong")


def test_malformed_row_raises_families_error(tmp_path):
    import pytest
    from lemma.families import FamiliesError
    p = tmp_path / "f.json"
    p.write_text('[{"pattern": "a", "family": "x"}]', encoding="utf-8")
    with pytest.raises(FamiliesError, match="row 0: missing tier"):
        load_families(p)
    p.write_text('[{"pattern": "a", "family": "x", "tier": "huge"}]', encoding="utf-8")
    with pytest.raises(FamiliesError):
        load_families(p)


def test_bare_discovered_gemini_ids_keep_their_tier():
    t = load_families()
    assert classify("gemini-4-neon", t) == ("gemini", "strong")
    assert classify("gemini-4-carbon", t) == ("gemini", "strong")
    assert classify("gemini-4-hydrogen", t) == ("gemini", "mid")


def test_gemini_bare_and_variants():
    # R8: a hyphen marks a variant. A longer word falls through to the Gemini default.
    table = load_families()
    for name in ("neon", "argon", "carbon"):
        base = "gemini-4-" + name
        assert classify(base, table) == ("gemini", "strong")
        assert classify(base + "-high", table) == ("gemini", "strong")
        assert classify(base + "ate", table) == ("gemini", "mid")


def test_gemini_tier_survives_effort_stripping_across_versions():
    table = load_families()
    for base in ("gemini-4.5-neon", "gemini-5-argon", "gemini-pro-orchestrator-carbon",
                 "gemini-pro-orchestrator-neon"):
        assert classify(base, table) == classify(base + "-high", table) == ("gemini", "strong")
        assert classify(base + "ate", table) == ("gemini", "mid")


def test_grok_family_and_tiers():
    """R2: grok-4.7 is strong, other grok ids mid, with or without the cursor- prefix."""
    t = load_families()
    for mid in ("grok-4.7", "grok-4.7-high"):
        assert classify(mid, t) == ("grok", "strong"), mid
    for mid in ("grok-4.5", "grok-code-1", "cursor-grok-4.5", "cursor-grok-4.5-high"):
        assert classify(mid, t) == ("grok", "mid"), mid
    # the spec does not settle the tier of the prefixed 4.7 spelling, only its family
    assert classify("cursor-grok-4.7", t)[0] == "grok"


def test_composer_family():
    """R2: composer models are the cursor family, tier mid."""
    t = load_families()
    for mid in ("composer-2.5", "composer-3"):
        assert classify(mid, t) == ("cursor", "mid"), mid


def test_cursor_claude_gpt_ids_map():
    """R2: Cursor's claude-* and gpt-* ids (bases and full ids) join the existing families."""
    t = load_families()
    for mid in ("claude-sonnet-5-thinking", "claude-sonnet-5-thinking-high",
                "claude-opus-5-5-thinking", "claude-fable-5-2-thinking-max",
                "claude-5-sonnet-thinking-high"):
        fam = classify(mid, t)
        assert fam is not None and fam[0] == "claude", mid
    for mid in ("gpt-5.2", "gpt-5.3-codex", "gpt-5.3-codex-xhigh"):
        fam = classify(mid, t)
        assert fam is not None and fam[0] == "gpt", mid
