from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
from dataclasses import asdict

import pytest

from lemma import cli, lineup, quota
from lemma.adapters.base import ModelInfo
from lemma.config import DEFAULTS
from lemma.proc import Result, Supervisor

CREDIT_ERROR = {"claude": {"error": "Haiku REQUIRES USAGE CREDITS"}}


def _propose(models, readings):
    return lineup.propose(
        [{"id": "T1", "risk": "trivial"}], {"family": "claude"}, models, {"models": {}},
        DEFAULTS, lambda cli, role: True, quota=readings,
    )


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


def test_credit_denial_drops_every_claude_cli_model():
    ids = ("haiku", "claude-haiku-5-5", "fable", "opus", "sonnet")
    claude = [ModelInfo(id, "claude", "claude", "strong", id, []) for id in ids]
    agy = ModelInfo("claude-opus-5-5", "agy", "claude", "strong", "claude-opus-5-5", [])
    codex = ModelInfo("gpt-6.2-sol", "codex", "gpt", "mid", "gpt-6.2-sol", [])
    result = _propose(claude + [agy, codex], CREDIT_ERROR)
    task = result["lineup"]["T1"]
    groups = [task["builder"], task["test_writer"], *task["reviewers"].values(),
              result["lineup"]["_final"]["test_writer"]]
    assert {slot["cli"] for slots in groups for slot in slots} == {"agy", "codex"}
    for model_id in ids:
        assert f"{model_id} (claude): unusable, requires usage credits" in result["notes"]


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


@pytest.mark.parametrize("agy_left,preferred", [(49, "claude"), (51, "agy")])
def test_unknown_quota_preserves_shared_tier_and_ranks_as_half(agy_left, preferred):
    claude = ModelInfo("haiku", "claude", "claude", None, "claude-haiku-5-5", [])
    agy = ModelInfo("claude-haiku-5-5", "agy", "claude", "fast", "claude-haiku-5-5", [])
    models = [claude, agy]
    skipped = _propose(models, None)
    assert skipped == _propose(models, {})
    assert "haiku (claude): unscored, using tier fast (40)" in skipped["notes"]

    planned = _propose(models, {"claude": {}, "agy": {"Claude and GPT models": {"left": agy_left}}})
    assert "quota claude: unknown" in planned["notes"]
    assert planned["lineup"]["T1"]["builder"][0]["cli"] == preferred


@pytest.mark.parametrize("exit_code,utilization", [(0, 1.15), (1, 1.0), (1, 1.15)])
def test_claude_exhaustion_is_a_reading(fake_quota_clis, exit_code, utilization):
    event = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
        "five_hour": {"utilization": 0.4, "resetsAt": 1796685600},
        "seven_day": {"utilization": utilization, "resetsAt": 1797069600},
    }}}
    fake_quota_clis(claude_stdout=json.dumps(event) + "\n", claude_exit=exit_code)
    assert quota.read_quota(Supervisor(), ["claude"])["claude"] == {
        "all": {"left": 0, "window": "7d", "resets_at": 1797069600},
    }


@pytest.mark.parametrize("cli_name", ["agy", "claude"])
@pytest.mark.parametrize("timed_out,error", [(True, "timed out"), (False, "status 1")])
def test_quota_command_failures(monkeypatch, cli_name, timed_out, error):
    monkeypatch.setattr(Supervisor, "run", lambda *args, **kwargs: Result(1, "", "", timed_out, 0))
    assert error in quota.read_quota(Supervisor(), [cli_name])[cli_name]["error"]


@pytest.mark.parametrize("used", [-1, "90", True, float("nan"), float("inf")])
def test_invalid_metered_usage_is_a_probe_error(fake_quota_clis, used):
    event = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
        "five_hour": {"utilization": used},
    }}}
    fake_quota_clis(claude_stdout=json.dumps(event) + "\n")
    assert quota.read_quota(Supervisor(), ["claude"])["claude"] == {"error": "invalid quota usage"}


def test_agy_reports_unused_groups_and_retains_tightest_active_window(fake_quota_clis):
    reset = "2026-12-12T20:00:00Z"
    epoch = "1970-01-01T00:00:00Z"
    response = "\n".join([
        "Quota status",
        "Gemini Models\t1h\t1%\treset",
        f"Gemini Models\t5h\t0%\t{epoch}",
        f"Gemini Models\t7d\t0%\t{epoch}",
        f"Claude and GPT models\t5h\t40%\t{reset}",
        f"Claude and GPT models\t7d\t50%\t{reset}",
        f"Claude and GPT models\t5h\t0%\t{epoch}",
    ])
    fake_quota_clis(agy_stdout=json.dumps({"result": {"response": response}}))
    readings = quota.read_quota(Supervisor(), ["agy"])
    assert readings["agy"] == {
        "Gemini Models": {"left": 100, "window": "5h", "resets_at": None},
        "Claude and GPT models": {"left": 40, "window": "5h", "resets_at": reset},
    }
    gemini = ModelInfo("gemini-4-neon", "agy", "gemini", "strong", "gemini-4-neon", [])
    notes = _propose([gemini], readings)["notes"]
    assert "quota agy / Gemini Models: 100% left (5h)" in notes
    assert f"quota agy / Claude and GPT models: 40% left (5h, resets at {reset})" in notes


