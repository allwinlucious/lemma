"""Prompt templates: prompts/<name>.md rendered with string.Template.safe_substitute."""
from __future__ import annotations

from pathlib import Path
from string import Template

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
PONYTAIL_ROLES = ("builder", "fixer")
PERSONA_DIRS = {"code": "personas", "plan": "plan_personas"}


def _read(name: str) -> str:
    return (PROMPTS_DIR / ("%s.md" % name)).read_text(encoding="utf-8")


def render(name: str, **fields) -> str:
    text = _read(name)
    if name in PONYTAIL_ROLES and fields.get("ponytail"):
        text = text.rstrip("\n") + "\n" + _read("ponytail")
    return Template(text).safe_substitute(fields)


def persona_text(name: str, kind: str = "code") -> str:
    """The persona's lane, from prompts/personas/<name>.md or prompts/plan_personas/<name>.md."""
    if kind not in PERSONA_DIRS:
        raise ValueError("unknown persona kind: %r" % kind)
    path = PROMPTS_DIR / PERSONA_DIRS[kind] / ("%s.md" % name)
    return path.read_text(encoding="utf-8").strip()
