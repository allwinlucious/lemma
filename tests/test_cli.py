import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from lemma import cli, gitops
from lemma.manifest import manifest_hash
from lemma.state import StateStore

from test_preflight import claude_test_writers
from test_scheduler import AGY, CHECK, CLAUDE, CODEX, final_tw, git, ok_task


def manifest(make_manifest, repo, **kw):
    kw.setdefault("checks", [{"name": "acc", "cmd": CHECK}])
    kw.setdefault("limits", {"task_rounds": 2, "verdict_retries": 1, "goldfish_timeout_s": 1800})
    return make_manifest(repo=str(repo),
                         tasks=[{"id": "T1", "title": "T1", "depends_on": [],
                                 "requirements": ["R1"], "brief": "make it ok",
                                 "test_spec": "spec", "panel": ["requirements_logic"]}],
                         lineup={"T1": {"test_writer": [CLAUDE], "builder": [CODEX],
                                        "reviewers": {"requirements_logic": [AGY]}},
                                 "_final": {"test_writer": [CODEX]}}, **kw)


def write(tmp_path, m, name="run.json"):
    p = tmp_path / name
    p.write_text(json.dumps(m))
    return p


def run_dir(repo, m):
    return repo / ".lemma" / "runs" / m["run_id"]


def approve(repo, m, name="run.json"):
    rd = run_dir(repo, m)
    rd.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(m) + "\n").encode("utf-8")
    mp = rd / name
    mp.write_bytes(raw)
    (rd / "approved.sha256").write_text(hashlib.sha256(raw).hexdigest() + "\n", encoding="utf-8")
    return mp


def assert_lock_released(rd):
    lock_path = rd / "lock"
    if lock_path.exists():
        with lock_path.open("r+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def test_cli_invalid_manifest_exits_2_with_problems_on_stderr(make_manifest, repo, tmp_path,
                                                             capsys):
    m = manifest(make_manifest, repo, checks=[])
    mp = approve(repo, m)
    assert cli.main(["run", "--manifest", str(mp)]) == 2
    err = capsys.readouterr().err
    assert "checks must not be empty" in err
    assert not (run_dir(repo, m) / "state.json").exists()


