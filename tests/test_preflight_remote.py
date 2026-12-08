"""Remote-mode preflight (R2). No network: `origin` is a local bare repo (or reached through
a fake ssh), and `gh` / `glab` are fakes."""
import json
import re
import shlex
import shutil
import subprocess
import sys

import pytest

from lemma.manifest import validate
from lemma.preflight import preflight
from lemma.proc import Supervisor

from test_preflight import _disc, _m

SIGN_IN = ("signed in", "sign in", "signed out", "auth", "logged in", "log in", "login")


def remote_manifest(make_manifest, repo, provider="github", name="origin", **kw):
    m = _m(make_manifest, repo, mode="remote",
           remote={"name": name, "provider": provider}, **kw)
    assert validate(m) == []
    return m


def run(manifest):
    return preflight(manifest, Supervisor(), _disc())


def blocking(problems):
    """The CLI treats entries starting `warning:` as notes; everything else blocks a run."""
    return [p for p in problems if not p.startswith("warning:")]


def mentions(problem, names, words):
    low = problem.lower()
    return bool(re.search(r"\b(%s)\b" % names, low)) and any(w in low for w in words)


def edit_gh(state, **changes):
    data = json.loads(state.read_text())
    data.update(changes)
    state.write_text(json.dumps(data))


def script(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def bare_path(tmp_path, monkeypatch):
    """Replace PATH with a directory holding only git and sh, so that no real or fake
    provider CLI can be found. Returns the directory, for adding fakes."""
    real = {tool: shutil.which(tool) for tool in ("git", "sh")}
    bindir = tmp_path / "only-bin"
    bindir.mkdir()
    for tool, target in real.items():
        script(bindir / tool, 'exec %s "$@"' % shlex.quote(target))
    monkeypatch.setenv("PATH", str(bindir))
    return bindir


def test_preflight_remote_ready(make_manifest, repo, fake_remote):
    """R2: signed in, remote present, push permission: nothing to report."""
    assert run(remote_manifest(make_manifest, repo)) == []


def test_preflight_remote_without_supervisor(make_manifest, repo, fake_remote):
    """R2: `preflight --discovered` calls preflight with sup=None; remote checks still run."""
    m = remote_manifest(make_manifest, repo)
    assert preflight(m, None, _disc()) == []
    edit_gh(fake_remote[1], permissions={"push": False, "admin": False})
    assert any("push" in p.lower() for p in blocking(preflight(m, None, _disc())))


def test_preflight_local_mode_ignores_provider(make_manifest, repo, bare_path):
    """R2: the provider checks apply to remote mode only."""
    assert run(_m(make_manifest, repo)) == []


def test_preflight_remote_gh_missing(make_manifest, repo, fake_remote, bare_path):
    """R2: gh is not installed."""
    problems = run(remote_manifest(make_manifest, repo))
    assert any(mentions(p, "gh|github", ("installed", "not found", "missing"))
               for p in blocking(problems)), problems


def test_preflight_remote_not_signed_in(make_manifest, repo, fake_remote):
    """R2: gh is installed but has no login."""
    edit_gh(fake_remote[1], signed_out=True)
    problems = run(remote_manifest(make_manifest, repo))
    assert any(mentions(p, "gh|github", SIGN_IN) for p in blocking(problems)), problems


def test_preflight_remote_no_push_permission(make_manifest, repo, fake_remote):
    """R2: read-only access to the repository."""
    edit_gh(fake_remote[1], permissions={"push": False, "admin": False})
    problems = run(remote_manifest(make_manifest, repo))
    assert any("push" in p.lower() and "permission" in p.lower()
               for p in blocking(problems)), problems


def test_preflight_remote_does_not_exist(make_manifest, repo, fake_remote):
    """R2: the named git remote must be configured in the repo."""
    problems = run(remote_manifest(make_manifest, repo, name="upstream"))
    assert any("upstream" in p and "remote" in p.lower()
               for p in blocking(problems)), problems


@pytest.mark.parametrize("ci", [{"owned": True}, {"owned": True, "stages": ["test"]}])
def test_preflight_owned_ci_without_admin_warns(make_manifest, repo, fake_remote, ci):
    """R2: owned CI without admin rights is a non-blocking note: the check isn't enforced."""
    edit_gh(fake_remote[1], permissions={"push": True, "admin": False})
    problems = run(remote_manifest(make_manifest, repo, ci=ci))
    assert len(problems) == 1, problems
    assert problems[0].startswith("warning:"), problems
    assert "enforce" in problems[0].lower(), problems


def test_preflight_owned_ci_with_admin_is_clean(make_manifest, repo, fake_remote):
    """R2: with admin rights there is nothing to note."""
    assert run(remote_manifest(make_manifest, repo, ci={"owned": True})) == []


@pytest.mark.parametrize("extra", [{}, {"ci": {}}, {"ci": {"owned": False}}])
def test_preflight_unowned_ci_does_not_need_admin(make_manifest, repo, fake_remote, extra):
    """R2: admin rights matter only when ci.owned."""
    edit_gh(fake_remote[1], permissions={"push": True, "admin": False})
    assert run(remote_manifest(make_manifest, repo, **extra)) == []


# --- GitLab: the provider named in the manifest decides which CLI is checked -----------------

def test_preflight_remote_glab_missing(make_manifest, repo, fake_remote, bare_path, tmp_path):
    """R2: a gitlab run needs glab, even when a signed-in gh is available."""
    shutil.copy(tmp_path / "gh-bin" / "gh", bare_path / "gh")
    problems = run(remote_manifest(make_manifest, repo, provider="gitlab"))
    assert any(mentions(p, "glab|gitlab", ("installed", "not found", "missing"))
               for p in blocking(problems)), problems


@pytest.fixture
def fake_gitlab(repo, fake_remote, tmp_path, monkeypatch):
    """`origin` becomes a gitlab.com SSH URL served from the local bare repo by a fake ssh,
    and a fake `glab` is first on PATH. Call the result to set login and access level."""
    bare = fake_remote[0]
    subprocess.run(["git", "-C", str(repo), "remote", "set-url", "origin",
                    "git@gitlab.com:acme/widget.git"], check=True, capture_output=True)
    bindir = tmp_path / "glab-bin"
    bindir.mkdir()
    script(bindir / "fake-ssh", "exec git upload-pack %s" % shlex.quote(str(bare)))
    monkeypatch.setenv("GIT_SSH_COMMAND", shlex.quote(str(bindir / "fake-ssh")))
    monkeypatch.setenv("GIT_SSH_VARIANT", "simple")
    state = tmp_path / "glab-state.json"
    fake = tmp_path / "fakeglab.py"
    fake.write_text("""import json, sys
state = json.load(open(sys.argv[1]))
args = sys.argv[2:]
if state["signed_out"]:
    sys.exit("glab: 401 Unauthorized. Run `glab auth login`")
if args[:2] == ["auth", "status"]:
    print("Logged in to gitlab.com")
elif args[:2] == ["api", "projects/acme%2Fwidget"]:
    print(json.dumps({"id": 1, "permissions": {
        "project_access": {"access_level": state["level"]}, "group_access": None}}))
else:
    sys.exit("fake glab: unsupported command: " + " ".join(args))
""")
    script(bindir / "glab", 'exec %s "$@"'
           % " ".join(shlex.quote(str(p)) for p in (sys.executable, fake, state)))
    monkeypatch.setenv("PATH", str(bindir), prepend=":")

    def configure(level=40, signed_out=False):
        state.write_text(json.dumps({"level": level, "signed_out": signed_out}))

    configure()
    return configure


def test_preflight_remote_gitlab_ready(make_manifest, repo, fake_gitlab):
    """R2: developer access (30) can push; no admin needed without owned CI."""
    fake_gitlab(level=30)
    assert run(remote_manifest(make_manifest, repo, provider="gitlab")) == []


def test_preflight_remote_gitlab_not_signed_in(make_manifest, repo, fake_gitlab):
    """R2: glab is installed but has no login."""
    fake_gitlab(signed_out=True)
    problems = run(remote_manifest(make_manifest, repo, provider="gitlab"))
    assert any(mentions(p, "glab|gitlab", SIGN_IN) for p in blocking(problems)), problems


def test_preflight_remote_gitlab_no_push_permission(make_manifest, repo, fake_gitlab):
    """R2: reporter access (20) cannot push."""
    fake_gitlab(level=20)
    problems = run(remote_manifest(make_manifest, repo, provider="gitlab"))
    assert any("push" in p.lower() and "permission" in p.lower()
               for p in blocking(problems)), problems
