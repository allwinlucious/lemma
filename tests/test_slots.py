import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from lemma import gitops
from lemma.pipeline import TaskPipeline, task_wt
from lemma.proc import Supervisor
from lemma.resume import reconcile
from lemma.slots import SlotsExhausted
from lemma.state import StateStore


class FakeClock:
    def __init__(self, start: datetime):
        self.current = start
        self.sleeps = []

    def now(self) -> datetime:
        return self.current

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.current += timedelta(seconds=seconds)


@pytest.fixture
def slot_pipeline(make_manifest, repo, fake_path, monkeypatch, tmp_path):
    def start(steps, run_id, *, clock=None, sleep=None, limits=None, sup=None):
        env = fake_path(steps)
        monkeypatch.setenv("PATH", env["PATH"])
        overrides = {"repo": str(repo), "run_id": run_id}
        if limits is not None:
            overrides["limits"] = limits
        manifest = make_manifest(**overrides)
        manifest["tasks"].append(dict(manifest["tasks"][0], id="T2"))
        manifest["lineup"]["T2"] = manifest["lineup"]["T1"]
        run_dir = tmp_path / run_id
        store = StateStore(run_dir)
        store.init(manifest, "hash")
        for task in manifest["tasks"]:
            (run_dir / "tasks" / task["id"]).mkdir(parents=True)
        supervisor = Supervisor() if sup is None else sup
        kwargs = {"backoff_s": 0}
        if clock is not None:
            kwargs["clock"] = clock
        if sleep is not None:
            kwargs["sleep"] = sleep
        pipeline = TaskPipeline(manifest, store, supervisor, run_dir, **kwargs)
        return pipeline, Path(env["LEMMA_FAKE_LOG"])
    return start


@pytest.fixture
def slot_run(slot_pipeline, repo):
    def start(*args, **kwargs):
        pipeline, log = slot_pipeline(*args, **kwargs)

        def call(task, slots, role="reviewer", persona="tests_ci", excluded=()):
            _, slot = pipeline.call_slot(task, role, persona, slots, repo, "review", excluded)
            return slot

        return call, log, pipeline.store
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


def test_all_rate_limited_with_reset_waits_then_retries_once(slot_run, slot_pipeline, repo):
    """R3: When all remaining slots fail with RATE_LIMITED and at least one gives a reset time, wait until earliest reset + 60s and retry once from the top (interruptibly)."""
    from lemma.slots import SlotsExhausted

    agy_excluded = {"cli": "agy", "model": "gemini-4-neon", "effort": "high", "family": "gemini"}
    codex = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    claude = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}

    clock = FakeClock(datetime(2026, 12, 9, 14, 0, 0))
    steps = [
        {"cli": "codex", "exit": 1,
         "stderr": "ERROR: You've hit your usage limit. Try again at 2:45 PM."},
        {"cli": "claude", "exit": 1,
         "stderr": "API Error: 429 rate_limit_error. Try again at 3:10 PM."},
        {"cli": "codex", "stdout": "review complete"},
    ]
    call, log, _ = slot_run(steps, "wait-and-retry", clock=clock.now, sleep=clock.sleep)
    assert call("T1", [agy_excluded, codex, claude], excluded=("gemini",)) == codex
    assert sum(clock.sleeps) == pytest.approx(46 * 60)
    assert [json.loads(line)["cli"] for line in log.read_text().splitlines()] == [
        "codex", "claude", "codex",
    ]

    # Retries only ONCE from the top: a second all-rate-limited pass fails without waiting again.
    clock2 = FakeClock(datetime(2026, 12, 9, 14, 0, 0))
    steps_twice = [
        {"cli": "codex", "exit": 1,
         "stderr": "ERROR: You've hit your usage limit. Try again at 2:45 PM."},
        {"cli": "codex", "exit": 1,
         "stderr": "ERROR: You've hit your usage limit. Try again at 3:30 PM."},
    ]
    call2, log2, _ = slot_run(steps_twice, "retry-once", clock=clock2.now, sleep=clock2.sleep)
    with pytest.raises(SlotsExhausted):
        call2("T1", [codex])
    assert sum(clock2.sleeps) == pytest.approx(46 * 60)
    assert [json.loads(line)["cli"] for line in log2.read_text().splitlines()] == [
        "codex", "codex",
    ]

    # Interruptible wait: supervisor stop during sleep prevents post-wait retry launches.
    sup = Supervisor()
    clock3 = FakeClock(datetime(2026, 12, 9, 14, 0, 0))

    def stop_during_sleep(seconds: float) -> None:
        clock3.sleep(seconds)
        if seconds > 0:
            sup.kill_all()

    pipe, log3 = slot_pipeline(
        [{"cli": "codex", "exit": 1,
          "stderr": "ERROR: You've hit your usage limit. Try again at 2:45 PM."},
         {"cli": "codex", "stdout": "ok after resume"}],
        "interrupt-wait", clock=clock3.now, sleep=stop_during_sleep, sup=sup,
    )
    with pytest.raises((RuntimeError, SystemExit)):
        pipe.call_slot("T1", "reviewer", "tests_ci", [codex], repo, "review", ())
    assert [json.loads(line)["cli"] for line in log3.read_text().splitlines()] == ["codex"]
    store = StateStore(pipe.run_dir)
    state = store.load()
    assert state["tasks"]["T1"]["quota_wait_s"] == 46 * 60
    assert state["unavailable"] == []

    clock3.current = datetime(2026, 12, 9, 14, 46)
    reconcile(pipe.m, store)
    resumed = TaskPipeline(pipe.m, store, Supervisor(), pipe.run_dir,
                           clock=clock3.now, sleep=clock3.sleep)
    assert resumed.call_slot("T1", "reviewer", "tests_ci", [codex], repo, "review", ())[1] == codex
    assert store.load()["tasks"]["T1"]["quota_wait_s"] == 46 * 60


