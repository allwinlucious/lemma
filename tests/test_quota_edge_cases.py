from __future__ import annotations

import json
import subprocess

import pytest

from lemma import lineup, quota
from lemma.adapters.base import ModelInfo
from lemma.config import DEFAULTS
from lemma.proc import Supervisor


def test_codex_timeout_reaps_child_and_allows_next_probe(fake_quota_clis, monkeypatch):
    calls = fake_quota_clis()
    sup = Supervisor()
    children = []
    popen = subprocess.Popen

    def track(*args, **kwargs):
        proc = popen(*args, **kwargs)
        children.append(proc)
        return proc

    monkeypatch.setattr(subprocess, "Popen", track)
    monkeypatch.setattr(quota, "select", lambda *args: ([], [], []))
    readings = quota.read_quota(sup, ["codex", "agy", "agy"])
    assert "timed out" in readings["codex"]["error"]
    assert children[0].poll() is not None
    assert calls.read_text().splitlines().count("agy") == 1
    assert readings["agy"]["Gemini Models"]["left"] == 94


@pytest.mark.parametrize("event_last", [False, True])
def test_claude_only_last_event_counts_with_non_json_output(fake_quota_clis, event_last):
    readings = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
        "seven_day": {"utilization": 0.75, "resetsAt": 1797069600},
    }}}
    unknown = {"type": "rate_limit_event", "rate_limit_info": {}}
    events = [unknown, readings] if event_last else [readings, unknown]
    fake_quota_clis(claude_stdout="startup log\n" + "\n".join(map(json.dumps, events)) + "\n")
    result = quota.read_quota(Supervisor(), ["claude"])["claude"]
    if event_last:
        assert result["all"] == {"left": 25, "window": "7d", "resets_at": 1797069600}
    else:
        assert result == {}


def test_credit_denial_keeps_other_claude_models():
    haiku = ModelInfo("haiku", "claude", "claude", "fast", "haiku", [])
    opus = ModelInfo("opus", "claude", "claude", "strong", "opus", [])
    result = lineup.propose(
        [{"id": "T1", "risk": "trivial"}], {"family": "claude"}, [haiku, opus], {"models": {}},
        DEFAULTS, lambda cli, role: True, quota={"claude": {"error": "Haiku requires usage credits"}},
    )
    assert [slot["model"] for slot in result["lineup"]["T1"]["builder"]] == ["opus"]
    assert any("haiku (claude): unusable" in note for note in result["notes"])


def test_unscored_offers_of_same_model_share_score_before_quota():
    claude = ModelInfo("claude-opus-5-5", "claude", "claude", "strong", "claude-opus-5-5", [])
    agy = ModelInfo("claude-opus-5.5", "agy", "claude", "mid", "claude-opus-5.5", [])
    result = lineup.propose(
        [{"id": "T1", "risk": "trivial"}], {"family": "claude"}, [claude, agy], {"models": {}},
        DEFAULTS, lambda cli, role: True, quota={
            "claude": {"all": {"left": 20}},
            "agy": {"Claude and GPT models": {"left": 90}},
        },
    )
    assert result["lineup"]["T1"]["builder"][0]["cli"] == "agy"
