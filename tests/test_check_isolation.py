from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

import pytest

from lemma import gitops
from lemma.envpolicy import check_env, goldfish_env
from lemma.pipeline import task_wt
from test_pipeline import Run, build, check_pipeline, review, tw


def test_proxy_userinfo_without_scheme():
    base = {"HTTP_PROXY": "user:pass@proxy:80", "https_proxy": "//user@proxy",
            "no_proxy": "localhost, user@proxy", "NO_PROXY": "localhost,127.0.0.1"}
    assert goldfish_env("codex", base) == {"NO_PROXY": base["NO_PROXY"]}
    assert check_env("/tmp/check", base) == {"NO_PROXY": base["NO_PROXY"], "TMPDIR": "/tmp/check"}


def test_proxy_settings_distinguish_url_paths_from_exclusion_lists():
    url = "http://localhost:4873/@scope/pkg"
    base = {"HTTPS_PROXY": url, "NO_PROXY": "http://localhost:80/,user:pass@proxy"}
    assert goldfish_env("codex", base) == {"HTTPS_PROXY": url}
    assert check_env("/tmp/check", base) == {"HTTPS_PROXY": url, "TMPDIR": "/tmp/check"}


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


@pytest.mark.parametrize("delimiter", ["/", "?", "#", ",", "'", '"', " ", "<", ">"])
def test_withholds_unescaped_userinfo(delimiter, caplog):
    password = "pa%sss" % delimiter
    proxy = "user:%s@proxy:80" % password
    url = "postgres://user:%s@host/db" % password
    assert goldfish_env("codex", {"HTTP_PROXY": proxy}) == {}
    assert check_env("/tmp/check", {"DATABASE_URL": url, "HTTP_PROXY": proxy}) == {
        "TMPDIR": "/tmp/check"}
    assert "HTTP_PROXY" in caplog.text
    assert password not in caplog.text


@pytest.mark.parametrize("username", ["o'connor", "last,first"])
def test_withholds_standalone_url_with_unescaped_username(username):
    value = "https://%s@host:8443/path" % username
    assert check_env("/tmp/check", {"SERVICE_URL": value}) == {"TMPDIR": "/tmp/check"}


@pytest.mark.parametrize("value", [
    '{"url":"https://host","owner":"a@b.com"}',
    "https://a.example,git@host:repo",
    "<https://host>some@other",
    "'https://host'owner@host",
    "https://host/users/me@example.com",
    "https://host:8443/users/me@example.com",
    "http://localhost:3000/@vite/client",
    "http://localhost:4873/@scope/pkg",
    "http://host:8080?email=a@b.com",
    "http://host:8080#me@example.com",
    "http://[::1]/@vite/client",
    "http://[::1]:8080/@vite/client",
    '{"url":"http://localhost:4873/@scope/pkg"}',
])
def test_check_env_keeps_urls_without_userinfo(value):
    assert check_env("/tmp/check", {"PUBLIC": value}) == {"PUBLIC": value, "TMPDIR": "/tmp/check"}


def test_check_env_denies_unlisted_aws_and_github_context():
    base = {"AWS_ACCOUNT_ID": "123", "GITHUB_ACTOR": "octocat"}
    assert check_env("/tmp/check", base) == {"TMPDIR": "/tmp/check"}


def test_failed_checks_report_withheld_names(check_pipeline, repo, monkeypatch):
    monkeypatch.setenv("ALL_PROXY", "http://user:other-password@proxy")
    monkeypatch.setenv("DATABASE_URL", "postgres://user:example-password@host/db")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    check_pipeline.m["checks"] = [
        {"name": "database", "cmd": 'if [ "$GITHUB_ACTIONS" = true ]; then test -n "$DATABASE_URL"; fi'},
    ]
    ok, findings = check_pipeline._checks(repo)
    assert not ok
    prefix = "Withheld check environment variables containing userinfo: "
    notice, = (line for line in findings.splitlines() if line.startswith(prefix))
    assert {"ALL_PROXY", "DATABASE_URL"} <= set(notice[len(prefix):].split(", "))
    events = check_pipeline.store.load()["events"]
    assert any(event["message"] == notice for event in events)
    for password in ("example-password", "other-password"):
        assert password not in findings + str(events)


