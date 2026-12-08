"""Provider layer (R1). The `fake_remote` fixture gives a bare `origin` and a fake `gh`."""
import json
import subprocess

import pytest

from lemma import provider
from lemma.proc import Supervisor
from lemma.provider import ProviderError


class RecordingSupervisor(Supervisor):
    def __init__(self):
        super().__init__()
        self.runs = []  # (argv, timeout_s)

    def run(self, argv, cwd, timeout_s, stdin=None, env=None, replace_env=False):
        self.runs.append((list(argv), timeout_s))
        return super().run(argv, cwd, timeout_s, stdin=stdin, env=env, replace_env=replace_env)


def git(where, *args):
    p = subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True,
                       text=True)
    return p.stdout.strip()


def make_branch(repo, branch, filename="b.txt", text="b\n", start="main"):
    """Commit one file on a new branch, leaving the checkout on main. Returns the SHA."""
    git(repo, "checkout", "-q", "-b", branch, start)
    sha = add_commit(repo, filename, text)
    git(repo, "checkout", "-q", "main")
    return sha


def add_commit(repo, filename, text):
    (repo / filename).write_text(text)
    git(repo, "add", filename)
    git(repo, "commit", "-q", "-m", "add " + filename)
    return git(repo, "rev-parse", "HEAD")


def move_branch(repo, branch, filename="more.txt"):
    git(repo, "checkout", "-q", branch)
    sha = add_commit(repo, filename, "more\n")
    git(repo, "checkout", "-q", "main")
    return sha


def bare_sha(bare, branch):
    return git(bare, "for-each-ref", "--format=%(objectname)", "refs/heads/" + branch) or None


def load(state):
    return json.loads(state.read_text())


def edit(state, **changes):
    data = load(state)
    data.update(changes)
    state.write_text(json.dumps(data))


def gh_calls(state, *prefix):
    return [c["argv"] for c in load(state)["calls"] if c["argv"][:len(prefix)] == list(prefix)]


@pytest.fixture
def sup():
    return RecordingSupervisor()


@pytest.fixture
def gh(repo, fake_remote, sup):
    return provider.get("github", repo, "origin", sup)


def open_task_pr(repo, gh, branch="task"):
    sha = make_branch(repo, branch, filename=branch + ".txt")
    gh.push(branch)
    return gh.open_pr(branch, "main", "Task title", "Body line 1\n\nBody `line` 2"), sha


# --- detect [R1] ---------------------------------------------------------

@pytest.mark.parametrize("url", [
    "git@github.com:acme/widget.git",
    "ssh://git@github.com/acme/widget.git",
    "https://github.com/acme/widget.git",
    "https://github.com/acme/widget",
])
def test_detect_github_ssh_and_https(repo, url):  # R1
    git(repo, "remote", "add", "origin", url)
    assert provider.detect(repo) == "github"


@pytest.mark.parametrize("url", [
    "git@gitlab.com:acme/widget.git",
    "ssh://git@gitlab.com/acme/group/widget.git",
    "https://gitlab.com/acme/widget.git",
])
def test_detect_gitlab(repo, url):  # R1
    git(repo, "remote", "add", "origin", url)
    assert provider.detect(repo) == "gitlab"


@pytest.mark.parametrize("url", [
    "git@bitbucket.org:acme/widget.git",
    "https://example.com/github.com/widget.git",  # the host decides, not the path
    "https://github.com.evil.example/acme/widget.git",
    "/srv/git/widget.git",
])
def test_detect_unknown_none(repo, url):  # R1
    git(repo, "remote", "add", "origin", url)
    assert provider.detect(repo) is None


def test_detect_reads_the_named_remote(repo):  # R1
    assert provider.detect(repo) is None  # no remote at all
    git(repo, "remote", "add", "origin", "git@bitbucket.org:acme/widget.git")
    git(repo, "remote", "add", "upstream", "git@github.com:acme/widget.git")
    assert provider.detect(repo, "upstream") == "github"
    assert provider.detect(repo, "origin") is None


def test_get_returns_a_provider_for_each_host(repo, sup):  # R1
    for name in ("github", "gitlab"):
        assert isinstance(provider.get(name, repo, "origin", sup), provider.Provider)


