from __future__ import annotations

import pytest

from lemma.adapters.base import ModelInfo
from lemma.lineup import FALLBACKS, LineupError, _Proposer


def model(name, cli, family="claude", tier="strong"):
    return ModelInfo(name, cli, family, tier, name, ["high"])


def proposer(models, **config):
    return _Proposer(models, {"models": {}}, config, lambda cli, role: True, None, "claude")


@pytest.mark.parametrize("role", ["reviewer", "blind_reviewer", "plan_reviewer"])
def test_lead_cli_pin_cannot_bypass_reservation(role):
    p = proposer([model("lead", "claude"), model("independent", "agy")],
                 pin={role: ["lead"]})
    slots = p.pick(role, lambda m: True, lambda m: "high", "persona")
    assert [s["cli"] for s in slots] == ["agy"]


@pytest.mark.parametrize("role", ["reviewer", "blind_reviewer", "plan_reviewer"])
def test_reserved_cli_error_names_persona_and_cli(role):
    p = proposer([model("lead", "claude")])
    with pytest.raises(LineupError, match="zoom_out.*lead's CLI \\(claude\\).*orchestrator"):
        p.pick(role, lambda m: True, lambda m: "high", "zoom_out")


def test_plan_reviewer_opt_in_and_lead_goldfish():
    models = [model("lead", "claude")]
    for role, config in [("plan_reviewer", {"lead_reviews": True}), ("lead", {})]:
        slots = proposer(models, **config).pick(role, lambda m: True, lambda m: "high", role)
        assert [s["cli"] for s in slots] == ["claude"]


def test_cap_appends_only_best_of_multiple_last_resort_clis():
    regular = [model("regular-%s" % i, "codex") for i in range(FALLBACKS + 2)]
    p = proposer(regular + [model("best", "agy"), model("other", "cursor", tier="mid")],
                 last_resort_clis=["agy", "cursor"])
    slots = p.pick("reviewer", lambda m: True, lambda m: "high", "persona")
    assert [s["model"] for s in slots] == [m.id for m in regular[:1 + FALLBACKS]] + ["best"]


def test_last_resort_outside_builder_family_is_not_appended():
    p = proposer([model("primary", "codex", "gpt"), model("other", "cursor", "grok")],
                 last_resort_clis=["cursor"])
    slots = p.pick("builder", lambda m: True, lambda m: "high", "builder", same_family=True)
    assert [s["model"] for s in slots] == ["primary"]
