import json
from pathlib import Path

import pytest

from lemma.adapters import get_adapter
from lemma.discovery import DetectInfo, ModelInfo, discover
from test_adapters import EnvSup

FIX = Path(__file__).parent / "fixtures" / "discovery"


def _fx(name):
    return (FIX / name).read_text()


def _step(cli, stdout="", exit=0):
    return {"cli": cli, "stdout": stdout, "exit": exit}


def _ver(cli):
    return _step(cli, "%s 1.2.3\n" % cli)


def test_agy_models_grouped_by_base_with_efforts(fake_path):
    env = fake_path([_ver("agy"), _step("agy", _fx("agy_models.txt"))])
    sup = EnvSup(env)
    ad = get_adapter("agy")
    info = ad.detect(sup)
    assert info.installed and info.version == "agy 1.2.3"
    ms = {m.base: m for m in ad.models(sup)}
    assert ms["gemini-4-neon"].efforts == ["low", "medium", "high", "xhigh"]
    assert ms["claude-opus-5-5"].family == "claude"
    assert ms["claude-opus-5-5"].display.startswith("Claude Opus 5.5")
    assert ms["gemini-pro-orchestrator"].efforts == []


def test_codex_models_parsed_with_efforts_and_description(fake_path):
    env = fake_path([_step("codex", _fx("codex_models.json"))])
    ms = {m.id: m for m in get_adapter("codex").models(EnvSup(env))}
    m = ms["gpt-6.2-sol"]
    assert m.cli == "codex" and m.base == "gpt-6.2-sol"
    assert m.efforts[:3] == ["low", "medium", "high"]
    assert m.display == "GPT-6.2-Sol" and m.description
    assert m.family == "gpt"
    assert "codex-auto-review" not in ms and "gpt-reserve" not in ms


def test_claude_models_from_data_aliases(fake_path):
    ms = get_adapter("claude").models(EnvSup(fake_path([])))
    assert [m.id for m in ms] == ["fable", "opus", "sonnet", "haiku"]
    assert ms[1].efforts == ["low", "medium", "high", "xhigh", "max"]
    assert ms[1].family == "claude"


def test_not_signed_in_cli_is_skipped(fake_path):
    env = fake_path([_ver("agy"), _step("agy", "", 1)])
    assert get_adapter("agy").detect(EnvSup(env)) == DetectInfo(True, "agy 1.2.3", False)
    env = fake_path([_ver("agy"), {"cli": "agy", "stdout": "Please sign in\n", "exit": 0},
                     _ver("claude"), _step("claude", _fx("claude_auth_status.json"))])
    out = discover(EnvSup(env), clis=("agy", "claude"))
    assert list(out) == ["claude"]
    assert out["claude"][0].signed_in
    env = fake_path([_ver("agy"), {"cli": "agy", "stdout": "Please sign in\n", "exit": 0}])
    assert get_adapter("agy").detect(EnvSup(env)) == DetectInfo(True, "agy 1.2.3", False)


def test_discover_survives_one_cli_crashing(fake_path):
    env = fake_path([_ver("codex"), _step("codex", "Logged in using ChatGPT"),
                     _step("codex", "{not json"),
                     _ver("claude"), _step("claude", _fx("claude_auth_status.json"))])
    out = discover(EnvSup(env), clis=("codex", "claude"))
    assert list(out) == ["claude"] and out["claude"][1]


def test_missing_cli_not_installed(fake_path):
    env = fake_path([_step("claude", "", 1)])
    assert get_adapter("claude").detect(EnvSup(env)).installed is False
    assert discover(EnvSup(env), clis=("claude",)) == {}


def test_modelinfo_defaults():
    m = ModelInfo("x", "claude", None, None, "x", [])
    assert m.display == "" and m.description == ""


def test_agy_discover_runs_models_once(fake_path):
    env = fake_path([_ver("agy"), _step("agy", _fx("agy_models.txt"))])
    out = discover(EnvSup(env), clis=("agy",))
    assert out["agy"][1]
    log = Path(env["LEMMA_FAKE_LOG"]).read_text().splitlines()
    assert sum(1 for l in log if '"models"' in l) == 1


LOGGED_IN = "\u2713 Logged in as someone@example.invalid\n"


def test_cursor_models_grouped_by_effort(fake_path):
    """R1: skip auto and -fast ids; group effort suffixes under a base; bare ids get []."""
    env = fake_path([_step("cursor-agent", _fx("cursor_models.txt"))])
    models = get_adapter("cursor").models(EnvSup(env))
    ms = {m.base: m for m in models}
    assert len(ms) == len(models)
    assert set(ms) == {"composer-2.5", "grok-4.7", "gpt-5.2", "gpt-5.3-codex",
                       "claude-sonnet-5-thinking"}
    assert all(m.cli == "cursor" and m.id == m.base for m in models)
    assert ms["grok-4.7"].efforts == ["low", "medium", "high", "xhigh"]
    assert ms["gpt-5.2"].efforts == [] and ms["composer-2.5"].efforts == []
    assert ms["gpt-5.3-codex"].efforts == ["high", "xhigh"]
    assert ms["claude-sonnet-5-thinking"].efforts == ["high"]
    assert ms["gpt-5.2"].display == "GPT-5.2"
    assert (ms["grok-4.7"].family, ms["grok-4.7"].tier) == ("grok", "strong")
    log = json.loads(Path(env["LEMMA_FAKE_LOG"]).read_text().splitlines()[0])
    assert log["argv"] == ["cursor-agent", "--list-models"]


@pytest.mark.parametrize(("status", "signed_in"), [
    (LOGGED_IN, True),
    ("\x1b[2K\x1b[1G\x1b[32m\u2713\x1b[0m Logged in as someone@example.invalid\n", True),
    ("Checking authentication status...\n" + LOGGED_IN, True),
    ("Not logged in\n", False),
    ("Run login. You will see \u2713 Logged in once done.\n", False),
    ("", False),
])
def test_cursor_signed_in_parses_status(fake_path, status, signed_in):
    """R1: signed in only when a `cursor-agent status` line starts with the check mark."""
    env = fake_path([_ver("cursor-agent"), _step("cursor-agent", status)])
    info = get_adapter("cursor").detect(EnvSup(env))
    assert info == DetectInfo(True, "cursor-agent 1.2.3", signed_in)
    log = [json.loads(l)["argv"] for l in Path(env["LEMMA_FAKE_LOG"]).read_text().splitlines()]
    assert log == [["cursor-agent", "--version"], ["cursor-agent", "status"]]


def test_cursor_missing_binary_not_installed(fake_path):
    """R1: a failing `cursor-agent --version` means not installed."""
    env = fake_path([_step("cursor-agent", "", 1)])
    assert get_adapter("cursor").detect(EnvSup(env)).installed is False


def test_discover_includes_cursor_by_default(fake_path):
    """R1: cursor is registered with discovery."""
    env = fake_path([_ver("cursor-agent"), _step("cursor-agent", LOGGED_IN),
                     _step("cursor-agent", _fx("cursor_models.txt"))])
    out = discover(EnvSup(env))
    assert list(out) == ["cursor"]
    assert out["cursor"][0].signed_in and out["cursor"][1]
