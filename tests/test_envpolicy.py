import json
import sys

import pytest

from lemma.adapters import get_adapter
from lemma.envpolicy import _load, check_env, goldfish_env
from lemma.proc import Supervisor

SLOT = {"cli": "claude", "model": "m", "effort": "low", "family": "claude"}


def test_goldfish_env_drops_secrets_and_scopes_cli_keys():
    base = {"GITHUB_TOKEN": "g", "AWS_SECRET_ACCESS_KEY": "a", "OPENAI_API_KEY": "o",
            "ANTHROPIC_API_KEY": "k", "PATH": "/bin", "LC_ALL": "C"}
    env = goldfish_env("claude", base)
    assert env == {"ANTHROPIC_API_KEY": "k", "PATH": "/bin", "LC_ALL": "C"}


def test_goldfish_env_custom_table():
    assert goldfish_env("x", {"A": "1", "B": "2"}, {"common": ["A"]}) == {"A": "1"}


@pytest.mark.parametrize(("cli", "blocked"), [
    ("claude", ["CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "AWS_REGION",
                "ANTHROPIC_VERTEX_PROJECT_ID", "CLOUD_ML_REGION"]),
    ("agy", ["GOOGLE_APPLICATION_CREDENTIALS"]),
])
def test_goldfish_env_drops_provider_switches(cli, blocked):
    """R1: Only the CLI's own login configuration reaches it."""
    assert goldfish_env(cli, dict.fromkeys(blocked, "1")) == {}
    assert set(blocked).isdisjoint(_load()[cli])


@pytest.mark.parametrize("cli", ["claude", "codex", "agy"])
def test_proxy_and_ca_reach_every_cli(cli):
    """R12: Each CLI gets proxy and CA settings, with provider variables withheld."""
    expected = {"HTTPS_PROXY": "http://proxy.example.invalid:8080", "no_proxy": "localhost,127.0.0.1",
                "SSL_CERT_FILE": "/certs/ca.pem"}
    provider = dict.fromkeys(("CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "AWS_REGION",
                              "ANTHROPIC_VERTEX_PROJECT_ID", "CLOUD_ML_REGION",
                              "GOOGLE_APPLICATION_CREDENTIALS"), "blocked")
    assert goldfish_env(cli, {**expected, **provider}) == expected


@pytest.mark.parametrize("cli", ["claude", "codex", "agy"])
def test_proxy_with_userinfo_not_forwarded(cli):
    """R1: Forward credential-free proxy settings to each CLI."""
    names = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")
    assert goldfish_env(cli, dict.fromkeys(names, "http://u:p@h:1")) == {}
    plain = dict.fromkeys(names, "http://h:1")
    assert goldfish_env(cli, plain) == plain


def test_replace_env_is_exact(tmp_path):
    res = Supervisor().run([sys.executable, "-c", "import os,json;print(json.dumps(dict(os.environ)))"],
                           tmp_path, 30, env={"ONLY": "1"}, replace_env=True)
    got = json.loads(res.stdout)
    assert got.get("ONLY") == "1" and "HOME" not in got and "PATH" not in got


def test_adapter_run_passes_allowlisted_env(tmp_path, fake_path, monkeypatch):
    dump = tmp_path / "env.json"
    for k, v in fake_path([{"cli": "claude", "stdout": "ok", "dump_env": str(dump)}]).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    monkeypatch.setenv("OPENAI_API_KEY", "secret2")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "mine")
    cwd = tmp_path / "wd"
    cwd.mkdir()
    res = get_adapter("claude").run(Supervisor(), "reviewer", SLOT, cwd, "p", 30)
    assert res.output == "ok"
    got = json.loads(dump.read_text())
    assert "GITHUB_TOKEN" not in got and "OPENAI_API_KEY" not in got
    assert got["ANTHROPIC_API_KEY"] == "mine"


