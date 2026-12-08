from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from lemma import lineup, manifest
from lemma.adapters import get_adapter
from lemma.config import DEFAULTS
from lemma.proc import Result


@pytest.mark.parametrize("exit_code, expected", [(0, [["low", "max"]]), (1, [])])
def test_cursor_model_list_orders_efforts_and_rejects_failed_output(monkeypatch, exit_code, expected):
    listing = "grok-4.7-max - Grok Max\ngrok-4.7-low - Grok Low\n"
    adapter = get_adapter("cursor")
    monkeypatch.setattr(adapter, "probe", Mock(return_value=Result(exit_code, listing, "", False, 0)))
    assert [model.efforts for model in adapter.models(None)] == expected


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
    assert manifest.validate(run) == []
    argv, _ = adapter.argv("reviewer", slot, Path("/w"), "prompt", Path("/out"), 60)
    assert argv[argv.index("--model") + 1] == "composer-2.5"
