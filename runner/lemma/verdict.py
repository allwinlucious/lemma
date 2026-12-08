from __future__ import annotations

import re
from typing import Dict, Optional

_VERDICT = re.compile(r"(?P<em>\*{1,3}|_{1,3}|)VERDICT: (?P<decision>APPROVE|CHANGES)(?P=em)")


def parse_verdict(text: str) -> Optional[str]:
    lines = text.rstrip().splitlines()
    final = _VERDICT.fullmatch(lines[-1].strip()) if lines else None
    if not final:
        return None
    decision = final["decision"]
    for line in lines[:-1]:
        line = line.strip()
        earlier = _VERDICT.fullmatch(line.lstrip(">").strip())
        if earlier and (line.startswith(">") or earlier["decision"] != decision):
            return None
    return decision


def panel_decision(verdicts: Dict[str, Optional[str]]) -> str:
    if not verdicts or any(v is None for v in verdicts.values()):
        return "incomplete"
    return "approve" if all(v == "APPROVE" for v in verdicts.values()) else "changes"