@pytest.mark.parametrize("task_id", ["T1", "_final"])
def test_quota_wait_retries_edit_in_clean_worktree(slot_pipeline, repo, task_id):
    clock = FakeClock(datetime(2026, 12, 9, 14))
    ok = {"cli": "codex", "stdout": "ok"}
    pipe, log = slot_pipeline([
        {"cli": "codex", "exit": 1, "stderr": "429 quota exceeded. Try again at 2:45 PM.",
         "delete": ["a.txt"], "write": {"partial": "unfinished"}},
        ok, ok,
    ], "wait-edit", clock=clock.now, sleep=clock.sleep)
    wt = pipe.run_wt if task_id == "_final" else task_wt(pipe.m, task_id)
    gitops.add_worktree(repo, wt, "edit", "HEAD")
    slot = pipe.m["lineup"]["T1"]["builder"][0]
    state = pipe.store.load()
    state["unavailable"] = [["claude", "opus"]]
    pipe.store.save(state)

    args = (task_id, "test_writer", None, [slot], wt, "write tests", ())
    assert pipe.call_slot(*args)[1] == slot
    first, retry = [json.loads(row) for row in log.read_text().splitlines()]
    assert retry["cwd_files"] == first["cwd_files"]
    assert "a.txt" in retry["cwd_files"] and "partial" not in retry["cwd_files"]
    assert sum(clock.sleeps) == 46 * 60
    assert pipe.store.load()["unavailable"] == [["claude", "opus"]]
    assert pipe.call_slot(*args)[1] == slot


@pytest.mark.parametrize("skip_retry", [False, True], ids=["skip-primary", "skip-same-slot-retry"])
@pytest.mark.parametrize("budget_min", [1, 60], ids=["expose-resets", "wait-and-retry"])
def test_quota_stop_preserves_rate_limit_reset(slot_pipeline, repo, monkeypatch, skip_retry,
                                              budget_min):
    clock = FakeClock(datetime(2026, 12, 9, 14))
    cli, minute = ("codex", 15) if skip_retry else ("claude", 45)
    pipe, log = slot_pipeline([
        {"cli": cli, "exit": 1, "stderr": "429 quota exceeded. Try again at 2:%d PM." % minute},
        {"cli": cli, "stdout": "ok after wait"},
    ], "quota-stop-wait", clock=clock.now, sleep=clock.sleep,
        limits={"max_quota_wait_min": budget_min})
    pipe.quota_stop = {"codex": 80}
    left = iter([21, 20, 100] if skip_retry else [20, 20])
    monkeypatch.setattr("lemma.pipeline.read_quota",
                        lambda sup, clis: {"codex": {"all": {"left": next(left)}}})
    lineup = pipe.m["lineup"]["T1"]
    slots = lineup["builder"] if skip_retry else lineup["builder"] + lineup["reviewers"]["tests_ci"]
    args = ("T1", "reviewer", "tests_ci", slots, repo, "review", ())
    if budget_min == 1:
        with pytest.raises(SlotsExhausted) as exc:
            pipe.call_slot(*args)
        assert exc.value.reason == "rate_limited"
        assert list(exc.value.resets) == [(datetime(2026, 12, 9, 14, minute), cli)]
        assert sum(clock.sleeps) == 0
    else:
        assert pipe.call_slot(*args)[1]["cli"] == cli
        assert sum(clock.sleeps) == (minute + 1) * 60
        assert [json.loads(row)["cli"] for row in log.read_text().splitlines()] == [cli, cli]


