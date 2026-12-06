import json
import os
import subprocess
import sys
from pathlib import Path

from lemma import cli, gitops
from lemma.manifest import manifest_hash
from lemma.state import StateStore

from test_scheduler import AGY, CHECK, CLAUDE, CODEX, final_tw, git, ok_task


def manifest(make_manifest, repo, **kw):
    kw.setdefault("checks", [{"name": "acc", "cmd": CHECK}])
    return make_manifest(repo=str(repo),
                         tasks=[{"id": "T1", "title": "T1", "depends_on": [],
                                 "requirements": ["R1"], "brief": "make it ok",
                                 "test_spec": "spec", "panel": ["requirements_logic"]}],
                         lineup={"T1": {"test_writer": [AGY], "builder": [CODEX],
                                        "reviewers": {"requirements_logic": [CLAUDE]}},
                                 "_final": {"test_writer": [CODEX]}}, **kw)


def write(tmp_path, m, name="run.json"):
    p = tmp_path / name
    p.write_text(json.dumps(m))
    return p


def run_dir(repo, m):
    return repo / ".lemma" / "runs" / m["run_id"]


def lock_by_other(rd):
    rd.mkdir(parents=True, exist_ok=True)
    (rd / "lock").write_text(str(os.getppid()))  # a live process that is not us


def test_cli_invalid_manifest_exits_2_with_problems_on_stderr(make_manifest, repo, tmp_path,
                                                             capsys):
    m = manifest(make_manifest, repo, checks=[])
    assert cli.main(["run", "--manifest", str(write(tmp_path, m))]) == 2
    err = capsys.readouterr().err
    assert "checks must not be empty" in err
    assert not run_dir(repo, m).exists()


def test_cli_refuses_second_run_while_locked(make_manifest, repo, tmp_path, capsys):
    m = manifest(make_manifest, repo)
    lock_by_other(run_dir(repo, m))
    assert cli.main(["run", "--manifest", str(write(tmp_path, m))]) == 3
    assert "lock" in capsys.readouterr().err
    assert not (run_dir(repo, m) / "state.json").exists()


def test_cli_run_refuses_existing_run(make_manifest, repo, tmp_path, capsys):
    m = manifest(make_manifest, repo)
    StateStore(run_dir(repo, m)).init(m, "hash")
    assert cli.main(["run", "--manifest", str(write(tmp_path, m))]) == 2
    assert "run already exists; use resume or clean" in capsys.readouterr().err
    assert not (run_dir(repo, m) / "lock").exists()


def test_cli_resume_rejects_changed_manifest(make_manifest, repo, tmp_path, capsys):
    m = manifest(make_manifest, repo)
    rd = run_dir(repo, m)
    rd.mkdir(parents=True)
    copy = write(rd, m, cli.MANIFEST_COPY)
    StateStore(rd).init(m, manifest_hash(copy))
    m["tasks"][0]["brief"] = "something else"
    copy.write_text(json.dumps(m))
    assert cli.main(["resume", "--run-dir", str(rd)]) == 2
    assert "manifest changed" in capsys.readouterr().err
    assert not (rd / "lock").exists()


def test_cli_clean_refuses_while_locked(make_manifest, repo, tmp_path, capsys):
    m = manifest(make_manifest, repo)
    rd = run_dir(repo, m)
    StateStore(rd).init(m, "hash")
    lock_by_other(rd)
    assert cli.main(["clean", "--run-dir", str(rd)]) == 3
    assert "lock" in capsys.readouterr().err


def test_cli_happy_path_run_exits_0_and_prints_report(make_manifest, repo, tmp_path, fake_path):
    git(repo, "checkout", "-q", "-b", "other")
    m = manifest(make_manifest, repo)
    env = dict(os.environ, **fake_path(ok_task("T1") + [final_tw()]))
    env["LEMMA_BACKOFF_S"] = "0"
    env["PYTHONPATH"] = str(Path(cli.__file__).resolve().parents[1])
    p = subprocess.run([sys.executable, "-m", "lemma", "run", "--manifest",
                        str(write(tmp_path, m))], env=env, capture_output=True, text=True,
                       timeout=120)
    assert p.returncode == 0, p.stderr
    rd = run_dir(repo, m)
    report = rd / "report.md"
    assert str(report) in p.stdout
    assert report.exists()
    assert (rd / cli.MANIFEST_COPY).read_bytes() == write(tmp_path, m).read_bytes()
    st = json.loads((rd / "state.json").read_text())
    assert st["result"] == "complete" and st["final"]["merge"] == "merged"
    assert not (rd / "lock").exists()
    assert "| proven |" in report.read_text()
    assert gitops.git(repo, "show", "main:fT1.txt") == "ok"
    assert git(repo, "status", "--porcelain") == ""  # .lemma/ excluded, tree untouched

    # resume on the finished run: same manifest, nothing new, exit 0
    p = subprocess.run([sys.executable, "-m", "lemma", "resume", "--run-dir", str(rd)],
                       env=env, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    assert str(report) in p.stdout
