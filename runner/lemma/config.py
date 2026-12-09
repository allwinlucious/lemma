"""User and repo config: defaults < user < repo, with additive restriction lists."""
from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
from typing import Optional

from lemma.manifest import CLIS, DEFAULT_LIMITS
from lemma.scores import load_weights

EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
RISKS = ("trivial", "routine", "high")
# roles whose slots the lineup picks from pins (fixer reuses the builder's slots; the lead
# is the session's model; the plan reviewer comes from the review-plan call)
PIN_ROLES = ("builder", "test_writer", "reviewer", "blind_reviewer")

DEFAULTS = {
    "merge": "auto",
    "ponytail": True,
    "lead_reviews": False,
    "lead_writes": False,
    "limits": dict(DEFAULT_LIMITS, max_reviewer_effort="high"),
    "efforts": {"trivial": "low", "routine": "medium", "high": "high"},
    "pin": {},
    "quota_stop": {},
    "ban_models": [],
    "ban_families": [],
    "last_resort_clis": [],
    "score_max_age_days": 7,
}


def user_config_path() -> Path:
    root = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(root) / "lemma" / "config.json"


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _str_list(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _validate(raw: dict, src: str, problems: list) -> dict:
    """Return only the valid entries of raw, reporting the rest."""
    out = {}
    roles = {r for r in load_weights() if not r.startswith("_")}
    for key, val in raw.items():
        if key not in DEFAULTS:
            problems.append("%s: unknown key %r" % (src, key))
        elif key == "merge":
            if val in ("auto", "manual"):
                out[key] = val
            else:
                problems.append("%s: merge must be auto or manual" % src)
        elif key in ("ponytail", "lead_reviews", "lead_writes"):
            if isinstance(val, bool):
                out[key] = val
            else:
                problems.append("%s: %s must be true or false" % (src, key))
        elif key == "score_max_age_days":
            if _is_int(val) and val >= 1:
                out[key] = val
            else:
                problems.append("%s: score_max_age_days must be an integer >= 1" % src)
        elif key in ("ban_models", "ban_families", "last_resort_clis"):
            if not _str_list(val):
                problems.append("%s: %s must be a list of strings" % (src, key))
                continue
            out[key] = []
            for name in val:
                if key == "last_resort_clis" and name not in CLIS:
                    problems.append("%s: %s: unknown CLI %r" % (src, key, name))
                else:
                    out[key].append(name)
        elif key == "quota_stop":
            if not isinstance(val, dict):
                problems.append("%s: quota_stop must be an object" % src)
                continue
            out[key] = {}
            for cli, percent in val.items():
                if cli not in CLIS:
                    problems.append("%s: quota_stop: unknown CLI %r" % (src, cli))
                elif type(percent) not in (int, float) or not 1 <= percent <= 100:
                    problems.append("%s: quota_stop.%s must be a number in 1..100" % (src, cli))
                else:
                    out[key][cli] = percent
        elif key == "limits":
            if not isinstance(val, dict):
                problems.append("%s: limits must be an object" % src)
                continue
            lim = {}
            for k, v in val.items():
                if k == "run_repairs":
                    logging.getLogger(__name__).warning("%s: limits.run_repairs is ignored", src)
                elif k == "max_reviewer_effort":
                    if v in EFFORTS:
                        lim[k] = v
                    else:
                        problems.append("%s: limits.%s must be one of %s"
                                        % (src, k, "|".join(EFFORTS)))
                elif k not in DEFAULT_LIMITS:
                    problems.append("%s: unknown limits key %r" % (src, k))
                elif not _is_int(v) or v < (0 if k == "verdict_retries" else 1):
                    problems.append("%s: limits.%s must be an integer >= %d"
                                    % (src, k, 0 if k == "verdict_retries" else 1))
                else:
                    lim[k] = v
            out[key] = lim
        elif key == "efforts":
            if not isinstance(val, dict):
                problems.append("%s: efforts must be an object" % src)
                continue
            eff = {}
            for k, v in val.items():
                if k not in RISKS:
                    problems.append("%s: unknown efforts key %r" % (src, k))
                elif v not in EFFORTS:
                    problems.append("%s: efforts.%s must be one of %s" % (src, k, "|".join(EFFORTS)))
                else:
                    eff[k] = v
            out[key] = eff
        elif key == "pin":
            if not isinstance(val, dict):
                problems.append("%s: pin must be an object" % src)
                continue
            pin = {}
            for k, v in val.items():
                if k not in roles:
                    problems.append("%s: pin role %r is not a known role" % (src, k))
                elif k not in PIN_ROLES:
                    problems.append("%s: pin role %r is not used by the lineup (pins apply to %s)"
                                    % (src, k, ", ".join(PIN_ROLES)))
                elif not _str_list(v):
                    problems.append("%s: pin.%s must be a list of model ids" % (src, k))
                else:
                    pin[k] = v
            out[key] = pin
    return out


def _read(path: Optional[Path], problems: list) -> dict:
    if path is None:
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError) as e:
        problems.append("%s: cannot read (%s)" % (path, e))
        return {}
    try:
        data = json.loads(text)
    except ValueError as e:
        problems.append("%s: invalid JSON (%s)" % (path, e))
        return {}
    if not isinstance(data, dict):
        problems.append("%s: top level must be an object" % path)
        return {}
    return _validate(data, str(path), problems)


def load_config(repo: Optional[Path], user_path: Optional[Path] = None):
    problems: list = []
    cfg = copy.deepcopy(DEFAULTS)
    upath = user_path if user_path is not None else user_config_path()
    rpath = Path(repo) / ".lemma" / "config.json" if repo is not None else None
    for layer in (_read(upath, problems), _read(rpath, problems)):
        for k, v in layer.items():
            if isinstance(cfg[k], dict):
                cfg[k].update(v)
            elif isinstance(cfg[k], list):
                cfg[k] = list(dict.fromkeys(cfg[k] + v))
            else:
                cfg[k] = v
    return cfg, problems