def test_quota_stop_does_not_replace_prior_failure_log(slot_pipeline, monkeypatch, repo):
    pipe, _ = slot_pipeline([{"cli": "claude", "exit": 1, "stderr": "401 Unauthorized"},
                             {"cli": "claude", "stdout": "ok"}], "quota-stop-swap")
    pipe.quota_stop = {"codex": 80}
    monkeypatch.setattr("lemma.pipeline.read_quota",
                        lambda sup, clis: {"codex": {"all": {"left": 20}}})
    lineup = pipe.m["lineup"]["T1"]
    first = lineup["reviewers"]["tests_ci"][0]
    last = dict(first, model="sonnet")
    slots = [first, lineup["builder"][0], last]
    assert pipe.call_slot("T1", "reviewer", "tests_ci", slots, repo, "review", ())[1] == last
    swap, = pipe.store.load()["tasks"]["T1"]["swaps"]
    assert (swap["from"], swap["to"], swap["reason"]) == (first, last, "auth_error")
    name, = swap["logs"]
    assert "401 Unauthorized" in (pipe.run_dir / "tasks" / "T1" / name).read_text()


def test_wait_capped_by_max_quota_wait_min_then_fails(slot_run, make_manifest):
    """R3: Total quota wait per task is capped at limits.max_quota_wait_min (default 360); beyond that, the task fails."""
    from lemma.manifest import DEFAULT_LIMITS, limits, validate
    from lemma.slots import SlotsExhausted

    assert DEFAULT_LIMITS.get("max_quota_wait_min") == 360
    assert limits({})["max_quota_wait_min"] == 360
    assert validate(make_manifest(limits={"max_quota_wait_min": 30})) == []
    for bad in (-1, True, "360"):
        assert any("max_quota_wait_min" in p
                   for p in validate(make_manifest(limits={"max_quota_wait_min": bad})))

    codex = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    claude = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
    agy = {"cli": "agy", "model": "gemini-4-neon", "effort": "high", "family": "gemini"}

    # Default 360-minute cap: 366 minutes (10:00 -> 16:05 + 60s) exceeds default cap and fails.
    clock1 = FakeClock(datetime(2026, 12, 9, 10, 0, 0))
    call1, log1, _ = slot_run(
        [{"cli": "codex", "exit": 1,
          "stderr": "ERROR: You've hit your usage limit. Try again at 4:05 PM."},
         {"cli": "codex", "stdout": "must not run"}],
        "cap-default-360", clock=clock1.now, sleep=clock1.sleep,
    )
    with pytest.raises(SlotsExhausted):
        call1("T1", [codex])
    assert sum(clock1.sleeps) <= 360 * 60
    assert [json.loads(line)["cli"] for line in log1.read_text().splitlines()] == ["codex"]

    # Cumulative per-task cap (max_quota_wait_min=30): 20m + 16m = 36m > 30m fails T1 on second wait,
    # while T2 gets its own 30m budget.
    clock2 = FakeClock(datetime(2026, 12, 9, 14, 0, 0))
    custom_limits = {"task_rounds": 2, "verdict_retries": 1,
                     "goldfish_timeout_s": 600, "max_quota_wait_min": 30}
    call2, log2, _ = slot_run(
        [
            {"cli": "codex", "exit": 1,
             "stderr": "ERROR: You've hit your usage limit. Try again at 2:19 PM."},
            {"cli": "codex", "stdout": "ok after 20m"},
            {"cli": "claude", "exit": 1,
             "stderr": "API Error: 429 quota exceeded. Try again at 2:35 PM."},
            {"cli": "claude", "stdout": "must not run"},
            {"cli": "agy", "exit": 1,
             "stderr": "Quota exhausted. Try again at 3:15 PM."},
            {"cli": "agy", "stdout": "T2 ok after 16m"},
        ],
        "cap-cumulative", clock=clock2.now, sleep=clock2.sleep, limits=custom_limits,
    )
    assert call2("T1", [codex], persona="requirements_logic") == codex
    with pytest.raises(SlotsExhausted):
        call2("T1", [claude], persona="tests_ci")
    assert 20 * 60 <= sum(clock2.sleeps) <= 30 * 60
    assert [json.loads(line)["cli"] for line in log2.read_text().splitlines()] == [
        "codex", "codex", "claude",
    ]

    clock2.current = datetime(2026, 12, 9, 15, 0, 0)
    clock2.sleeps.clear()
    assert call2("T2", [agy], persona="requirements_logic") == agy
    assert sum(clock2.sleeps) == pytest.approx(16 * 60)


