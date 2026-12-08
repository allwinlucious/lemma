import os
from pathlib import Path

import pytest

from lemma.adapters.base import DetectInfo, ModelInfo
from lemma.manifest import validate
from lemma.preflight import preflight


def _mi(cli, id_, base=None):
    return ModelInfo(id=id_, cli=cli, family=None, tier=None, base=base or id_, efforts=[])


def _disc():
    ok = DetectInfo(True, "1", True)
    return {"claude": (ok, [_mi("claude", "opus")]),
            "codex": (ok, [_mi("codex", "gpt-6.2-astra")]),
            "agy": (ok, [_mi("agy", "gemini-3-high", "gemini-3")])}


def claude_test_writers(m):
    """agy cannot enforce edit roles (worktree_edits False): task test writers go to claude,
    the final one (family must differ from the claude lead) to codex."""
    for key, entry in m["lineup"].items():
        tw = (("codex", "gpt-6.2-astra", "gpt") if key == "_final"
              else ("claude", "opus", "claude"))
        entry["test_writer"] = [{"cli": tw[0], "model": tw[1], "effort": "high", "family": tw[2]}]
    return m


def _m(make_manifest, repo, **kw):
    kw.setdefault("checks", [{"name": "unit", "cmd": "sh -c true", "needs": ["sh"]}])
    return claude_test_writers(make_manifest(repo=str(repo), **kw))


def test_clean_preflight_is_empty(make_manifest, repo):
    assert preflight(_m(make_manifest, repo), None, _disc()) == []


def test_cli_missing(make_manifest, repo):
    d = _disc()
    del d["codex"]
    p = preflight(_m(make_manifest, repo), None, d)
    assert any("T1" in x and "builder" in x and "codex" in x for x in p)


def test_model_not_offered(make_manifest, repo):
    d = _disc()
    d["codex"] = (d["codex"][0], [_mi("codex", "other")])
    p = preflight(_m(make_manifest, repo), None, d)
    assert any("gpt-6.2-astra" in x and "not offered" in x for x in p)


def test_cannot_enforce(make_manifest, repo, monkeypatch):
    from lemma.adapters import get_adapter
    monkeypatch.setattr(type(get_adapter("codex")), "can_enforce", lambda self, role: False)
    p = preflight(_m(make_manifest, repo), None, _disc())
    assert any("cannot enforce" in x and "builder" in x for x in p)


def test_blind_reviewer_role(make_manifest, repo, monkeypatch):
    from lemma.adapters import get_adapter
    m = _m(make_manifest, repo)
    m["lineup"]["T1"]["reviewers"]["robustness_blind"] = m["lineup"]["T1"]["reviewers"]["tests_ci"]
    monkeypatch.setattr(type(get_adapter("claude")), "can_enforce",
                        lambda self, role: role != "blind_reviewer")
    p = preflight(m, None, _disc())
    assert any("blind_reviewer" in x for x in p) and not any(", reviewer " in x for x in p)


def test_check_without_needs_is_unverified_warning(make_manifest, repo):
    """R1: A check without `needs` is reported as 'prerequisites not verified' (warning, not problem)."""
    m = _m(make_manifest, repo,
           checks=[{"name": "unit", "cmd": "unverified-tool-xyz --quiet"}])
    assert validate(m) == []
    problems = preflight(m, None, _disc())
    assert len(problems) == 1, problems
    assert problems[0].startswith("warning:"), problems
    assert "unit" in problems[0], problems
    assert "prerequisites not verified" in problems[0].lower(), problems
    assert "unverified-tool-xyz" not in problems[0], problems


