"""Which CLIs are installed and signed in, and which models each offers."""
from __future__ import annotations

from typing import Dict, List, Tuple

from lemma.adapters import get_adapter
from lemma.adapters.base import DetectInfo, ModelInfo
from lemma.proc import Supervisor

__all__ = ["DetectInfo", "ModelInfo", "discover"]


def discover(sup: Supervisor, clis=("claude", "codex", "agy", "cursor"), include_signed_out: bool = False
             ) -> Dict[str, Tuple[DetectInfo, List[ModelInfo]]]:
    """Installed, signed-in CLIs and their models. include_signed_out also lists installed
    but signed-out CLIs, with no models."""
    out = {}
    for cli in clis:
        try:
            ad = get_adapter(cli)
            info = ad.detect(sup)
            if not info.installed:
                continue
            if not info.signed_in:
                if include_signed_out:
                    out[cli] = (info, [])
                continue
            out[cli] = (info, ad.models(sup))
        except Exception:
            continue
    return out
