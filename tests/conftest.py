import copy
import json
import sys
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_user_config(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


# --- manifest fixtures (Task 2) ---

def _slot(cli, model, effort, family):
    return {"cli": cli, "model": model, "effort": effort, "family": family}


_DEFAULT_MANIFEST = {
    "schema": 1,
    "run_id": "20261206-demo",
    "repo": "/tmp/repo",
    "base_branch": "main",
    "mode": "local",
    "merge": "auto",
    "limits": {"task_rounds": 2, "run_repairs": 2, "verdict_retries": 1, "goldfish_timeout_s": 1800},
    "lead": _slot("claude", "opus", "high", "claude"),
    "ponytail": True,
    "requirements": [{"id": "R1", "text": "demo requirement"}],
    "checks": [{"name": "unit", "cmd": "python3 -m pytest -q"}],
    "integration_test_spec": "integration spec",
    "tasks": [{
        "id": "T1", "title": "first", "depends_on": [], "requirements": ["R1"],
        "risk": "routine", "brief": "do it", "test_spec": "spec",
        "panel": ["requirements_logic", "tests_ci"],
    }],
    "lineup": {
        "T1": {
            "test_writer": [_slot("agy", "gemini-3", "high", "gemini")],
            "builder": [_slot("codex", "gpt-6.2-astra", "high", "gpt")],
            "reviewers": {
                "requirements_logic": [_slot("claude", "opus", "high", "claude")],
                "tests_ci": [_slot("claude", "opus", "high", "claude")],
            },
        },
        "_final": {"test_writer": [_slot("agy", "gemini-3", "high", "gemini")]},
    },
}


@pytest.fixture
def make_manifest():
    def factory(**overrides):
        data = copy.deepcopy(_DEFAULT_MANIFEST)
        data.update(copy.deepcopy(overrides))
        return data
    return factory


# --- fake CLI fixture (Task 6) ---

@pytest.fixture
def fake_path(tmp_path):
    import os
    import stat

    fake = Path(__file__).parent / "fakes" / "fakecli.py"

    def factory(scenario):
        bindir = tmp_path / "fakebin"
        bindir.mkdir(exist_ok=True)
        scen = tmp_path / "scenario.json"
        scen.write_text(json.dumps(scenario))
        idx = Path(str(scen) + ".idx")  # fresh step counter per scenario
        if idx.exists():
            idx.unlink()
        log = tmp_path / "fake.log"
        # control vars are baked into the shim: goldfish envs are allowlisted and drop them
        for name in ("claude", "codex", "agy"):
            shim = bindir / name
            shim.write_text('#!/bin/sh\nLEMMA_FAKE_SCENARIO="%s" LEMMA_FAKE_LOG="%s" '
                            'exec python3 "%s" "$0" "$@"\n' % (scen, log, fake))
            shim.chmod(shim.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return {"PATH": "%s:%s" % (bindir, os.environ["PATH"]),
                "LEMMA_FAKE_SCENARIO": str(scen), "LEMMA_FAKE_LOG": str(log)}
    return factory


@pytest.fixture
def fake_quota_clis(tmp_path, monkeypatch):
    from lemma import NAME, VERSION

    bindir = tmp_path / "quota-bin"
    bindir.mkdir()
    calls = tmp_path / "quota-calls"
    monkeypatch.setenv("PATH", str(bindir), prepend=":")
    monkeypatch.setenv("LEMMA_QUOTA_PRIVATE", "must not reach probes")
    usage = (Path(__file__).parent / "fixtures" / "quota" / "agy_usage.txt").read_text()

    def install(cli, args, code):
        executable = bindir / cli
        argv_slice = "1:2" if cli == "codex" else "1:"
        log_entry = cli + "\n"
        executable.write_text(
            f"#!{sys.executable}\n"
            "import json, os, signal, sys\n"
            "assert 'LEMMA_QUOTA_PRIVATE' not in os.environ\n"
            f"assert sys.argv[{argv_slice}] == {args!r}\n"
            f"with open({str(calls)!r}, 'a') as log:\n"
            f"    log.write({log_entry!r})\n"
            + code
        )
        executable.chmod(0o755)

    def configure(*, agy_stdout=json.dumps({"result": {"response": usage}}),
                  claude_stdout='{"type":"result","result":"ok"}\n', claude_exit=0,
                  claude_stderr="", codex_weekly_used=63):
        install("agy", ["usage", "--json"], f"print({agy_stdout!r})\n")
        claude_args = ["-p", "reply ok", "--model", "haiku", "--output-format", "stream-json",
                       "--verbose", "--setting-sources", "", "--strict-mcp-config", "--tools", ""]
        install("claude", claude_args,
                f"sys.stdout.write({claude_stdout!r})\nsys.stderr.write({claude_stderr!r})\n"
                f"sys.exit({claude_exit})\n")
        rate_limits = {
            "primary": {"usedPercent": 26, "windowDurationMins": 300, "resetsAt": 1796685600},
            "secondary": {"usedPercent": codex_weekly_used, "windowDurationMins": 10080,
                          "resetsAt": 1797069600},
        }
        install("codex", ["app-server"], f"""
def reply(method, result):
    request = json.loads(sys.stdin.readline())
    assert request["method"] == method, request
    print(json.dumps({{"jsonrpc": "2.0", "id": request["id"], "result": result}}), flush=True)
    return request

request = reply("initialize", {{"userAgent": "fake codex"}})
assert request["params"]["clientInfo"] == {{"name": {NAME!r}, "version": {VERSION!r}}}
notification = json.loads(sys.stdin.readline())
assert notification["method"] == "initialized" and "id" not in notification
reply("account/rateLimits/read", {{"rateLimits": {rate_limits!r}}})
signal.pause()
""")
        return calls

    configure()
    return configure


# --- git repo fixture (Task 7) ---

@pytest.fixture
def repo(tmp_path):
    import subprocess
    r = tmp_path / "my repo"
    r.mkdir()

    def g(*a):
        subprocess.run(["git", "-C", str(r), *a], check=True, capture_output=True)
    g("init", "-q", "-b", "main")
    g("config", "user.name", "Test")
    g("config", "user.email", "test@example.com")
    (r / "a.txt").write_text("one\n")
    g("add", "-A")
    g("commit", "-q", "-m", "init")
    return r


# --- fake remote + fake gh (Plan 3, Task 1) ---

@pytest.fixture
def fake_remote(repo, tmp_path, monkeypatch):
    """(bare_path, gh_state_path): `origin` is a local bare repo holding `main`, and a fake
    `gh` (tests/fakegh.py) is first on PATH, keeping its state in the JSON file."""
    import shlex
    import subprocess

    bare = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True,
                   capture_output=True)
    for args in (["remote", "add", "origin", str(bare)], ["push", "-q", "origin", "main"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    state = tmp_path / "gh-state.json"
    state.write_text(json.dumps({
        "bare": str(bare), "permissions": {"admin": True, "push": True}, "prs": [],
        "checks": {}, "protection": {}, "calls": [], "run_ids": {}, "logs": {}}))
    bindir = tmp_path / "gh-bin"
    bindir.mkdir()
    shim = bindir / "gh"
    fake = Path(__file__).parent / "fakegh.py"
    shim.write_text("#!/bin/sh\nexec %s \"$@\"\n"
                    % " ".join(shlex.quote(str(p)) for p in (sys.executable, fake, state)))
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir), prepend=":")
    return bare, state
