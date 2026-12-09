import json
import os
import subprocess
import time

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


def _codex_rate_limits_event(primary_used, primary_reset, secondary_used, secondary_reset):
    return {
        "timestamp": "2026-12-09T01:00:00.000Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {"total_token_usage": {"total_tokens": 1000}},
            "rate_limits": {
                "limit_id": "codex",
                "limit_name": None,
                "primary": {
                    "used_percent": float(primary_used),
                    "window_minutes": 300,
                    "resets_at": primary_reset,
                },
                "secondary": {
                    "used_percent": float(secondary_used),
                    "window_minutes": 10080,
                    "resets_at": secondary_reset,
                },
            },
        },
    }


def _write_codex_session(path, lines, mtime=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(
        line if isinstance(line, str) else json.dumps(line) + "\n"
        for line in lines
    )
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def test_codex_prefers_app_server_over_session_files(quota, fake_quota_clis, monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    reset = int(time.time()) + 3600
    _write_codex_session(tmp_path / "sessions" / "rollout.jsonl",
                         [_codex_rate_limits_event(30, reset, 0, reset + 86400)])
    calls = fake_quota_clis(codex_limits={
        "primary": {"usedPercent": 89, "windowDurationMins": 300, "resetsAt": reset},
    })

    assert quota.read_quota(Supervisor(), ["codex"]) == {
        "codex": {"all": {"left": 11, "window": "5h", "resets_at": reset}},
    }
    assert calls.read_text().splitlines() == ["codex"]


def test_codex_reads_newest_session_rate_limits(quota, fake_quota_clis, monkeypatch, tmp_path):
    """[R3] Read the newest session rate_limits record when app-server has no window."""
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    calls = fake_quota_clis(codex_limits={})

    now = int(time.time())
    reset_5h = now + 3600
    reset_7d = now + 5 * 86400
    sessions = tmp_path / ".codex" / "sessions"
    meta = {"timestamp": "2026-12-09T00:00:00.000Z", "type": "session_meta", "payload": {}}
    done = {"timestamp": "2026-12-09T01:05:00.000Z", "type": "event_msg",
            "payload": {"type": "task_complete"}}

    _write_codex_session(
        sessions / "2026" / "12" / "08" / "rollout-older.jsonl",
        [meta, _codex_rate_limits_event(80, reset_5h, 10, reset_7d), done],
        mtime=now - 3600,
    )
    _write_codex_session(
        sessions / "2026" / "12" / "09" / "rollout-newer.jsonl",
        [
            meta,
            _codex_rate_limits_event(15, reset_5h, 10, reset_7d),
            _codex_rate_limits_event(42, reset_5h, 10, reset_7d),
            done,
        ],
        mtime=now - 120,
    )
    _write_codex_session(
        sessions / "2026" / "12" / "09" / "rollout-started.jsonl",
        [meta],
        mtime=now - 10,
    )

    readings = quota.read_quota(Supervisor(), ["codex"])
    assert readings == {"codex": {"all": {"left": 58, "window": "5h", "resets_at": reset_5h}}}
    assert calls.read_text().splitlines() == ["codex"]


@pytest.mark.parametrize("case", ["primary_expired", "secondary_expired", "both_expired"])
def test_codex_expired_window_counts_as_full(quota, fake_quota_clis, monkeypatch, tmp_path, case):
    """[R3] A window whose resets_at is in the past counts as 100 left."""
    codex_home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    calls = fake_quota_clis(codex_limits={})

    now = int(time.time())
    past_reset = now - 3600
    future_5h = now + 3600
    future_7d = now + 5 * 86400

    if case == "primary_expired":
        event = _codex_rate_limits_event(90, past_reset, 35, future_7d)
    elif case == "secondary_expired":
        event = _codex_rate_limits_event(25, future_5h, 95, past_reset)
    else:
        event = _codex_rate_limits_event(85, past_reset, 60, past_reset - 600)

    _write_codex_session(
        codex_home / "sessions" / "2026" / "12" / "09" / "rollout.jsonl",
        [event],
        mtime=now - 60,
    )

    readings = quota.read_quota(Supervisor(), ["codex"])
    assert calls.read_text().splitlines() == ["codex"]
    reading = readings["codex"]["all"]
    if case == "primary_expired":
        assert reading == {"left": 65, "window": "7d", "resets_at": future_7d}
    elif case == "secondary_expired":
        assert reading == {"left": 75, "window": "5h", "resets_at": future_5h}
    else:
        assert set(reading) == {"left", "window", "resets_at"}
        assert reading["left"] == 100
        assert reading["window"] in ("5h", "7d")


@pytest.mark.parametrize("primary_used,secondary_used,expected_left,expected_window", [
    (68, 20, 32, "5h"),
    (15, 72, 28, "7d"),
])
def test_codex_reports_window_with_least_left(
    quota, fake_quota_clis, monkeypatch, tmp_path,
    primary_used, secondary_used, expected_left, expected_window,
):
    """[R3] Keep {'codex': {'all': {'left', 'window', 'resets_at'}}} and report the window with least left."""
    codex_home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    calls = fake_quota_clis(codex_limits={})

    now = int(time.time())
    resets = {"5h": now + 3600, "7d": now + 5 * 86400}
    _write_codex_session(
        codex_home / "sessions" / "2026" / "12" / "09" / "rollout.jsonl",
        [_codex_rate_limits_event(primary_used, resets["5h"], secondary_used, resets["7d"])],
        mtime=now - 30,
    )

    readings = quota.read_quota(Supervisor(), ["codex"])
    assert readings == {
        "codex": {
            "all": {
                "left": expected_left,
                "window": expected_window,
                "resets_at": resets[expected_window],
            },
        },
    }
    assert calls.read_text().splitlines() == ["codex"]


@pytest.mark.parametrize("scenario", [
    "missing_sessions_dir",
    "no_rate_limits_record",
    "malformed_jsonl",
    "invalid_rate_limits",
])
def test_codex_uses_app_server_without_usable_sessions(
    quota, fake_quota_clis, monkeypatch, tmp_path, scenario,
):
    """[R3] No usable session record is needed for an app-server reading."""
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    calls = fake_quota_clis(codex_weekly_used=63)

    now = int(time.time())
    session_file = codex_home / "sessions" / "2026" / "12" / "09" / "rollout.jsonl"
    if scenario == "no_rate_limits_record":
        _write_codex_session(
            session_file,
            [
                {"type": "session_meta", "payload": {}},
                {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": None}},
                {"type": "event_msg", "payload": {"type": "task_complete"}},
            ],
            mtime=now - 30,
        )
    elif scenario == "malformed_jsonl":
        _write_codex_session(session_file, ["{not valid json\n"], mtime=now - 30)
    elif scenario == "invalid_rate_limits":
        _write_codex_session(
            session_file,
            [{
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "rate_limits": {
                        "limit_id": "codex",
                        "primary": {
                            "used_percent": "bad",
                            "window_minutes": 300,
                            "resets_at": now + 3600,
                        },
                        "secondary": {
                            "used_percent": -5,
                            "window_minutes": 10080,
                            "resets_at": now + 86400,
                        },
                    },
                },
            }],
            mtime=now - 30,
        )

    readings = quota.read_quota(Supervisor(), ["codex"])
    assert readings == {"codex": {"all": {"left": 37, "window": "7d", "resets_at": 1797069600}}}
    assert calls.read_text().splitlines() == ["codex"]


@pytest.mark.parametrize("age_seconds", [7 * 86400 + 3600, 7 * 86400 - 3600])
def test_codex_ignores_session_files_older_than_7_days(
    quota, fake_quota_clis, monkeypatch, tmp_path, age_seconds,
):
    """[R3] Consider only session files modified in the last 7 days."""
    codex_home = tmp_path / "codex-home"
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    calls = fake_quota_clis(codex_limits={})

    now = int(time.time())
    reset_5h = now + 3600
    reset_7d = now + 5 * 86400
    _write_codex_session(
        codex_home / "sessions" / "2026" / "12" / "01" / "rollout.jsonl",
        [_codex_rate_limits_event(12, reset_5h, 5, reset_7d)],
        mtime=now - age_seconds,
    )

    readings = quota.read_quota(Supervisor(), ["codex"])
    if age_seconds > 7 * 86400:
        assert readings == {"codex": {"error": "codex returned no 5h or 7d quota window"}}
    else:
        assert readings == {"codex": {"all": {"left": 88, "window": "5h", "resets_at": reset_5h}}}
    assert calls.read_text().splitlines() == ["codex"]


def test_codex_home_env_respected(quota, fake_quota_clis, monkeypatch, tmp_path):
    """[R3] Read session files from $CODEX_HOME/sessions, defaulting to ~/.codex/sessions."""
    home = tmp_path / "home"
    custom = tmp_path / "custom-codex"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(custom))
    calls = fake_quota_clis(codex_limits={})

    now = int(time.time())
    reset_5h = now + 3600
    reset_7d = now + 5 * 86400

    _write_codex_session(
        home / ".codex" / "sessions" / "2026" / "12" / "09" / "default.jsonl",
        [_codex_rate_limits_event(80, reset_5h, 10, reset_7d)],
        mtime=now - 10,
    )
    _write_codex_session(
        custom / "sessions" / "2026" / "12" / "09" / "custom.jsonl",
        [_codex_rate_limits_event(28, reset_5h, 10, reset_7d)],
        mtime=now - 60,
    )

    assert quota.read_quota(Supervisor(), ["codex"]) == {
        "codex": {"all": {"left": 72, "window": "5h", "resets_at": reset_5h}},
    }
    assert calls.read_text().splitlines() == ["codex"]

    monkeypatch.delenv("CODEX_HOME")
    assert quota.read_quota(Supervisor(), ["codex"]) == {
        "codex": {"all": {"left": 20, "window": "5h", "resets_at": reset_5h}},
    }
    assert calls.read_text().splitlines() == ["codex", "codex"]
