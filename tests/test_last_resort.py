from __future__ import annotations

import json

from lemma import config, lineup

from test_lineup import AVAIL, GROK, GROK_SCORES, LEAD, SCORES, cfg, model, row, task, yes


def test_config_deduplicates_lists_and_keeps_known_clis(tmp_path):
    user = tmp_path / "user.json"
    user.write_text(json.dumps({"ban_models": ["a", "a"], "ban_families": ["f"],
                                "last_resort_clis": ["cursor", "agy"]}), encoding="utf-8")
    repo = tmp_path / ".lemma"
    repo.mkdir()
    repo_config = {"ban_models": ["a", "b"], "ban_families": ["f", "g"],
                   "last_resort_clis": ["cursor", "unknown", "codex"]}
    (repo / "config.json").write_text(json.dumps(repo_config), encoding="utf-8")

    result, problems = config.load_config(tmp_path, user)

    assert result["ban_models"] == ["a", "b"]
    assert result["ban_families"] == ["f", "g"]
    assert result["last_resort_clis"] == ["cursor", "agy", "codex"]
    assert len(problems) == 1 and "unknown CLI 'unknown'" in problems[0]


def test_reviewers_spread_across_regular_cli_families_first():
    result = lineup.propose([task()], LEAD, [*AVAIL, GROK], GROK_SCORES,
                            cfg(last_resort_clis=["cursor"]), yes)

    reviewers = result["lineup"]["T1"]["reviewers"]
    assert [s["cli"] for s in reviewers["requirements_logic"]] == ["agy", "cursor"]
    assert [s["cli"] for s in reviewers["tests_ci"]] == ["agy", "cursor"]

    avail = [AVAIL[0], AVAIL[3], model("claude-opus-5-5", "codex", "claude"), GROK]
    result = lineup.propose([task()], LEAD, avail, GROK_SCORES,
                            cfg(last_resort_clis=["cursor"]), yes)
    reviewers = result["lineup"]["T1"]["reviewers"]
    assert [s["cli"] for s in reviewers["requirements_logic"]] == [
        "codex", "agy", "cursor"]
    assert [s["cli"] for s in reviewers["tests_ci"]] == ["agy", "codex", "cursor"]


def test_spread_does_not_replace_best_last_resort_tail():
    regular = [model("gem-%s" % i, "agy", "gemini") for i in range(3)]
    cursor_gemini = model("cursor-gemini", "cursor", "gemini")
    cursor_claude = model("cursor-claude", "cursor", "claude")
    scores = {"models": {**SCORES["models"],
                         **{m.id: row(80 - i) for i, m in enumerate(regular)},
                         cursor_gemini.id: row(90), cursor_claude.id: row(40)}}
    result = lineup.propose(
        [task()], LEAD, [AVAIL[0], *regular, cursor_gemini, cursor_claude], scores,
        cfg(last_resort_clis=["cursor"]), yes)

    reviewers = result["lineup"]["T1"]["reviewers"]
    assert [(reviewers[persona][-1]["cli"], reviewers[persona][-1]["model"])
            for persona in ("requirements_logic", "tests_ci")] == [
                ("cursor", "cursor-gemini"), ("cursor", "cursor-gemini")]


def test_last_resort_order_applies_before_builder_fallback_limit():
    avail = [*AVAIL, model("regular-gpt", "codex", "gpt"),
             model("last-resort-gpt", "cursor", "gpt")]
    result = lineup.propose([task()], LEAD, avail, SCORES,
                            cfg(last_resort_clis=["cursor"],
                                pin={"builder": ["last-resort-gpt"]}), yes)

    builder = result["lineup"]["T1"]["builder"]
    assert len(builder) == 4
    assert [s["cli"] for s in builder] == ["codex", "codex", "codex", "cursor"]
