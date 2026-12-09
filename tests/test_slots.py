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

        def call(task, slots, role="reviewer", persona="tests_ci", excluded=()):
            _, slot = pipeline.call_slot(task, role, persona, slots, repo, "review", excluded)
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


def test_slot_that_cannot_enforce_role_is_skipped_not_launched(slot_run, repo):
    """R5: Slots whose adapter cannot enforce the role (primary or fallback) are skipped with a note and never launched; agy refuses edit roles."""
    from lemma.adapters import get_adapter
    from lemma.adapters.base import ROLE_EDIT, ROLE_READ_ONLY
    from lemma.slots import SlotsExhausted

    agy = {"cli": "agy", "model": "gemini-4-neon", "effort": "high", "family": "gemini"}
    agy2 = {"cli": "agy", "model": "gemini-4-argon", "effort": "high", "family": "gemini"}
    codex_a = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    codex_b = {"cli": "codex", "model": "gpt-b", "effort": "high", "family": "gpt"}

    steps = [
        {"cli": "codex", "stdout": "built"},
        {"cli": "codex", "exit": 1, "stderr": "401 Unauthorized"},
        {"cli": "codex", "stdout": "fixed"},
    ]
    call, log, store = slot_run(steps, "enforce-role")
    assert call("T1", [agy, codex_a], role="builder", persona=None,
                excluded=("claude",)) == codex_a
    assert call("T2", [codex_a, agy2, codex_b], role="fixer", persona=None,
                excluded=("claude",)) == codex_b

    rows = [json.loads(line) for line in log.read_text().splitlines()]
    assert [(r["cli"], r["argv"][r["argv"].index("-m") + 1]) for r in rows] == [
        ("codex", "gpt-a"),
        ("codex", "gpt-a"),
        ("codex", "gpt-b"),
    ]
    messages = "\n".join(e["message"] for e in store.load()["events"])
    assert "skip" in messages.lower()
    assert "gemini-4-neon" in messages
    assert "gemini-4-argon" in messages

    exhaust_call, exhaust_log, _ = slot_run([], "enforce-none")
    with pytest.raises(SlotsExhausted):
        exhaust_call("T1", [agy, agy2], role="test_writer", persona=None)
    assert not exhaust_log.exists()

    agy_adapter = get_adapter("agy")
    for edit_role in sorted(ROLE_EDIT):
        with pytest.raises((ValueError, RuntimeError, NotImplementedError)):
            agy_adapter.argv(edit_role, agy, repo, "p", repo / "out.txt", 60)
    for ro_role in sorted(ROLE_READ_ONLY):
        argv, _ = agy_adapter.argv(ro_role, agy, repo, "p", repo / "out.txt", 60)
        assert argv[argv.index("--mode") + 1] == "plan"


def test_family_mismatch_skipped(slot_run):
    """R5: Slots whose family disagrees with the model's known family (primary or fallback) are skipped with a note and never launched; unknown models still run."""
    from lemma.slots import SlotsExhausted

    disguised_opus = {"cli": "claude", "model": "opus", "effort": "high", "family": "gemini"}
    disguised_gpt = {"cli": "codex", "model": "gpt-6.2-astra", "effort": "high", "family": "gemini"}
    codex_fail = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    claude_sonnet = {"cli": "claude", "model": "sonnet", "effort": "high", "family": "claude"}
    unknown_model = {"cli": "claude", "model": "custom-local-v1", "effort": "high",
                     "family": "local"}

    steps = [
        {"cli": "codex", "exit": 1, "stderr": "401 Unauthorized"},
        {"cli": "claude", "stdout": "review ok"},
        {"cli": "claude", "stdout": "unknown model ok"},
    ]
    call, log, store = slot_run(steps, "family-mismatch")
    assert call("T1", [disguised_opus, codex_fail, disguised_gpt, claude_sonnet]) == claude_sonnet
    assert call("T2", [disguised_opus, unknown_model], excluded=("claude",)) == unknown_model

    rows = [json.loads(line) for line in log.read_text().splitlines()]
    launched = [(r["cli"], r["argv"][r["argv"].index("--model" if r["cli"] == "claude" else "-m") + 1])
                for r in rows]
    assert launched == [
        ("codex", "gpt-a"),
        ("claude", "sonnet"),
        ("claude", "custom-local-v1"),
    ]
    messages = "\n".join(e["message"] for e in store.load()["events"])
    assert "opus" in messages and "gpt-6.2-astra" in messages
    assert "skip" in messages.lower()

    exhaust_call, exhaust_log, _ = slot_run([], "family-mismatch-all")
    with pytest.raises(SlotsExhausted):
        exhaust_call("T1", [disguised_opus, disguised_gpt])
    assert not exhaust_log.exists()