@pytest.mark.parametrize("response,error", [
    ("No quota information", "no 5h or 7d quota rows"),
    ("Gemini Models\t5h\t90\treset", "percentage missing %"),
    ("Gemini Models\t5h\t-1%\treset", "invalid remaining quota percentage"),
    ("Gemini Models\t5h\t101%\treset", "invalid remaining quota percentage"),
])
def test_agy_rejects_bad_quota_rows(fake_quota_clis, response, error):
    fake_quota_clis(agy_stdout=json.dumps({"result": {"response": response}}))
    assert error in quota.read_quota(Supervisor(), ["agy"])["agy"]["error"]


@pytest.mark.parametrize("reply,expected", [
    (None, {"error": "codex app-server closed before replying"}),
    ({"error": {"code": -32603}}, {"error": "codex app-server rejected request 2"}),
    ({"result": {"rateLimits": {"secondary": {"usedPercent": 0}}}},
     {"error": "codex returned no 5h or 7d quota window"}),
    ({"result": {"rateLimits": {"primary": {"usedPercent": -5, "windowDurationMins": 300}}}},
     {"error": "invalid quota usage"}),
    ({"result": {"rateLimits": {
        "primary": {"usedPercent": 125, "windowDurationMins": 300, "resetsAt": 1796685600},
        "secondary": {"usedPercent": 0},
    }}}, {"all": {"left": 0, "window": "5h", "resets_at": 1796685600}}),
])
def test_codex_rpc_ignores_notifications_and_handles_incomplete_replies(
    tmp_path, monkeypatch, reply, expected,
):
    executable = tmp_path / "codex"
    executable.write_text(f"""#!{sys.executable}
import json, sys
init = json.loads(sys.stdin.readline())
print(json.dumps({{"id": init["id"], "result": {{}}}}), flush=True)
sys.stdin.readline()
request = json.loads(sys.stdin.readline())
print(json.dumps({{"method": "account/rateLimits/updated", "params": {{}}}}), flush=True)
reply = {reply!r}
if reply is not None:
    print(json.dumps(dict(reply, id=request["id"])), flush=True)
""")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    assert quota.read_quota(Supervisor(), ["codex"])["codex"] == expected


@pytest.fixture
def claude_lineup_args(make_manifest, repo, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr("lemma.scores.load_scores", lambda **kwargs: {"models": {}})
    model = ModelInfo("opus", "claude", "claude", "strong", "opus", [])
    draft = tmp_path / "draft.json"
    draft.write_text(json.dumps(make_manifest(repo=str(repo))))
    discovered = tmp_path / "discovered.json"
    discovered.write_text(json.dumps({"claude": {
        "installed": True, "signed_in": True, "version": "test", "models": [asdict(model)],
    }}))
    args = ["lineup", "--draft", str(draft), "--out", str(tmp_path / "run.json"),
            "--discovered", str(discovered), "--parent-pid", str(os.getpid())]
    return args, model


def test_saved_credit_denial_preserves_lineup_error_notes(claude_lineup_args, tmp_path, capsys):
    args, model = claude_lineup_args
    with pytest.raises(lineup.LineupError, match="no usable model") as error:
        _propose([model], CREDIT_ERROR)
    notes = error.value.notes
    assert "quota claude: Haiku REQUIRES USAGE CREDITS" in notes
    assert "opus (claude): unusable, requires usage credits" in notes

    path = tmp_path / "quota.json"
    path.write_text(json.dumps(CREDIT_ERROR))
    assert cli.main(args + ["--quota", str(path)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report == {"error": "no usable model available", "notes": notes}
    assert not (tmp_path / "run.json").exists()


@pytest.mark.parametrize("saved", [
    [],
    {"claude": {"error": 1}},
    {"claude": {"error": "bad probe", "all": {"left": 20}}},
    *({"claude": {"all": reading}} for reading in (
        {}, {"left": True}, {"left": "50"}, {"left": -1}, {"left": 101},
    )),
])
def test_malformed_quota_file_exits_2(claude_lineup_args, tmp_path, capsys, saved):
    args, _ = claude_lineup_args
    path = tmp_path / "quota.json"
    path.write_text(json.dumps(saved))
    assert cli.main(args + ["--quota", str(path)]) == 2
    assert "expected quota readings by CLI and group" in capsys.readouterr().err


def test_quota_file_and_no_quota_are_mutually_exclusive(claude_lineup_args, capsys):
    args, _ = claude_lineup_args
    with pytest.raises(SystemExit) as error:
        cli.main(args + ["--quota", "quota.json", "--no-quota"])
    assert error.value.code == 2
    assert "--no-quota: not allowed with argument --quota" in capsys.readouterr().err


def test_lineup_releases_in_process_supervisor(
    claude_lineup_args, fake_quota_clis, monkeypatch, tmp_path,
):
    args, _ = claude_lineup_args
    config_path = tmp_path / "config" / "lemma" / "config.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(json.dumps({"lead_reviews": True}))
    calls = fake_quota_clis()
    signals = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)
    previous = [signal.getsignal(sig) for sig in signals]
    assert cli.main(args) == 0
    assert calls.read_text().splitlines() == ["claude"]
    assert [signal.getsignal(sig) for sig in signals] == previous
    monkeypatch.setattr(os, "getppid", lambda: 100)
    assert not any(t.name == "lemma-parent-watch" for t in threading.enumerate())
