from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from lemma import lineup, manifest
from lemma.adapters import get_adapter
from lemma.config import DEFAULTS
from lemma.families import classify, load_families
from lemma.proc import Result


@pytest.mark.parametrize("exit_code, expected", [
    (0, [("Grok 4.7", ["low", "max"]), ("GPT-5.3 Codex", ["high", "xhigh"])]),
    (1, []),
])
def test_cursor_model_list_orders_efforts_and_rejects_failed_output(monkeypatch, exit_code, expected):
    listing = ("grok-4.7-max - Grok 4.7 Max\ngrok-4.7-low - Grok 4.7 Low\n"
               "gpt-5.3-codex-xhigh - GPT-5.3 Codex Extra High\n"
               "gpt-5.3-codex-high - GPT-5.3 Codex High\n")
    adapter = get_adapter("cursor")
    monkeypatch.setattr(adapter, "probe", Mock(return_value=Result(exit_code, listing, "", False, 0)))
    assert [(model.display, model.efforts) for model in adapter.models(None)] == expected


def test_cursor_signed_in_rejects_failed_status(monkeypatch):
    adapter = get_adapter("cursor")
    result = Result(1, "✓ Logged in as someone@example.invalid\n", "", False, 0)
    monkeypatch.setattr(adapter, "probe", Mock(return_value=result))
    assert adapter.signed_in(None) is False


def test_cursor_bare_model_survives_lineup_and_manifest(make_manifest):
    run = make_manifest()
    adapter = get_adapter("cursor")
    models = [adapter.make_model("composer-2.5", "composer-2.5", []),
              get_adapter("codex").make_model("gpt-6.2-astra", "gpt-6.2-astra", ["high"]),
              get_adapter("claude").make_model("opus", "opus", ["high"])]
    proposed = lineup.propose(run["tasks"], run["lead"], models, {}, DEFAULTS,
                             lambda cli, role: get_adapter(cli).can_enforce(role))
    run["lineup"] = proposed["lineup"]
    entry = run["lineup"]["T1"]
    edits = entry["builder"] + entry["test_writer"] + run["lineup"]["_final"]["test_writer"]
    assert all(slot["cli"] != "cursor" for slot in edits)
    slot = next(slot for slots in entry["reviewers"].values() for slot in slots
                if slot["cli"] == "cursor")
    assert slot["bare_model"] == slot["model"] == "composer-2.5"
    del slot["efforts"]
    assert manifest.validate(run) == []
    argv, _ = adapter.argv("reviewer", slot, Path("/w"), "prompt", Path("/out"), 60)
    assert argv[argv.index("--model") + 1] == "composer-2.5"


def test_cursor_manual_bare_slot_without_efforts():
    slot = {"cli": "cursor", "model": "composer-2.5", "effort": "high", "family": "cursor"}
    adapter = get_adapter("cursor")
    argv, _ = adapter.argv("reviewer", slot, Path("/w"), "prompt", Path("/out"), 60)
    assert argv[argv.index("--model") + 1] == "composer-2.5"


@pytest.mark.parametrize("model, family, tier", [
    ("cursor-grok-4.7", "grok", "strong"),
    ("claude-5-opus", "claude", "strong"),
    ("claude-5-opus-thinking", "claude", "strong"),
    ("claude-5-fable", "claude", "strong"),
    ("claude-5-fable-thinking", "claude", "strong"),
    ("claude-5-haiku", "claude", "fast"),
    ("claude-5-haiku-thinking", "claude", "fast"),
])
def test_cursor_family_tiers(model, family, tier):
    assert classify(model, load_families()) == (family, tier)


def test_unknown_claude_id_has_no_family():
    assert classify("claude-unknown-model", load_families()) is None
