from __future__ import annotations

import json
import subprocess

import pytest

from lemma.manifest import validate

from test_preflight_remote import remote_manifest, run


@pytest.mark.parametrize("name,extra,field", [
    ("origin\0", {}, "remote.name"),
    ("origin", {"ci": None}, "ci"),
])
def test_remote_manifest_rejects_invalid_values(make_manifest, name, extra, field):
    m = make_manifest(mode="remote", remote={"name": name, "provider": "github"}, **extra)
    assert any(problem.startswith(field + " must") for problem in validate(m))


def test_preflight_checks_named_remote_host(make_manifest, repo, fake_remote, monkeypatch):
    subprocess.run(["git", "-C", str(repo), "remote", "add", "upstream",
                    "git@github.example:acme/widget.git"], check=True, capture_output=True)
    monkeypatch.setenv("LEMMA_TEST_USER_ENV", "user")

    assert run(remote_manifest(make_manifest, repo, name="upstream")) == []

    calls = json.loads(fake_remote[1].read_text())["calls"]
    assert calls == [
        {"argv": ["auth", "status", "--hostname", "github.example"], "user_env": "user"},
        {"argv": ["api", "repos/acme/widget", "--hostname", "github.example"], "user_env": "user"},
    ]
