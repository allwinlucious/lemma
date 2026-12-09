"""Docs and license exist and say the required things."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from lemma.manifest import CLIS

ROOT = Path(__file__).resolve().parent.parent


def _read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_plan_checks_instruct_lead_to_declare_prerequisites():
    checks = re.search(r"^\d+\. \*\*Checks\*\*:.*", _read("skills/lemma-plan/SKILL.md"), re.M)
    assert checks, "missing Checks instruction"
    assert ". Fill `needs` for each check" in checks[0]
    assert ". Use `[]` for no prerequisites; omitting the field leaves prerequisites unverified." in checks[0]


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


def test_install_links_safely(tmp_path):
    """R10: The Codex snippet creates and replaces links and reports collisions."""
    codex = re.split(r"^## .+$", _read("INSTALL.md").split("## Codex\n", 1)[1],
                     maxsplit=1, flags=re.MULTILINE)[0]
    blocks = re.findall(r"^```[^\n]*\n(.*?)^```", codex, re.MULTILINE | re.DOTALL)
    assert blocks, "Codex installation commands are missing"

    source = tmp_path / "lemma" / "skills"
    for name in ("new-skill", "old-link", "local-file", "local-directory"):
        (source / name).mkdir(parents=True)
    home = tmp_path / "home"
    target = home / ".agents" / "skills"
    target.mkdir(parents=True)
    (target / "old-link").symlink_to(tmp_path / "missing-old-target")
    local_file = target / "local-file"
    local_file.write_text("keep this file", encoding="utf-8")
    local_dir = target / "local-directory"
    local_dir.mkdir()
    (local_dir / "keep.txt").write_text("keep this directory", encoding="utf-8")

    # The fixture already contains the checkout, so no remote clone is needed.
    script = "git() { :; }\n" + "\n".join(blocks)
    result = subprocess.run(["bash", "-c", script], cwd=tmp_path,
                            env={"HOME": str(home), "PATH": os.defpath, "GIT_ALLOW_PROTOCOL": ""},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert not local_file.is_symlink(), "The Codex install overwrote a local file"
    assert local_file.read_text(encoding="utf-8") == "keep this file"
    assert local_dir.is_dir() and not local_dir.is_symlink()
    assert sorted(p.name for p in local_dir.iterdir()) == ["keep.txt"]
    assert (local_dir / "keep.txt").read_text(encoding="utf-8") == "keep this directory"
    for name in ("new-skill", "old-link"):
        link = target / name
        assert link.is_symlink() and link.resolve() == source / name
    report = result.stdout + result.stderr
    for name in (local_file.name, local_dir.name):
        assert name in report, f"The Codex install did not report the collision at {name}"


@pytest.mark.parametrize("doc", ["README.md", "data/roles.md"])
def test_readme_mentions_claude_temp_dir_and_pins(doc):
    """R11: Document Claude's write scope and both model-picking exceptions."""
    paragraphs = re.split(r"\n\s*\n", _read(doc).lower())
    assert any("claude" in p and "writ" in p and
               re.search(r"/tmp/claude-|(?:per.user|own).*temp|temp.*(?:per.user|current user)", p, re.DOTALL)
               for p in paragraphs), f"{doc} should describe Claude's writable per-user temp directory"
    assert any(re.search(r"\bpin(?:s|ned)?\b", p) and
               re.search(r"eligib|family rules|independen", p) and
               re.search(r"wins?|first|precedence|priorit|prefer|overrid|honou?r", p)
               for p in paragraphs), f"{doc} should say an eligible pin takes precedence"
    assert any("panel" in p and "famil" in p and "score" in p and
               re.search(r"unused|unrepresented|not (?:yet |already )?(?:used|represented)|new famil", p) and
               re.search(r"prefer|first|before|ahead|over|priorit|wins?|outrank", p)
               for p in paragraphs), f"{doc} should say unused panel families outrank higher scores"


@pytest.mark.parametrize("doc", ["README.md", "data/roles.md"])
def test_docs_list_cli_environment_variables(doc):
    """R11: Document the CLI-specific variables that survive filtering after R1."""
    text = _read(doc)
    allowlist = json.loads(_read("data/env_allow.json"))
    for cli in CLIS:
        missing = [name for name in allowlist[cli] if not re.search(rf"\b{re.escape(name)}\b", text)]
        assert not missing, f"{doc} omits {cli} environment variables {missing}"


