from __future__ import annotations

from unittest.mock import Mock

import pytest

from lemma import pipeline, slots
from lemma.adapters.base import RunResult, RunStatus
from lemma.proc import Result
from lemma.state import StateStore


@pytest.mark.parametrize("failure,reason", [
    (RunStatus.RATE_LIMITED, "rate_limited"),
    (RunStatus.TIMEOUT, "timeout"),
    (RunStatus.ERROR, "error"),
    (RunStatus.UNAVAILABLE, "unavailable"),
    (OSError("missing CLI"), "not started"),
])
def test_retry_hook_receives_failed_attempt_and_supplies_prompt(monkeypatch, tmp_path,
                                                               failure, reason):
    """R1: callback context is the last actual attempt, including launch failures."""
    adapter = Mock()
    failed = failure if isinstance(failure, OSError) else RunResult(
        failure, "", Result(1, "", "", False, 0))
    ok = RunResult(RunStatus.OK, "done", Result(0, "done", "", False, 0))
    adapter.run.side_effect = [failed, ok]
    monkeypatch.setattr(slots, "get_adapter", lambda cli: adapter)
    candidates = [dict(cli=cli, model="custom-local", family="custom", effort="high")
                  for cli in ("codex", "claude")]
    retry = Mock(return_value="continued prompt")

    result, _ = slots.call_with_fallback(
        None, "builder", None, candidates, tmp_path, "original prompt", 60, (), 0,
        before_retry=retry, sleep=lambda seconds: None)

    assert result is ok
    retry.assert_called_once_with({"role": "builder", "persona": None,
                                   "from": candidates[0], "reason": reason})
    assert [call.args[4] for call in adapter.run.call_args_list] == [
        "original prompt", "continued prompt"]


@pytest.mark.parametrize("role", ["builder", "fixer", "test_writer", "reviewer"])
def test_notes_cleanup_on_unexpected_failure(role, monkeypatch, tmp_path, make_manifest):
    """R2: even an unexpected chain exception removes edit-role progress notes."""
    manifest = make_manifest(repo=str(tmp_path))
    store = StateStore(tmp_path / "run")
    store.init(manifest, "hash")
    pipe = pipeline.TaskPipeline(manifest, store, Mock(), store.run_dir)
    notes = tmp_path / pipeline.NOTES
    notes.write_text("unfinished\n", encoding="utf-8")
    monkeypatch.setattr(pipeline, "call_with_fallback", Mock(side_effect=RuntimeError("stop")))

    with pytest.raises(RuntimeError, match="stop"):
        pipe.call_slot("T1", role, None, [], tmp_path, "work", ())

    assert notes.exists() == (role == "reviewer")