def test_cli_refuses_second_run_while_locked(make_manifest, repo, tmp_path, capsys):
    m = manifest(make_manifest, repo)
    rd = run_dir(repo, m)
    mp = approve(repo, m)
    with (rd / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert cli.main(["run", "--manifest", str(mp)]) == 3
    assert "lock" in capsys.readouterr().err
    assert not (run_dir(repo, m) / "state.json").exists()


def test_cli_run_refuses_existing_run(make_manifest, repo, tmp_path, capsys):
    m = manifest(make_manifest, repo)
    mp = approve(repo, m)
    StateStore(run_dir(repo, m)).init(m, manifest_hash(mp))
    assert cli.main(["run", "--manifest", str(mp)]) == 2
    assert "run already exists; use resume or clean" in capsys.readouterr().err
    assert_lock_released(run_dir(repo, m))


def test_cli_resume_rejects_changed_manifest(make_manifest, repo, tmp_path, capsys):
    m = manifest(make_manifest, repo)
    rd = run_dir(repo, m)
    mp = approve(repo, m)
    copy = rd / cli.MANIFEST_COPY
    if copy != mp:
        copy.write_bytes(mp.read_bytes())
    StateStore(rd).init(m, manifest_hash(mp))
    m["tasks"][0]["brief"] = "something else"
    changed_raw = (json.dumps(m) + "\n").encode("utf-8")
    mp.write_bytes(changed_raw)
    copy.write_bytes(changed_raw)
    assert cli.main(["resume", "--run-dir", str(rd)]) == 2
    assert re.search(r"manifest|approv|chang|mismatch", capsys.readouterr().err, re.I)
    assert_lock_released(rd)


def test_run_refuses_unapproved_or_changed_manifest(make_manifest, repo, tmp_path, fake_path,
                                                    monkeypatch, capsys):
    """R4: lemma run verifies manifest bytes against approved.sha256 before checks or goldfish."""
    git(repo, "checkout", "-q", "-b", "other")
    check_ran = tmp_path / "check.ran"
    env = _env_for(fake_path, ok_task("T1") + [final_tw()], monkeypatch)
    fake_log = Path(env["LEMMA_FAKE_LOG"])
    m = manifest(make_manifest, repo,
                 checks=[{"name": "acc", "cmd": "touch '%s' && %s" % (check_ran, CHECK)}])
    rd = run_dir(repo, m)
    rd.mkdir(parents=True, exist_ok=True)
    mp = rd / "run.json"
    mp.write_text(json.dumps(m) + "\n", encoding="utf-8")

    # Missing approved.sha256 -> exit 2, clear message, no check or goldfish started.
    assert cli.main(["run", "--manifest", str(mp)]) == 2
    err = capsys.readouterr().err
    assert err.strip() and re.search(r"approv|sha256|manifest", err, re.I), err
    assert not check_ran.exists()
    assert not fake_log.exists()
    assert not (rd / "state.json").exists()

    # Approved, then run.json changed -> exit 2, clear message, no check or goldfish started.
    mp = approve(repo, m)
    changed = dict(m, tasks=[dict(m["tasks"][0], brief="changed after approval")])
    mp.write_text(json.dumps(changed) + "\n", encoding="utf-8")
    assert cli.main(["run", "--manifest", str(mp)]) == 2
    err = capsys.readouterr().err
    assert err.strip() and re.search(r"approv|sha256|manifest|chang|mismatch", err, re.I), err
    assert not check_ran.exists()
    assert not fake_log.exists()
    assert not (rd / "state.json").exists()


@pytest.mark.parametrize("command", ["run", "resume"])
def test_cli_refuses_approved_manifest_at_wrong_path(command, make_manifest, repo, fake_path,
                                                     monkeypatch, capsys):
    env = _env_for(fake_path, [], monkeypatch)
    m = manifest(make_manifest, repo)
    rd = run_dir(repo, m)
    if command == "run":
        mp = approve(repo, m, name="draft.json")
        args = ["run", "--manifest", str(mp)]
    else:
        mp = approve(repo, m)
        StateStore(rd).init(m, manifest_hash(mp))
        moved = rd.rename(rd.with_name("other-run"))
        args = ["resume", "--run-dir", str(moved)]

    assert cli.main(args) == 2
    assert "approved manifest must be %s" % (rd / "run.json") in capsys.readouterr().err
    assert not (rd / "lock").exists()
    if command == "resume":
        assert not (moved / "lock").exists()
    assert not Path(env["LEMMA_FAKE_LOG"]).exists()


def test_resume_refuses_changed_manifest(make_manifest, repo, tmp_path, fake_path,
                                         monkeypatch, capsys):
    """R4: lemma resume verifies manifest bytes against approved.sha256 before parsing, checks or goldfish."""
    git(repo, "checkout", "-q", "-b", "other")
    check_ran = tmp_path / "resume-check.ran"
    env = _env_for(fake_path, ok_task("T1") + [final_tw()], monkeypatch)
    fake_log = Path(env["LEMMA_FAKE_LOG"])
    m = manifest(make_manifest, repo,
                 checks=[{"name": "acc", "cmd": "touch '%s' && %s" % (check_ran, CHECK)}])
    rd = run_dir(repo, m)
    rd.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(m) + "\n").encode("utf-8")
    orig_hash = hashlib.sha256(raw).hexdigest()
    (rd / "run.json").write_bytes(raw)
    (rd / cli.MANIFEST_COPY).write_bytes(raw)
    StateStore(rd).init(m, orig_hash)

    # Missing approved.sha256 -> exit 2 even when manifest matches state.json's manifest_hash.
    assert cli.main(["resume", "--run-dir", str(rd)]) == 2
    err = capsys.readouterr().err
    assert err.strip() and re.search(r"approv|sha256|manifest", err, re.I), err
    assert not check_ran.exists()
    assert not fake_log.exists()
    assert_lock_released(rd)

    # Mismatched approved.sha256 -> exit 2 even if state.json's manifest_hash matches the edited file.
    (rd / "approved.sha256").write_text(orig_hash + "\n", encoding="utf-8")
    changed = dict(m, tasks=[dict(m["tasks"][0], brief="changed before resume")])
    changed_raw = (json.dumps(changed) + "\n").encode("utf-8")
    (rd / "run.json").write_bytes(changed_raw)
    (rd / cli.MANIFEST_COPY).write_bytes(changed_raw)
    StateStore(rd).init(changed, hashlib.sha256(changed_raw).hexdigest())
    assert cli.main(["resume", "--run-dir", str(rd)]) == 2
    err = capsys.readouterr().err
    assert err.strip() and re.search(r"approv|sha256|manifest|chang|mismatch", err, re.I), err
    assert not check_ran.exists()
    assert not fake_log.exists()
    assert_lock_released(rd)

    # Comparison happens before validation: unapproved invalid manifest fails on approval/hash, not checks.
    invalid = manifest(make_manifest, repo, checks=[])
    invalid_raw = (json.dumps(invalid) + "\n").encode("utf-8")
    (rd / "run.json").write_bytes(invalid_raw)
    (rd / cli.MANIFEST_COPY).write_bytes(invalid_raw)
    assert cli.main(["resume", "--run-dir", str(rd)]) == 2
    err = capsys.readouterr().err
    assert "checks must not be empty" not in err
    assert re.search(r"approv|sha256|manifest|chang|mismatch", err, re.I), err
    assert_lock_released(rd)


