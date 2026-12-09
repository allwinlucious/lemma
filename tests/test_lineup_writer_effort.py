from __future__ import annotations

import pytest

from lemma.adapters.base import ModelInfo
from lemma.lineup import LineupError, _Proposer


def model(name, cli, efforts, has_bare=False):
    return ModelInfo(name, cli, "gpt", "strong", name, efforts, has_bare=has_bare)


def proposer(models, **config):
    return _Proposer(models, {}, config, lambda cli, role: True, None, "claude")


@pytest.mark.parametrize("role", ["builder", "test_writer", "fixer"])
def test_lead_writer_excluded_even_in_same_family(role):
    p = proposer([model("lead", "claude", ["high"]),
                  model("other", "cursor", ["high"])],
                 pin={role: ["lead"]}, last_resort_clis=["cursor"])
    slots = p.pick(role, lambda m: True, lambda m: "high", role, same_family=True)
    assert [s["cli"] for s in slots] == ["cursor"]
    assert "lead CLI used as writer: no other CLI can write" not in p.notes


@pytest.mark.parametrize("role", ["reviewer", "blind_reviewer"])
def test_sparse_efforts_cap_uses_lower_supported_effort(role):
    p = proposer([model("review", "codex", ["low", "ultra"])])
    slots = p.pick(role, lambda m: True, lambda m: "ultra", role)
    assert slots[0]["effort"] == "low"


@pytest.mark.parametrize("role", ["reviewer", "blind_reviewer"])
def test_models_with_only_efforts_above_cap_are_unavailable(role):
    high_only = model("high-only", "codex", ["ultra"])
    p = proposer([high_only, model("usable", "cursor", ["high"])])
    slots = p.pick(role, lambda m: True, lambda m: "ultra", role)
    assert [(s["model"], s["effort"]) for s in slots] == [("usable", "high")]
    with pytest.raises(LineupError):
        proposer([high_only]).pick(role, lambda m: True, lambda m: "ultra", role)


def test_cap_can_choose_cursor_bare_medium():
    p = proposer([model("review", "cursor", ["xhigh"], has_bare=True)])
    slot, = p.pick("reviewer", lambda m: True, lambda m: "xhigh", "review")
    assert slot["effort"] == "medium"
    assert slot["bare_model"] == "review"


def test_effort_pin_first_wins_and_does_not_change_fallback_effort():
    p = proposer([model("review", "codex", ["low", "high", "ultra"]),
                  model("fallback", "cursor", ["low", "high"])],
                 pin={"reviewer": ["review-ultra", "review-low"]})
    slots = p.pick("reviewer", lambda m: True, lambda m: "low", "review")
    assert [(s["model"], s["effort"]) for s in slots] == [
        ("review", "high"), ("fallback", "low")]
    assert any("pinned effort ultra lowered to cap high" in n for n in p.notes)


def test_exact_model_id_takes_precedence_over_effort_suffix():
    p = proposer([model("review", "codex", ["low", "high"]),
                  model("review-high", "cursor", ["low", "high"])],
                 pin={"reviewer": ["review-high"]})
    slots = p.pick("reviewer", lambda m: True, lambda m: "low", "review")
    assert (slots[0]["model"], slots[0]["effort"]) == ("review-high", "low")