def test_no_reset_time_fails_as_before(slot_run):
    """R3: When all slots fail with RATE_LIMITED without a parseable reset time, fail immediately without quota waiting or top-level retry."""
    from lemma.slots import SlotsExhausted

    codex = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    claude = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
    clock = FakeClock(datetime(2026, 12, 9, 14, 0, 0))
    steps = [
        {"cli": "codex", "exit": 1, "stderr": "429 Too Many Requests"},
        {"cli": "codex", "exit": 1, "stderr": "429 Too Many Requests"},
        {"cli": "claude", "exit": 1, "stderr": "API Error: 429 rate_limit_error. Try again later."},
        {"cli": "claude", "exit": 1, "stderr": "API Error: 429 rate_limit_error. Try again later."},
    ]
    call, log, store = slot_run(steps, "no-reset", clock=clock.now, sleep=clock.sleep)
    with pytest.raises(SlotsExhausted) as exc:
        call("T1", [codex, claude])
    assert exc.value.reason == "rate_limited"
    assert [s for s in clock.sleeps if s > 0] == []
    assert [json.loads(line)["cli"] for line in log.read_text().splitlines()] == [
        "codex", "codex", "claude", "claude",
    ]
    assert store.load()["tasks"]["T1"]["notes"] == []


def test_wait_note_recorded(slot_run):
    """R3: Quota wait logs one status line and records task note 'waiting for <cli> quota until HH:MM'."""
    claude = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
    codex = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    clock = FakeClock(datetime(2026, 12, 9, 13, 0, 20))
    steps = [
        {"cli": "claude", "exit": 1,
         "stderr": "API Error: 429 rate_limit_error. Try again at 2:30 PM."},
        {"cli": "codex", "exit": 1,
         "stderr": "ERROR: You've hit your usage limit. Try again at 2:04 PM."},
        {"cli": "claude", "stdout": "ok"},
        {"cli": "codex", "stdout": "ok"},
    ]
    call, _, store = slot_run(steps, "wait-note", clock=clock.now, sleep=clock.sleep)
    chosen = call("T1", [claude, codex])
    assert chosen in (claude, codex)
    assert sum(clock.sleeps) == pytest.approx(64 * 60 + 40)

    state = store.load()
    expected_note = "waiting for codex quota until 14:05"
    assert state["tasks"]["T1"]["notes"] == [expected_note]
    events = [e["message"] for e in state["events"] if e["task"] == "T1"]
    assert 1 <= sum(expected_note in m for m in events) <= 2


HANDOFF_TEXT = (
    "A previous agent (%s %s) hit its usage limit mid-task. Its partial work is in "
    "the working tree (see git status / git diff HEAD) and its progress notes are in "
    ".lemma-notes.md if present. Continue from that work; redo a part only if it is wrong."
)


