import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from lemma.pipeline import TaskPipeline
from lemma.proc import Supervisor
from lemma.state import StateStore


@pytest.fixture
def slot_run(make_manifest, repo, fake_path, monkeypatch, tmp_path):
    def start(steps, run_id):
        env = fake_path(steps)
        monkeypatch.setenv("PATH", env["PATH"])
        manifest = make_manifest(repo=str(repo), run_id=run_id)
        manifest["tasks"].append(dict(manifest["tasks"][0], id="T2"))
        manifest["lineup"]["T2"] = manifest["lineup"]["T1"]
        run_dir = tmp_path / run_id
        store = StateStore(run_dir)
        store.init(manifest, "hash")
        for task in manifest["tasks"]:
            (run_dir / "tasks" / task["id"]).mkdir(parents=True)
        pipeline = TaskPipeline(manifest, store, Supervisor(), run_dir, backoff_s=0)

        def call(task, slots):
            _, slot = pipeline.call_slot(task, "reviewer", "tests_ci", slots, repo, "review", [])
            return slot

        return call, Path(env["LEMMA_FAKE_LOG"]), store
    return start


def test_unavailable_skips_model_for_rest_of_run(slot_run):
    # R15: the refusal applies to this CLI/model, across tasks and efforts.
    fable = {"cli": "claude", "model": "fable", "effort": "high", "family": "claude"}
    opus = dict(fable, model="opus")
    denied = {"cli": "claude", "stdout": "Fable 5.2 requires usage credits. Switch to another "
              "model, or manage usage credits at https://claude.ai/settings/usage?"
              "from=cc_cli_limit_message, to continue."}
    ok = {"cli": "claude", "stdout": "review complete"}
    call, log, store = slot_run([denied, ok, ok], "run-one")
    assert call("T1", [fable, opus]) == opus
    assert call("T2", [dict(fable, effort="low"), opus]) == opus
    argvs = [json.loads(row)["argv"] for row in log.read_text().splitlines()]
    assert [a[a.index("--model") + 1] for a in argvs] == ["fable", "opus", "opus"]
    events = store.load()["events"]
    assert any("fable" in json.dumps(event) for event in events if event["task"] == "T2")

    fresh_call, _, _ = slot_run([ok], "run-two")
    assert fresh_call("T1", [fable, opus]) == fable


def test_distant_reset_skips_cli_for_rest_of_run(slot_run):
    # R15: keep the advertised reset twelve hours away regardless of when pytest runs.
    reset = (datetime.now() + timedelta(hours=12)).strftime("%I:%M %p")
    limited = {"cli": "codex", "exit": 1, "stderr":
               "ERROR: You’ve hit your usage limit. Upgrade to Pro (...) or try again at " +
               reset + "."}
    ok = {"cli": "claude", "stdout": "review complete"}
    codex = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    claude = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
    call, log, _ = slot_run([limited, ok, ok], "run-quota")
    assert call("T1", [codex, claude]) == claude
    assert call("T2", [dict(codex, model="gpt-b"), claude]) == claude
    assert [json.loads(row)["cli"] for row in log.read_text().splitlines()] == [
        "codex", "claude", "claude"]


def test_reset_in_codex_output_file_skips_other_models(slot_run, tmp_path):
    reset = (datetime.now() + timedelta(hours=12)).strftime("%I:%M %p")
    message = "You've hit your usage limit. Try again at %s." % reset
    codex = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    claude = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
    call, log, store = slot_run([{"cli": "codex", "exit": 1, "stdout": message},
                                 {"cli": "claude", "stdout": "ok"}], "file-reset")
    assert call("T1", [codex, dict(codex, model="gpt-b"), claude]) == claude
    assert [json.loads(row)["cli"] for row in log.read_text().splitlines()] == ["codex", "claude"]
    swap, = store.load()["tasks"]["T1"]["swaps"]
    assert swap["reason"] == "rate_limited"
    name, = swap["logs"]
    assert message in (tmp_path / "file-reset" / "tasks" / "T1" / name).read_text()


def test_missing_cli_falls_back_once_and_records_error(slot_run, tmp_path, monkeypatch):
    codex = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    claude = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
    call, _, store = slot_run([{"cli": "claude", "stdout": "ok"}], "missing-cli")
    attempted = []
    run = Supervisor.run

    def missing_codex(self, argv, *args, **kwargs):
        attempted.append(argv[0])
        if argv[0] == "codex":
            raise FileNotFoundError("codex executable missing")
        return run(self, argv, *args, **kwargs)

    monkeypatch.setattr(Supervisor, "run", missing_codex)
    assert call("T1", [codex, claude]) == claude
    assert attempted == ["codex", "claude"]
    state = store.load()
    swap, = state["tasks"]["T1"]["swaps"]
    assert (swap["from"], swap["to"], swap["reason"]) == (codex, claude, "not started")
    name, = swap["logs"]
    assert "stderr:\ncodex executable missing" in (
        tmp_path / "missing-cli" / "tasks" / "T1" / name).read_text()
    assert any(name in event["message"] for event in state["events"])