def test_declared_needs_missing_program_is_problem(make_manifest, repo):
    """R1: Explicitly declared `needs` verifies executables on PATH and repo paths."""
    (repo / "scripts").mkdir()
    (repo / "scripts" / "check.sh").write_text("#!/bin/sh\ntrue\n")
    ok_manifest = _m(make_manifest, repo, checks=[{
        "name": "unit", "cmd": "sh scripts/check.sh", "needs": ["sh", "scripts/check.sh"],
    }])
    assert validate(ok_manifest) == []
    assert preflight(ok_manifest, None, _disc()) == []

    missing_prog = _m(make_manifest, repo, checks=[{
        "name": "unit", "cmd": "true", "needs": ["sh", "nope-xyz"],
    }])
    problems = preflight(missing_prog, None, _disc())
    assert len(problems) == 1, problems
    assert not problems[0].startswith("warning:"), problems
    assert "unit" in problems[0] and "nope-xyz" in problems[0], problems

    missing_path = _m(make_manifest, repo, checks=[{
        "name": "unit", "cmd": "true", "needs": ["scripts/missing.sh"],
    }])
    problems = preflight(missing_path, None, _disc())
    assert len(problems) == 1, problems
    assert not problems[0].startswith("warning:"), problems
    assert "unit" in problems[0] and "scripts/missing.sh" in problems[0], problems


def test_syntax_error_still_caught(make_manifest, repo):
    """R1: Shell syntax check (sh -n) catches malformed check commands as a blocking problem."""
    valid = _m(make_manifest, repo, checks=[{
        "name": "lint", "cmd": "if true; then sh -c true; fi", "needs": ["sh"],
    }])
    assert preflight(valid, None, _disc()) == []

    for broken_cmd in ("if true; then sh -c true", "sh -c 'unclosed"):
        bad = _m(make_manifest, repo, checks=[{
            "name": "lint", "cmd": broken_cmd, "needs": ["sh"],
        }])
        problems = preflight(bad, None, _disc())
        assert len(problems) == 1, (broken_cmd, problems)
        assert not problems[0].startswith("warning:"), problems
        assert "lint" in problems[0], problems


def test_check_command_repo_file(make_manifest, repo):
    (repo / "run.sh").write_text("#!/bin/sh\n")
    check = {"name": "u", "cmd": "./run.sh a", "needs": ["run.sh"]}
    assert preflight(_m(make_manifest, repo, checks=[check]), None, _disc()) == []


def test_base_branch_missing(make_manifest, repo):
    p = preflight(_m(make_manifest, repo, base_branch="nope"), None, _disc())
    assert any("base branch nope" in x for x in p)


def test_not_git_repo(make_manifest, tmp_path):
    d = tmp_path / "plain"
    d.mkdir()
    p = preflight(_m(make_manifest, d), None, _disc())
    assert any("not a git repo" in x for x in p)


def test_degraded_flagged_when_two_families_can_write(make_manifest, repo):
    # R5 changed this: claude and gpt can both write, so a degraded run is a problem
    # (the warning-only cases are test_degraded_allowed_* and test_degraded_ok_*)
    p = preflight(_m(make_manifest, repo, degraded=True), None, _disc())
    assert len(p) == 1 and "can write independently" in p[0] and "claude, gpt" in p[0]


def _ck(make_manifest, repo, cmd, needs=("sh",)):
    check = {"name": "u", "cmd": cmd}
    if needs is not None:
        check["needs"] = list(needs)
    return preflight(_m(make_manifest, repo, checks=[check]), None, _disc())


def test_check_env_prefix_ok(make_manifest, repo):
    assert _ck(make_manifest, repo, "FOO=1 sh -c true") == []


def test_check_cd_and_ok(make_manifest, repo):
    assert _ck(make_manifest, repo, "cd sub && sh -c true") == []


def test_check_relative_script(make_manifest, repo):
    (repo / "ci").mkdir()
    (repo / "ci" / "test.sh").write_text("#!/bin/sh\n")
    assert _ck(make_manifest, repo, "./ci/test.sh", needs=("./ci/test.sh",)) == []


