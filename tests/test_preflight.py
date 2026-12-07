import os
from pathlib import Path

from lemma.adapters.base import DetectInfo, ModelInfo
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
    kw.setdefault("checks", [{"name": "unit", "cmd": "sh -c true"}])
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


def test_check_command_missing(make_manifest, repo):
    p = preflight(_m(make_manifest, repo, checks=[{"name": "u", "cmd": "nope-xyz --q"}]),
                  None, _disc())
    assert any("nope-xyz" in x for x in p)


def test_check_command_repo_file(make_manifest, repo):
    (repo / "run.sh").write_text("#!/bin/sh\n")
    assert preflight(_m(make_manifest, repo, checks=[{"name": "u", "cmd": "run.sh a"}]),
                     None, _disc()) == []


def test_base_branch_missing(make_manifest, repo):
    p = preflight(_m(make_manifest, repo, base_branch="nope"), None, _disc())
    assert any("base branch nope" in x for x in p)


def test_not_git_repo(make_manifest, tmp_path):
    d = tmp_path / "plain"
    d.mkdir()
    p = preflight(_m(make_manifest, d), None, _disc())
    assert any("not a git repo" in x for x in p)


def test_degraded_is_warning_only(make_manifest, repo):
    p = preflight(_m(make_manifest, repo, degraded=True), None, _disc())
    assert p == ["warning: degraded (one family does all writing: tests and code)"]


def _ck(make_manifest, repo, cmd):
    return preflight(_m(make_manifest, repo, checks=[{"name": "u", "cmd": cmd}]), None, _disc())


def test_check_env_prefix_ok(make_manifest, repo):
    assert _ck(make_manifest, repo, "FOO=1 sh -c true") == []


def test_check_cd_and_ok(make_manifest, repo):
    assert _ck(make_manifest, repo, "cd sub && sh -c true") == []


def test_check_cd_and_missing_flagged(make_manifest, repo):
    p = _ck(make_manifest, repo, "cd sub && nosuchtool")
    assert len(p) == 1 and "nosuchtool" in p[0]


def test_check_relative_script(make_manifest, repo):
    (repo / "ci").mkdir()
    (repo / "ci" / "test.sh").write_text("#!/bin/sh\n")
    assert _ck(make_manifest, repo, "./ci/test.sh") == []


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


def test_check_keyword_body_still_checked(make_manifest, repo):
    p = _ck(make_manifest, repo, "if true; then nosuchtool; fi")
    assert len(p) == 1 and "nosuchtool" in p[0]
