import json
import subprocess

import pytest

from lemma import lineup
from lemma.adapters.base import ModelInfo
from lemma.config import DEFAULTS
from lemma.proc import Supervisor


@pytest.fixture
def quota():
    # Keep the new tests collectible before the quota module exists.
    from lemma import quota
    return quota


def test_agy_usage_parsed(quota, fake_quota_clis):
    # R13: percentages are remaining quota, and an epoch reset marks an unused window.
    readings = quota.read_quota(Supervisor(), ["agy"])["agy"]
    gemini = readings["Gemini Models"]
    assert (gemini["left"], gemini["window"]) == (94, "7d")
    assert gemini["resets_at"] in ("2026-12-12T20:00:00Z", "2026-12-12T20:00:00+00:00", 1797105600)
    other = readings["Claude and GPT models"]
    assert (other["left"], other["window"]) == (81, "5h")


@pytest.mark.parametrize("weekly_used,left,window,reset", [
    (63, 37, "7d", 1797069600),
    (3, 74, "5h", 1796685600),
])
def test_codex_rate_limits_parsed(quota, fake_quota_clis, monkeypatch,
                                  weekly_used, left, window, reset):
    # R13: get both windows over JSON-RPC and report the smaller amount left.
    fake_quota_clis(codex_weekly_used=weekly_used)
    children = []
    popen = subprocess.Popen

    def track_child(*args, **kwargs):
        child = popen(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", track_child)
    sup = Supervisor()
    try:
        reading = quota.read_quota(sup, ["codex"])["codex"]["all"]
        assert reading == {"left": left, "window": window, "resets_at": reset}
        assert len(children) == 1
        # The fake server waits indefinitely after answering unless the runner stops it.
        children[0].wait(timeout=2)
    finally:
        sup.kill_all()
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()


def test_group_for(quota):
    # R13: agy splits by model prefix, while codex and Claude have account-wide quota.
    assert quota.group_for("agy", "gemini-4-neon") == "Gemini Models"
    assert quota.group_for("agy", "claude-opus-5-5") == "Claude and GPT models"
    assert quota.group_for("agy", "gpt-6.2-sol") == "Claude and GPT models"
    assert quota.group_for("codex", "gpt-6.2-sol") == "all"
    assert quota.group_for("claude", "opus") == "all"


@pytest.mark.parametrize("agy_stdout", ["not JSON", '{"result": {}}'])
def test_probe_failure_is_error_not_crash(quota, fake_quota_clis, agy_stdout):
    # R14: a bad probe yields a per-CLI error and does not erase another CLI's reading.
    fake_quota_clis(agy_stdout=agy_stdout)
    readings = quota.read_quota(Supervisor(), ["agy", "codex"])
    assert isinstance(readings["agy"]["error"], str) and readings["agy"]["error"]
    assert readings["codex"]["all"]["left"] == 37


def test_claude_rate_limit_event_parsed(quota, fake_quota_clis):
    # R13: inspect the last rate_limit_event even when a result follows it.
    events = [
        {"type": "system", "subtype": "init"},
        {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
            "five_hour": {"utilization": 0.90, "resetsAt": 1796670000},
            "seven_day": {"utilization": 0.80, "resetsAt": 1797000000},
        }}},
        {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
            "five_hour": {"utilization": 0.26, "resetsAt": 1796685600},
            "seven_day": {"utilization": 0.03, "resetsAt": 1797069600},
        }}},
        {"type": "result", "result": "ok"},
    ]
    fake_quota_clis(claude_stdout="".join(json.dumps(event) + "\n" for event in events))
    reading = quota.read_quota(Supervisor(), ["claude"])["claude"]["all"]
    assert reading["left"] == pytest.approx(74)
    assert (reading["window"], reading["resets_at"]) == ("5h", 1796685600)


def test_claude_no_event_is_unknown(quota, fake_quota_clis):
    # R13: a successful Claude probe with no rate-limit event provides no percentage.
    calls = fake_quota_clis()
    readings = quota.read_quota(Supervisor(), ["claude"])
    assert calls.read_text().splitlines() == ["claude"]
    assert readings.get("claude", {}).get("all", {}).get("left") is None


def test_claude_probe_requires_credits_marks_unusable(quota, fake_quota_clis):
    # R17: propagate a credit denial through to lineup, including its fallback slots.
    message = "Haiku requires usage credits. Switch to another model."
    fake_quota_clis(claude_stdout=message + "\n", claude_exit=1)
    readings = quota.read_quota(Supervisor(), ["claude"])
    assert "requires usage credits" in readings["claude"]["error"]

    haiku = ModelInfo("haiku", "claude", "claude", "fast", "haiku", [])
    sol = ModelInfo("gpt-6.2-sol", "codex", "gpt", "mid", "gpt-6.2-sol", [])
    result = lineup.propose(
        [{"id": "T1", "risk": "trivial"}], {"family": "gpt"}, [haiku, sol], {"models": {}},
        DEFAULTS, lambda cli, role: True, quota=readings,
    )
    for entry in result["lineup"].values():
        slot_groups = [entry["test_writer"], entry.get("builder", [])]
        slot_groups.extend(entry.get("reviewers", {}).values())
        assert all(slot["model"] != "haiku" for group in slot_groups for slot in group)
    notes = [note.lower() for note in result["notes"]]
    assert any(("haiku" in note or "claude" in note) and ("credit" in note or "unusable" in note)
               for note in notes)