def test_check_env_drops_secret_looking_names():
    base = {"PATH": "/bin", "HOME": "/h", "JAVA_HOME": "/j", "CI": "1", "NODE_ENV": "test",
            "MY_API_KEY": "s", "GITHUB_TOKEN": "s", "GH_HOST": "s", "DB_PASSWORD": "s",
            "PGPASSWD": "s", "AWS_ACCESS_KEY_ID": "s", "AZURE_X": "s", "SSH_AUTH_SOCK": "s",
            "GOOGLE_APPLICATION_CREDENTIALS": "s", "ANTHROPIC_BASE_URL": "s",
            "OPENAI_ORG": "s", "GEMINI_X": "s", "X_SECRET": "s", "MY_CREDENTIALS": "s",
            "BASIC_AUTH": "s", "SESSION_ID": "s", "COOKIE_JAR": "s", "TMPDIR": "/t"}
    env = check_env("/wt/.lemma-tmp", base)
    assert env == {"PATH": "/bin", "HOME": "/h", "JAVA_HOME": "/j", "CI": "1",
                   "NODE_ENV": "test", "TMPDIR": "/wt/.lemma-tmp"}


def test_check_deny_lives_in_data():
    deny = _load()["check_deny"]
    assert "*TOKEN*" in deny and "AWS_*" in deny


def test_check_env_lowercase_secret_names_denied():
    """R2: Deny secret names regardless of case."""
    base = {"db_password": "s", "Api_Key": "s", "db_host": "localhost"}
    assert check_env("/tmp/check", base) == {"db_host": "localhost", "TMPDIR": "/tmp/check"}


def test_check_env_withholds_userinfo_urls():
    """R2: Credentials in values take precedence even over an allowed name."""
    base = {"DATABASE_URL": "postgres://u:p@h/db",
            "CI_REPOSITORY_URL": "https://gitlab-ci-token:x@h/r",
            "FLAGS": "--remote https://u:p@h/r --quiet",
            "AWS_ENDPOINT_URL": "http://u:p@h:1",
            "PUBLIC_URL": "https://h/users/me@example.com"}
    assert check_env("/tmp/check", base) == {"PUBLIC_URL": base["PUBLIC_URL"],
                                             "TMPDIR": "/tmp/check"}


def test_check_env_keeps_ci_context():
    """R2: Keep the configured CI and AWS context alongside the broad deny patterns."""
    names = ("CI", "GITHUB_ACTIONS", "GITHUB_WORKFLOW", "GITHUB_EVENT_NAME", "GITHUB_REF",
             "GITHUB_REF_NAME", "GITHUB_SHA", "GITHUB_REPOSITORY", "GITHUB_WORKSPACE",
             "GITHUB_RUN_ID", "AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_REGION",
             "AWS_DEFAULT_REGION", "AWS_ENDPOINT_URL")
    context = {name: name.lower() for name in names}
    context.update(AWS_ENDPOINT_URL="http://localhost:4566", AWS_ENDPOINT_URL_S3="http://s3:4566")
    base = dict(context, GITHUB_TOKEN="s", AWS_SECRET_ACCESS_KEY="s")
    assert check_env("/tmp/check", base) == dict(context, TMPDIR="/tmp/check")
    assert set(names + ("AWS_ENDPOINT_URL_*",)) <= set(_load()["check_allow"])


def test_cursor_key_only_to_cursor():
    """R2: CURSOR_API_KEY and GROK_BUILD_API_KEY reach the cursor CLI and no other."""
    keys = {"CURSOR_API_KEY": "c", "GROK_BUILD_API_KEY": "g"}
    others = {"ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "o", "GEMINI_API_KEY": "m"}
    assert goldfish_env("cursor", {**keys, **others, "PATH": "/bin"}) == {**keys, "PATH": "/bin"}
    for cli in ("claude", "codex", "agy"):
        assert set(keys).isdisjoint(goldfish_env(cli, keys)), cli
