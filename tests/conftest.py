import copy

import pytest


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
