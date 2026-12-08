from __future__ import annotations

import json

import pytest

from lemma.proc import Result, Supervisor
from lemma.provider import ProviderError, get

HEAD = "a" * 40
MERGE = "b" * 40
PROJECT = "https://gitlab.com/group/subgroup/project"
LAB_SLUG = "group%2Fsubgroup%2Fproject"
PAGINATE = ("--paginate", "--output", "ndjson")


class ScriptedSupervisor:
    def __init__(self, repo, steps):
        self.repo = repo
        self.steps = iter(steps)

    def run(self, argv, cwd, timeout_s, stdin=None):
        expected, result, input_text = next(self.steps)
        assert tuple(argv) == expected
        assert cwd == self.repo
        assert 0 < timeout_s < float("inf")
        if isinstance(input_text, dict):
            assert json.loads(stdin) == input_text
        else:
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


def gitlab(repo, *steps, before_remote=()):
    remote = step("git", "remote", "get-url", "--", "publish",
                  stdout="git@gitlab.com:group/subgroup/project.git\n")
    sup = ScriptedSupervisor(repo, (*before_remote, remote, *steps))
    return get("gitlab", repo, "publish", sup), sup


def mr(**overrides):
    row = dict(iid=7, web_url=f"{PROJECT}/-/merge_requests/7", sha=HEAD,
               state="opened", source_branch="task", source_project_id=42)
    return {**row, **overrides}


@pytest.mark.parametrize("already_exists", [False, True])
@pytest.mark.parametrize(("body", "description"), [("Some\nbody\n", "Some\nbody\n"),
                                                    ("-", "-\n"), ("", "")])
def test_gitlab_reuses_project_mr_after_create(tmp_path, already_exists, body, description):
    query = "42/merge_requests?state=opened&source_branch=task&scope=all"
    unrelated = dict(mr(), iid=8, source_project_id=43)
    lookup = api(query, "--paginate", "--output", "ndjson", stdout=json.dumps(unrelated))
    found = api(query, "--paginate", "--output", "ndjson",
                stdout="\n".join(map(json.dumps, [unrelated, mr()])))
    project = api(LAB_SLUG, data={"id": 42})
    remote, sup = gitlab(
        tmp_path, project, lookup,
        lab("mr", "create", "--source-branch=task", "--target-branch=main", "--title=Title",
            f"--description={description}", "--yes",
            code=int(already_exists), stderr="Another open merge request already exists"
            if already_exists else ""),
        project, found, project, found, lab("mr", "close", "7"),
    )
    opened = {"number": 7, "url": mr()["web_url"], "head_sha": HEAD, "state": "open"}
    assert remote.open_pr("task", "main", "Title", body) == opened
    assert remote.open_pr("task", "release", "Different title", "") == opened
    remote.close(7)
    sup.assert_finished()


@pytest.mark.parametrize(("error", "match", "commit_fields", "expected"), [
    ("409 SHA does not match HEAD of source branch", "^head moved$", {}, None),
    ("405 Method Not Allowed", "405 Method Not Allowed", {}, None),
    ("", "", {"merge_commit_sha": MERGE}, MERGE),
    ("", "", {"squash_commit_sha": MERGE}, MERGE),
    ("", "", {}, HEAD),
])
def test_gitlab_merge_uses_server_side_sha_guard(tmp_path, error, match, commit_fields, expected):
    view = lab("mr", "view", "7", "--output", "json", data=mr())
    command = ("mr", "merge", "7", "--sha", HEAD, "--message=Merge",
               "--auto-merge=false", "--remove-source-branch=false", "--yes")
    if error:
        remote, sup = gitlab(tmp_path, view, lab(*command, code=1, stderr=error))
        with pytest.raises(ProviderError, match=match):
            remote.merge(7, HEAD, "Merge")
    else:
        merged = dict(mr(), state="merged", **commit_fields)
        remote, sup = gitlab(tmp_path, view, lab(*command),
                             lab("mr", "view", "7", "--output", "json", data=merged))
        assert remote.merge(7, HEAD, "Merge") == expected
    sup.assert_finished()


