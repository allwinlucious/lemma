from __future__ import annotations

import json
import shlex
import subprocess
import sys

import pytest

from lemma.manifest import validate

from test_preflight_remote import remote_manifest, run, script


@pytest.mark.parametrize("name,extra,field", [
    ("origin\0", {}, "remote.name"),
    ("origin", {"ci": None}, "ci"),
])
def test_remote_manifest_rejects_invalid_values(make_manifest, name, extra, field):
    m = make_manifest(mode="remote", remote={"name": name, "provider": "github"}, **extra)
    assert any(problem.startswith(field + " must") for problem in validate(m))


def test_preflight_checks_named_remote_host(make_manifest, repo, fake_remote, monkeypatch, tmp_path):
    subprocess.run(["git", "-C", str(repo), "remote", "add", "upstream",
                    "git@github.example:acme/widget.git"], check=True, capture_output=True)
    monkeypatch.setenv("LEMMA_TEST_USER_ENV", "user")
    # The shared fake accepts --hostname for auth status but cannot serve host-specific API calls.
    fake = tmp_path / "host_gh.py"
    fake.write_text("""import json, os, sys
state_path, *argv = sys.argv[1:]
with open(state_path) as f:
    state = json.load(f)
state["calls"].append({"argv": argv, "user_env": os.environ.get("LEMMA_TEST_USER_ENV")})
with open(state_path, "w") as f:
    json.dump(state, f)
if argv == ["api", "repos/acme/widget", "--hostname", "github.example"]:
    print(json.dumps({"permissions": state["permissions"]}))
elif argv != ["auth", "status", "--hostname", "github.example"]:
    sys.exit("unexpected gh command: " + " ".join(argv))
""")
    command = " ".join(shlex.quote(str(p)) for p in (sys.executable, fake, fake_remote[1]))
    script(tmp_path / "gh-bin" / "gh", 'exec %s "$@"' % command)

    assert run(remote_manifest(make_manifest, repo, name="upstream")) == []

    calls = json.loads(fake_remote[1].read_text())["calls"]
    assert calls == [
        {"argv": ["auth", "status", "--hostname", "github.example"], "user_env": "user"},
        {"argv": ["api", "repos/acme/widget", "--hostname", "github.example"], "user_env": "user"},
    ]