@pytest.mark.parametrize("task_id,role", [
    ("T1", "test_writer"),
    ("T1", "builder"),
    ("T1", "fixer"),
    ("_final", "test_writer"),
])
def test_rate_limited_edit_attempt_keeps_worktree_for_next_slot(slot_pipeline, repo, task_id, role):
    """[R1] When an edit-role attempt ends RATE_LIMITED, the next attempt in the fallback chain keeps the worktree."""
    codex_a = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    claude_opus = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}

    # Non-distant 429 retries the same slot once and then falls back to the next slot;
    # both transitions in the fallback chain must keep tracked edits and untracked files.
    pipe, log = slot_pipeline([
        {"cli": "codex", "exit": 1, "stderr": "429 rate limit exceeded",
         "write": {"a.txt": "edited\n", "part1.txt": "first\n", ".lemma-notes.md": "step 1\n"}},
        {"cli": "codex", "exit": 1, "stderr": "429 rate limit exceeded",
         "write": {"part2.txt": "second\n", ".lemma-notes.md": "step 2\n"}},
        {"cli": "claude", "write": {"done.txt": "ok\n"}, "stdout": "completed"},
    ], "keep-wt-%s-%s" % (task_id, role))
    wt = pipe.run_wt if task_id == "_final" else task_wt(pipe.m, task_id)
    gitops.add_worktree(repo, wt, "branch-%s-%s" % (task_id, role), "HEAD")

    _, chosen = pipe.call_slot(task_id, role, None, [codex_a, claude_opus], wt, "do work", ())
    assert chosen == claude_opus

    first, retry, fallback = [json.loads(line) for line in log.read_text().splitlines()]
    assert "part1.txt" not in first["cwd_files"]
    assert "part1.txt" in retry["cwd_files"] and ".lemma-notes.md" in retry["cwd_files"]
    assert "part1.txt" in fallback["cwd_files"] and "part2.txt" in fallback["cwd_files"]
    assert ".lemma-notes.md" in fallback["cwd_files"]
    assert (wt / "a.txt").read_text() == "edited\n"
    assert (wt / "part1.txt").read_text() == "first\n"
    assert (wt / "part2.txt").read_text() == "second\n"
    assert (wt / "done.txt").read_text() == "ok\n"

    # Distant reset skips the same-slot retry and moves straight to the next slot, also keeping edits.
    clock = FakeClock(datetime(2026, 12, 9, 14, 0, 0))
    pipe2, log2 = slot_pipeline([
        {"cli": "codex", "exit": 1,
         "stderr": "ERROR: You've hit your usage limit. Try again at 11:30 PM.",
         "write": {"a.txt": "distant-edit\n", "distant.txt": "kept\n"}},
        {"cli": "claude", "stdout": "finished"},
    ], "keep-distant-%s-%s" % (task_id, role), clock=clock.now, sleep=clock.sleep)
    wt2 = pipe2.run_wt if task_id == "_final" else task_wt(pipe2.m, task_id)
    gitops.add_worktree(repo, wt2, "distant-%s-%s" % (task_id, role), "HEAD")

    _, chosen2 = pipe2.call_slot(task_id, role, None, [codex_a, claude_opus], wt2, "do work", ())
    assert chosen2 == claude_opus
    _, next_slot_row = [json.loads(line) for line in log2.read_text().splitlines()]
    assert "distant.txt" in next_slot_row["cwd_files"]
    assert (wt2 / "a.txt").read_text() == "distant-edit\n"
    assert (wt2 / "distant.txt").read_text() == "kept\n"


