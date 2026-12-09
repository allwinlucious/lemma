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


# --- Builder, fixer and test writer prompt quality (plan: better builder prompts) ---

ROLE_PLACEHOLDERS = {
    "builder": ("$task_brief", "$requirements", "$acceptance_files", "$submission_path"),
    "fixer": ("$task_brief", "$requirements", "$acceptance_files", "$findings",
              "$submission_path"),
    "test_writer": ("$task_brief", "$test_spec", "$requirements"),
}
MAX_PONYTAIL_LINES = 25


def _has_chunk(text: str, *patterns: str) -> bool:
    """True when one paragraph, list item or heading matches every regex in patterns."""
    return any(all(re.search(p, c) for p in patterns) for c in _chunks(text))


def _assert_placeholders_and_sections(name: str) -> str:
    raw = _read(name)
    for placeholder in ROLE_PLACEHOLDERS[name]:
        assert placeholder in raw, (name, placeholder)
    if name != "test_writer":
        for section in SECTIONS:  # submission format unchanged
            assert re.search(r"^%s\s*$" % re.escape(section), raw, re.MULTILINE), (name, section)
        assert "| Requirement | Test | Result |" in raw, name
    return raw


def test_builder_has_red_green_and_verification_rules():
    """R4: red/green steps, read callers, smallest change, evidence before 'done', self-review."""
    raw = _assert_placeholders_and_sections("builder")
    low = raw.lower()

    # Small red/green steps against the acceptance tests: run one, make it pass, run all.
    assert re.search(r"\bred\b", low) and re.search(r"\bgreen\b", low), "red/green steps"
    assert _has_chunk(raw, r"\bred\b", r"\bgreen\b"), "red and green belong to one rule"
    assert _has_chunk(raw, r"\bone\b", r"\bpass", r"\ball\b"), \
        "run one acceptance test, make it pass, then run them all"

    # Read the code and its callers before changing it.
    assert _has_chunk(raw, r"\bread", r"caller", r"before"), \
        "read the code and its callers before changing it"

    # Prefer the smallest change.
    assert "smallest" in low, "prefer the smallest change"

    # Before claiming done: run every check, paste the real output, no pass without output.
    assert _has_chunk(raw, r"\bclaim", r"output", r"this run|fresh"), \
        "never claim a pass without check output from this run"
    assert _has_chunk(raw, r"\bpaste", r"output"), "paste the real check output"
    assert _has_chunk(raw, r"every check|all (?:the )?checks|every (?:check )?command",
                      r"\bdone\b|claim|submi"), "run every check before claiming done"

    # Self-review of the diff before writing the submission.
    assert _has_chunk(raw, r"self-review|review your (?:own )?diff", r"diff"), \
        "self-review the diff before writing the submission"
    assert _has_chunk(raw, r"every requirement", r"diff|review|complete"), \
        "self-review checks completeness against every requirement"
    assert _has_chunk(raw, r"debug"), "self-review removes leftover debug code"
    assert _has_chunk(raw, r"unrelated", r"diff|change"), "self-review drops unrelated changes"
    assert _has_chunk(raw, r"concern", r"not done"), "honest concerns go under ## Not done"

    # Existing contract stays.
    assert "weaken" in low and "delete" in low


def test_ponytail_prompt_core_rules_and_length():
    """R4: ponytail.md is expanded with its key rules, stays short, and Lemma's rules win."""
    raw = _read("ponytail")
    low = raw.lower()
    lines = raw.rstrip("\n").splitlines()
    assert 4 < len(lines) <= MAX_PONYTAIL_LINES, len(lines)
    assert "Keep it small" in raw  # pipeline relies on this heading
    assert "$" not in raw  # appended to templates before substitution

    assert _has_chunk(raw, r"speculative", r"abstraction"), "no speculative abstraction"
    assert _has_chunk(raw, r"reuse", r"helper|existing|already"), "reuse existing helpers"
    assert _has_chunk(raw, r"delet", r"\badd"), "delete over add"
    assert _has_chunk(raw, r"option", r"nobody|no one|not asked|asked for"), \
        "no options nobody asked for"
    assert _has_chunk(raw, r"lemma's rules win"), "Lemma's rules still win"

    # Still appended to builder and fixer only, with no placeholders left behind.
    for name in ("builder", "fixer"):
        text = render(name, task_brief="B", requirements="R", acceptance_files="A",
                      findings="F", submission_path=".lemma-submission.md", ponytail=True)
        assert "Keep it small" in text and "$" not in text, name


