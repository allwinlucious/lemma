"""Role and persona prompt files: wording contracts the pipeline relies on."""
from __future__ import annotations

import re

import pytest

from lemma import prompts
from lemma.manifest import PERSONAS
from lemma.prompts import PROMPTS_DIR, persona_text, render

VERDICT_LINE = "End your answer with exactly one line: VERDICT: APPROVE or VERDICT: CHANGES"
PLAN_PERSONAS = ("zoom_out", "comprehension", "readiness")
REVIEWER_TEMPLATES = ("reviewer", "reviewer_blind", "plan_reviewer")
SECTIONS = ("## Built", "## Requirements → tests", "## Check output", "## Coverage",
            "## CI stages touched", "## New lint suppressions", "## Not done")


def _last_line(text: str) -> str:
    return text.rstrip("\n").splitlines()[-1]


def test_every_persona_has_a_file():
    assert not hasattr(prompts, "PERSONAS")  # names live in manifest.PERSONAS only
    for name in PERSONAS:
        path = PROMPTS_DIR / "personas" / ("%s.md" % name)
        assert path.is_file(), path
        text = persona_text(name)
        assert text.strip() and "ignore findings outside your lane" in text.lower(), name
    for name in PLAN_PERSONAS:
        assert (PROMPTS_DIR / "plan_personas" / ("%s.md" % name)).is_file()
        assert persona_text(name, kind="plan").strip()
    with pytest.raises(ValueError):
        persona_text("security", kind="other")


def test_persona_lanes_match_spec():
    rob = persona_text("robustness_blind").lower()
    for phrase in ("edge case", "silent", "exact-match", "size", "type", "invariant"):
        assert phrase in rob, phrase
    assert "every caller" in persona_text("regression").lower()


def test_reviewer_templates_end_with_verdict_instruction():
    for name in REVIEWER_TEMPLATES:
        text = render(name)
        assert _last_line(text) == VERDICT_LINE, name
        for sev in ("Critical", "Important", "Minor"):
            assert sev in text, (name, sev)
        assert "file:line" in text or name == "plan_reviewer"


def test_blind_reviewer_has_no_context():
    text = render("reviewer_blind", diff_path="diff.patch",
                  persona=persona_text("robustness_blind")).lower()
    for word in ("plan", "intent", "submission", "task", "requirement"):
        assert not re.search(r"\b%s" % word, text), word
    assert "$" not in text


def test_builder_prompt_defines_submission_sections():
    text = render("builder", task_brief="B", requirements="R", acceptance_files="A",
                  submission_path=".lemma-submission.md")
    for section in SECTIONS:
        assert re.search(r"^%s\s*$" % re.escape(section), text, re.MULTILINE), section
    assert "| Requirement | Test | Result |" in text
    assert "before" in text and "after" in text
    for name in ("builder", "fixer"):
        body = _read(name).lower()
        assert "weaken" in body and "delete" in body, name


def test_plan_personas_credit_egm():
    for name in PLAN_PERSONAS:
        assert "Adapted from google/elephant-goldfish-model (Apache 2.0)" in \
            persona_text(name, kind="plan")
    for name in ("requirements_logic", "regression", "robustness_blind", "security",
                 "performance"):
        assert "Adapted from yeameen/claude-code-review-council (MIT)" in persona_text(name)


def test_render_uses_persona_file():
    on_disk = (PROMPTS_DIR / "personas" / "security.md").read_text(encoding="utf-8")
    assert persona_text("security") == on_disk.strip()
    text = render("reviewer", persona=persona_text("security"))
    assert on_disk.strip() in text
    plan = render("plan_reviewer", persona=persona_text("zoom_out", kind="plan"),
                  plan="PLAN-BODY")
    assert "PLAN-BODY" in plan and persona_text("zoom_out", kind="plan") in plan


def test_lead_goldfish_answer_format():
    text = render("lead_goldfish", plan="P", state="S", question="Q")
    assert "$" not in text and "DECISION:" in text
    assert (PROMPTS_DIR.parent / "data" / "roles.md").is_file()


def _read(name: str) -> str:
    return (PROMPTS_DIR / ("%s.md" % name)).read_text(encoding="utf-8")
