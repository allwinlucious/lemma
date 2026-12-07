from __future__ import annotations

import re
from typing import Dict, Optional

_VERDICT = re.compile(r"^\s*VERDICT:\s*(APPROVE|CHANGES)\s*$", re.MULTILINE)


def parse_verdict(text: str) -> Optional[str]:
    found = _VERDICT.findall(text)
    return found[-1] if found else None


def panel_decision(verdicts: Dict[str, Optional[str]]) -> str:
    if not verdicts or any(v is None for v in verdicts.values()):
        return "incomplete"
    return "approve" if all(v == "APPROVE" for v in verdicts.values()) else "changes"
