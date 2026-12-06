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
