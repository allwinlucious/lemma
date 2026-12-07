"""Docs and license exist and say the required things."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_license_is_apache_2():
    text = _read("LICENSE")
    assert "Apache License" in text and "Version 2.0, January 2004" in text


def test_notice_credits_all_sources():
    text = _read("NOTICE")
    for name in ("google/elephant-goldfish-model", "yeameen/claude-code-review-council",
                 "DietrichGebert/ponytail", "addyosmani/agent-skills", "LiveBench"):
        assert name in text, name
    assert "not affiliated" in text


def test_readme_mentions_livebench_and_requirements():
    text = _read("README.md")
    for word in ("LiveBench", "Python 3", "git", "INSTALL.md", "lemma-plan", "lemma-build",
                 "lemma-review"):
        assert word in text, word
    assert "@" not in text.replace("@lemma", "")
    for name in ("INSTALL.md", "AGENTS.md"):
        assert (ROOT / name).is_file()
