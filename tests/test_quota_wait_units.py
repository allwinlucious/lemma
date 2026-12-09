from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from lemma import slots
from lemma.adapters.base import RunResult, RunStatus
from lemma.proc import Result
from lemma.quota import stop_note


@pytest.mark.parametrize("text,expected", [
    ("Try again at 12:01 AM.", datetime(2026, 12, 10, 0, 1)),
    ("Try again at Dec 11th, 2026 12:01 PM.", datetime(2026, 12, 11, 12, 1)),
    ("Try again at Feb 30th, 2027 1:00 PM.", None),
    ("Try again later.", None),
])
def test_reset_timestamp(text, expected):
    assert slots.reset_time(text, datetime(2026, 12, 9, 14)) == expected


@pytest.mark.parametrize("readings", [
    {}, {"error": "failed"}, {"all": {"left": None}},
    {"all": {"left": float("nan")}}, {"all": {"left": True}},
])
def test_unknown_quota_is_eligible(readings):
    assert stop_note("codex", readings, {"codex": 80}) == ""


def test_mixed_failures_cannot_trigger_quota_wait(monkeypatch, tmp_path):
    adapter = Mock()
    adapter.run.side_effect = [
        RunResult(status, "", Result(1, "", text, False, 0))
        for status, text in [
            (RunStatus.RATE_LIMITED, "429 quota exceeded. Try again at 3:00 PM."),
            (RunStatus.AUTH_ERROR, "not logged in"),
        ]
    ]
    monkeypatch.setattr(slots, "get_adapter", lambda cli: adapter)
    candidates = [dict(cli=cli, model="custom-local", family="custom", effort="high")
                  for cli in ("codex", "claude")]
    with pytest.raises(slots.SlotsExhausted) as exc:
        slots.call_with_fallback(None, "reviewer", None, candidates, tmp_path, "", 60,
                                 (), 0, clock=lambda: datetime(2026, 12, 9, 14),
                                 sleep=lambda seconds: pytest.fail("unexpected sleep"))
    assert exc.value.resets == ()


def test_quota_gate_runs_before_same_slot_retry(monkeypatch, tmp_path):
    adapter = Mock()
    adapter.run.return_value = RunResult(RunStatus.ERROR, "", Result(1, "", "bad", False, 0))
    monkeypatch.setattr(slots, "get_adapter", lambda cli: adapter)
    gate = Mock(side_effect=[True, False])
    slot = dict(cli="codex", model="custom-local", family="custom", effort="high")
    with pytest.raises(slots.SlotsExhausted):
        slots.call_with_fallback(None, "reviewer", None, [slot], tmp_path, "", 60,
                                 (), 0, before_launch=gate)
    assert gate.call_count == 2
    assert adapter.run.call_count == 1


@pytest.mark.parametrize("task_id", ["T1", "_final"])
def test_wait_budget_survives_pipeline_resume(task_id, monkeypatch, tmp_path, make_manifest):
    from lemma import pipeline
    from lemma.proc import Supervisor
    from lemma.state import StateStore

    manifest = make_manifest(repo=str(tmp_path), limits={"max_quota_wait_min": 30})
    store = StateStore(tmp_path / "run")
    store.init(manifest, "hash")
    current = [datetime(2026, 12, 9, 14)]
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        current[0] += timedelta(seconds=seconds)

    slot = manifest["lineup"]["T1"]["builder"][0]
    call = Mock(side_effect=[
        slots.SlotsExhausted("builder", "rate_limited",
                             [(datetime(2026, 12, 9, 14, 19), "codex")]),
        (RunResult(RunStatus.OK, "ok", Result(0, "ok", "", False, 0)), slot),
        slots.SlotsExhausted("builder", "rate_limited",
                             [(datetime(2026, 12, 9, 14, 35), "codex")]),
    ])
    monkeypatch.setattr(pipeline, "call_with_fallback", call)
    for attempt in (0, 1):
        pipe = pipeline.TaskPipeline(manifest, store, Supervisor(), store.run_dir,
                                     clock=lambda: current[0], sleep=sleep)
        if attempt == 0:
            pipe.call_slot(task_id, "builder", None, [slot], tmp_path, "", ())
        else:
            with pytest.raises(slots.SlotsExhausted):
                pipe.call_slot(task_id, "builder", None, [slot], tmp_path, "", ())
    assert sum(slept) == 20 * 60
    state = store.load()
    entry = state["final"] if task_id == "_final" else state["tasks"][task_id]
    assert entry["quota_wait_s"] == 20 * 60
    assert entry["notes"] == ["waiting for codex quota until 14:20"]
