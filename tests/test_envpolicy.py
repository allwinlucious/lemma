import json
import os
import sys

from lemma.adapters import get_adapter
from lemma.envpolicy import goldfish_env
from lemma.proc import Supervisor

SLOT = {"cli": "claude", "model": "m", "effort": "low", "family": "claude"}


def test_goldfish_env_drops_secrets_and_scopes_cli_keys():
    base = {"GITHUB_TOKEN": "g", "AWS_SECRET_ACCESS_KEY": "a", "OPENAI_API_KEY": "o",
            "ANTHROPIC_API_KEY": "k", "PATH": "/bin", "LC_ALL": "C"}
    env = goldfish_env("claude", base)
    assert env == {"ANTHROPIC_API_KEY": "k", "PATH": "/bin", "LC_ALL": "C"}


def test_goldfish_env_custom_table():
    assert goldfish_env("x", {"A": "1", "B": "2"}, {"common": ["A"]}) == {"A": "1"}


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
