from __future__ import annotations

import json

import pytest

from lemma.proc import Result, Supervisor
from lemma.provider import ProviderError, get

HEAD = "a" * 40
MERGE = "b" * 40
PROJECT = "https://gitlab.com/group/subgroup/project"


class ScriptedSupervisor:
    def __init__(self, repo, steps):
        self.repo = repo
        self.steps = iter(steps)

    def run(self, argv, cwd, timeout_s, stdin=None):
        expected, result, input_text = next(self.steps)
        assert tuple(argv) == expected
        assert cwd == self.repo
        assert 0 < timeout_s < float("inf")
        assert stdin == input_text
        return result

    def assert_finished(self):
        assert next(self.steps, None) is None


def step(*argv, data=None, stdout="", stderr="", code=0, timed_out=False, stdin=None):
    if data is not None:
        stdout = json.dumps(data)
    return argv, Result(code, stdout, stderr, timed_out, 0), stdin


def lab(*argv, **kwargs):
    return step("glab", *argv, "--repo", PROJECT, **kwargs)


def api(path, *args, **kwargs):
    return step("glab", "api", f"projects/{path}", "--hostname", "gitlab.com", *args, **kwargs)


def gitlab(repo, *steps):
    remote = step("git", "remote", "get-url", "--", "publish",
                  stdout="git@gitlab.com:group/subgroup/project.git\n")
    sup = ScriptedSupervisor(repo, (remote, *steps))
    return get("gitlab", repo, "publish", sup), sup


def mr(**overrides):
    return dict(iid=7, web_url=f"{PROJECT}/-/merge_requests/7", sha=HEAD,
                state="opened", source_branch="task", source_project_id=42, **overrides)


def test_gitlab_reuses_project_mr_after_create(tmp_path):
    query = "42/merge_requests?state=opened&source_branch=task&scope=all"
    unrelated = dict(mr(), iid=8, source_project_id=43)
    lookup = api(query, "--paginate", "--output", "ndjson", stdout=json.dumps(unrelated))
    found = api(query, "--paginate", "--output", "ndjson",
                stdout="\n".join(map(json.dumps, [unrelated, mr()])))
    project = api("group%2Fsubgroup%2Fproject", data={"id": 42})
    remote, sup = gitlab(
        tmp_path, project, lookup,
        lab("mr", "create", "--source-branch=task", "--target-branch=main", "--title=Title",
            "--description-file", "-", "--yes", stdin="Some\nbody\n"),
        project, found, project, found, lab("mr", "close", "7"),
    )
    opened = {"number": 7, "url": mr()["web_url"], "head_sha": HEAD, "state": "open"}
    assert remote.open_pr("task", "main", "Title", "Some\nbody\n") == opened
    assert remote.open_pr("task", "release", "Different title", "") == opened
    remote.close(7)
    sup.assert_finished()


@pytest.mark.parametrize("races", [False, True])
def test_gitlab_merge_uses_server_side_sha_guard(tmp_path, races):
    view = lab("mr", "view", "7", "--output", "json", data=mr())
    command = ("mr", "merge", "7", "--sha", HEAD, "--message=Merge",
               "--auto-merge=false", "--remove-source-branch=false", "--yes")
    if races:
        merge = lab(*command, code=1, stderr="409 SHA does not match HEAD of source branch")
        remote, sup = gitlab(tmp_path, view, merge)
        with pytest.raises(ProviderError, match="^head moved$"):
            remote.merge(7, HEAD, "Merge")
    else:
        merged = dict(mr(), state="merged", merge_commit_sha=MERGE)
        remote, sup = gitlab(tmp_path, view, lab(*command),
                             lab("mr", "view", "7", "--output", "json", data=merged))
        assert remote.merge(7, HEAD, "Merge") == MERGE
    sup.assert_finished()