@pytest.mark.parametrize(("state", "expected"), [
    ("running", ("pending", "")),
    ("failed", ("red", "first failure\nsecond failure")),
])
def test_gitlab_ci_reads_merged_results_pipeline(tmp_path, state, expected):
    view = lab("mr", "view", "7", "--output", "json",
               data=mr(head_pipeline={"id": 17, "project_id": 43, "sha": MERGE, "status": state}))
    steps = [view, api(f"43/repository/commits/{MERGE}", data={"parent_ids": ["c" * 40, HEAD]})]
    if state == "failed":
        steps.extend([
            api("43/pipelines/17/jobs?scope%5B%5D=failed", *PAGINATE,
                stdout='{"id": 101}\n{"id": 102}\n'),
            api("43/jobs/101/trace", stdout="first failure"),
            api("43/jobs/102/trace", stdout="second failure"),
        ])
    remote, sup = gitlab(tmp_path, *steps)
    assert remote.ci(7) == expected
    sup.assert_finished()


def test_gitlab_ci_keeps_red_when_a_job_trace_is_unavailable(tmp_path):
    pipeline = {"id": 17, "project_id": 42, "sha": HEAD, "status": "failed"}
    remote, sup = gitlab(
        tmp_path, lab("mr", "view", "7", "--output", "json", data=mr(head_pipeline=pipeline)),
        api("42/pipelines/17/jobs?scope%5B%5D=failed", *PAGINATE,
            stdout='{"id": 101, "name": "lint"}\n{"id": 102, "name": "unit"}\n'),
        api("42/jobs/101/trace", code=1, stderr="glab: 404 Not Found (HTTP 404)"),
        api("42/jobs/102/trace", stdout="unit failed"),
    )
    assert remote.ci(7) == ("red", "lint (job 101): trace unavailable\nunit failed")
    sup.assert_finished()


@pytest.mark.parametrize("lookup_error", ["", "500 Internal Server Error"])
def test_gitlab_ci_requires_a_merge_commit_for_a_different_sha(tmp_path, lookup_error):
    pipeline = {"id": 17, "project_id": 43, "sha": MERGE, "status": "success"}
    steps = [
        lab("mr", "view", "7", "--output", "json", data=mr(head_pipeline=pipeline)),
        api(f"43/repository/commits/{MERGE}", data={"parent_ids": [HEAD]},
            code=int(bool(lookup_error)), stderr=lookup_error),
    ]
    if not lookup_error:
        steps.append(api(f"{LAB_SLUG}/merge_requests/7/pipelines", *PAGINATE))
    remote, sup = gitlab(tmp_path, *steps)
    if lookup_error:
        with pytest.raises(ProviderError, match=lookup_error):
            remote.ci(7)
    else:
        assert remote.ci(7) == (
            "pending", "GitLab pipeline could not be matched to the current MR head",
        )
    sup.assert_finished()


@pytest.mark.parametrize("listed_pipeline", [False, True])
def test_gitlab_ci_reads_mr_pipelines_when_head_pipeline_is_absent(tmp_path, listed_pipeline):
    pipeline = {"id": 17, "project_id": 42, "sha": HEAD, "status": "success"}
    remote, sup = gitlab(
        tmp_path, lab("mr", "view", "7", "--output", "json", data=mr(source_project_id=None)),
        api(f"{LAB_SLUG}/merge_requests/7/pipelines", *PAGINATE,
            stdout=json.dumps(pipeline) if listed_pipeline else ""),
    )
    assert remote.ci(7) == ("green" if listed_pipeline else "none", "")
    sup.assert_finished()


def test_gitlab_ci_for_missing_remote_branch(tmp_path):
    sup = ScriptedSupervisor(tmp_path, (
        step("git", "check-ref-format", "refs/heads/task"),
        step("git", "ls-remote", "--heads", "--", "publish", "refs/heads/task"),
    ))
    assert get("gitlab", tmp_path, "publish", sup).ci("task") == ("none", "")
    sup.assert_finished()