@pytest.mark.parametrize("failure_kind", [
    "error",
    "timeout",
    "credit_refusal",
    "family_and_enforce_skip",
])
def test_error_and_timeout_still_reset_worktree(slot_pipeline, repo, monkeypatch, failure_kind):
    """[R1] Non-RATE_LIMITED failures (ERROR, TIMEOUT, credit refusal, family/enforce skip) still reset the worktree."""
    from dataclasses import replace

    codex_a = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    claude_fable = {"cli": "claude", "model": "fable", "effort": "high", "family": "claude"}
    claude_sonnet = {"cli": "claude", "model": "sonnet", "effort": "high", "family": "claude"}
    claude_opus = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
    agy_edit = {"cli": "agy", "model": "gemini-4-neon", "effort": "high", "family": "gemini"}
    disguised_opus = {"cli": "claude", "model": "opus", "effort": "high", "family": "gemini"}

    dirty = {"a.txt": "clobbered\n", "junk.txt": "partial\n"}
    credit_msg = (
        "Fable 5.2 requires usage credits. Switch to another model, or manage usage credits "
        "at https://claude.ai/settings/usage?from=cc_cli_limit_message, to continue."
    )
    sup = Supervisor()
    if failure_kind == "error":
        slots = [codex_a]
        steps = [
            {"cli": "codex", "exit": 1, "stderr": "boom", "write": dirty, "commit": True},
            {"cli": "codex", "stdout": "ok"},
        ]
    elif failure_kind == "timeout":
        slots = [codex_a]
        steps = [
            {"cli": "codex", "exit": 1, "stderr": "", "write": dirty},
            {"cli": "codex", "stdout": "ok"},
        ]
        real_run = sup.run
        calls = []

        def timeout_first(argv, *args, **kwargs):
            res = real_run(argv, *args, **kwargs)
            if argv[:2] == ["codex", "exec"]:
                calls.append(1)
                if len(calls) == 1:
                    return replace(res, timed_out=True)
            return res

        monkeypatch.setattr(sup, "run", timeout_first)
    elif failure_kind == "credit_refusal":
        slots = [claude_fable, claude_opus]
        steps = [
            {"cli": "claude", "write": dirty, "stdout": credit_msg},
            {"cli": "claude", "stdout": "ok"},
        ]
    else:
        slots = [codex_a, agy_edit, disguised_opus, claude_opus]
        steps = [
            {"cli": "codex", "exit": 1, "stderr": "401 Unauthorized", "write": dirty},
            {"cli": "claude", "stdout": "ok"},
        ]

    pipe, log = slot_pipeline(steps, "reset-" + failure_kind, sup=sup)
    wt = task_wt(pipe.m, "T1")
    gitops.add_worktree(repo, wt, "reset-" + failure_kind, "HEAD")

    pipe.call_slot("T1", "builder", None, slots, wt, "build feature", ())
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    assert len(rows) == 2
    assert "junk.txt" not in rows[1]["cwd_files"]
    assert "a.txt" in rows[1]["cwd_files"]
    assert "A previous agent" not in rows[1]["stdin"]
    assert (wt / "a.txt").read_text() == "one\n"
    assert not (wt / "junk.txt").exists()

    # Even after a RATE_LIMITED handoff kept partial work, a subsequent non-rate-limit failure
    # resets the worktree back to the pre-call HEAD and does not append the handoff section.
    clock = FakeClock(datetime(2026, 12, 9, 14, 0, 0))
    sup2 = Supervisor()
    rl_step = {
        "cli": "codex", "exit": 1,
        "stderr": "ERROR: You've hit your usage limit. Try again at 11:30 PM.",
        "write": {"rate_kept.txt": "partial\n"},
    }
    if failure_kind == "error":
        slots2 = [codex_a, claude_opus]
        steps2 = [
            rl_step,
            {"cli": "claude", "exit": 1, "stderr": "boom", "write": dirty, "commit": True},
            {"cli": "claude", "stdout": "recovered"},
        ]
    elif failure_kind == "timeout":
        slots2 = [codex_a, claude_opus]
        steps2 = [
            rl_step,
            {"cli": "claude", "exit": 1, "stderr": "", "write": dirty},
            {"cli": "claude", "stdout": "recovered"},
        ]
        real_run2 = sup2.run
        claude_calls = []

        def timeout_first_claude(argv, *args, **kwargs):
            res = real_run2(argv, *args, **kwargs)
            if argv[:1] == ["claude"]:
                claude_calls.append(1)
                if len(claude_calls) == 1:
                    return replace(res, timed_out=True)
            return res

        monkeypatch.setattr(sup2, "run", timeout_first_claude)
    elif failure_kind == "credit_refusal":
        slots2 = [codex_a, claude_fable, claude_opus]
        steps2 = [
            rl_step,
            {"cli": "claude", "write": dirty, "stdout": credit_msg},
            {"cli": "claude", "stdout": "recovered"},
        ]
    else:
        slots2 = [codex_a, claude_sonnet, agy_edit, disguised_opus, claude_opus]
        steps2 = [
            rl_step,
            {"cli": "claude", "exit": 1, "stderr": "401 Unauthorized", "write": dirty},
            {"cli": "claude", "stdout": "recovered"},
        ]

    pipe2, log2 = slot_pipeline(
        steps2, "reset-after-rl-" + failure_kind, clock=clock.now, sleep=clock.sleep, sup=sup2,
    )
    wt2 = task_wt(pipe2.m, "T1")
    gitops.add_worktree(repo, wt2, "reset-after-rl-" + failure_kind, "HEAD")

    pipe2.call_slot("T1", "builder", None, slots2, wt2, "build feature", ())
    _, after_rl, after_fail = [json.loads(line) for line in log2.read_text().splitlines()]
    assert "rate_kept.txt" in after_rl["cwd_files"]
    assert "rate_kept.txt" not in after_fail["cwd_files"]
    assert "junk.txt" not in after_fail["cwd_files"]
    assert "A previous agent" not in after_fail["stdin"]
    assert (wt2 / "a.txt").read_text() == "one\n"