def test_real_agy_edit_slot_rejected(make_manifest, repo):
    m = _m(make_manifest, repo)
    m["lineup"]["T1"]["test_writer"] = [{"cli": "agy", "model": "gemini-3-high",
                                         "effort": "high", "family": "gemini"}]
    p = preflight(m, None, _disc())
    assert any("agy cannot enforce the test_writer role" in x for x in p)


# --- final review: families checked, degraded refused, shell keywords ----------------------

def test_slot_family_must_match_model_family(make_manifest, repo):
    m = _m(make_manifest, repo)
    m["lineup"]["T1"]["builder"][0]["family"] = "claude"  # gpt-6.2-astra is gpt
    p = preflight(m, None, _disc())
    assert any("gpt-6.2-astra" in x and "family" in x and "gpt" in x for x in p)


def test_slot_with_unknown_model_family_is_flagged(make_manifest, repo):
    m = _m(make_manifest, repo)
    m["lineup"]["T1"]["builder"] = [{"cli": "codex", "model": "mystery-1", "effort": "high",
                                     "family": "gpt"}]
    d = _disc()
    d["codex"] = (d["codex"][0], [_mi("codex", "mystery-1")])
    p = preflight(m, None, d)
    assert any("mystery-1" in x and "family" in x for x in p)


def _fam_disc():
    ok = DetectInfo(True, "1", True)
    claude = ModelInfo("opus", "claude", "claude", "strong", "opus", [])
    gpt = ModelInfo("gpt-6.2-astra", "codex", "gpt", "strong", "gpt-6.2-astra", [])
    gem = ModelInfo("gemini-3", "agy", "gemini", "mid", "gemini-3", [])
    return {"claude": (ok, [claude]), "codex": (ok, [gpt]), "agy": (ok, [gem])}


def test_degraded_refused_when_two_families_can_edit(make_manifest, repo):
    p = preflight(_m(make_manifest, repo, degraded=True), None, _fam_disc())
    assert any("degraded" in x and "claude" in x and "gpt" in x
               and not x.startswith("warning") for x in p)


def test_degraded_allowed_when_one_family_can_edit(make_manifest, repo):
    d = _fam_disc()
    del d["codex"]  # agy cannot edit: claude is the only editing family
    m = _m(make_manifest, repo, degraded=True)
    m["lineup"]["T1"]["builder"] = [{"cli": "claude", "model": "opus", "effort": "high",
                                     "family": "claude"}]
    m["lineup"]["_final"]["test_writer"] = [{"cli": "claude", "model": "opus",
                                             "effort": "high", "family": "claude"}]
    assert preflight(m, None, d) == [
        "warning: degraded (one family does all writing: tests and code)"]


def test_degraded_allowed_when_other_family_banned(make_manifest, repo, monkeypatch, tmp_path):
    import json
    cfg = tmp_path / "xdg" / "lemma" / "config.json"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps({"ban_families": ["gpt"]}))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    p = preflight(_m(make_manifest, repo, degraded=True), None, _fam_disc())
    assert not any("degraded" in x and not x.startswith("warning") for x in p)


def test_check_shell_keywords_not_flagged(make_manifest, repo):
    for cmd in ("if true; then sh -c true; else sh -c false; fi",
                "for f in a b; do sh -c true; done",
                "while false; do sh -c true; done",
                "until true; do sh -c true; done",
                "case x in x) sh -c true;; esac",
                "{ sh -c true; }",
                "! sh -c false",
                "time sh -c true",
                "$(command -v sh) -c true"):
        assert _ck(make_manifest, repo, cmd) == [], cmd