def test_fixer_verifies_findings_and_pushes_back():
    """R5: verify findings first, push back with evidence, root cause, one at a time, evidence."""
    raw = _assert_placeholders_and_sections("fixer")
    low = raw.lower()

    # Verify each finding against the code before changing anything.
    assert _has_chunk(raw, r"verif", r"finding", r"reproduc|trace"), \
        "verify each finding by reproducing it or tracing the path"
    assert _has_chunk(raw, r"verif|reproduc|trace", r"before"), \
        "verify before changing anything"

    # A wrong finding: say why with evidence under ## Not done instead of complying.
    assert _has_chunk(raw, r"wrong", r"evidence"), "push back on wrong findings with evidence"
    assert _has_chunk(raw, r"wrong|disagree|push back", r"not done"), \
        "wrong findings are explained under ## Not done"

    # Failing checks: root cause, full error, one hypothesis, not the symptom.
    assert "root cause" in low, "find the root cause"
    assert _has_chunk(raw, r"full error|whole error|entire error|full (?:check )?output"), \
        "read the full error"
    assert _has_chunk(raw, r"hypothes"), "form one hypothesis and test it"
    assert "symptom" in low, "do not patch the symptom"

    # One finding at a time, rerunning the checks.
    assert _has_chunk(raw, r"one (?:finding )?at a time", r"re-?run"), \
        "fix one finding at a time and rerun the checks"

    # Never claim a fix without the check output.
    assert _has_chunk(raw, r"\bclaim", r"\bfix", r"output"), \
        "never claim a fix without the check output"

    # Existing contract stays.
    assert "weaken" in low and "delete" in low


def test_test_writer_behaviour_not_implementation_and_fails_for_right_reason():
    """R6: behaviour via public interfaces, tests that catch wrong code, right-reason failures."""
    raw = _assert_placeholders_and_sections("test_writer")
    low = raw.lower()

    assert "public interface" in low, "test through public interfaces"
    assert "implementation detail" in low, "not implementation details"
    assert _has_chunk(raw, r"wrong implementation|broken|break", r"\bfail|catch"), \
        "each test must fail if its requirement is broken"
    assert _has_chunk(raw, r"\bmock", r"under test"), "do not mock the thing under test"
    assert _has_chunk(raw, r"one behaviou?r", r"\bname"), \
        "one behaviour per test, with a name that says it"
    assert "right reason" in low, "confirm each new test fails for the right reason"
    assert _has_chunk(raw, r"\bpaste", r"output"), "paste the failing output"
    assert _has_chunk(raw, r"boundar", r"error path"), "cover boundaries and error paths"

    # Existing contract stays: tests only, no submission file, no ponytail appended.
    assert "Do not write a work submission file" in raw
    assert "Keep it small" not in render("test_writer", ponytail=True)


WRITER_PROMPT_FIELDS = {
    "builder": dict(task_brief="B", requirements="R", acceptance_files="A",
                    submission_path=".lemma-submission.md"),
    "fixer": dict(task_brief="B", requirements="R", acceptance_files="A", findings="F",
                  submission_path=".lemma-submission.md"),
    "test_writer": dict(task_brief="B", test_spec="S", requirements="R"),
    "integration_test_writer": dict(integration_test_spec="S", requirements="R", tasks="T"),
}


def _notes_block(text: str) -> str:
    """Return the section or top-level list item that gives the .lemma-notes.md instructions."""
    for section in re.split(r"(?=^## )", text, flags=re.MULTILINE):
        if ".lemma-notes.md" not in section:
            continue
        lines = section.splitlines()
        heading = lines[0].strip().lower() if lines and lines[0].startswith("## ") else ""
        body = "\n".join(lines[1:]) if heading else section
        if heading == "## what to do":
            items = re.split(r"(?=^\d+\.\s+)", body, flags=re.MULTILINE)
        elif heading == "## rules":
            items = re.split(r"(?=^[-*]\s+)", body, flags=re.MULTILINE)
        else:
            items = [section]
        matched = [item for item in items if ".lemma-notes.md" in item]
        if matched:
            return "\n".join(matched).lower()
    return ""


@pytest.mark.parametrize("name", sorted(WRITER_PROMPT_FIELDS))
def test_writer_prompts_ask_for_lemma_notes(name):
    """[R2] Edit-role prompts instruct the agent to keep .lemma-notes.md at the worktree root up to date for handoff."""
    rendered = render(name, **WRITER_PROMPT_FIELDS[name])
    assert "$" not in rendered, "%s: unexpanded placeholder left after render" % name
    assert ".lemma-notes.md" in rendered, "%s: must name .lemma-notes.md" % name

    block = _notes_block(rendered)
    assert block, "%s: missing .lemma-notes.md instruction block" % name
    assert re.search(r"\broot\b", block), (
        "%s: must place .lemma-notes.md at the worktree root" % name
    )
    assert re.search(r"up to date|updat|current|maintain", block), (
        "%s: must ask to keep .lemma-notes.md up to date" % name
    )
    assert re.search(
        r"while (?:you |it )?work|while working|as you (?:work|go)|throughout|during|along the way",
        block,
    ), "%s: must ask to update .lemma-notes.md while working" % name
    assert re.search(r"\bdone\b|complet|finish", block), (
        "%s: .lemma-notes.md must record what is done" % name
    )
    assert re.search(r"\bnext\b|remain|left to do|todo", block), (
        "%s: .lemma-notes.md must record what is next" % name
    )
    assert re.search(r"\bdecision", block), (
        "%s: .lemma-notes.md must record any decision made" % name
    )
    assert re.search(
        r"take over|pick up|continue|hand[ -]?off|another agent|next agent|resume",
        block,
    ), "%s: must explain that another agent can take over" % name
    assert ".lemma-notes.md" not in render(
        "reviewer_blind", diff_path="diff.patch", persona=persona_text("robustness_blind")
    )
