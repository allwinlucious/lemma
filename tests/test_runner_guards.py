from __future__ import annotations

import fcntl
import hashlib
import json
from pathlib import Path

import pytest

from lemma import cli, gitops, slots
from lemma.adapters.base import RunResult, RunStatus
from lemma.proc import Result
from lemma.resume import reconcile
from lemma.state import StateStore
from lemma.verdict import parse_verdict
from test_cli import _discovered, _fresh_cache, approve, manifest
from test_scheduler import AGY, CLAUDE, Sched, final_tw, ok_task


def _assert_lock_released(rd):
    with (rd / "lock").open("r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _start(command, path):
    if command == "run":
        return cli.main(["run", "--manifest", str(path)])
    return cli.main(["resume", "--run-dir", str(path.parent)])


@pytest.mark.parametrize("command", ["run", "resume"])
def test_executes_the_verified_snapshot(command, make_manifest, repo, monkeypatch):
    m = manifest(make_manifest, repo)
    path = approve(repo, m)
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    (path.parent / "approved.sha256").write_text(" \t%s\r\n" % digest.upper())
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
    assert _start(command, path) == 0
    assert reads == [raw]
    _assert_lock_released(path.parent)


@pytest.mark.parametrize("command,message", [("run", "run already exists"),
                                            ("resume", "manifest changed since the run started")])
def test_reapproved_manifest_cannot_replace_existing_run(command, message, make_manifest, repo,
                                                        monkeypatch, capsys):
    m = manifest(make_manifest, repo)
    path = approve(repo, m)
    StateStore(path.parent).init(m, hashlib.sha256(path.read_bytes()).hexdigest())
    m["tasks"][0]["brief"] = "revised and reapproved"
    approve(repo, m)
    monkeypatch.setattr(cli, "_execute", lambda *a: pytest.fail("started an altered run"))
    assert _start(command, path) == 2
    assert message in capsys.readouterr().err
    _assert_lock_released(path.parent)


@pytest.mark.parametrize("command", ["run", "resume"])
def test_approval_errors_precede_parse_and_lock(command, make_manifest, repo, monkeypatch, capsys):
    m = manifest(make_manifest, repo)
    path = approve(repo, m)
    approval = path.with_name("approved.sha256")
    digest = approval.read_bytes().strip()
    StateStore(path.parent).init(m, digest.decode())
    monkeypatch.setattr(cli, "load_manifest", lambda *a, **kw: pytest.fail("parsed before approval"))
    approval.unlink()
    for data, message in [(None, "cannot verify manifest approval"),
                          (b"0" * 64, "does not match approved.sha256"),
                          (digest + b"  run.json\n", "malformed approved.sha256"),
                          (digest + b"\n" + digest, "malformed approved.sha256"),
                          (digest + b" " * 2048 + b"x", "malformed approved.sha256")]:
        if data is not None:
            approval.write_bytes(data)
        assert _start(command, path) == 2
        assert message in capsys.readouterr().err
        assert not (path.parent / "lock").exists()


def test_verdict_requires_matching_emphasis_and_exact_spacing():
    for line in ("**VERDICT: APPROVE*", "_VERDICT: CHANGES**", "VERDICT:APPROVE",
                 "VERDICT:  CHANGES"):
        assert parse_verdict(line) is None
    assert parse_verdict("> **VERDICT: APPROVE**\nVERDICT: CHANGES") is None
    assert parse_verdict("VERDICT: CHANGES\n\n**VERDICT: CHANGES**") == "CHANGES"


@pytest.mark.parametrize("earlier", ["VERDICT: CHANGES.", "`VERDICT: CHANGES`",
                                     "“VERDICT: CHANGES”", "Verdict: CHANGES"])
def test_noncanonical_verdict_can_conflict_but_cannot_approve(earlier):
    assert parse_verdict(earlier + "\nVERDICT: APPROVE") is None
    assert parse_verdict(earlier) is None


@pytest.mark.parametrize("line", ["VERDICT: APPROVE", "**VERDICT: CHANGES**"])
def test_earlier_blockquote_invalid_even_when_decisions_agree(line):
    assert parse_verdict("> %s\n%s" % (line, line)) is None


@pytest.mark.parametrize("slot,reason", [(AGY, "cannot_enforce"),
                                         (dict(CLAUDE, family="gpt"), "family_mismatch")])
def test_exhaustion_explains_ineligible_slots(slot, reason, tmp_path):
    with pytest.raises(slots.SlotsExhausted, match="failed to run builder: " + reason):
        slots.call_with_fallback(None, "builder", None, [slot], tmp_path, "", 60, [], 0)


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
                                                         monkeypatch, capsys, caplog):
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
    assert "%s: limits.run_repairs is ignored" % path in caplog.messages
    out.unlink()
    path.write_text(json.dumps(dict(draft, merge="Manual")))
    assert cli.main(args) == 2 and "merge" in capsys.readouterr().err
    assert not out.exists()


