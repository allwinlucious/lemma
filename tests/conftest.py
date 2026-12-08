import copy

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
    import json
    import os
    import stat
    from pathlib import Path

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
