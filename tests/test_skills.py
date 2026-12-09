"""Skill files: valid frontmatter, only real runner subcommands, never detach the runner."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from lemma import cli

SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"
SKILLS = ("lemma-plan", "lemma-build", "lemma-review")
# `bin/lemma <word>` or `$LEMMA <word>` / `${LEMMA} <word>`
CMD_RE = re.compile(r"(?:bin/lemma|\$\{?LEMMA\}?)\"?[ \t]+([A-Za-z][A-Za-z_-]*)")


def _text(name):
    return (SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8")


def _frontmatter(text):
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert m, "missing YAML frontmatter"
    fields = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith((" ", "\t")):
            k, v = line.split(":", 1)
            fields[k.strip()] = v.strip()
    return fields


def _subcommands():
    ap = cli._parser()
    sub = next(a for a in ap._actions if a.dest == "cmd")
    return set(sub.choices)


@pytest.mark.parametrize("name", SKILLS)
def test_skill_frontmatter_valid(name):
    fm = _frontmatter(_text(name))
    assert fm.get("name") == name
    assert fm.get("description", "").strip(" \"'")
    assert fm.get("license") == "Apache-2.0"


@pytest.mark.parametrize("name", SKILLS)
def test_skills_reference_only_real_subcommands(name):
    used = set(CMD_RE.findall(_text(name)))
    assert used, "no runner commands referenced"
    assert used <= _subcommands(), used - _subcommands()


def test_skills_cover_their_subcommands():
    assert {"discover", "scores", "lineup", "review-plan", "preflight"} \
        <= set(CMD_RE.findall(_text("lemma-plan")))
    assert {"run", "status", "resume", "clean"} <= set(CMD_RE.findall(_text("lemma-build")))
    assert {"discover", "lineup", "review"} <= set(CMD_RE.findall(_text("lemma-review")))


def test_plan_skill_mentions_quota_in_lineup():
    # R14: the planning workflow calls out quota during lineup.
    lineup_section = _text("lemma-plan").split("## 3. Lineup", 1)[1].split("\n## ", 1)[0]
    assert re.search(r"\bquota\b", lineup_section, re.I)


def test_approval_gate_lists_only_supported_limits():
    approval = _text("lemma-plan").split("## 6. Approval gate", 1)[1].split("\n## ", 1)[0]
    for key in ("task_rounds", "verdict_retries", "goldfish_timeout_s"):
        assert key in approval
    assert "run_repairs" not in approval


def test_plan_skill_tells_lead_to_fill_check_needs():
    # R1: skills/lemma-plan/SKILL.md tells the lead to fill `needs` for each check while planning.
    planning = _text("lemma-plan").split("\n## 4.", 1)[0]
    assert re.search(r'["`]needs["`]', planning)


@pytest.mark.parametrize("panel", ["trivial", "routine", "high"])
def test_review_skill_draft_passes_lineup(panel, repo, tmp_path, monkeypatch, capsys,
                                         fake_quota_clis):
    from test_cli import _discovered, _fresh_cache
    _fresh_cache(tmp_path, monkeypatch, {})
    block = re.search(r"```json\n(.*?)```", _text("lemma-review"), re.S).group(1)
    for k, v in {"<YYYYMMDD-HHMMSS>": "20261207-120000", "<REPO absolute>": str(repo),
                 "<base>": "main", "<cli>": "claude", "<model>": "opus",
                 "<family>": "claude", "<panel>": panel}.items():
        block = block.replace(k, v)
    draft, out = tmp_path / "draft.json", tmp_path / "lineup.json"
    draft.write_text(block)
    assert cli.main(["lineup", "--draft", str(draft), "--out", str(out),
                     "--discovered", str(_discovered(tmp_path))]) == 0, capsys.readouterr()
    run = json.loads(out.read_text())
    assert set(run["lineup"]["T1"]["reviewers"]) == set(run["tasks"][0]["panel"])


@pytest.mark.parametrize("name", SKILLS)
def test_skills_never_suggest_detaching(name):
    text = _text(name)
    for word in ("nohup", "setsid", "disown"):
        assert word not in text, word
    for line in text.splitlines():
        assert not re.search(r"(?<!&)&\s*(`|$)", line.rstrip()), line
