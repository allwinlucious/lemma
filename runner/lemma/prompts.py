"""Prompt templates: prompts/<name>.md rendered with string.Template.safe_substitute."""
from __future__ import annotations

from pathlib import Path
from string import Template

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
PONYTAIL_ROLES = ("builder", "fixer")

PERSONAS = {
    "requirements_logic": "Requirements and logic: does the change do exactly what the task and "
                          "its requirements ask, with correct logic on every path?",
    "regression": "Regressions: could this change break existing behaviour, callers or data?",
    "robustness_blind": "Robustness: error handling, edge cases, resource leaks, silent failures.",
    "security": "Security: injection, unsafe input handling, secrets, permissions, path traversal.",
    "tests_ci": "Tests and CI: do the tests really prove the requirements, are they deterministic, "
                "and will the checks stay green?",
    "design": "Design: is the change simple, consistent with the codebase and easy to change later?",
    "performance": "Performance: needless work, bad complexity, blocking calls, memory growth.",
}


def _read(name: str) -> str:
    return (PROMPTS_DIR / ("%s.md" % name)).read_text(encoding="utf-8")


def render(name: str, **fields) -> str:
    text = _read(name)
    if name in PONYTAIL_ROLES and fields.get("ponytail"):
        text = text.rstrip("\n") + "\n" + _read("ponytail")
    return Template(text).safe_substitute(fields)


def persona_text(persona: str) -> str:
    return PERSONAS.get(persona, persona)
