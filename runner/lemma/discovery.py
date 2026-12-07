"""Which CLIs are installed and signed in, and which models each offers."""
from __future__ import annotations

from typing import Dict, List, Tuple

from lemma.adapters import get_adapter
from lemma.adapters.base import DetectInfo, ModelInfo
from lemma.proc import Supervisor

__all__ = ["DetectInfo", "ModelInfo", "discover"]


def discover(sup: Supervisor, clis=("claude", "codex", "agy")
             ) -> Dict[str, Tuple[DetectInfo, List[ModelInfo]]]:
    out = {}
    for cli in clis:
        try:
            ad = get_adapter(cli)
            info = ad.detect(sup)
            if not (info.installed and info.signed_in):
                continue
            out[cli] = (info, ad.models(sup))
        except Exception:
            continue
    return out
