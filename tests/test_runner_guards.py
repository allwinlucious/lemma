from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from lemma import cli, slots
from lemma.adapters.base import RunResult, RunStatus
from lemma.proc import Result
from lemma.resume import reconcile
from lemma.state import StateStore
from lemma.verdict import parse_verdict
from test_cli import _discovered, _fresh_cache, approve, manifest
from test_scheduler import Sched, final_tw, ok_task


@pytest.mark.parametrize("command", ["run", "resume"])
def test_executes_the_verified_snapshot(command, make_manifest, repo, monkeypatch):
    m = manifest(make_manifest, repo)
    path = approve(repo, m)
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if command == "resume":
        StateStore(path.parent).init(m, digest)

    read_bytes = Path.read_bytes
    reads = []

    def replace_after_read(p):
        data = read_bytes(p)
        if p == path:
            reads.append(data)
            p.write_bytes(b"not the approved bytes")
        return data

    def execute(loaded, store, run_dir, parent_pid):
        assert loaded == m and store.load()["manifest_hash"] == digest
        if command == "run":
            assert (run_dir / cli.MANIFEST_COPY).read_bytes() == raw
        return 0

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    monkeypatch.setattr(cli, "_execute", execute)
    args = ["run", "--manifest", str(path)] if command == "run" else [
        "resume", "--run-dir", str(path.parent)]
    assert cli.main(args) == 0
    assert reads == [raw]


def test_verdict_requires_matching_emphasis_and_exact_spacing():
    for line in ("**VERDICT: APPROVE*", "_VERDICT: CHANGES**", "VERDICT:APPROVE",
                 "VERDICT:  CHANGES"):
        assert parse_verdict(line) is None
    assert parse_verdict("> **VERDICT: APPROVE**\nVERDICT: CHANGES") is None
    assert parse_verdict("VERDICT: CHANGES\n\n**VERDICT: CHANGES**") == "CHANGES"


def test_retry_rechecks_adapter_before_launch(monkeypatch, tmp_path):
    slot = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
    adapter = slots.get_adapter("claude")
    launches, notes = [], []

    def fail(*args, **kwargs):
        launches.append(slot)
        return RunResult(RunStatus.ERROR, "", Result(1, "", "error", False, 0.1))

    monkeypatch.setattr(slots, "get_adapter", lambda cli_name: adapter)
    monkeypatch.setattr(adapter, "run", fail)
    monkeypatch.setattr(adapter, "can_enforce", lambda role: not launches)
    with pytest.raises(slots.SlotsExhausted):
        slots.call_with_fallback(None, "builder", None, [slot], tmp_path, "", 60, [], 0,
                                 log=notes.append)
    assert launches == [slot]
    assert any("skipped claude/opus" in note for note in notes)


def test_lineup_omits_legacy_limits_and_rejects_bad_merge(make_manifest, repo, tmp_path,
                                                         monkeypatch, capsys):
    _fresh_cache(tmp_path, monkeypatch, {})
    config = repo / ".lemma" / "config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"limits": {"run_repairs": 4}}))
    draft = make_manifest(repo=str(repo), limits={"run_repairs": 7, "task_rounds": 3})
    path, out = tmp_path / "draft.json", tmp_path / "run.json"
    args = ["lineup", "--draft", str(path), "--out", str(out), "--discovered",
            str(_discovered(tmp_path)), "--no-quota"]
    path.write_text(json.dumps(draft))
    assert cli.main(args) == 0
    settings = json.loads(out.read_text())["limits"]
    assert settings["task_rounds"] == 3 and "run_repairs" not in settings
    out.unlink()
    path.write_text(json.dumps(dict(draft, merge="Manual")))
    assert cli.main(args) == 2 and "merge" in capsys.readouterr().err
    assert not out.exists()


def test_final_gate_rechecks_rejected_paths_on_resume(make_manifest, repo, fake_path, monkeypatch):
    first = final_tw()
    first["write"]["src/helper.spec.js/not_a_test.py"] = "code\n"
    second = {"cli": "codex", "write": {"tests/second.sh": "exit 0\n"}, "stdout": "tests"}
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [first, second])
    assert s.sched.run() == "failed"
    reconcile(s.m, s.store)
    assert s.sched.run() == "failed"
    assert "src/helper.spec.js/not_a_test.py" in (s.run_dir / "final-gate.txt").read_text()
    assert s.state()["final"].get("merge") is None