@pytest.mark.parametrize("task_id,role", [
    ("T1", "test_writer"),
    ("T1", "builder"),
    ("T1", "fixer"),
    ("_final", "test_writer"),
])
def test_handoff_section_appended_after_rate_limit(slot_pipeline, repo, task_id, role):
    """[R1] After RATE_LIMITED on an edit role, the next attempt's prompt gets the appended handoff section naming (<cli> <model>)."""
    codex_a = {"cli": "codex", "model": "gpt-a", "effort": "high", "family": "gpt"}
    claude_opus = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
    claude_sonnet = {"cli": "claude", "model": "sonnet", "effort": "high", "family": "claude"}

    clock = FakeClock(datetime(2026, 12, 9, 14, 0, 0))
    base_prompt = "Primary instructions.\nFollow all rules."
    pipe, log = slot_pipeline([
        {"cli": "codex", "exit": 1,
         "stderr": "ERROR: You've hit your usage limit. Try again at 11:30 PM."},
        {"cli": "claude", "exit": 1, "stderr": "API Error: 429 rate_limit_error"},
        {"cli": "claude", "exit": 1, "stderr": "API Error: 429 rate_limit_error"},
        {"cli": "claude", "stdout": "done"},
    ], "handoff-prompt-%s-%s" % (task_id, role), clock=clock.now, sleep=clock.sleep)
    wt = pipe.run_wt if task_id == "_final" else task_wt(pipe.m, task_id)
    gitops.add_worktree(repo, wt, "handoff-%s-%s" % (task_id, role), "HEAD")

    _, chosen = pipe.call_slot(
        task_id, role, None, [codex_a, claude_opus, claude_sonnet], wt, base_prompt, (),
    )
    assert chosen == claude_sonnet

    p0, p1, p2, p3 = [json.loads(line)["stdin"] for line in log.read_text().splitlines()]
    assert p0 == base_prompt
    for prompt_seen, expected_prev in (
        (p1, ("codex", "gpt-a")),
        (p2, ("claude", "opus")),
        (p3, ("claude", "opus")),
    ):
        assert prompt_seen.startswith(base_prompt.rstrip("\n") + "\n")
        tail = prompt_seen[len(base_prompt.rstrip("\n")):]
        assert HANDOFF_TEXT % expected_prev in tail
        assert prompt_seen.count("A previous agent") == 1

    # Read-only roles in the task worktree never get the edit-role handoff section on RATE_LIMITED.
    ro_pipe, ro_log = slot_pipeline([
        {"cli": "claude", "exit": 1, "stderr": "API Error: 429 rate_limit_error"},
        {"cli": "claude", "stdout": "VERDICT: APPROVE"},
    ], "handoff-ro-%s-%s" % (task_id, role))
    ro_wt = task_wt(ro_pipe.m, "T1")
    gitops.add_worktree(repo, ro_wt, "handoff-ro-%s-%s" % (task_id, role), "HEAD")
    ro_pipe.call_slot("T1", "reviewer", "tests_ci", [claude_opus], ro_wt, base_prompt, ())
    ro_first, ro_retry = [json.loads(line)["stdin"] for line in ro_log.read_text().splitlines()]
    assert ro_first == base_prompt
    assert ro_retry == base_prompt