@pytest.mark.parametrize("found", [False, True])
def test_gitlab_ci_checks_mr_pipelines_when_head_pipeline_is_stale(tmp_path, found):
    stale = {"id": 17, "project_id": 43, "sha": MERGE, "status": "success"}
    rows = [stale]
    if found:
        rows.append({"id": 18, "project_id": 43, "sha": HEAD, "status": "success"})
    remote, sup = gitlab(
        tmp_path, lab("mr", "view", "7", "--output", "json", data=mr(head_pipeline=stale)),
        api(f"43/repository/commits/{MERGE}", code=1, stderr="glab: 404 Commit Not Found (HTTP 404)"),
        api(f"{LAB_SLUG}/merge_requests/7/pipelines", *PAGINATE,
            stdout="\n".join(map(json.dumps, rows))),
    )
    status, logs = remote.ci(7)
    if found:
        assert (status, logs) == ("green", "")
    else:
        assert status == "pending"
        assert "current MR head" in logs
    sup.assert_finished()


@pytest.mark.parametrize(("state", "expected"), [
    ("success", ("green", "")),
    ("skipped", ("none", "GitLab pipeline was skipped")),
    ("manual", ("red", "GitLab pipeline is blocked waiting for a manual job")),
    ("canceled", ("red", "GitLab pipeline 17 canceled")),
])
def test_gitlab_ci_uses_matching_head_pipeline(tmp_path, state, expected):
    pipeline = {"id": 17, "project_id": 42, "sha": HEAD, "status": state}
    steps = [lab("mr", "view", "7", "--output", "json", data=mr(head_pipeline=pipeline))]
    if state == "canceled":
        steps.append(api("42/pipelines/17/jobs?scope%5B%5D=failed", *PAGINATE))
    remote, sup = gitlab(tmp_path, *steps)
    assert remote.ci(7) == expected
    sup.assert_finished()


@pytest.mark.parametrize(("ref", "found"), [(HEAD, True), ("task", True), (7, True), (7, False)])
def test_gitlab_ci_reads_branch_pipelines_by_sha(tmp_path, ref, found):
    steps = []
    before_remote = ()
    project = LAB_SLUG
    ref_filter = ""
    if ref == 7:
        steps.extend([lab("mr", "view", "7", "--output", "json", data=mr()),
                      api(f"{LAB_SLUG}/merge_requests/7/pipelines", *PAGINATE)])
        project = "42"
        ref_filter = "&ref=task"
    elif ref == "task":
        before_remote = (
            step("git", "check-ref-format", "refs/heads/task"),
            step("git", "ls-remote", "--heads", "--", "publish", "refs/heads/task",
                 stdout=f"{HEAD}\trefs/heads/task\n"),
        )
        ref_filter = "&ref=task"
    steps.append(api(f"{project}/pipelines?sha={HEAD}&per_page=1{ref_filter}",
                     data=[{"id": 17, "status": "success"}] if found else []))
    remote, sup = gitlab(tmp_path, *steps, before_remote=before_remote)
    assert remote.ci(ref) == ("green" if found else "none", "")
    sup.assert_finished()


@pytest.mark.parametrize("allowed", [True, False])
def test_gitlab_requires_pipeline_success_project_wide(tmp_path, allowed):
    remote, sup = gitlab(tmp_path, api(
        LAB_SLUG, "--method", "PUT", "--field", "only_allow_merge_if_pipeline_succeeds=true",
        data={"only_allow_merge_if_pipeline_succeeds": True} if allowed else None,
        code=0 if allowed else 1, stderr="" if allowed else "403 Forbidden",
    ))
    if allowed:
        remote.require_check("main", "unit")
    else:
        with pytest.raises(ProviderError, match="403 Forbidden"):
            remote.require_check("main", "unit")
    sup.assert_finished()


@pytest.mark.parametrize(("group", "direct", "expected"), [
    (20, None, {"push": False, "admin": False}),
    (30, None, {"push": True, "admin": False}),
    (40, None, {"push": True, "admin": True}),
    (20, {"access_level": 40}, {"push": True, "admin": True}),
])
def test_gitlab_permissions_consider_direct_and_inherited_access(tmp_path, group, direct, expected):
    project = {"permissions": {"group_access": {"access_level": group}, "project_access": direct}}
    remote, sup = gitlab(tmp_path, api("group%2Fsubgroup%2Fproject", data=project))
    assert remote.permissions() == expected
    sup.assert_finished()


GITHUB_PR = "https://github.com/acme/widget/pull/3"