# --- push, remote_sha, delete_branch [R1] --------------------------------

def test_push_returns_pushed_sha(repo, fake_remote, gh):  # R1
    bare, _ = fake_remote
    sha = make_branch(repo, "lemma/run/T1")
    assert gh.remote_sha("lemma/run/T1") is None
    assert gh.push("lemma/run/T1") == sha  # not the checked-out branch's SHA
    assert bare_sha(bare, "lemma/run/T1") == sha
    assert gh.remote_sha("lemma/run/T1") == sha
    newer = move_branch(repo, "lemma/run/T1")
    assert gh.push("lemma/run/T1") == newer
    assert gh.remote_sha("lemma/run/T1") == newer
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert git(repo, "status", "--porcelain") == ""


def test_push_no_force(repo, fake_remote, gh, sup, tmp_path):  # R1
    bare, _ = fake_remote
    make_branch(repo, "task")
    gh.push("task")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", "-b", "task", str(bare), str(other)], check=True,
                   capture_output=True)
    git(other, "config", "user.name", "Other")
    git(other, "config", "user.email", "other@example.com")
    theirs = add_commit(other, "theirs.txt", "theirs\n")
    git(other, "push", "-q", "origin", "task")
    move_branch(repo, "task", "ours.txt")

    with pytest.raises(ProviderError):
        gh.push("task")

    assert bare_sha(bare, "task") == theirs
    pushes = [argv for argv, _ in sup.runs if "push" in argv]
    assert pushes, "git push must run through the Supervisor"
    for argv in pushes:
        assert not [a for a in argv if a == "-f" or a.startswith(("--force", "+", "--mirror"))]


def test_push_missing_branch_raises(gh):  # R1
    with pytest.raises(ProviderError):
        gh.push("no-such-branch")


def test_delete_branch_removes_only_that_remote_branch(repo, fake_remote, gh):  # R1
    bare, _ = fake_remote
    make_branch(repo, "task")
    gh.push("task")
    main = bare_sha(bare, "main")
    gh.delete_branch("task")
    assert bare_sha(bare, "task") is None
    assert gh.remote_sha("task") is None
    assert bare_sha(bare, "main") == main


# --- open_pr, pr, close [R1] ---------------------------------------------

def test_open_pr_returns_number_url_head_and_state(repo, fake_remote, gh):  # R1
    _, state = fake_remote
    opened, sha = open_task_pr(repo, gh)
    assert opened["number"] == 1
    assert opened["url"] == "https://github.com/acme/widget/pull/1"
    assert opened["head_sha"] == sha
    assert opened["state"].lower() == "open"
    [record] = load(state)["prs"]
    assert (record["head"], record["base"], record["title"]) == ("task", "main", "Task title")
    assert record["body"].rstrip("\n") == "Body line 1\n\nBody `line` 2"


def test_open_pr_idempotent(repo, fake_remote, gh, sup):  # R1
    _, state = fake_remote
    first, _ = open_task_pr(repo, gh)
    newer = move_branch(repo, "task")
    gh.push("task")
    # a fresh Provider, as after a resume: the existing PR is found on the remote
    again = provider.get("github", repo, "origin", sup).open_pr("task", "main", "Other", "other")
    assert again["number"] == first["number"]
    assert again["url"] == first["url"]
    assert again["head_sha"] == newer
    assert again["state"].lower() == "open"
    assert len(load(state)["prs"]) == 1


def test_open_pr_ignores_closed_and_other_heads(repo, gh):  # R1
    first, _ = open_task_pr(repo, gh, "task")
    other, _ = open_task_pr(repo, gh, "other")
    assert other["number"] != first["number"]
    gh.close(first["number"])
    reopened = gh.open_pr("task", "main", "Again", "again")
    assert reopened["number"] not in (first["number"], other["number"])
    assert reopened["state"].lower() == "open"


def test_pr_reads_state_head_and_merged(repo, gh):  # R1
    opened, sha = open_task_pr(repo, gh)
    info = gh.pr(opened["number"])
    assert info["number"] == opened["number"]
    assert info["url"] == opened["url"]
    assert info["head_sha"] == sha
    assert info["state"].lower() == "open"
    assert info["merged"] is False
    newer = move_branch(repo, "task")
    gh.push("task")
    assert gh.pr(opened["number"])["head_sha"] == newer


