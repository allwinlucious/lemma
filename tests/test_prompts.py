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


# --- Reviewer prompt quality (plan: better built-in reviewer prompts) ---

SHARED_REVIEWER_FILES = ("reviewer", "reviewer_blind")
REVIEWER_PLACEHOLDERS = {
    "reviewer": ("$persona", "$task_brief", "$requirements", "$submission", "$red_flags",
                 "$diff_path"),
    "reviewer_blind": ("$persona", "$diff_path"),
}
SEVERITY_EXAMPLES = {
    "Critical": ("data loss", "security", "crash", "main path"),
    "Important": ("less common", "missing test", "guarantee"),
    "Minor": ("clarity", "naming", "simplif"),
}
MAX_PERSONA_LINES = 60


def _chunks(text: str) -> list:
    """Lower-cased paragraphs, list items and headings, each on its own line-joined."""
    parts = re.split(r"\n\s*\n|\n(?=\s*(?:[-*#]|\d+\.)\s*)", text.lower())
    return [" ".join(p.split()) for p in parts if p.strip()]


def _sections_after(text: str, heading: str) -> list:
    """Lower-cased body under each line-start occurrence of heading, up to the next ## heading."""
    pattern = r"^%s\s*$(.*?)(?=^## |\Z)" % re.escape(heading)
    return [body.lower() for body in re.findall(pattern, text, re.MULTILINE | re.DOTALL)]


def _numbered_items(text: str) -> list:
    return re.findall(r"^\s*\d+\.\s+(.+)$", text, re.MULTILINE)


def _bullets(text: str) -> list:
    return re.findall(r"^\s*[-*]\s+(.+)$", text, re.MULTILINE)


@pytest.mark.parametrize("name", SHARED_REVIEWER_FILES)
def test_shared_reviewer_rules_have_evidence_and_severity_rubric(name):
    """R1: shared rules carry method, evidence, verification, rubric and lane rules."""
    raw = _read(name)
    low = raw.lower()
    chunks = _chunks(raw)

    # Existing contract stays: placeholders, verdict line, findings fields.
    for placeholder in REVIEWER_PLACEHOLDERS[name]:
        assert placeholder in raw, (name, placeholder)
    assert _last_line(raw) == VERDICT_LINE, name
    for field in ("**Severity:**", "**Where:**", "**Why:**", "**Fix:**", "No findings."):
        assert field in raw, (name, field)

    # Method: read the diff, then the surrounding code and callers, before judging.
    assert "diff" in low and "caller" in low and "surrounding" in low, \
        "%s: method should read the diff, then the surrounding code and callers" % name

    # Evidence rule: file:line, triggering input or state, wrong result, failure scenario.
    assert "file:line" in raw, name
    assert "failure scenario" in low, "%s: no finding without a failure scenario" % name
    assert re.search(r"\binput\b|\bstate\b", low), \
        "%s: evidence rule should name the triggering input or state" % name

    # Verify before reporting; drop unsupported findings; pre-existing is not a blocker.
    assert re.search(r"\bdrop\b", low), "%s: drop findings you cannot support" % name
    assert "pre-existing" in low, name
    assert any("pre-existing" in c and re.search(r"block|verdict|not count", c)
               for c in chunks), "%s: pre-existing problems are not blockers" % name

    # Severity rubric with an example for each level.
    for sev, examples in SEVERITY_EXAMPLES.items():
        assert any(sev.lower() in c and any(e in c for e in examples) for c in chunks), \
            "%s: %s needs an example such as %s" % (name, sev, examples)

    # No style nits a formatter or linter would catch.
    assert re.search(r"formatter|linter", low), "%s: no formatter/linter nits" % name

    # Out-of-lane problems under their own heading, never counted in the verdict.
    assert "## Outside my lane" in raw, name
    assert any("outside my lane" in c and "verdict" in c for c in chunks) or \
        any("verdict" in sec for sec in _sections_after(raw, "## Outside my lane")), \
        "%s: Outside my lane must say it does not count toward the verdict" % name

    # APPROVE when only Minor findings remain.
    assert any("approve" in c and "minor" in c for c in chunks), \
        "%s: APPROVE even when Minor findings remain" % name


@pytest.mark.parametrize("name", PERSONAS)
def test_every_persona_has_method_checklist_and_not_flag(name):
    """R2: question, numbered method, checklist, 'Do not flag' part, at most 60 lines."""
    text = persona_text(name)
    lines = text.splitlines()
    assert len(lines) <= MAX_PERSONA_LINES, (name, len(lines))
    first = next(line for line in lines if line.strip())
    assert "?" in first, "%s: the first line should be the lane's question" % name
    assert len(_numbered_items(text)) >= 3, "%s: needs a numbered investigation method" % name
    assert len(_bullets(text)) >= 3, "%s: needs a checklist of typical defects" % name
    assert "do not flag" in text.lower(), "%s: needs a 'Do not flag' part" % name
    # Existing contracts stay.
    assert "ignore findings outside your lane" in text.lower(), name


LANE_METHOD_WORDS = {
    "regression": (("grep", "search"), ("caller",)),
    "security": (("source",), ("sink",)),
    "tests_ci": (("fail",), ("mutat", "if the code were wrong", "broke")),
}


@pytest.mark.parametrize("name", sorted(LANE_METHOD_WORDS))
def test_persona_methods_are_lane_specific(name):
    """R2: the numbered method is specific to the lane."""
    method = " ".join(_numbered_items(persona_text(name))).lower()
    for alternatives in LANE_METHOD_WORDS[name]:
        assert any(word in method for word in alternatives), (name, alternatives)


def test_blind_persona_never_mentions_requirements():
    """R2: robustness_blind has no requirements, task, plan or submission context."""
    text = persona_text("robustness_blind").lower()
    for word in ("requirement", "submission", "plan", "intent", "task", "brief"):
        assert not re.search(r"\b%s" % word, text), word
    assert "$" not in text


def test_security_persona_covers_core_classes():
    """R2: the security checklist covers the core vulnerability classes."""
    text = persona_text("security").lower()
    for phrase in ("injection", "path traversal", "ssrf", "deserializ", "secret",
                   "supply chain", "temp"):
        assert phrase in text, phrase
    assert re.search(r"authori[sz]", text) and re.search(r"authenticat", text)
    assert "source" in text and "sink" in text


def test_performance_persona_covers_core_defects():
    """R2: the performance checklist covers growth, N+1, needless I/O and memory."""
    text = persona_text("performance").lower()
    assert "n+1" in text
    assert "complexity" in text or "quadratic" in text
    assert "i/o" in text
    assert "unbounded" in text and "memory" in text


def test_requirements_persona_asks_if_every_line_is_needed():
    """R2: requirements_logic carries ponytail's 'is every line needed' check."""
    text = persona_text("requirements_logic").lower()
    assert "every line" in text
    for phrase in ("speculative", "unused", "duplicat"):
        assert phrase in text, phrase