def _blocks(text):
    """Lower-cased paragraphs, list items, headings and table rows, each on its own."""
    parts = re.split(r"\n\s*\n|\n(?=\s*(?:[-*|#]|\d+\.)\s*)", text.lower())
    return [" ".join(p.split()) for p in parts]


def test_docs_describe_cursor_sandboxed_edits_and_last_resort():
    """R4: Document Cursor's role sandboxes, the grok family and last_resort_clis."""
    for doc in ("README.md", "INSTALL.md", "data/roles.md"):
        cursor_blocks = [b for b in _blocks(_read(doc)) if re.search(r"\bcursor\b", b)]
        assert any("sandbox" in b and re.search(r"\bedit|\bwrit", b) for b in cursor_blocks), (
            f"{doc} should describe Cursor's sandboxed edit roles")
        assert any("ask" in b and re.search(r"read.only|\breview", b) for b in cursor_blocks), (
            f"{doc} should describe Cursor's read-only roles in Ask mode")
        assert not any("cannot enforce worktree-only edits" in b for b in cursor_blocks), (
            f"{doc} still says Cursor cannot enforce worktree-only edits")

    readme_blocks = _blocks(_read("README.md"))
    assert any(all(cli in b for cli in ("claude", "codex", "cursor")) and
               "network" in b and "off" in b and "edit role" in b
               for b in readme_blocks), (
        "README.md should list all CLIs whose edit roles enforce network-off")

    for doc in ("README.md", "INSTALL.md"):
        text = _read(doc)
        # \b keeps GROK_BUILD_API_KEY from counting as a mention of the family.
        assert any(re.search(r"\bgrok\b", b) and "famil" in b
                   for b in _blocks(text)), f"{doc} should describe the grok family"
        # Which CLI is a last resort is the user's local choice, not a public default.
        assert not re.search(r'"last_resort_clis"\s*:\s*\[\s*"cursor"', text), (
            f"{doc} should not recommend Cursor as the last resort")
    assert '"last_resort_clis"' in _read("README.md"), "README.md should document last_resort_clis"


def test_notice_credits_review_sources():
    """R3: NOTICE credits each review source with its author/licence and says the text is original."""
    blocks = _blocks(_read("NOTICE"))
    expected = {
        "superpowers": ("jesse vincent", r"\bmit\b"),
        "ponytail": ("dietrich gebert", r"\bmit\b"),
        "getsentry/skills": ("", r"apache[- ]2\.0"),
        "addyosmani/agent-skills": ("", r"\bmit\b"),
    }
    for source, (author, licence) in expected.items():
        assert any(source in b and author in b and re.search(licence, b) for b in blocks), \
            f"NOTICE should credit {source} ({author or 'no author'}, {licence})"
    text = _read("NOTICE").lower()
    assert "original" in text and "inspired" in text, \
        "NOTICE should say Lemma's prompt text is original and inspired by the sources"
    assert "apache-2.0" in text


def test_readme_says_builtin_personas_make_extra_review_skills_optional():
    """R3: the review section names the built-in lanes and calls extra skills optional."""
    paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", _read("README.md").lower())]
    words = ("security", "regression", "test", "robustness", "performance", "simplicity")
    assert any(all(w in p for w in words) and "optional" in p and "skill" in p
               for p in paragraphs), \
        "README should say the built-in personas cover %s, so extra skills are optional" % (words,)


def test_notice_credits_builder_sources():
    """R7: NOTICE credits the builder, fixer and test writer sources; the text is Lemma's own."""
    blocks = _blocks(_read("NOTICE"))
    expected = {
        "superpowers": ("jesse vincent", (
            "test-driven-development", "systematic-debugging",
            "verification-before-completion", "receiving-code-review",
            "executing-plans", "implementer")),
        "ponytail": ("dietrich gebert", ()),
        "addyosmani/agent-skills": ("", (
            "incremental-implementation", "test-driven-development",
            "debugging-and-error-recovery", "code-simplification",
            "source-driven-development")),
    }
    for source, (author, skills) in expected.items():
        assert any(source in b and author in b and re.search(r"\bmit\b", b) for b in blocks), \
            f"NOTICE should credit {source} ({author or 'no author'}, MIT)"
        for skill in skills:
            pattern = skill.replace("-", "[- ]")
            assert any(source in b and re.search(pattern, b) for b in blocks), \
                f"NOTICE should credit {source} {skill}"
    assert any("builder" in b and re.search(r"original|lemma's own|own words", b)
               for b in blocks), "NOTICE should say the builder prompt text is Lemma's own"
    assert any(re.search(r"inspir", b) for b in blocks), "sources are credited as inspiration"