def gh(*argv, **kwargs):
    return step("gh", *argv, "--repo", "github.com/acme/widget", **kwargs)


def gh_api(path="", *args, **kwargs):
    return step("gh", "api", f"repos/acme/widget{path}", "--hostname", "github.com", *args,
                **kwargs)


def github(repo, *steps, url="git@github.com:acme/widget.git"):
    remote = step("git", "remote", "get-url", "--", "publish", stdout=url)
    sup = ScriptedSupervisor(repo, (remote, *steps))
    return get("github", repo, "publish", sup), sup


def github_view(ref="3", merged=False):
    return gh("pr", "view", ref, "--json", "number,url,headRefOid,state,mergeCommit",
              data={"number": 3, "url": GITHUB_PR, "headRefOid": HEAD,
                    "state": "MERGED" if merged else "OPEN",
                    "mergeCommit": {"oid": MERGE} if merged else None})


@pytest.mark.parametrize("existing", [False, True])
def test_github_opens_or_reuses_pr_on_named_remote(tmp_path, existing):
    steps = [gh_api("/pulls?head=acme%3Atask%2Fchild&state=open",
                    data=[{"number": 3}] if existing else [])]
    if not existing:
        steps.append(gh("pr", "create", "--head=task/child", "--base=main", "--title=Title",
                        "--body-file", "-", stdin="Body\n", stdout=GITHUB_PR + "\n"))
    steps.append(github_view("3" if existing else GITHUB_PR))
    remote, sup = github(tmp_path, *steps)
    assert remote.open_pr("task/child", "main", "Title", "Body\n") == {
        "number": 3, "url": GITHUB_PR, "head_sha": HEAD, "state": "open",
    }
    sup.assert_finished()


@pytest.mark.parametrize("url", ["/tmp/widget.git", "./widget.git", "file:///tmp/widget.git"])
def test_github_local_path_allows_cli_repo_resolution(tmp_path, url):
    remote, sup = github(
        tmp_path, step("gh", "api", "repos/{owner}/{repo}", data={"permissions": {"push": True}}),
        url=url,
    )
    assert remote.permissions() == {"push": True, "admin": False}
    sup.assert_finished()


@pytest.mark.parametrize("url", [
    "", "https://github.com", "https:///acme/widget.git", "https:/acme/widget.git",
    "git@github.com:", "https://github.com/acme", "file://elsewhere/acme/widget.git",
])
@pytest.mark.parametrize("method", ["permissions", "close"])
def test_github_rejects_remotes_without_a_repo(tmp_path, url, method):
    remote, sup = github(tmp_path, url=url)
    with pytest.raises(ProviderError, match="GitHub remote must identify a repository"):
        if method == "permissions":
            remote.permissions()
        else:
            remote.close(3)
    sup.assert_finished()


def github_queue_status(**kwargs):
    query = ("query($owner:String!,$name:String!,$number:Int!){"
             "repository(owner:$owner,name:$name){"
             "pullRequest(number:$number){isMergeQueueEnabled}}}")
    return step("gh", "api", "graphql", "--hostname", "github.com", "-f", f"query={query}",
                "-f", "owner=acme", "-f", "name=widget", "-F", "number=3",
                "--jq", ".data.repository.pullRequest.isMergeQueueEnabled", **kwargs)


def test_github_merge_refuses_a_required_queue(tmp_path):
    remote, sup = github(tmp_path, github_view(), github_queue_status(stdout="true\n"))
    with pytest.raises(ProviderError, match="requires a merge queue"):
        remote.merge(3, HEAD, "Merge")
    sup.assert_finished()


@pytest.mark.parametrize("stderr", [
    "gh: Forbidden (HTTP 403)", "gh: Not Found (HTTP 404)", "gh: Internal Server Error (HTTP 500)",
])
def test_github_merge_stops_on_queue_lookup_errors(tmp_path, stderr):
    remote, sup = github(
        tmp_path, github_view(), github_queue_status(code=1, stderr=stderr),
    )
    with pytest.raises(ProviderError) as error:
        remote.merge(3, HEAD, "Merge")
    assert str(error.value) == stderr
    sup.assert_finished()