def test_close_pr(repo, fake_remote, gh):  # R1
    bare, _ = fake_remote
    opened, _ = open_task_pr(repo, gh)
    main = bare_sha(bare, "main")
    gh.close(opened["number"])
    info = gh.pr(opened["number"])
    assert info["state"].lower() == "closed"
    assert info["merged"] is False
    assert bare_sha(bare, "main") == main


# --- ci [R1] -------------------------------------------------------------

def check(name, bucket, log=""):
    return {"name": name, "bucket": bucket, "log": log}


@pytest.mark.parametrize("checks, expected", [
    ([], "none"),
    ([check("unit", "pending")], "pending"),
    ([check("lint", "pass"), check("unit", "pending")], "pending"),
    ([check("lint", "pass"), check("unit", "pass")], "green"),
    ([check("lint", "pass"), check("docs", "skipping")], "green"),
    ([check("lint", "pass"), check("unit", "fail", "boom")], "red"),
    ([check("unit", "cancel")], "red"),
])
def test_ci_states(repo, fake_remote, gh, checks, expected):  # R1
    _, state = fake_remote
    opened, sha = open_task_pr(repo, gh)
    edit(state, checks={sha: checks})
    status, logs = gh.ci(opened["number"])
    assert status == expected
    assert isinstance(logs, str)


def test_ci_states_and_failed_logs(repo, fake_remote, gh):  # R1
    _, state = fake_remote
    opened, sha = open_task_pr(repo, gh)
    edit(state, checks={sha: [
        check("lint", "pass", "LINT-PASSED-OUTPUT"),
        check("unit", "fail", "E   assert 1 == 2\nFAILED tests/test_x.py::test_y"),
        check("types", "fail", "error: incompatible return type"),
    ]})
    status, logs = gh.ci(opened["number"])
    assert status == "red"
    assert "E   assert 1 == 2" in logs
    assert "FAILED tests/test_x.py::test_y" in logs
    assert "error: incompatible return type" in logs
    assert "LINT-PASSED-OUTPUT" not in logs


def test_ci_reads_the_current_head(repo, fake_remote, gh):  # R1
    _, state = fake_remote
    opened, old = open_task_pr(repo, gh)
    new = move_branch(repo, "task")
    gh.push("task")
    edit(state, checks={old: [check("unit", "fail", "old failure")],
                        new: [check("unit", "pass")]})
    status, logs = gh.ci(opened["number"])
    assert status == "green"
    assert "old failure" not in logs


def test_ci_by_ref_without_a_pr(repo, fake_remote, gh):  # R1
    _, state = fake_remote
    sha = make_branch(repo, "lemma/run")
    gh.push("lemma/run")
    assert gh.ci("lemma/run")[0] == "none"
    edit(state, checks={sha: [check("unit", "pending")]})
    assert gh.ci("lemma/run")[0] == "pending"
    edit(state, checks={sha: [check("unit", "pass")]})
    assert gh.ci("lemma/run")[0] == "green"
    edit(state, checks={sha: [check("unit", "fail", "RUN-BRANCH-FAILURE")]})
    status, logs = gh.ci("lemma/run")
    assert status == "red"
    assert "RUN-BRANCH-FAILURE" in logs


def test_unreachable_provider_raises_instead_of_reporting_no_ci(repo, fake_remote, gh):  # R1
    _, state = fake_remote
    opened, sha = open_task_pr(repo, gh)
    edit(state, down=True)
    for call in (lambda: gh.ci(opened["number"]), lambda: gh.pr(opened["number"]),
                 lambda: gh.open_pr("task", "main", "t", "b"), gh.permissions):
        with pytest.raises(ProviderError):
            call()


# --- merge [R1] ----------------------------------------------------------