@pytest.mark.parametrize(("state", "expected"), [
    (None, ("none", "")), ("running", ("pending", "")), ("success", ("green", "")),
    ("failed", ("red", "first failure\nsecond failure")),
])
def test_gitlab_ci_uses_current_sha_and_failed_job_traces(tmp_path, state, expected):
    view = lab("mr", "view", "7", "--output", "json",
               data=mr(head_pipeline={"id": 1, "sha": MERGE, "status": "success"}))
    rows = [{"id": 17, "project_id": 42, "status": state}] if state else []
    steps = [view, api(f"42/pipelines?sha={HEAD}&per_page=1&ref=task", data=rows)]
    if state == "failed":
        urls = [f"{PROJECT}/-/jobs/{i}" for i in (101, 102)]
        steps.extend([
            api("42/pipelines/17/jobs?scope[]=failed",
                "--paginate", "--output", "ndjson",
                stdout="\n".join(json.dumps({"web_url": url}) for url in urls)),
            lab("ci", "trace", urls[0], stdout="first failure"),
            lab("ci", "trace", urls[1], stdout="second failure"),
        ])
    remote, sup = gitlab(tmp_path, *steps)
    assert remote.ci(7) == expected
    sup.assert_finished()


@pytest.mark.parametrize(("level", "expected"), [
    (20, {"push": False, "admin": False}),
    (30, {"push": True, "admin": False}),
    (40, {"push": True, "admin": True}),
])
def test_gitlab_permissions_consider_inherited_access(tmp_path, level, expected):
    project = {"permissions": {"group_access": {"access_level": level}, "project_access": None}}
    remote, sup = gitlab(tmp_path, api("group%2Fsubgroup%2Fproject", data=project))
    assert remote.permissions() == expected
    sup.assert_finished()


def test_github_merge_refuses_a_required_queue(tmp_path):
    sup = ScriptedSupervisor(tmp_path, (
        step("git", "remote", "get-url", "--", "publish", stdout="git@github.com:acme/widget.git"),
        step("gh", "pr", "view", "3", "--json", "number,url,headRefOid,state,baseRefName,mergeCommit",
             "--repo", "github.com/acme/widget",
             data={"number": 3, "url": "https://github.com/acme/widget/pull/3", "headRefOid": HEAD,
                   "state": "OPEN", "baseRefName": "main", "mergeCommit": None}),
        step("gh", "api", "repos/acme/widget/rules/branches/main?per_page=100&page=1",
             "--hostname", "github.com", data=[{"type": "merge_queue"}]),
    ))
    with pytest.raises(ProviderError, match="requires a merge queue"):
        get("github", tmp_path, "publish", sup).merge(3, HEAD, "Merge")
    sup.assert_finished()


def test_github_require_check_preserves_existing_protection(repo, fake_remote):
    _, state_path = fake_remote
    state = json.loads(state_path.read_text())
    protection = {
        "required_status_checks": {
            "strict": True,
            "contexts": ["lint"],
            "checks": [{"context": "lint", "app_id": 12}],
        },
        "enforce_admins": {"enabled": True},
    }
    state["protection"]["main"] = protection
    state_path.write_text(json.dumps(state))
    github = get("github", repo, "origin", Supervisor())
    github.require_check("main", "unit")
    github.require_check("main", "unit")
    protection["required_status_checks"]["contexts"].append("unit")
    assert json.loads(state_path.read_text())["protection"]["main"] == protection


def test_provider_does_not_use_output_from_a_timed_out_command(tmp_path):
    sup = ScriptedSupervisor(tmp_path, (
        step("git", "check-ref-format", "refs/heads/task"),
        step("git", "ls-remote", "--heads", "--", "origin", "refs/heads/task",
             stdout=f"{HEAD}\trefs/heads/task\n", timed_out=True),
    ))
    with pytest.raises(ProviderError, match="timed out"):
        get("github", tmp_path, "origin", sup).remote_sha("task")
    sup.assert_finished()