def test_run_rejects_null_limits(make_manifest, repo, capsys):
    path = approve(repo, manifest(make_manifest, repo, limits=None))
    assert cli.main(["run", "--manifest", str(path)]) == 2
    assert "limits must be an object" in capsys.readouterr().err


def test_final_gate_rechecks_rejected_paths_on_resume(make_manifest, repo, fake_path, monkeypatch):
    first = final_tw()
    bad_path = "src/helper.spec.js/production.py"
    first["write"][bad_path] = "code\n"
    second = {"cli": "codex", "write": {"tests/second.sh": "exit 0\n"}, "stdout": "tests"}
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [first, second])
    assert s.sched.run() == "failed"
    reconcile(s.m, s.store)
    assert s.sched.run() == "failed"
    assert bad_path in (s.run_dir / "final-gate.txt").read_text()
    assert s.state()["final"].get("merge") is None


@pytest.mark.parametrize("status,expected", [
    ("A", "unterminated"), ("fatal: bad revision", "unterminated"),
    ("A\0tests/ok.py\0A\0", "incomplete"), ("R100\0old\0", "incomplete"),
    ("A\0tests/ok.py\0\0", "incomplete"),
    ("C100\0old\0new\0A\0tests/ok.py\0", "C100\told\tnew\nA\ttests/ok.py"),
    ("R100\0old\0new\0", "R100\told\tnew"),
    ("A\0tests/../test_bad.py\0", "only additions to test paths"),
])
def test_final_gate_rejects_bad_diff_before_checks(status, expected, make_manifest, repo,
                                                   fake_path, monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, [], integration_test_spec="")
    monkeypatch.setattr(gitops, "head", lambda *a: "a" * 40)
    monkeypatch.setattr(s.sched.pipe, "call_slot", lambda *a: None)
    monkeypatch.setattr(gitops, "commit_all", lambda *a: None)
    monkeypatch.setattr(gitops, "git", lambda *a: status)
    monkeypatch.setattr(s.sched.pipe, "_checks", lambda *a: pytest.fail("ran checks on bad diff"))
    assert not s.sched.final_gate()
    assert s.state()["final"]["state"] == "failed"
    assert expected in (s.run_dir / "final-gate.txt").read_text()


def test_final_gate_normalizes_test_paths():
    from lemma.scheduler import _test_path
    assert _test_path("./tests/fixtures/data.bin")
    assert _test_path("tests/./a.py")
    assert _test_path("test/helper.py")
    assert _test_path("src/app.spec.ts")
    assert _test_path("pkg/test_x.py")
    assert not _test_path("test")
    assert not _test_path("tests")
    assert not _test_path("Tests/app.py")
    assert not _test_path("TEST/helper.py")
    assert not _test_path("teſts/app.py")
    assert not _test_path("src/FOO_TEST.py")
    assert not _test_path("src/app.SPEC.ts")
    assert not _test_path("foo/../tests/x.py")
    assert not _test_path("/tests/x.py")
    assert not _test_path("/Tests/file.spec.ts")
    assert not _test_path("../tests/file.spec.ts")


@pytest.mark.parametrize("failure", ["base_sha", "commit_all", "git"])
def test_final_gate_records_git_failure(failure, make_manifest, repo, fake_path, monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, [])
    monkeypatch.setattr(gitops, "head", lambda *a: "a" * 40)
    monkeypatch.setattr(s.sched.pipe, "call_slot", lambda *a: None)
    monkeypatch.setattr(gitops, "commit_all", lambda *a: None)
    if failure == "base_sha":
        s.sched._set_final(base_sha="HEAD^")
        monkeypatch.setattr(s.sched.pipe, "call_slot", lambda *a: pytest.fail("bad base accepted"))
    else:
        def fail(*args):
            raise gitops.GitError("%s failed" % failure)
        monkeypatch.setattr(gitops, failure, fail)
    assert not s.sched.final_gate()
    assert s.state()["final"]["state"] == "failed"
    assert failure in (s.run_dir / "final-gate.txt").read_text()
