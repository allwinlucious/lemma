from __future__ import annotations

from lemma import gitops
from lemma.envpolicy import check_env, goldfish_env
from lemma.pipeline import task_wt
from test_pipeline import Run, tw


def test_proxy_userinfo_without_scheme():
    base = {"HTTP_PROXY": "user:pass@proxy:80", "https_proxy": "//user@proxy",
            "no_proxy": "localhost, user@proxy", "NO_PROXY": "localhost,127.0.0.1"}
    assert goldfish_env("codex", base) == {"NO_PROXY": base["NO_PROXY"]}
    assert check_env("/tmp/check", base) == {"NO_PROXY": base["NO_PROXY"], "TMPDIR": "/tmp/check"}


def test_check_env_custom_deny_and_url_authority():
    base = {"My_Secret": "hidden", "OPTIONS": "--origin=ssh://git@host",
            "PUBLIC": "https://host?q=me@example.com#@page"}
    assert check_env("/tmp/check", base, {"check_deny": ["*_sEcReT"]}) == {
        "PUBLIC": base["PUBLIC"], "TMPDIR": "/tmp/check"}


def test_invalid_check_root_fails_task_before_build(make_manifest, repo, fake_path, monkeypatch):
    (repo / ".lemma-tmp").touch()
    gitops.commit_all(repo, "add conflicting temp path", [])
    run = Run(make_manifest, repo, fake_path, monkeypatch, [tw()])
    assert run.execute() == "failed"
    root = task_wt(run.m, "T1") / ".lemma-tmp"
    assert any(str(root) in note for note in run.task()["notes"])
    assert run.log("codex") == []