@pytest.fixture
def claude_degraded_manifest(make_manifest, repo, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    m = _m(make_manifest, repo, degraded=True)
    m["lineup"]["T1"]["builder"] = [dict(m["lead"])]
    m["lineup"]["_final"]["test_writer"] = [dict(m["lead"])]
    assert validate(m) == []
    return m


# R5: a CLI outside the manifest can offer a second editing family.
@pytest.mark.parametrize("builder_only", [False, True])
def test_degraded_discovers_all_clis(claude_degraded_manifest, monkeypatch, builder_only):
    from lemma.adapters import get_adapter

    if builder_only:
        monkeypatch.setattr(type(get_adapter("codex")), "can_enforce",
                            lambda self, role: role == "builder")
    available = _fam_disc()
    probed = set()

    def discover_stub(sup, clis=("claude", "codex", "agy"), include_signed_out=False):
        probed.update(clis)
        return {cli: available[cli] for cli in clis}

    monkeypatch.setattr("lemma.preflight.discover", discover_stub)
    p = preflight(claude_degraded_manifest, None)
    assert probed == set(available), p
    assert any("degraded" in x and "gpt" in x and not x.startswith("warning:") for x in p), p
    assert not any(x.startswith("warning:") for x in p), p


# R5: read-only, signed-out and banned models cannot add an editing family.
@pytest.mark.parametrize("codex_status", ["absent", "signed_out", "banned"])
def test_degraded_ok_when_only_one_edit_family(claude_degraded_manifest, tmp_path, codex_status):
    d = _fam_disc()
    if codex_status == "absent":
        del d["codex"]
    elif codex_status == "signed_out":
        d["codex"] = (DetectInfo(True, "1", False), d["codex"][1])
    else:
        cfg = tmp_path / "xdg" / "lemma" / "config.json"
        cfg.parent.mkdir(parents=True)
        cfg.write_text('{"ban_models": ["gpt-6.2-astra"]}', encoding="utf-8")
    assert preflight(claude_degraded_manifest, None, d) == [
        "warning: degraded (one family does all writing: tests and code)"]


# R6: agy preflight checks the effort against discovery for the selected base.
def test_agy_unoffered_effort_reported(make_manifest, repo):
    m = _m(make_manifest, repo)
    slot = {"cli": "agy", "model": "gemini-4-neon", "effort": "high", "family": "gemini"}
    m["lineup"]["T1"]["reviewers"]["tests_ci"] = [slot]
    d = _disc()
    d["agy"] = (d["agy"][0], [
        ModelInfo("gemini-4-neon", "agy", "gemini", "strong", "gemini-4-neon",
                  ["low", "medium", "high"]),
        ModelInfo("gemini-4-carbon", "agy", "gemini", "strong", "gemini-4-carbon", ["xhigh"]),
    ])
    assert preflight(m, None, d) == []
    slot["effort"] = "xhigh"
    p = preflight(m, None, d)
    assert any("gemini-4-neon" in x and "xhigh" in x for x in p), p


@pytest.mark.parametrize("model, family, effort, metadata, missing", [
    ("grok-4.7", "grok", "max", {"efforts": ["low", "high"]}, "grok-4.7-max"),
    ("grok-4.7", "grok", "high", {}, "grok-4.7"),
    ("grok-4.7-high", "grok", "low", {"efforts": ["low", "high"]}, None),
    ("gpt-5.2", "gpt", "high", {}, None),
])
def test_cursor_preflight_checks_invoked_model(make_manifest, repo, model, family, effort,
                                              metadata, missing):
    m = _m(make_manifest, repo)
    m["lineup"]["T1"]["reviewers"]["tests_ci"] = [
        dict(cli="cursor", model=model, family=family, effort=effort, **metadata)]
    d = _disc()
    d["cursor"] = (DetectInfo(True, "1", True), [
        ModelInfo("grok-4.7", "cursor", "grok", "strong", "grok-4.7", ["low", "high"]),
        ModelInfo("grok-4.5", "cursor", "grok", "mid", "grok-4.5", ["max"]),
        _mi("cursor", "gpt-5.2"),
    ])
    expected = ["task T1, reviewer (cursor/%s): model %s is not offered by cursor"
                % (model, missing)] if missing else []
    assert preflight(m, None, d) == expected
