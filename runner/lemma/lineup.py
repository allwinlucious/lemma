"""Lineup proposer: which CLI + model + effort fills every slot, with ordered fallbacks.

Picking order (spec section 9): enforce family independence and put last-resort CLIs
behind other eligible candidates. Rank by score (LiveBench role score or name-pattern
tier), then quota left, the CLI with the fewest slots so far, and CLI name and model id.
Effort is sized to the task's risk.
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional

from lemma.adapters.base import ModelInfo
from lemma.config import EFFORTS, RISKS
from lemma.quota import CREDIT_DENIAL, group_for, stop_note
from lemma.scores import load_weights, normalize, resolve, role_score

PANELS = {"trivial": ["requirements_logic"],
          "routine": ["requirements_logic", "tests_ci"],
          "high": ["requirements_logic", "regression", "robustness_blind", "security",
                   "tests_ci"]}
FALLBACKS = 2
SINGLE_FAMILY_NOTE = "one family does all writing (tests and code)"
_CURSOR_BARE_EFFORT = "medium"


class LineupError(Exception):
    def __init__(self, message, notes=()):
        super().__init__(message)
        self.notes = list(notes)


def panel_for(task: dict) -> List[str]:
    panel = list(PANELS[task["risk"]])
    if task.get("performance") is True:
        panel.append("performance")
    return panel


def _reviewer_role(persona: str) -> str:
    return "blind_reviewer" if persona == "robustness_blind" else "reviewer"


def clamp_effort(target: str, efforts: List[str]) -> str:
    """The target if supported, else the nearest lower supported effort, else the nearest higher."""
    known = [e for e in efforts if e in EFFORTS]
    if not known or target in known:
        return target
    t = EFFORTS.index(target)
    lower = [e for e in known if EFFORTS.index(e) < t]
    if lower:
        return max(lower, key=EFFORTS.index)
    return min(known, key=EFFORTS.index)


def step_up_effort(builder_effort: str, target: str, efforts: List[str]) -> str:
    """The model's next supported effort above the builder's; else its clamped target effort."""
    b = EFFORTS.index(builder_effort) if builder_effort in EFFORTS else -1
    higher = [e for e in efforts if e in EFFORTS and EFFORTS.index(e) > b]
    if higher:
        return min(higher, key=EFFORTS.index)
    return clamp_effort(target, efforts)


def _review_efforts(m: ModelInfo) -> List[str]:
    offered = m.efforts
    if m.has_bare and offered and _CURSOR_BARE_EFFORT not in offered:
        offered = [*offered, _CURSOR_BARE_EFFORT]
    return offered


class _Proposer:
    def __init__(self, available, scores, config, can_enforce, quota, lead_cli):
        self.scores = scores
        self.config = config
        self.can_enforce = can_enforce
        self.lead_cli = lead_cli
        self.notes: List[str] = []
        self.load: Dict[str, int] = {}
        self._score_cache: Dict[tuple, float] = {}
        self.quota = quota or {}
        self.last_resort_clis = set(config.get("last_resort_clis") or [])
        for cli, readings in sorted(self.quota.items()):
            if "error" in readings:
                self.note("quota %s: %s" % (cli, readings["error"]))
            elif not readings:
                self.note("quota %s: unknown" % cli)
            else:
                for group, reading in sorted(readings.items()):
                    reset = reading.get("resets_at")
                    reset_note = "" if reset is None else ", resets at %s" % reset
                    self.note("quota %s / %s: %g%% left (%s%s)"
                              % (cli, group, reading["left"], reading.get("window", "?"),
                                 reset_note))
        weights = load_weights()
        self.tier_scores = weights["_tier_scores"]
        banned_models = set(config.get("ban_models") or [])
        banned_fams = set(config.get("ban_families") or [])
        claude_error = self.quota.get("claude", {}).get("error", "")
        usable = []
        for m in sorted(available, key=lambda m: (m.cli, m.id)):
            stopped = stop_note(m.cli, self.quota.get(m.cli, {}),
                                config.get("quota_stop", {}))
            if stopped:
                self.note(stopped)
            elif m.cli == "claude" and CREDIT_DENIAL in claude_error.lower():
                self.note("%s (%s): unusable, %s" % (m.id, m.cli, CREDIT_DENIAL))
            elif not m.family:
                self.note("%s (%s): unknown family, not used" % (m.id, m.cli))
            elif m.id in banned_models or m.base in banned_models:
                self.note("%s (%s): banned model, not used" % (m.id, m.cli))
            elif m.family in banned_fams:
                self.note("%s (%s): banned family %s, not used" % (m.id, m.cli, m.family))
            else:
                usable.append(m)
        self.models = usable
        self._rows = {(m.cli, m.id): resolve(scores, m) for m in usable}
        self._shared_tiers = {}
        for m in usable:
            identity = self.identity(m)
            previous = self._shared_tiers.get(identity)
            self._shared_tiers[identity] = max(
                (previous, m.tier), key=lambda tier: (self.tier_score(tier), tier is not None))
        # degraded when at most one family can fill the edit roles (builder, test writer):
        # then the test writer cannot be independent of the builder. Reviewers still prefer
        # another family when one is available (pick's avoid).
        editors = {m.family for m in usable
                   if can_enforce(m.cli, "builder") and can_enforce(m.cli, "test_writer")}
        self.degraded = len(editors) <= 1
        if self.degraded:
            self.note(SINGLE_FAMILY_NOTE)

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def identity(self, m: ModelInfo) -> str:
        return self._rows[m.cli, m.id] or normalize(m.base or m.id)

    def tier_score(self, tier: Optional[str]) -> float:
        return float(self.tier_scores.get(tier or "", min(self.tier_scores.values())))

    def left(self, m: ModelInfo) -> float:
        group = group_for(m.cli, m.id)
        return self.quota.get(m.cli, {}).get(group, {}).get("left", 50)

    def score(self, m: ModelInfo, role: str) -> float:
        key = (m.cli, m.id, role)
        if key not in self._score_cache:
            name = self._rows[m.cli, m.id]
            s = role_score(self.scores, name, role) if name else None
            if s is None:
                tier = self._shared_tiers.get(self.identity(m), m.tier)
                s = self.tier_score(tier)
                self.note("%s (%s): unscored, using tier %s (%g)"
                          % (m.id, m.cli, tier or "unknown", s))
            self._score_cache[key] = s
        return self._score_cache[key]

    def pick(self, role: str, ok: Callable[[ModelInfo], bool], effort: Callable[[ModelInfo], str],
             label: str, same_family: bool = False, spread: Optional[set] = None,
             avoid: Optional[str] = None) -> List[dict]:
        """Primary + up to FALLBACKS slots, plus an eligible last resort; every slot passes ok.
        same_family keeps fallbacks in the primary's family (so reviewers stay independent).
        spread: families already used by earlier primaries of this panel; the primary
        (unless pinned) prefers a family not in it. Fallbacks keep the score order.
        avoid: when degraded (ok accepts every family), slots of this family go last."""
        cands = [m for m in self.models if self.can_enforce(m.cli, role)]
        cap = self.config.get("limits", {}).get("max_reviewer_effort", "high")
        if role in ("reviewer", "blind_reviewer"):
            cands = [m for m in cands if not _review_efforts(m) or any(
                e in EFFORTS and EFFORTS.index(e) <= EFFORTS.index(cap)
                for e in _review_efforts(m))]
        if (self.lead_cli and role in ("builder", "test_writer", "fixer")
                and not self.config.get("lead_writes", False)):
            others = [m for m in cands if m.cli != self.lead_cli]
            if any(ok(m) for m in others):
                cands = others
            elif any(ok(m) and m.cli == self.lead_cli for m in cands):
                self.note("lead CLI used as writer: no other CLI can write")
        if (self.lead_cli and role in ("reviewer", "blind_reviewer", "plan_reviewer")
                and not self.config.get("lead_reviews", False)):
            lead_cands = [m for m in cands if m.cli == self.lead_cli]
            cands = [m for m in cands if m.cli != self.lead_cli]
            if any(ok(m) for m in lead_cands) and not any(ok(m) for m in cands):
                raise LineupError("%s: no eligible model for the %s role; the lead's CLI (%s) "
                                  "is reserved for the orchestrator"
                                  % (label, role, self.lead_cli), self.notes)
        if not cands:
            raise LineupError("%s: no available model's CLI can enforce the %s role"
                              % (label, role), self.notes)

        def rank(m):
            return (-self.score(m, role), -self.left(m), self.load.get(m.cli, 0), m.cli, m.id)

        cands.sort(key=rank)
        pinned = []
        pin_efforts = {}
        for pid in (self.config.get("pin") or {}).get(role, []):
            hits = [m for m in cands if pid in (m.id, m.base)]
            pin_effort = None
            if not hits and role in ("reviewer", "blind_reviewer"):
                base, _, suffix = pid.rpartition("-")
                if suffix in EFFORTS:
                    hits = [m for m in cands if base in (m.id, m.base)]
                    pin_effort = suffix
            if not hits:
                self.note("pin %s for %s: not available, ignored" % (pid, role))
            for m in hits:
                if ok(m):
                    if m not in pinned:
                        pinned.append(m)
                        if pin_effort:
                            pin_efforts[m.cli, m.id] = pin_effort
                else:
                    self.note("pin %s for %s (%s): breaks family independence, ignored"
                              % (pid, role, label))
        chosen = pinned + [m for m in cands if m not in pinned and ok(m)]
        if not chosen:
            raise LineupError("%s: no model keeps family independence for the %s role"
                              % (label, role), self.notes)
        if spread and not pinned:
            fresh = [m for m in chosen if m.family not in spread]
            if fresh:
                preferred = min(fresh, key=lambda m: m.cli in self.last_resort_clis)
                if (preferred.cli not in self.last_resort_clis
                        or all(m.cli in self.last_resort_clis for m in chosen)):
                    chosen.remove(preferred)
                    chosen.insert(0, preferred)
        if self.degraded and avoid is not None:
            chosen.sort(key=lambda m: m.family == avoid)  # stable: score order otherwise
        chosen.sort(key=lambda m: m.cli in self.last_resort_clis)
        if same_family and not self.degraded:
            chosen = [m for m in chosen if m.family == chosen[0].family]
        regular = [m for m in chosen if m.cli not in self.last_resort_clis]
        last_resort = [m for m in chosen if m.cli in self.last_resort_clis]
        chosen = (regular[:1 + FALLBACKS] + last_resort[:1] if regular
                  else chosen[:1 + FALLBACKS])
        if chosen[0].cli in self.last_resort_clis:
            self.note("%s used as last resort for %s" % (chosen[0].cli, role))
        self.load[chosen[0].cli] = self.load.get(chosen[0].cli, 0) + 1
        slots = []
        for m in chosen:
            slot = {"cli": m.cli, "model": m.id, "effort": effort(m), "family": m.family,
                    "efforts": list(m.efforts)}
            if role in ("reviewer", "blind_reviewer"):
                offered = _review_efforts(m)
                requested = pin_efforts.get((m.cli, m.id))
                if requested:
                    slot["effort"] = clamp_effort(requested, offered)
                    if EFFORTS.index(requested) > EFFORTS.index(cap):
                        self.note("%s: pinned effort %s lowered to cap %s"
                                  % (label, requested, cap))
                if EFFORTS.index(slot["effort"]) > EFFORTS.index(cap):
                    slot["effort"] = clamp_effort(cap, offered)
            if m.cli in ("agy", "cursor") and (
                    not m.efforts or (m.has_bare and slot["effort"] == _CURSOR_BARE_EFFORT
                                     and _CURSOR_BARE_EFFORT not in m.efforts)):
                # Preserve the offered ID independently of the slot's effort metadata.
                slot["bare_model"] = m.id
            slots.append(slot)
        return slots

    def other_family(self, family: str) -> Callable[[ModelInfo], bool]:
        if self.degraded:
            return lambda m: True
        return lambda m: m.family != family


def propose(tasks: List[dict], lead: dict, available: List[ModelInfo], scores: dict,
            config: dict, can_enforce: Callable[[str, str], bool],
            quota: Optional[dict] = None) -> dict:
    p = _Proposer(available, scores, config, can_enforce, quota, lead.get("cli"))
    if not p.models:
        raise LineupError("no usable model available", p.notes)
    efforts = config["efforts"]
    lineup: dict = {}
    panels: Dict[str, List[str]] = {}
    for t in tasks:
        tid, risk = t["id"], t.get("risk")
        if risk not in RISKS:
            raise LineupError("task %s: risk must be one of %s" % (tid, "|".join(RISKS)))
        target = efforts[risk]
        cap = config.get("limits", {}).get("max_reviewer_effort", "high")
        if EFFORTS.index(target) > EFFORTS.index(cap):
            p.note("task %s: reviewer effort override %s lowered to cap %s" % (tid, target, cap))

        def clamped(m, target=target):
            return clamp_effort(target, m.efforts)

        builder = p.pick("builder", lambda m: True, clamped, "lineup.%s.builder" % tid,
                         same_family=True)
        bfam, beff = builder[0]["family"], builder[0]["effort"]
        indep = p.other_family(bfam)
        writer = p.pick("test_writer", indep, clamped, "lineup.%s.test_writer" % tid,
                        avoid=bfam)

        def stepped(m, target=target, beff=beff):
            return step_up_effort(beff, target, _review_efforts(m))

        panels[tid] = panel_for(t)
        reviewers = {}
        used: set = set()
        for persona in panels[tid]:
            reviewers[persona] = p.pick(_reviewer_role(persona), indep, stepped,
                                        "lineup.%s.reviewers.%s" % (tid, persona), spread=used,
                                        avoid=bfam)
            used.add(reviewers[persona][0]["family"])
        lineup[tid] = {"test_writer": writer, "builder": builder, "reviewers": reviewers}
    top = max((RISKS.index(t["risk"]) for t in tasks), default=RISKS.index("routine"))
    final_target = efforts[RISKS[top]]
    lineup["_final"] = {"test_writer": p.pick(
        "test_writer", p.other_family(lead["family"]),
        lambda m: clamp_effort(final_target, m.efforts), "lineup._final.test_writer",
        avoid=lead["family"])}
    return {"lineup": lineup, "panels": panels, "degraded": p.degraded, "notes": p.notes}
