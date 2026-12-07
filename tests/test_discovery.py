import json
from pathlib import Path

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
