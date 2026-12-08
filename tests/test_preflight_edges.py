from __future__ import annotations

import json
import shlex

import pytest

from lemma.adapters.base import DetectInfo, ModelInfo
from lemma.manifest import validate
from lemma.preflight import preflight

from test_cli import FIX_DISC, _step, _sub
from test_preflight import _ck, _disc, _m


@pytest.mark.parametrize("needs", [
    None, "sh", [5], [""], ["/etc/passwd"], ["../outside"], ["bad\0path"],
])
def test_invalid_needs_reports_check_index(make_manifest, needs):
    problems = validate(make_manifest(checks=[{"name": "unit", "cmd": "true", "needs": needs}]))
    assert len(problems) == 1 and "checks[0].needs" in problems[0]


def test_syntax_check_never_executes_or_infers_commands(make_manifest, repo):
    marker = repo / "executed"
    cmd = 'case "$(touch %s)" in x) unknown-command ;; esac' % shlex.quote(str(marker))
    assert _ck(make_manifest, repo, cmd, needs=[]) == []
    assert not marker.exists()


def test_degraded_without_an_eligible_family(make_manifest, repo, tmp_path, monkeypatch):
    config = tmp_path / "xdg" / "lemma" / "config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"ban_families": ["claude"]}), encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config.parent.parent))
    available = _disc()
    available["claude"][1][0].family = "claude"
    available["codex"] = (DetectInfo(False, "1", True), [
        ModelInfo("gpt-6.2-astra", "codex", "gpt", "strong", "gpt-6.2-astra", []),
    ])

    problems = preflight(_m(make_manifest, repo, degraded=True), None, available)

    assert any("no signed-in, non-banned model" in problem for problem in problems)
    assert not any(problem.startswith("warning:") for problem in problems)


@pytest.mark.parametrize("detection", [DetectInfo(False, "1", True), DetectInfo(True, "1", False)])
def test_slot_cli_must_be_installed_and_signed_in(make_manifest, repo, detection):
    available = _disc()
    available["claude"] = (detection, available["claude"][1])

    problems = preflight(_m(make_manifest, repo), None, available)

    assert "lead, lead (claude/opus): claude is not installed or not signed in" in problems


def test_cli_preflight_reports_family_outside_degraded_manifest(
        make_manifest, repo, tmp_path, fake_path):
    manifest = _m(make_manifest, repo, degraded=True)
    manifest["lineup"]["T1"]["builder"] = [dict(manifest["lead"])]
    manifest["lineup"]["_final"]["test_writer"] = [dict(manifest["lead"])]
    path = tmp_path / "run.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    env = fake_path([
        _step("claude", "claude 1.2.3\n"),
        _step("claude", (FIX_DISC / "claude_auth_status.json").read_text(encoding="utf-8")),
        _step("codex", "codex 1.2.3\n"),
        _step("codex", "Logged in using ChatGPT"),
        _step("codex", (FIX_DISC / "codex_models.json").read_text(encoding="utf-8")),
        _step("agy", "agy 1.2.3\n"),
        _step("agy", "", 1),
    ])
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")

    result = _sub(["preflight", "--manifest", str(path)], env)
    assert result.returncode == 1, result.stderr
    problems = json.loads(result.stdout)
    assert len(problems) == 1
    assert "degraded" in problems[0] and "claude" in problems[0] and "gpt" in problems[0]


@pytest.mark.parametrize(("offered", "missing"), [
    ("gemini-4-neon-high", False),
    ("gemini-4-neon-low", True),
    ("gemini-4-neon", True),
])
def test_agy_preflight_checks_the_invoked_variant(make_manifest, repo, offered, missing):
    manifest = _m(make_manifest, repo)
    manifest["lineup"]["T1"]["reviewers"]["tests_ci"] = [
        {"cli": "agy", "model": "gemini-4-neon-low", "effort": "high", "family": "gemini"},
    ]
    available = _disc()
    available["agy"][1][:] = [
        ModelInfo(offered, "agy", "gemini", "strong", "gemini-4-neon", []),
    ]

    problems = preflight(manifest, None, available)

    assert problems == (
        ["task T1, reviewer (agy/gemini-4-neon-low): model gemini-4-neon-high is not offered by agy"]
        if missing else []
    )


@pytest.mark.parametrize(("offered", "efforts", "missing"), [
    ("gemini-4-neon", [], False),
    ("gemini-4-carbon", [], True),
    ("gemini-4-neon", ["high"], True),
])
def test_agy_preflight_checks_bare_model(make_manifest, repo, offered, efforts, missing):
    manifest = _m(make_manifest, repo)
    manifest["lineup"]["T1"]["reviewers"]["tests_ci"] = [
        {"cli": "agy", "model": "gemini-4-neon", "bare_model": "gemini-4-neon",
         "effort": "high", "family": "gemini"},
    ]
    available = _disc()
    available["agy"][1][:] = [ModelInfo(offered, "agy", "gemini", "strong", offered, efforts)]

    problems = preflight(manifest, None, available)

    expected = "task T1, reviewer (agy/gemini-4-neon): model gemini-4-neon is not offered by agy"
    assert problems == ([expected] if missing else [])