def test_checks_private_tmpdir_is_fresh_and_removed(check_pipeline, repo):
    mode_check = ('import os, stat; path = os.environ["TMPDIR"]; '
                  'assert stat.S_IMODE(os.stat(path).st_mode) == 0o700')
    root = repo / ".lemma-tmp"
    batches = []
    for status in (0, 1):
        check_pipeline.m["checks"] = [
            {"name": "create", "cmd": "%s -c %s && touch \"$TMPDIR/first\""
             % (shlex.quote(sys.executable), shlex.quote(mode_check))},
            {"name": "observe", "cmd": 'test -f "$TMPDIR/first" && echo "$TMPDIR" > observed'},
            {"name": "result", "cmd": "exit %d" % status},
        ]
        ok, message = check_pipeline._checks(repo)
        assert ok == (status == 0), message
        batch = Path((repo / "observed").read_text().strip())
        assert batch.parent == root and batch.name.startswith("check-")
        assert not batch.exists()
        assert not root.exists()
        batches.append(batch)
        (repo / "observed").unlink()
    assert batches[0] != batches[1]


def test_builder_cleans_temp_files_after_early_checks(make_manifest, repo, fake_path, monkeypatch):
    builder = build(write={".lemma-tmp/builder-scratch": "scratch", "feature.txt": "ok\n"})
    run = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), builder, review("APPROVE")])
    run.m["checks"].append({"name": "scratch", "cmd": "test ! -e .lemma-tmp/builder-scratch"})
    assert run.execute() == "merged"
    assert len(run.log("codex")) == 1


@pytest.mark.parametrize("mode", ["000", "500"])
def test_checks_clean_up_read_only_directories(check_pipeline, repo, monkeypatch, mode):
    chmod = os.chmod

    def chmod_without_follow_symlinks(path, mode):
        chmod(path, mode)

    monkeypatch.setattr(os, "chmod", chmod_without_follow_symlinks)
    check_pipeline.m["checks"] = [
        {"name": "cache", "cmd": 'mkdir "$TMPDIR/cache" && touch "$TMPDIR/cache/entry"'
         ' && chmod %s "$TMPDIR/cache"' % mode},
    ]
    ok, message = check_pipeline._checks(repo)
    assert ok, message
    assert not (repo / ".lemma-tmp").exists()


def test_cleanup_failure_keeps_passing_result_and_removes_other_files(check_pipeline, repo,
                                                                      monkeypatch):
    monkeypatch.setenv("ALL_PROXY", "http://user:other-password@proxy")
    check_pipeline.m["checks"] = [
        {"name": "scratch", "cmd": 'touch "$TMPDIR/blocked" "$TMPDIR/removable"'},
    ]
    unlink = os.unlink

    def fail_one_unlink(path, *args, **kwargs):
        if Path(path).name == "blocked":
            raise PermissionError("simulated cleanup failure")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", fail_one_unlink)
    ok, message = check_pipeline._checks(repo)
    assert ok, message
    batch, = (repo / ".lemma-tmp").iterdir()
    assert {path.name for path in batch.iterdir()} == {"blocked"}
    cleanup, = (event["message"] for event in check_pipeline.store.load()["events"]
                if event["message"].startswith("could not remove check directory "))
    assert str(batch) in cleanup


def test_cleanup_limits_logged_errors_and_preserves_check_result(check_pipeline, repo, monkeypatch):
    check_pipeline.m["checks"] = [{"name": "scratch", "cmd":
        'for n in 1 2 3 4 5 6 7; do touch "$TMPDIR/blocked-$n" || exit; done'}]
    root = repo / ".lemma-tmp"
    unlink, chmod, rmdir = os.unlink, os.chmod, Path.rmdir
    root_attempts = []

    def fail_unlink(path, *args, **kwargs):
        if Path(path).name.startswith("blocked-"):
            raise PermissionError("simulated unlink failure")
        return unlink(path, *args, **kwargs)

    def fail_chmod(path, *args, **kwargs):
        if Path(path).name.startswith("check-"):
            raise NotImplementedError("simulated chmod failure")
        return chmod(path, *args, **kwargs)

    def record_rmdir(path):
        if path == root:
            root_attempts.append(path)
        return rmdir(path)

    monkeypatch.setattr(os, "unlink", fail_unlink)
    monkeypatch.setattr(os, "chmod", fail_chmod)
    monkeypatch.setattr(Path, "rmdir", record_rmdir)
    ok, message = check_pipeline._checks(repo)
    assert ok, message
    assert root_attempts == [root]
    batch, = root.iterdir()
    cleanup, = (event["message"] for event in check_pipeline.store.load()["events"]
                if event["message"].startswith("could not remove check directory "))
    assert str(batch) in cleanup
    assert cleanup.count("simulated chmod failure") == 5
    assert "3 more cleanup errors" in cleanup