def test_github_merge_stops_when_queue_status_is_unknown(tmp_path):
    remote, sup = github(tmp_path, github_view(), github_queue_status(stdout="null\n"))
    with pytest.raises(ProviderError, match="did not return the merge queue status"):
        remote.merge(3, HEAD, "Merge")
    sup.assert_finished()


def test_github_merges_on_named_remote_without_a_queue(tmp_path):
    remote, sup = github(
        tmp_path, github_view(), github_queue_status(stdout="false\n"),
        gh("pr", "merge", "3", "--merge", "--match-head-commit", HEAD,
           "--subject=Merge task", "--body=Details"),
        github_view(merged=True),
    )
    assert remote.merge(3, HEAD, "Merge task\n\nDetails") == MERGE
    sup.assert_finished()


def test_github_merge_requires_a_merged_pr_after_success(tmp_path):
    remote, sup = github(
        tmp_path, github_view(), github_queue_status(stdout="false\n"),
        gh("pr", "merge", "3", "--merge", "--match-head-commit", HEAD,
           "--subject=Merge", "--body="),
        github_view(),
    )
    with pytest.raises(ProviderError, match="provider did not return a merge commit"):
        remote.merge(3, HEAD, "Merge")
    sup.assert_finished()


def test_github_ci_uses_job_logs_when_run_logs_fail(tmp_path):
    link = "https://github.com/acme/widget/actions/runs/10/job/11"
    remote, sup = github(
        tmp_path,
        gh("pr", "checks", "3", "--json", "bucket,link,name,state",
           data=[{"bucket": "fail", "link": link, "name": "unit", "state": "FAILURE"}]),
        gh("run", "view", "10", "--log-failed", code=1, stderr="Run still in progress"),
        gh_api("/actions/jobs/11/logs", stdout="unit failed\n"),
    )
    assert remote.ci(3) == ("red", "unit failed\n")
    sup.assert_finished()


def test_github_ci_describes_cancelled_check_with_empty_logs(tmp_path):
    link = "https://github.com/acme/widget/actions/runs/10/job/11"
    remote, sup = github(
        tmp_path,
        gh("pr", "checks", "3", "--json", "bucket,link,name,state",
           data=[{"bucket": "cancel", "link": link, "name": "unit", "state": "CANCELLED"}]),
        gh("run", "view", "10", "--log-failed"),
        gh_api("/actions/jobs/11/logs", code=1, stderr="Not Found"),
    )
    assert remote.ci(3) == ("red", f"unit (CANCELLED): {link}")
    sup.assert_finished()


def test_github_ci_by_ref_reports_cancelled_check_alongside_failed_logs(tmp_path):
    failed = "https://github.com/acme/widget/actions/runs/10/job/11"
    cancelled = "https://github.com/acme/widget/actions/runs/10/job/12"
    runs = [
        {"status": "completed", "conclusion": "failure", "details_url": failed, "name": "unit"},
        {"status": "completed", "conclusion": "cancelled", "details_url": cancelled, "name": "lint"},
    ]
    remote, sup = github(
        tmp_path,
        gh_api(f"/commits/{HEAD}/check-runs?per_page=100&page=1", data={"check_runs": runs}),
        gh_api(f"/commits/{HEAD}/status?per_page=100&page=1", data={"statuses": []}),
        gh("run", "view", "10", "--log-failed", stdout="unit failed"),
        gh_api("/actions/jobs/12/logs", code=1, stderr="Not Found"),
    )
    assert remote.ci(HEAD) == ("red", f"unit failed\nlint (cancelled): {cancelled}")
    sup.assert_finished()


@pytest.mark.parametrize("page", [1, 2])
def test_github_ci_describes_failed_commit_status(tmp_path, page):
    link = "https://ci.example.com/build/7"
    endpoint = f"/commits/{HEAD}/status?per_page=100&page="
    steps = [gh_api(f"/commits/{HEAD}/check-runs?per_page=100&page=1", data={"check_runs": []})]
    if page == 2:
        passing = {"state": "success", "context": "unit", "target_url": None}
        steps.append(gh_api(f"{endpoint}1", data={"statuses": [passing] * 100}))
    failed = {"state": "failure", "context": "external", "target_url": link}
    steps.append(gh_api(f"{endpoint}{page}", data={"statuses": [failed]}))
    remote, sup = github(tmp_path, *steps)
    assert remote.ci(HEAD) == ("red", f"external (failure): {link}")
    sup.assert_finished()


