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