def test_cli_clean_refuses_while_locked(make_manifest, repo, tmp_path, capsys):
    m = manifest(make_manifest, repo)
    rd = run_dir(repo, m)
    StateStore(rd).init(m, "hash")
    with (rd / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert cli.main(["clean", "--run-dir", str(rd)]) == 3
    assert "lock" in capsys.readouterr().err


def test_cli_happy_path_run_exits_0_and_prints_report(make_manifest, repo, tmp_path, fake_path):
    git(repo, "checkout", "-q", "-b", "other")
    m = manifest(make_manifest, repo)
    mp = approve(repo, m)
    expected_bytes = mp.read_bytes()
    env = dict(os.environ, **fake_path(ok_task("T1") + [final_tw()]))
    env["LEMMA_BACKOFF_S"] = "0"
    env["PYTHONPATH"] = str(Path(cli.__file__).resolve().parents[1])
    p = subprocess.run([sys.executable, "-m", "lemma", "run", "--manifest",
                        str(mp)], env=env, capture_output=True, text=True,
                       timeout=120)
    assert p.returncode == 0, p.stderr
    rd = run_dir(repo, m)
    report = rd / "report.md"
    assert str(report) in p.stdout
    assert report.exists()
    assert (rd / cli.MANIFEST_COPY).read_bytes() == expected_bytes
    st = json.loads((rd / "state.json").read_text())
    assert st["result"] == "complete" and st["final"]["merge"] == "merged"
    assert_lock_released(rd)
    assert "| proven |" in report.read_text()
    assert gitops.git(repo, "show", "main:fT1.txt") == "ok"
    assert git(repo, "status", "--porcelain") == ""  # .lemma/ excluded, tree untouched

    # resume on the finished run: same manifest, nothing new, exit 0
    p = subprocess.run([sys.executable, "-m", "lemma", "resume", "--run-dir", str(rd)],
                       env=env, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    assert str(report) in p.stdout


# --- Plan 2 Task 11: planning subcommands, parent auto-detect, status, bin/lemma ---

ROOT = Path(__file__).resolve().parents[1]
FIX_DISC = Path(__file__).parent / "fixtures" / "discovery"


def _step(cli_name, stdout="", exit=0):
    return {"cli": cli_name, "stdout": stdout, "exit": exit}


def _env_for(fake_path, scenario, monkeypatch=None):
    env = fake_path(scenario)
    if monkeypatch is not None:
        for k, v in env.items():
            monkeypatch.setenv(k, v)
    return env


def _sub(args, env, cwd=None):
    full = dict(os.environ, **env)
    full["PYTHONPATH"] = str(ROOT / "runner")
    full["LEMMA_BACKOFF_S"] = "0"
    return subprocess.run([sys.executable, "-m", "lemma"] + args, env=full, cwd=cwd,
                          capture_output=True, text=True, timeout=120)


def _model(id_, cli_name, family, base=None, efforts=("low", "medium", "high")):
    return {"id": id_, "cli": cli_name, "family": family, "tier": "strong",
            "base": base or id_, "efforts": list(efforts), "display": "", "description": ""}


def _discovered(tmp_path, clis=("claude", "codex", "agy")):
    all_models = {"claude": [_model("opus", "claude", "claude")],
                  "codex": [_model("gpt-6.2-astra", "codex", "gpt")],
                  "agy": [_model("gemini-4-neon", "agy", "gemini")]}
    data = {c: {"installed": True, "version": "%s 1" % c, "signed_in": True,
                "models": all_models[c]} for c in clis}
    p = tmp_path / "discovered.json"
    p.write_text(json.dumps(data))
    return p


def _fresh_cache(tmp_path, monkeypatch, models):
    from datetime import datetime, timezone
    from lemma import scores
    cache = tmp_path / "xdg-cache"
    (cache / "lemma").mkdir(parents=True)
    (cache / "lemma" / "livebench.json").write_text(json.dumps({
        "release": "20261106", "fetched": datetime.now(timezone.utc).isoformat(),
        "source": "https://livebench.ai/", "license": "CC BY 4.0",
        "columns": ["coding"], "models": models}))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    calls = []

    def no_net(url):
        calls.append(url)
        raise OSError("no network in tests")
    monkeypatch.setattr(scores, "http_fetch", no_net)
    return calls


def test_cli_discover_prints_clis_and_models(fake_path):
    fx = lambda n: (FIX_DISC / n).read_text()
    env = fake_path([
        _step("claude", "claude 1.2.3\n"), _step("claude", fx("claude_auth_status.json")),
        _step("codex", "codex 1.2.3\n"), _step("codex", "Logged in using ChatGPT"),
        _step("codex", fx("codex_models.json")),
        _step("agy", "agy 1.2.3\n"), _step("agy", "", 1)])
    p = _sub(["discover", "--parent-pid", str(os.getpid())], env)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert sorted(out) == ["agy", "claude", "codex"]
    assert out["agy"] == {"installed": True, "version": "agy 1.2.3", "signed_in": False,
                          "models": []}  # signed out: listed so the skill can say so
    assert out["claude"]["installed"] and out["claude"]["signed_in"]
    assert out["codex"]["version"] == "codex 1.2.3"
    assert "opus" in [m["id"] for m in out["claude"]["models"]]
    m = {m["id"]: m for m in out["codex"]["models"]}["gpt-6.2-sol"]
    assert m["family"] == "gpt" and m["cli"] == "codex" and m["efforts"][:2] == ["low", "medium"]


def test_cli_discover_installs_supervisor_with_parent_pid(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(cli.Supervisor, "install", lambda self: seen.append(self.parent_pid))
    monkeypatch.setattr("lemma.discovery.discover", lambda sup, **kw: {})
    for cmd in (["discover"], ["preflight", "--manifest", "/nonexistent.json"]):
        cli.main(cmd + ["--parent-pid", "4242"])
    assert seen == [4242]  # preflight with a bad manifest never probes
    capsys.readouterr()


def test_cli_scores_uses_fresh_cache(tmp_path, monkeypatch, capsys):
    calls = _fresh_cache(tmp_path, monkeypatch, {"cached-model-1.0": {"coding": 1.0}})
    assert cli.main(["scores", "--need", "cached-model-1.0"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["release"] == "20261106" and out["origin"] == "cache" and out["fetched"]
    assert calls == []


def test_cli_lineup_completes_draft(make_manifest, repo, tmp_path, monkeypatch, capsys,
                                   fake_quota_clis):
    from lemma.manifest import validate
    calls = _fresh_cache(tmp_path, monkeypatch, {
        "claude-opus-5.5": {"coding": 80.0}, "gpt-6.2-astra": {"coding": 90.0},
        "gemini-4-neon": {"coding": 70.0}})
    draft = make_manifest(repo=str(repo),
                          tasks=[{"id": "T1", "title": "a", "depends_on": [],
                                  "requirements": ["R1"], "risk": "high", "brief": "b",
                                  "test_spec": "s"}])
    del draft["lineup"]
    dp, out = write(tmp_path, draft, "draft.json"), tmp_path / "run.json"
    assert cli.main(["lineup", "--draft", str(dp), "--out", str(out),
                     "--discovered", str(_discovered(tmp_path))]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["degraded"] is False and isinstance(printed["notes"], list)
    assert printed["scores"] == {"release": "20261106", "origin": "cache"}
    run = json.loads(out.read_text())
    assert validate(run) == []
    assert run["degraded"] is False
    assert run["tasks"][0]["panel"] == ["requirements_logic", "regression", "robustness_blind",
                                        "security", "tests_ci"]
    assert set(run["lineup"]) == {"T1", "_final"}
    assert run["lineup"]["_final"]["test_writer"][0]["family"] != "claude"  # lead is claude
    assert calls == []


def test_cli_lineup_single_family_is_degraded(make_manifest, repo, tmp_path, monkeypatch,
                                              capsys, fake_quota_clis):
    _fresh_cache(tmp_path, monkeypatch, {"claude-opus-5.5": {"coding": 80.0}})
    config_path = tmp_path / "xdg-config" / "lemma" / "config.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(json.dumps({"lead_reviews": True}))
    draft = make_manifest(repo=str(repo))
    del draft["lineup"]
    del draft["tasks"][0]["panel"]
    out = tmp_path / "run.json"
    assert cli.main(["lineup", "--draft", str(write(tmp_path, draft, "draft.json")),
                     "--out", str(out),
                     "--discovered", str(_discovered(tmp_path, ("claude",)))]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["degraded"] is True
    assert json.loads(out.read_text())["degraded"] is True


def test_cli_lineup_fills_run_settings_from_config(make_manifest, repo, tmp_path,
                                                   monkeypatch, capsys, fake_quota_clis):
    _fresh_cache(tmp_path, monkeypatch, {"claude-opus-5.5": {"coding": 80.0}})
    cfg = tmp_path / "xdg-config" / "lemma" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"ponytail": False, "merge": "manual",
                               "limits": {"task_rounds": 5, "verdict_retries": 3}}))
    disc = str(_discovered(tmp_path))
    draft = make_manifest(repo=str(repo))
    for k in ("lineup", "ponytail", "merge", "limits"):
        del draft[k]
    out = tmp_path / "run.json"
    args = ["lineup", "--draft", str(write(tmp_path, draft, "draft.json")), "--out", str(out),
            "--discovered", disc]
    assert cli.main(args) == 0
    run = json.loads(out.read_text())
    assert run["ponytail"] is False and run["merge"] == "manual"
    assert run["limits"]["task_rounds"] == 5 and run["limits"]["verdict_retries"] == 3
    assert "run_repairs" not in run["limits"]
    assert run["limits"]["goldfish_timeout_s"] == 1800
    draft.update(ponytail=True, merge="auto", limits={"task_rounds": 1})  # run approval wins
    write(tmp_path, draft, "draft.json")
    assert cli.main(args) == 0
    run = json.loads(out.read_text())
    assert run["ponytail"] is True and run["merge"] == "auto"
    assert run["limits"]["task_rounds"] == 1 and run["limits"]["verdict_retries"] == 3
    assert "run_repairs" not in run["limits"]
    capsys.readouterr()


def test_cli_lineup_error_prints_json(make_manifest, repo, tmp_path, monkeypatch, capsys):
    _fresh_cache(tmp_path, monkeypatch, {})
    draft = make_manifest(repo=str(repo))
    del draft["lineup"]
    empty = tmp_path / "none.json"
    empty.write_text("{}")
    out = tmp_path / "run.json"
    assert cli.main(["lineup", "--draft", str(write(tmp_path, draft, "draft.json")),
                     "--out", str(out), "--discovered", str(empty)]) == 1
    assert "no usable model" in json.loads(capsys.readouterr().out)["error"]
    assert not out.exists()


def test_cli_lineup_bad_draft_exits_2(tmp_path, capsys):
    bad = tmp_path / "draft.json"
    bad.write_text("{not json")
    assert cli.main(["lineup", "--draft", str(bad), "--out", str(tmp_path / "o.json")]) == 2
    assert capsys.readouterr().out == ""
    assert not (tmp_path / "o.json").exists()


def test_cli_quota_subcommand_json(fake_quota_clis):
    # R14 and R17: stdout contains the readings and reports a credit denial per CLI.
    calls = fake_quota_clis(claude_stderr="Haiku requires usage credits.\n", claude_exit=1)
    p = _sub(["quota"], {})
    assert p.stdout, p.stderr
    readings = json.loads(p.stdout)
    assert readings["codex"]["all"] == {"left": 37, "window": "7d", "resets_at": 1797069600}
    assert readings["agy"]["Gemini Models"]["left"] == 94
    assert "requires usage credits" in readings["claude"]["error"]
    assert sorted(calls.read_text().splitlines()) == ["agy", "claude", "codex"]


def _quota_lineup_args(make_manifest, repo, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    config_path = tmp_path / "xdg-config" / "lemma" / "config.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(json.dumps({"lead_reviews": True}))
    monkeypatch.setattr("lemma.scores.load_scores", lambda **kwargs: {
        "release": "20261206", "origin": "cache",
        "models": {name: {"long_agentic": score, "coding": score, "reasoning": score}
                   for name, score in (("gpt-6.2-astra", 90), ("claude-opus-5.5", 80))},
    })
    discovered = _discovered(tmp_path)
    found = json.loads(discovered.read_text())
    found["agy"]["models"] = [_model("claude-opus-5-5", "agy", "claude", efforts=())]
    write(tmp_path, found, discovered.name)
    draft = make_manifest(repo=str(repo))
    del draft["lineup"]
    out = tmp_path / "run.json"
    return ["lineup", "--draft", str(write(tmp_path, draft, "draft.json")),
            "--out", str(out), "--discovered", str(discovered)], out


def _assert_quota_note(notes, cli_name, left):
    assert any(cli_name in note.lower() and str(left) in note for note in notes), notes


def test_cli_lineup_uses_quota_file_and_notes_it(make_manifest, repo, tmp_path, monkeypatch,
                                               capsys, fake_quota_clis):
    # R14: a saved reading drives the lineup and appears in notes without any probes.
    args, out = _quota_lineup_args(make_manifest, repo, tmp_path, monkeypatch)
    calls = fake_quota_clis()
    quota_file = write(tmp_path, {
        "agy": {"Claude and GPT models": {"left": 20, "window": "7d", "resets_at": 1797069600}},
        "claude": {"all": {"left": 90, "window": "5h", "resets_at": 1796685600}},
    }, "quota.json")
    assert cli.main(args + ["--quota", str(quota_file)]) == 0, capsys.readouterr().err
    notes = json.loads(capsys.readouterr().out)["notes"]
    _assert_quota_note(notes, "agy", 20)
    _assert_quota_note(notes, "claude", 90)
    reviewer = json.loads(out.read_text())["lineup"]["T1"]["reviewers"]["requirements_logic"][0]
    assert (reviewer["cli"], reviewer["model"]) == ("claude", "opus")
    assert not calls.exists()


def test_cli_lineup_probes_quota_once_per_cli_and_can_skip(
    make_manifest, repo, tmp_path, monkeypatch, capsys, fake_quota_clis,
):
    # R14: planning probes each available CLI once by default, and --no-quota skips them.
    args, out = _quota_lineup_args(make_manifest, repo, tmp_path, monkeypatch)
    event = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
        "five_hour": {"utilization": 0.05, "resetsAt": 1796685600},
        "seven_day": {"utilization": 0.01, "resetsAt": 1797069600},
    }}}
    calls = fake_quota_clis(claude_stdout=json.dumps(event) + "\n")
    assert cli.main(args) == 0, capsys.readouterr().err
    assert sorted(calls.read_text().splitlines()) == ["agy", "claude", "codex"]
    notes = json.loads(capsys.readouterr().out)["notes"]
    _assert_quota_note(notes, "agy", 81)
    _assert_quota_note(notes, "claude", 95)
    _assert_quota_note(notes, "codex", 37)
    entry = json.loads(out.read_text())["lineup"]["T1"]
    assert entry["reviewers"]["requirements_logic"][0]["cli"] == "claude"
    calls.unlink()

    assert cli.main(args + ["--no-quota"]) == 0, capsys.readouterr().err
    assert not calls.exists()
    entry = json.loads(out.read_text())["lineup"]["T1"]
    assert entry["reviewers"]["requirements_logic"][0]["cli"] == "agy"


def _preflight_manifest(make_manifest, repo, tmp_path):
    # lineup: codex gpt-6.2-astra builder, claude opus test writers, reviewers and lead
    return write(tmp_path, claude_test_writers(make_manifest(
        repo=str(repo), checks=[{"name": "unit", "cmd": "sh -c true", "needs": ["sh"]}])))


def test_cli_preflight_clean_and_failing(make_manifest, repo, tmp_path, capsys):
    mp = _preflight_manifest(make_manifest, repo, tmp_path)
    disc = json.loads(_discovered(tmp_path).read_text())
    disc["agy"]["models"] = [_model("gemini-3", "agy", "gemini")]
    full = tmp_path / "full.json"
    full.write_text(json.dumps(disc))
    assert cli.main(["preflight", "--manifest", str(mp), "--discovered", str(full)]) == 0
    assert json.loads(capsys.readouterr().out) == []
    del disc["codex"]
    full.write_text(json.dumps(disc))
    assert cli.main(["preflight", "--manifest", str(mp), "--discovered", str(full)]) == 1
    problems = json.loads(capsys.readouterr().out)
    assert any("codex" in p and "not installed" in p for p in problems)


def test_cli_preflight_invalid_manifest_exits_2(make_manifest, repo, tmp_path, capsys):
    m = manifest(make_manifest, repo, checks=[])
    assert cli.main(["preflight", "--manifest", str(write(tmp_path, m))]) == 2
    assert "checks must not be empty" in capsys.readouterr().err


def test_cli_review_plan_on_repo_without_commits(tmp_path, fake_path):
    fresh = tmp_path / "fresh repo"
    fresh.mkdir()
    subprocess.run(["git", "init", "-q", str(fresh)], check=True)
    plan = tmp_path / "plan.md"
    plan.write_text("# Plan\nPLAN-MARKER\n")
    slots = tmp_path / "slots.json"
    slots.write_text(json.dumps({p: [CODEX] for p in ("zoom_out", "comprehension",
                                                      "readiness")}))
    env = fake_path([{"cli": "codex", "stdout": "ok\nVERDICT: APPROVE\n"}] * 3)
    out = tmp_path / "out"
    p = _sub(["review-plan", "--plan", str(plan), "--repo", str(fresh), "--lead-family",
              "claude", "--slots", str(slots), "--out", str(out)], env)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout)
    assert {k: v["verdict"] for k, v in res["personas"].items()} == {
        "zoom_out": "APPROVE", "comprehension": "APPROVE", "readiness": "APPROVE"}
    assert res["summary"] == str(out / "summary.md")
    with open(env["LEMMA_FAKE_LOG"]) as f:
        rows = [json.loads(l) for l in f if l.strip()]
    assert len(rows) == 3
    for r in rows:
        assert not r["cwd"].startswith(str(fresh)) and "plan.md" in r["cwd_files"]
        assert not os.path.exists(r["cwd"])  # temp dir removed
    assert os.listdir(str(fresh)) == [".git"]


def test_cli_review_branch(repo, tmp_path, fake_path):
    git(repo, "checkout", "-q", "-b", "feat")
    (repo / "feature.txt").write_text("FEATURE\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "feature")
    git(repo, "checkout", "-q", "main")
    slots = tmp_path / "slots.json"
    slots.write_text(json.dumps({"requirements_logic": [CODEX, CLAUDE]}))
    env = fake_path([{"cli": "claude", "stdout": "fine\nVERDICT: APPROVE\n"}])
    out = tmp_path / "out"
    p = _sub(["review", "--repo", str(repo), "--base", "main", "--head", "feat", "--panel",
              "trivial", "--author-family", "gpt", "--slots", str(slots), "--out", str(out),
              "--parent-pid", str(os.getpid())], env)
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout)
    assert res["personas"]["requirements_logic"]["verdict"] == "APPROVE"
    assert res["personas"]["requirements_logic"]["slot"]["cli"] == "claude"
    assert (out / "summary.md").exists()


def test_cli_review_bad_ref_exits_2(repo, tmp_path, capsys):
    slots = tmp_path / "slots.json"
    slots.write_text("{}")
    assert cli.main(["review", "--repo", str(repo), "--base", "main", "--head", "nope",
                     "--panel", "trivial", "--author-family", "gpt", "--slots", str(slots),
                     "--out", str(tmp_path / "out"), "--parent-pid", str(os.getpid())]) == 2
    assert capsys.readouterr().out == ""


def test_cli_status(make_manifest, repo, tmp_path, capsys):
    m = manifest(make_manifest, repo)
    rd = run_dir(repo, m)
    store = StateStore(rd)
    store.init(m, "hash")
    store.set_task("T1", state="merged", rounds=2)
    assert cli.main(["status", "--run-dir", str(rd)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["tasks"] == {"T1": {"state": "merged", "rounds": 2}}
    assert out["result"] is None or isinstance(out["result"], str)
    assert out["final"] == store.load()["final"]
    assert cli.main(["status", "--run-dir", str(tmp_path)]) == 2


def test_session_pid_walks_ancestors_with_fake_ps(monkeypatch):
    tree = {100: (90, "-zsh"), 90: (80, "/opt/homebrew/bin/node"),
            80: (70, "/Users/x/.local/bin/claude"), 70: (1, "launchd")}
    monkeypatch.setattr(os, "getppid", lambda: 100)
    assert cli.session_pid(ps=tree.get) == 80
    tree[80] = (70, "bash")
    assert cli.session_pid(ps=tree.get) == 100  # no session: our parent
    assert cli.session_pid(ps=lambda pid: None) == 100  # ps failed
    daemon = {100: (90, "-zsh"), 90: (1, "/usr/local/bin/claude")}
    assert cli.session_pid(ps=daemon.get) == 100  # a daemon outlives sessions: not one
    nested = {100: (90, "sh"), 90: (80, "codex"), 80: (1, "claude")}
    assert cli.session_pid(ps=nested.get) == 90


def test_parent_pid_auto_finds_session_ancestor(tmp_path):
    fake = tmp_path / "bin" / "claude"
    fake.parent.mkdir()
    code = "from lemma.cli import session_pid; print(session_pid())"
    fake.write_text("#!/bin/sh\necho $$\nsh -c '%s -c \"%s\"; true'\n" % (sys.executable, code))
    fake.chmod(0o755)
    env = dict(os.environ, PYTHONPATH=str(ROOT / "runner"))
    p = subprocess.run([str(fake)], env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
    session, detected = p.stdout.split()
    assert detected == session


def test_parent_pid_accepts_auto_and_numbers():
    ap = cli._parser()
    assert ap.parse_args(["run", "--manifest", "x"]).parent_pid == "auto"
    assert ap.parse_args(["resume", "--run-dir", "x", "--parent-pid", "42"]).parent_pid == 42


def test_bin_lemma_runs_from_any_cwd(tmp_path, make_manifest, repo):
    launcher = ROOT / "bin" / "lemma"
    assert os.access(str(launcher), os.X_OK)
    links = tmp_path / "links"
    links.mkdir()
    (links / "a").symlink_to(launcher)
    (links / "lemma").symlink_to("a")  # relative symlink to a symlink
    m = manifest(make_manifest, repo)
    rd = run_dir(repo, m)
    StateStore(rd).init(m, "hash")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    for exe in (launcher, links / "lemma"):
        p = subprocess.run([str(exe), "status", "--run-dir", str(rd)], cwd=str(tmp_path),
                           env=env, capture_output=True, text=True, timeout=60)
        assert p.returncode == 0, p.stderr
        assert json.loads(p.stdout)["tasks"]["T1"]["state"] == "pending"
    bogus = tmp_path / "work"
    (bogus / "lemma").mkdir(parents=True)
    (bogus / "lemma" / "__init__.py").write_text("raise SystemExit('shadowed')\n")
    (bogus / "lemma" / "__main__.py").write_text("raise SystemExit('shadowed')\n")
    p = subprocess.run([str(links / "lemma"), "status", "--run-dir", str(rd)], cwd=str(bogus),
                       env=dict(env, CDPATH=str(tmp_path)), capture_output=True, text=True,
                       timeout=60)
    assert p.returncode == 0, p.stderr
    assert "shadowed" not in p.stderr


def test_cli_lineup_claude_plus_agy_is_degraded_and_valid(make_manifest, repo, tmp_path,
                                                          monkeypatch, capsys, fake_quota_clis):
    # agy cannot enforce edit roles: claude writes tests and code, agy reviews
    from lemma.manifest import validate
    _fresh_cache(tmp_path, monkeypatch, {"claude-opus-5.5": {"coding": 80.0},
                                         "gemini-4-neon": {"coding": 70.0}})
    draft = make_manifest(repo=str(repo))
    del draft["lineup"]
    del draft["tasks"][0]["panel"]
    out = tmp_path / "run.json"
    assert cli.main(["lineup", "--draft", str(write(tmp_path, draft, "draft.json")),
                     "--out", str(out),
                     "--discovered", str(_discovered(tmp_path, ("claude", "agy")))]) == 0
    printed = json.loads(capsys.readouterr().out)
    run = json.loads(out.read_text())
    assert printed["degraded"] is True and run["degraded"] is True
    assert validate(run) == []
    e = run["lineup"]["T1"]
    assert {s["cli"] for s in e["builder"] + e["test_writer"]} == {"claude"}
    assert all(s[0]["cli"] == "agy" for s in e["reviewers"].values())


def test_cli_review_missing_repo_exits_2(tmp_path, capsys):
    slots = tmp_path / "slots.json"
    slots.write_text("{}")
    assert cli.main(["review", "--repo", str(tmp_path / "nope"), "--base", "main",
                     "--head", "HEAD", "--panel", "trivial", "--author-family", "gpt",
                     "--slots", str(slots), "--out", str(tmp_path / "out"),
                     "--parent-pid", str(os.getpid())]) == 2
    err = capsys.readouterr().err
    assert "nope" in err and "not found" in err
