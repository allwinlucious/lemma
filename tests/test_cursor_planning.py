from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from lemma import cli, scores
from test_cli import FIX_DISC, _step, _sub, write


@pytest.fixture
def cursor_plan(tmp_path, fake_path, make_manifest, monkeypatch, capsys):
    env = fake_path([
        _step("codex", "codex 1"), _step("codex", "Logged in using ChatGPT"),
        _step("codex", json.dumps([{"slug": "gpt-6.2-astra"}])),
        _step("agy", "agy 1"), _step("agy", "gemini-4-neon-high\tGemini 4 Neon (High)"),
        _step("cursor-agent", "cursor-agent 1"), _step("cursor-agent", "✓ Logged in"),
        _step("cursor-agent", (FIX_DISC / "cursor_models.txt").read_text()),
    ])
    discovery = _sub(["discover", "--parent-pid", str(os.getpid())], env)
    assert discovery.returncode == 0, discovery.stderr
    discovered = tmp_path / "discovered.json"
    discovered.write_text(discovery.stdout)

    draft = make_manifest(repo=str(tmp_path))
    del draft["lineup"]
    draft["tasks"][0]["risk"] = "high"  # include the blind reviewer
    quota = {"cursor": {"all": {"left": 100}}, "agy": {"Gemini Models": {"left": 1}}}
    out = tmp_path / "run.json"
    args = ["lineup", "--draft", str(write(tmp_path, draft, "draft.json")),
            "--discovered", str(discovered), "--out", str(out),
            "--quota", str(write(tmp_path, quota, "quota.json"))]
    # Use offline tier scores. Grok and Gemini Neon tie before quota ordering.
    monkeypatch.setattr(scores, "load_scores", lambda **kwargs: {})

    def propose(user, repo):
        for directory, config in [(Path(os.environ["XDG_CONFIG_HOME"]) / "lemma", user),
                                  (tmp_path / ".lemma", repo)]:
            directory.mkdir(exist_ok=True, parents=True)
            write(directory, config, "config.json")
        status = cli.main(args)
        result = capsys.readouterr()
        assert status == 0, (result.err, result.out)
        return json.loads(out.read_text())["lineup"], json.loads(result.out)["notes"]

    return json.loads(discovery.stdout), propose


@pytest.mark.parametrize("pinned", [False, True], ids=["quota", "pin-and-quota"])
def test_r3_r4_discovered_grok_is_a_sandboxed_last_resort(cursor_plan, pinned):
    found, propose = cursor_plan
    grok, = [m for m in found["cursor"]["models"] if m["id"] == "grok-4.7"]
    assert grok["family"] == "grok"
    assert set(grok["efforts"]) == {"low", "medium", "high", "xhigh"}

    # Keep the builder on GPT so Grok is eligible for the reviewer assertion below.
    pin = {"builder": ["gpt-6.2-astra"]}
    # Composer is mid-tier while Grok is strong, so this pin must override score order.
    pinned_model = "composer-2.5"
    if pinned:
        pin.update({role: [pinned_model] for role in ("reviewer", "blind_reviewer")})
    user = {"pin": pin}
    default, _ = propose(user, {})
    assert default["T1"]["reviewers"]["requirements_logic"][0]["model"] == (
        pinned_model if pinned else "grok-4.7")

    lineup, _ = propose(user, {"last_resort_clis": ["cursor"]})
    task = lineup["T1"]
    for slots in task["reviewers"].values():
        assert {slot["cli"] for slot in slots} == {"agy", "cursor"}
        assert slots[-1]["cli"] == "cursor"
        assert slots[-1]["model"] == (pinned_model if pinned else "grok-4.7")
    assert [task["builder"][0]["cli"], task["builder"][-1]["cli"]] == ["codex", "cursor"]
    assert {slot["cli"] for slot in task["test_writer"]} == {"cursor"}
    final_writer = lineup["_final"]["test_writer"]
    assert [final_writer[0]["cli"], final_writer[-1]["cli"]] == ["codex", "cursor"]


def test_r3_r5_lineup_combines_last_resorts_and_reports_forced_choices(cursor_plan):
    _, propose = cursor_plan
    lineup, notes = propose({"last_resort_clis": ["cursor"]}, {"last_resort_clis": ["agy"]})
    for persona, slots in lineup["T1"]["reviewers"].items():
        role = "blind_reviewer" if persona == "robustness_blind" else "reviewer"
        assert [(slot["cli"], slot["model"]) for slot in slots] == [
            ("cursor", "grok-4.7"),
            ("agy", "gemini-4-neon"),
            ("cursor", "claude-sonnet-5-thinking"),
        ]
        assert f"cursor used as last resort for {role}" in notes

    lineup, notes = propose({"last_resort_clis": ["cursor", "codex"]},
                            {"last_resort_clis": ["agy"]})
    assert lineup["T1"]["builder"][0]["cli"] == "cursor"
    assert "cursor used as last resort for builder" in notes
    assert lineup["T1"]["test_writer"][0]["cli"] == "codex"
    assert "codex used as last resort for test_writer" in notes
    for persona, slots in lineup["T1"]["reviewers"].items():
        role = "blind_reviewer" if persona == "robustness_blind" else "reviewer"
        assert f"{slots[0]['cli']} used as last resort for {role}" in notes


def test_r5_lineup_enforces_model_and_family_bans_from_both_files(cursor_plan):
    _, propose = cursor_plan
    user = {"ban_models": ["grok-4.7"], "ban_families": ["cursor"]}
    repo = {"ban_models": ["gemini-4-neon"], "ban_families": ["claude"]}
    # Give a model from each banned group priority if its restriction is lost.
    repo["pin"] = {"reviewer": ["grok-4.7", "composer-2.5", "gemini-4-neon",
                                "claude-sonnet-5-thinking"]}
    lineup, _ = propose(user, repo)
    for slots in lineup["T1"]["reviewers"].values():
        assert {s["model"] for s in slots} == {"gpt-6.2-astra", "gpt-5.2", "gpt-5.3-codex"}


def test_r3_lineup_rejects_unknown_last_resort_cli(tmp_path, make_manifest, capsys):
    config_dir = tmp_path / ".lemma"
    config_dir.mkdir()
    write(config_dir, {"last_resort_clis": ["curser"]}, "config.json")
    draft = write(tmp_path, make_manifest(repo=str(tmp_path)), "draft.json")
    out = tmp_path / "run.json"
    discovered = write(tmp_path, {}, "discovered.json")
    assert cli.main(["lineup", "--draft", str(draft), "--out", str(out),
                     "--discovered", str(discovered), "--no-quota"]) == 2
    err = capsys.readouterr().err
    assert "last_resort_clis" in err and "curser" in err
    assert not out.exists()