def test_github_permissions_and_require_check_on_named_remote(tmp_path):
    endpoint = "/branches/release%2Fcurrent/protection"
    protection = {
        "enforce_admins": {"enabled": True},
        "required_conversation_resolution": {"enabled": True},
        "allow_force_pushes": {"enabled": False},
        "allow_deletions": {"enabled": False},
        "restrictions": {"users": [{"login": "dev"}], "teams": [{"slug": "release"}],
                         "apps": [{"slug": "deploy"}]},
        "required_pull_request_reviews": {
            "url": "read-only",
            "dismissal_restrictions": {"users": [{"login": "lead"}]},
            "bypass_pull_request_allowances": {"apps": [{"slug": "release-bot"}]},
            "required_approving_review_count": 2,
            "require_last_push_approval": True,
            "require_code_owner_reviews": True,
        },
    }
    update = {
        "required_status_checks": {"strict": False, "contexts": ["unit"]},
        "enforce_admins": True,
        "required_conversation_resolution": True,
        "allow_force_pushes": False,
        "allow_deletions": False,
        "restrictions": {"users": ["dev"], "teams": ["release"], "apps": ["deploy"]},
        "required_pull_request_reviews": {
            "dismissal_restrictions": {"users": ["lead"], "teams": [], "apps": []},
            "bypass_pull_request_allowances": {"users": [], "teams": [], "apps": ["release-bot"]},
            "required_approving_review_count": 2,
            "require_last_push_approval": True,
            "require_code_owner_reviews": True,
        },
    }
    remote, sup = github(
        tmp_path, gh_api(data={"permissions": {"push": True, "admin": True}}),
        gh_api(endpoint, data=protection), gh_api(endpoint, "--method", "PUT", "--input", "-",
                                                stdin=update),
    )
    assert remote.permissions() == {"push": True, "admin": True}
    remote.require_check("release/current", "unit")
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


@pytest.mark.parametrize("checks", [{"contexts": ["unit"]}, {"checks": [{"context": "unit"}]}])
def test_github_require_check_does_not_post_an_existing_check(tmp_path, checks):
    remote, sup = github(tmp_path, gh_api(
        "/branches/main/protection", data={"required_status_checks": checks},
    ))
    remote.require_check("main", "unit")
    sup.assert_finished()


@pytest.mark.parametrize(("provider", "url", "cli"), [
    ("github", "https://github.com/acme/widget.git", "gh"),
    ("gitlab", "https://gitlab.com/group/subgroup/project.git", "glab"),
])
def test_provider_reports_missing_cli(tmp_path, monkeypatch, provider, url, cli):
    sup = Supervisor()

    def run(argv, cwd, timeout_s, stdin):
        if argv == ["git", "remote", "get-url", "--", "origin"]:
            return Result(0, url, "", False, 0)
        assert argv[0] == cli
        raise FileNotFoundError(cli)

    monkeypatch.setattr(sup, "run", run)
    with pytest.raises(ProviderError, match=f"^{cli}:"):
        get(provider, tmp_path, "origin", sup).permissions()


def test_provider_rejects_invalid_json(tmp_path):
    remote, sup = github(tmp_path, gh_api(stdout="not JSON"))
    with pytest.raises(ProviderError, match="invalid JSON from provider"):
        remote.permissions()
    sup.assert_finished()


def test_get_rejects_unknown_provider(tmp_path):
    with pytest.raises(ProviderError, match="unsupported provider"):
        get("other", tmp_path, "origin", ScriptedSupervisor(tmp_path, ()))


def test_provider_does_not_use_output_from_a_timed_out_command(tmp_path):
    sup = ScriptedSupervisor(tmp_path, (
        step("git", "check-ref-format", "refs/heads/task"),
        step("git", "ls-remote", "--heads", "--", "origin", "refs/heads/task",
             stdout=f"{HEAD}\trefs/heads/task\n", timed_out=True),
    ))
    with pytest.raises(ProviderError, match="timed out"):
        get("github", tmp_path, "origin", sup).remote_sha("task")
    sup.assert_finished()