def test_merge_expected_head(repo, fake_remote, gh):  # R1
    bare, state = fake_remote
    opened, sha = open_task_pr(repo, gh)
    base = bare_sha(bare, "main")
    merge_sha = gh.merge(opened["number"], sha, "Merge T1: the task")
    assert merge_sha == bare_sha(bare, "main")
    assert git(bare, "rev-list", "--parents", "-n", "1", merge_sha).split() == [merge_sha, base, sha]
    assert "Merge T1: the task" in git(bare, "log", "-1", "--format=%B", merge_sha)
    info = gh.pr(opened["number"])
    assert info["merged"] is True
    assert info["state"].lower() in ("merged", "closed")
    [call] = gh_calls(state, "pr", "merge")
    assert "--match-head-commit" in " ".join(call) and sha in " ".join(call)
    # never provider-side auto-merge, never an admin override of the branch rules
    assert "--auto" not in call and "--admin" not in call


def test_merge_requires_expected_head(repo, fake_remote, gh):  # R1
    bare, _ = fake_remote
    opened, reviewed = open_task_pr(repo, gh)
    moved = move_branch(repo, "task")
    gh.push("task")
    base = bare_sha(bare, "main")
    with pytest.raises(ProviderError, match="head moved"):
        gh.merge(opened["number"], reviewed, "Merge")
    assert bare_sha(bare, "main") == base
    assert bare_sha(bare, "task") == moved
    info = gh.pr(opened["number"])
    assert info["state"].lower() == "open" and info["merged"] is False


def test_merge_head_moving_during_the_merge_is_refused(repo, fake_remote, gh):  # R1
    # a check-then-merge in the runner is not enough: the provider must enforce the head
    bare, state = fake_remote
    opened, reviewed = open_task_pr(repo, gh)
    base = bare_sha(bare, "main")
    edit(state, race_on_merge=True)
    with pytest.raises(ProviderError, match="head moved"):
        gh.merge(opened["number"], reviewed, "Merge")
    assert bare_sha(bare, "main") == base
    assert load(state)["prs"][0]["state"] == "OPEN"


def test_merge_other_failure_is_not_reported_as_head_moved(repo, fake_remote, gh):  # R1
    _, state = fake_remote
    opened, sha = open_task_pr(repo, gh)
    edit(state, permissions={"admin": False, "push": False})
    with pytest.raises(ProviderError) as err:
        gh.merge(opened["number"], sha, "Merge")
    assert "head moved" not in str(err.value)
    assert load(state)["prs"][0]["state"] == "OPEN"


# --- permissions, require_check [R1] -------------------------------------

@pytest.mark.parametrize("admin, push", [(True, True), (False, True), (False, False)])
def test_permissions(fake_remote, gh, admin, push):  # R1
    _, state = fake_remote
    edit(state, permissions={"admin": admin, "push": push})
    assert gh.permissions() == {"push": push, "admin": admin}


def test_require_check_calls_branch_protection_api(fake_remote, gh):  # R1
    _, state = fake_remote
    gh.require_check("main", "lemma-ci")
    calls = [" ".join(c) for c in gh_calls(state, "api")]
    assert any("branches/main/protection" in c for c in calls)
    required = load(state)["protection"]["main"]["required_status_checks"]
    names = list(required.get("contexts") or [])
    names += [c["context"] for c in required.get("checks") or []]
    assert "lemma-ci" in names


def test_require_check_without_admin_raises(fake_remote, gh):  # R1
    _, state = fake_remote
    edit(state, permissions={"admin": False, "push": True})
    with pytest.raises(ProviderError):
        gh.require_check("main", "lemma-ci")
    assert load(state)["protection"] == {}


# --- how commands run ----------------------------------------------------

def test_commands_run_supervised_with_user_env_and_timeout(  # R1
        repo, fake_remote, gh, sup, monkeypatch):
    _, state = fake_remote
    monkeypatch.setenv("LEMMA_TEST_USER_ENV", "the user's own")  # not on the goldfish allowlist
    open_task_pr(repo, gh)
    gh.permissions()
    calls = load(state)["calls"]
    assert calls
    assert all(c["user_env"] == "the user's own" for c in calls)
    gh_runs = [argv for argv, _ in sup.runs if argv[0].rsplit("/", 1)[-1] == "gh"]
    assert len(gh_runs) == len(calls), "every gh command must go through the Supervisor"
    assert all(t is not None and 0 < t < float("inf") for _, t in sup.runs)
