from __future__ import annotations

import json
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

from lemma import cli, quota

from test_cli import approve
from test_e2e import E2E, RUN_BRANCH, manifest
from test_quota import _codex_rate_limits_event
from test_scheduler import AGY, CLAUDE, CODEX, final_tw, git, ok_task


NOTES = ".lemma-notes.md"


@pytest.mark.parametrize("failure,keep_partial", [
    ("429 rate limit exceeded", True),
    ("editor crashed", False),
])
def test_final_writer_fallback_after_session_quota_changes(
        failure, keep_partial, make_manifest, repo, fake_path, tmp_path, monkeypatch):
    """R1/R2/R3: fresh quota skips the retry, while the actual exit decides handoff."""
    m = manifest(make_manifest, repo, [("T1", "R1", [])], lead=AGY)
    m["lineup"]["_final"]["test_writer"] = [CODEX, CLAUDE]
    approved = approve(repo, m)
    (repo / ".lemma" / "config.json").write_text(json.dumps({"quota_stop": {"codex": 80}}))

    home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(home))
    session = home / "sessions" / "rollout.jsonl"
    session.parent.mkdir(parents=True)
    session.touch()
    now = int(session.stat().st_mtime)
    clock = Mock(wraps=time)
    clock.time.return_value = now
    monkeypatch.setattr(quota, "time", clock)
    monkeypatch.setattr(quota, "_codex_app_server", Mock(side_effect=TimeoutError))

    # The five-hour limit already reset. Weekly usage crosses the stop mid-task.
    def record(weekly_used):
        return json.dumps(_codex_rate_limits_event(100, now - 1, weekly_used, now + 86400)) + "\n"

    available = record(10)
    session.write_text(available)
    partial = "tests/partial.sh"
    first = {"cli": "codex", "exit": 1, "stderr": failure, "write": {
        partial: "test -f fT1.txt\n", NOTES: "Check fT1.txt next\n",
        str(session): available + record(90),
    }}
    fallback = dict(final_tw(), cli="claude")
    env = fake_path(ok_task("T1") + [first, fallback])
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("LEMMA_BACKOFF_S", "0")

    assert cli.main(["run", "--manifest", str(approved)]) == 0
    rows = [json.loads(line) for line in Path(env["LEMMA_FAKE_LOG"]).read_text().splitlines()]
    assert [row["cli"] for row in rows] == ["claude", "codex", "agy", "codex", "claude"]
    original, successor = rows[-2:]
    assert NOTES in original["stdin"]
    if keep_partial:
        assert successor["stdin"].startswith(original["stdin"].rstrip())
        assert successor["stdin"].rstrip().endswith(
            f"A previous agent (codex {CODEX['model']}) hit its usage limit mid-task. Its partial "
            "work is in the working tree (see git status / git diff HEAD) and its progress notes "
            "are in .lemma-notes.md if present. Continue from that work; redo a part only if it is wrong.")
        assert git(repo, "show", f"{RUN_BRANCH}:{partial}") == "test -f fT1.txt"
    else:
        assert successor["stdin"] == original["stdin"]
        assert git(repo, "ls-tree", "--name-only", RUN_BRANCH, partial) == ""
    assert (NOTES in successor["cwd_files"]) == keep_partial
    assert not (Path(successor["cwd"]) / NOTES).exists()
    state = json.loads((approved.parent / "state.json").read_text())
    assert "codex skipped: 90% used, stop at 80%" in state["final"]["notes"]


def test_builder_progress_notes_stay_out_of_self_commit_history(
        make_manifest, repo, fake_path, tmp_path):
    """R2: notes stay out of history even when a builder stages its work with git add -A."""
    steps = ok_task("T1")
    builder = steps[1]
    builder["write"][NOTES] = "Implementation complete; review next.\n"
    builder["commit"] = True
    run = E2E(tmp_path, repo, fake_path, manifest(make_manifest, repo, [("T1", "R1", [])]),
              steps + [final_tw()])

    result = run.run()
    assert result.returncode == 0, result.stderr
    assert git(repo, "show", f"{RUN_BRANCH}:fT1.txt") == "ok"
    assert git(repo, "log", "--full-history", "--format=%H", RUN_BRANCH, "--", NOTES) == ""


def test_quota_command_uses_app_server_with_unreadable_session(
        tmp_path, monkeypatch, fake_quota_clis, capsys):
    """R3: a truncated session still yields a Codex reading through the quota command."""
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "rollout.jsonl").write_text('{"payload":')
    calls = fake_quota_clis(codex_weekly_used=78)

    assert cli.main(["quota"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["codex"] == {"all": {"left": 22, "window": "7d", "resets_at": 1797069600}}
    assert calls.read_text().splitlines().count("codex") == 1
