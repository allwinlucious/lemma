from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from lemma import lineup, quota
from lemma.adapters import get_adapter
from lemma.config import DEFAULTS
from lemma.discovery import discover
from lemma.preflight import preflight

from test_adapters import EnvSup
from test_preflight import _disc, _m


def _cursor_discovery(fake_path):
    fixture = Path(__file__).parent / "fixtures" / "discovery" / "cursor_models_with_bare_and_effort.txt"
    env = fake_path([{"cli": "cursor-agent", "stdout": stdout} for stdout in (
        "cursor-agent 1.2.3\n", "✓ Logged in\n", fixture.read_text())])
    return discover(EnvSup(env), clis=("cursor",))


def test_cursor_discovery_keeps_bare_id_with_effort_variants(fake_path):
    _, models = _cursor_discovery(fake_path)["cursor"]
    model, = models
    assert model.id == "gpt-5.2"
    assert model.efforts == ["low", "high"]
    assert model.has_bare


@pytest.mark.parametrize("builder_effort, expected_effort, expected_id", [
    ("low", "medium", "gpt-5.2"),
    ("high", "medium", "gpt-5.2"),
    ("medium", "high", "gpt-5.2-high"),
])
def test_cursor_lineup_selects_bare_id_for_medium(fake_path, make_manifest, repo,
                                                  builder_effort, expected_effort, expected_id):
    run = _m(make_manifest, repo)
    cursor = get_adapter("cursor")
    found = _cursor_discovery(fake_path)
    info, cursor_models = found["cursor"]
    claude = get_adapter("claude").make_model("opus", "opus", [builder_effort])
    codex = get_adapter("codex").make_model("gpt-6.2-astra", "gpt-6.2-astra", ["high"])
    found.update(claude=(info, [claude]), codex=(info, [codex]))
    config = dict(DEFAULTS, lead_writes=True,
                  pin={"builder": ["opus"], "reviewer": ["gpt-5.2"]})
    result = lineup.propose(run["tasks"], run["lead"], cursor_models + [claude, codex], {}, config,
                            lambda cli, role: get_adapter(cli).can_enforce(role),
                            quota=quota.read_quota(None, ["cursor"]))
    run["lineup"] = result["lineup"]
    slot = run["lineup"]["T1"]["reviewers"]["requirements_logic"][0]
    assert slot["cli"] == "cursor"
    assert slot["effort"] == expected_effort
    assert cursor.model_id(slot) == expected_id
    assert preflight(run, None, found) == []
    assert "quota cursor: unknown" in result["notes"]


@pytest.mark.parametrize("model, effort, expected_id, offered", [
    ("gpt-5.2", "high", "gpt-5.2", True),
    ("gpt-5.2-high", "low", "gpt-5.2-low", True),
    ("gpt-5.2-high", "max", "gpt-5.2-max", False),
])
def test_cursor_manual_slot_without_efforts(fake_path, make_manifest, repo,
                                            model, effort, expected_id, offered):
    run = _m(make_manifest, repo)
    slot = {"cli": "cursor", "model": model, "effort": effort, "family": "gpt"}
    run["lineup"]["T1"]["reviewers"]["tests_ci"] = [slot]
    adapter = get_adapter("cursor")
    argv, _ = adapter.argv("reviewer", slot, repo, "prompt", repo / "out", 60)
    assert argv[argv.index("--model") + 1] == expected_id
    found = dict(_disc(), **_cursor_discovery(fake_path))
    expected = [] if offered else [
        "task T1, reviewer (cursor/%s): model %s is not offered by cursor" % (model, expected_id)]
    assert preflight(run, None, found) == expected


def test_cursor_without_quota_probe_is_unknown(monkeypatch):
    reading = {"Gemini Models": {"left": 94, "window": "7d"}}
    probe = Mock(return_value=reading)
    monkeypatch.setattr(quota, "_agy", probe)
    assert quota.read_quota(None, ["cursor", "agy", "cursor"]) == {"cursor": {}, "agy": reading}
    probe.assert_called_once_with(None)


def test_explicit_medium_variant_wins_over_bare_id(fake_path, make_manifest, repo):
    # Lead fix: when Cursor lists X, X-medium and X-high, a medium slot runs X-medium.
    run = _m(make_manifest, repo)
    cursor = get_adapter("cursor")
    info = _cursor_discovery(fake_path)["cursor"][0]
    model = cursor.make_model("gpt-5.2", "gpt-5.2", ["low", "medium", "high"])
    model.has_bare = True
    claude = get_adapter("claude").make_model("opus", "opus", ["low"])
    codex = get_adapter("codex").make_model("gpt-6.2-astra", "gpt-6.2-astra", ["high"])
    config = dict(DEFAULTS, lead_writes=True,
                  pin={"builder": ["opus"], "reviewer": ["gpt-5.2"]})
    result = lineup.propose(run["tasks"], run["lead"], [model, claude, codex], {}, config,
                            lambda cli, role: get_adapter(cli).can_enforce(role),
                            quota=quota.read_quota(None, ["cursor"]))
    slot = result["lineup"]["T1"]["reviewers"]["requirements_logic"][0]
    assert slot["effort"] == "medium"
    assert "bare_model" not in slot
    assert cursor.model_id(slot) == "gpt-5.2-medium"
