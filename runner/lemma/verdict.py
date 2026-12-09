from __future__ import annotations

import re
from typing import Dict, Optional

_VERDICT = re.compile(r"(?P<em>\*{1,3}|_{1,3}|)VERDICT: (?P<decision>APPROVE|CHANGES)(?P=em)")
_EARLIER_VERDICT = re.compile(r"(?:\b|_)verdict[\W_]+(approve|changes)(?=\b|_)", re.IGNORECASE)
_QUOTES = ">`'\"“”‘’"
_WRAPPERS = _QUOTES + "*_ \t"


def parse_verdict(text: str) -> Optional[str]:
    lines = text.rstrip().splitlines()
    final = _VERDICT.fullmatch(lines[-1].strip()) if lines else None
    if not final:
        return None
    decision = final["decision"]
    for line in lines[:-1]:
        # A noncanonical earlier verdict can invalidate, but never grant, approval.
        if any(match[1].upper() != decision for match in _EARLIER_VERDICT.finditer(line)):
            return None
        # Preserve standalone wrapped verdicts (underscores are regex word characters).
        bare = line.strip().strip(_WRAPPERS).removesuffix(".").rstrip(_WRAPPERS)
        earlier = _VERDICT.fullmatch(bare.upper())
        if earlier and (earlier["decision"] != decision or any(q in line for q in _QUOTES)):
            return None
    return decision


def panel_decision(verdicts: Dict[str, Optional[str]]) -> str:
    if not verdicts or any(v is None for v in verdicts.values()):
        return "incomplete"
    return "approve" if all(v == "APPROVE" for v in verdicts.values()) else "changes"
