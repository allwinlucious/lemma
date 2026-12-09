import copy
import json
import re

import pytest

from lemma import config as config_mod, lineup, manifest
from lemma.adapters.base import ModelInfo
from lemma.config import DEFAULTS

ALL = ["low", "medium", "high", "xhigh", "max"]
LEAD = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}


def model(mid, cli, family, tier="strong", efforts=ALL, base=None):
    return ModelInfo(mid, cli, family, tier, base or mid, list(efforts))


def row(v):
    return {"long_agentic": v, "coding": v, "reasoning": v}


SCORES = {"models": {"gpt-6.2-astra": row(90), "claude-opus-5.5": row(80),
                     "gemini-4-neon": row(70), "gpt-6.2-sol": row(60)}}

AVAIL = [model("gpt-6.2-astra", "codex", "gpt"),
         model("gpt-6.2-sol", "codex", "gpt", "mid"),
         model("claude-opus-5-5", "claude", "claude"),
         model("gemini-4-neon", "agy", "gemini")]


def cfg(**kw):
    c = copy.deepcopy(DEFAULTS)
    c.update(kw)
    return c


def yes(cli, role):
    return True


def task(tid="T1", risk="routine", **kw):
    return dict({"id": tid, "risk": risk}, **kw)


def slots_of(entry):
    yield from entry["test_writer"]
    for s in entry["reviewers"].values():
        yield from s


def test_reviewers_and_test_writer_differ_from_builder_family():
    r = lineup.propose([task(risk="high")], LEAD, AVAIL, SCORES, cfg(), yes)
    e = r["lineup"]["T1"]
    assert e["builder"][0]["model"] == "gpt-6.2-astra"
    assert all(s["family"] != "gpt" for s in slots_of(e))
    assert all(s["family"] != "claude" for s in r["lineup"]["_final"]["test_writer"])
    assert r["degraded"] is False


def test_effort_follows_risk_and_reviewers_one_step_up():
    avail = [model("gpt-6.2-astra", "codex", "gpt", efforts=["low", "medium", "high"]),
             model("claude-opus-5-5", "claude", "claude", efforts=ALL),
             model("gemini-4-neon", "agy", "gemini", efforts=["medium", "high"])]
    uncapped = dict(DEFAULTS["limits"], max_reviewer_effort="xhigh")
    for risk, b, rev_claude in (("trivial", "low", "medium"), ("routine", "medium", "high"),
                                ("high", "high", "xhigh")):
        r = lineup.propose([task(risk=risk)], LEAD, avail, SCORES,
                           cfg(lead_reviews=True, limits=uncapped), yes)
        e = r["lineup"]["T1"]
        assert e["builder"][0]["effort"] == b
        assert e["reviewers"]["requirements_logic"][0]["effort"] == rev_claude
    # gemini supports no step above high: keeps its clamped effort
    r = lineup.propose([task(risk="high")], LEAD, avail[::2], SCORES,
                       cfg(lead_reviews=True), yes)
    assert r["lineup"]["T1"]["reviewers"]["requirements_logic"][0]["effort"] == "high"
    # trivial wants low; gemini has no low: nearest higher (and one step up from builder's low)
    r = lineup.propose([task(risk="trivial")], LEAD, avail[::2], SCORES,
                       cfg(lead_reviews=True), yes)
    assert r["lineup"]["T1"]["test_writer"][0]["effort"] == "medium"
    # config overrides the risk effort
    r = lineup.propose([task(risk="routine")], LEAD, avail, SCORES,
                       cfg(lead_reviews=True,
                           efforts={"trivial": "low", "routine": "high", "high": "high"}), yes)
    assert r["lineup"]["T1"]["builder"][0]["effort"] == "high"


@pytest.mark.parametrize("quota", [None, {
    "agy": {"Claude and GPT models": {"left": 65, "window": "7d", "resets_at": 1797069600}},
    "claude": {"all": {"left": 65, "window": "5h", "resets_at": 1796685600}},
}], ids=["no-quota", "equal-quota"])
def test_ties_balance_across_clis(quota):
    # R14: equal score and quota fall through to load, then the CLI name.
    avail = [model("gpt-6.2-astra", "codex", "gpt"),
             model("claude-opus-5-5", "claude", "claude"),
             model("claude-opus-5-5", "agy", "claude")]
    kwargs = {} if quota is None else {"quota": quota}
    r = lineup.propose([task()], LEAD, avail, SCORES, cfg(lead_reviews=True), yes, **kwargs)
    e = r["lineup"]["T1"]
    clis = [e["test_writer"][0]["cli"], e["reviewers"]["requirements_logic"][0]["cli"],
            e["reviewers"]["tests_ci"][0]["cli"]]
    assert clis == ["agy", "claude", "agy"]
    # the same inputs in another order give the same lineup
    assert lineup.propose([task()], LEAD, avail[::-1], SCORES,
                          cfg(lead_reviews=True), yes, **kwargs) == r


def test_fallbacks_keep_independence():
    avail = AVAIL + [model("claude-sonnet-5", "claude", "claude", "mid"),
                     model("gemini-4-hydrogen", "agy", "gemini", "mid"),
                     model("claude-haiku-5", "agy", "claude", "fast"),
                     model("gpt-6.2-luna", "codex", "gpt", "fast")]
    r = lineup.propose([task(risk="high")], LEAD, avail, SCORES, cfg(), yes)
    e = r["lineup"]["T1"]
    assert all(len(v) == 3 for v in [e["builder"], e["test_writer"]] + list(e["reviewers"].values()))
    assert all(s["family"] == "gpt" for s in e["builder"])
    assert all(s["family"] != "gpt" for s in slots_of(e))
    for v in [e["builder"], e["test_writer"]] + list(e["reviewers"].values()):
        assert len({(s["cli"], s["model"]) for s in v}) == len(v)
    assert all(s["family"] != "claude" for s in r["lineup"]["_final"]["test_writer"])


def test_unscored_model_uses_pattern_tier_and_is_flagged():
    avail = AVAIL + [model("gemini-9-argon", "agy", "gemini", "strong")]
    r = lineup.propose([task()], LEAD, avail, SCORES, cfg(lead_writes=True), yes)
    # tier strong -> 70 beats nothing scored higher than 80, so claude stays first
    assert r["lineup"]["T1"]["test_writer"][0]["model"] == "claude-opus-5-5"
    assert any("gemini-9-argon" in n and "unscored" in n for n in r["notes"])
    # with no scores at all the tier decides: strong (70) beats mid (55)
    r = lineup.propose([task()], LEAD, AVAIL[:3], {"models": {}}, cfg(lead_writes=True), yes)
    assert r["lineup"]["T1"]["builder"][0]["model"] == "claude-opus-5-5"
    assert [s["model"] for s in r["lineup"]["T1"]["test_writer"]] == ["gpt-6.2-astra",
                                                                      "gpt-6.2-sol"]


def test_single_family_is_degraded_and_flagged():
    avail = [model("claude-opus-5-5", "claude", "claude"),
             model("claude-sonnet-5", "claude", "claude", "mid")]
    r = lineup.propose([task()], LEAD, avail, SCORES, cfg(lead_reviews=True), yes)
    assert r["degraded"] is True
    assert "one family does all writing (tests and code)" in r["notes"]
    assert r["lineup"]["T1"]["test_writer"][0]["family"] == "claude"


def test_banned_and_unenforceable_models_never_used():
    avail = AVAIL + [model("mystery-1", "agy", None, None),
                     model("claude-sonnet-5", "claude", "claude", "mid")]

    def enforce(cli, role):
        return not (cli == "agy" and role in ("reviewer", "blind_reviewer"))

    r = lineup.propose([task(risk="high")], LEAD, avail, SCORES,
                       cfg(ban_models=["gpt-6.2-astra"], ban_families=["claude"]), enforce)
    e = r["lineup"]["T1"]
    used = [(s["cli"], s["model"]) for s in e["builder"]] + [(s["cli"], s["model"]) for s in slots_of(e)]
    assert ("codex", "gpt-6.2-astra") not in used
    assert all(m != "mystery-1" for _, m in used)
    assert all(s["family"] != "claude" for s in list(slots_of(e)) + e["builder"])
    assert all(s["cli"] != "agy" for v in e["reviewers"].values() for s in v)
    assert any("mystery-1" in n and "unknown family" in n for n in r["notes"])


def test_high_risk_gets_full_panel():
    tasks = [task("T1", "high"), task("T2", "routine"), task("T3", "trivial"),
             task("T4", "routine", performance=True)]
    r = lineup.propose(tasks, LEAD, AVAIL, SCORES, cfg(), yes)
    assert r["panels"]["T1"] == ["requirements_logic", "regression", "robustness_blind",
                                 "security", "tests_ci"]
    assert r["panels"]["T2"] == ["requirements_logic", "tests_ci"]
    assert r["panels"]["T3"] == ["requirements_logic"]
    assert r["panels"]["T4"] == ["requirements_logic", "tests_ci", "performance"]
    assert sorted(r["lineup"]["T1"]["reviewers"]) == sorted(r["panels"]["T1"])
    assert lineup.PANELS["high"] == ["requirements_logic", "regression", "robustness_blind",
                                     "security", "tests_ci"]


def test_pin_puts_model_first_when_independent():
    pin = {"reviewer": ["gemini-4-neon", "gpt-6.2-sol"], "builder": ["claude-opus-5-5"]}
    r = lineup.propose([task()], LEAD, AVAIL, SCORES, cfg(lead_writes=True, pin=pin), yes)
    e = r["lineup"]["T1"]
    assert e["builder"][0]["model"] == "claude-opus-5-5"
    assert e["reviewers"]["tests_ci"][0]["model"] == "gemini-4-neon"
    pin = {"reviewer": ["gpt-6.2-sol"]}
    r = lineup.propose([task()], LEAD, AVAIL, SCORES, cfg(pin=pin), yes)
    assert all(s["family"] != "gpt" for s in r["lineup"]["T1"]["reviewers"]["tests_ci"])
    assert any("gpt-6.2-sol" in n and "pin" in n for n in r["notes"])


def _manifest(make_manifest, r, tasks):
    full = [dict(t, title=t["id"], depends_on=[], requirements=["R1"], brief="b",
                 test_spec="s", panel=r["panels"][t["id"]]) for t in tasks]
    return make_manifest(tasks=full, lineup=r["lineup"], lead=LEAD, degraded=r["degraded"])


def test_result_validates_as_manifest(make_manifest):
    tasks = [task("T1", "high"), task("T2", "trivial", performance=True)]
    r = lineup.propose(tasks, LEAD, AVAIL, SCORES, cfg(lead_reviews=True), yes)
    assert manifest.validate(_manifest(make_manifest, r, tasks)) == []
    solo = [model("claude-opus-5-5", "claude", "claude")]
    r = lineup.propose(tasks, LEAD, solo, SCORES, cfg(lead_reviews=True), yes)
    assert manifest.validate(_manifest(make_manifest, r, tasks)) == []


def test_reviewers_spread_across_families():
    r = lineup.propose([task(risk="high")], LEAD, AVAIL, SCORES, cfg(), yes)
    fams = {v[0]["family"] for v in r["lineup"]["T1"]["reviewers"].values()}
    assert fams == {"gemini"}

    avail = [AVAIL[0], AVAIL[3], model("claude-opus-5-5", "agy", "claude")]
    r = lineup.propose([task(risk="high")], LEAD, avail, SCORES, cfg(), yes)
    fams = {v[0]["family"] for v in r["lineup"]["T1"]["reviewers"].values()}
    assert fams == {"claude", "gemini"}

    two = [m for m in AVAIL if m.family != "gemini"]
    with pytest.raises(lineup.LineupError, match="requirements_logic.*orchestrator"):
        lineup.propose([task(risk="high")], LEAD, two, SCORES, cfg(), yes)


def test_banned_models_and_families_are_noted():
    r = lineup.propose([task()], LEAD, AVAIL, SCORES,
                       cfg(lead_reviews=True, ban_models=["gpt-6.2-sol"],
                           ban_families=["gemini"]), yes)
    assert any("gpt-6.2-sol" in n and "banned" in n for n in r["notes"])
    assert any("gemini-4-neon" in n and "banned" in n for n in r["notes"])


def _real_can_enforce(cli, role):
    from lemma.adapters import get_adapter
    return get_adapter(cli).can_enforce(role)


def test_real_agy_never_fills_edit_slots():
    # agy 1.5.25 cannot keep edits inside the worktree (worktree_edits False); its argv for
    # edit roles is kept for re-enabling once a later agy can.
    r = lineup.propose([task(risk="high")], LEAD, AVAIL, SCORES, cfg(), _real_can_enforce)
    for key, e in r["lineup"].items():
        edit = list(e["test_writer"]) + list(e.get("builder", []))
        assert all(s["cli"] != "agy" for s in edit), key
    assert any(s["cli"] == "agy" for s in slots_of(r["lineup"]["T1"]))  # still reviews


def test_one_family_can_edit_is_degraded_with_cross_family_reviewers():
    avail = [model("claude-opus-5-5", "claude", "claude"),
             model("gemini-4-neon", "agy", "gemini")]
    r = lineup.propose([task(risk="routine")], LEAD, avail, SCORES, cfg(), _real_can_enforce)
    e = r["lineup"]["T1"]
    assert r["degraded"] is True and lineup.SINGLE_FAMILY_NOTE in r["notes"]
    assert e["builder"][0]["cli"] == "claude" and e["test_writer"][0]["cli"] == "claude"
    assert all(s[0]["family"] == "gemini" for s in e["reviewers"].values())
    assert r["lineup"]["_final"]["test_writer"][0]["cli"] == "claude"


def _review_quota(claude_left, agy_left):
    readings = {"agy": {"Claude and GPT models": {
        "left": agy_left, "window": "7d", "resets_at": 1797069600,
    }}}
    if claude_left is not None:
        readings["claude"] = {"all": {"left": claude_left, "window": "5h",
                                      "resets_at": 1796685600}}
    return readings


@pytest.mark.parametrize("claude_left,agy_left,preferred", [(20, 90, "agy"), (90, 20, "claude")])
@pytest.mark.parametrize("scored", [True, False], ids=["livebench-row", "normalized-base"])
def test_same_model_prefers_cli_with_more_quota(claude_left, agy_left, preferred, scored):
    # R13: a shared LiveBench row or normalized unscored base uses quota to break ties.
    agy_id = "claude-opus-5-5" if scored else "claude-opus-5.5"
    avail = [AVAIL[0], AVAIL[2], model(agy_id, "agy", "claude")]
    scores = SCORES if scored else {"models": {"gpt-6.2-astra": row(90)}}
    result = lineup.propose([task()], LEAD, avail, scores, cfg(lead_reviews=True),
                            _real_can_enforce,
                            quota=_review_quota(claude_left, agy_left))
    reviewer = result["lineup"]["T1"]["reviewers"]["requirements_logic"][0]
    assert reviewer["cli"] == preferred
    assert reviewer["model"] == (agy_id if preferred == "agy" else "claude-opus-5-5")


@pytest.mark.parametrize("agy_left,preferred", [(49, "claude"), (51, "agy")])
def test_unknown_quota_counts_as_half(agy_left, preferred):
    # R13: known quota just below and above 50% brackets an unknown reading.
    avail = [AVAIL[0], AVAIL[2], model("claude-opus-5-5", "agy", "claude")]
    result = lineup.propose([task()], LEAD, avail, SCORES, cfg(lead_reviews=True),
                            _real_can_enforce,
                            quota=_review_quota(None, agy_left))
    assert result["lineup"]["T1"]["reviewers"]["requirements_logic"][0]["cli"] == preferred


def test_quota_does_not_override_score():
    # R13: LiveBench score ranks distinct models ahead of available quota.
    avail = [AVAIL[0], AVAIL[2], model("claude-sonnet-5-5", "agy", "claude")]
    scores = {"models": {**SCORES["models"], "claude-sonnet-5.5": row(79)}}
    result = lineup.propose([task()], LEAD, avail, scores, cfg(lead_reviews=True),
                            _real_can_enforce,
                            quota=_review_quota(1, 100))
    reviewer = result["lineup"]["T1"]["reviewers"]["requirements_logic"][0]
    assert (reviewer["cli"], reviewer["model"]) == ("claude", "claude-opus-5-5")


# --- last-resort CLIs (R3) ---

GROK = model("grok-5", "cursor", "grok")
GROK_SCORES = {"models": {**SCORES["models"], "grok-5": row(95)}}


def _ids(slots):
    return [(s["cli"], s["model"]) for s in slots]


@pytest.mark.parametrize("extra_cursor", [False, True], ids=["one-cursor", "two-cursors"])
def test_last_resort_appended_after_cap(extra_cursor):
    # R1: keep the full regular budget, then exactly the highest-ranked last resort.
    regular = [model("review-%s" % i, "agy", "gemini") for i in range(4)]
    scores = {"models": {**GROK_SCORES["models"],
                         **{m.id: row(80 - i) for i, m in enumerate(regular)}}}
    avail = [AVAIL[0], *regular, GROK]
    if extra_cursor:
        avail.append(model("cursor-alternative", "cursor", "grok", "mid"))
    result = lineup.propose([task()], LEAD, avail, scores, cfg(last_resort_clis=["cursor"]), yes)
    slots = result["lineup"]["T1"]["reviewers"]["requirements_logic"]
    assert _ids(slots) == [(m.cli, m.id) for m in regular[:1 + lineup.FALLBACKS]] + [
        (GROK.cli, GROK.id)]


def test_last_resort_respects_family_rules():
    # R1: builder fallbacks share the primary's family, reviewers stay independent.
    cursor_author = model("cursor-author", "cursor", "gpt")
    avail = [AVAIL[0], AVAIL[3], cursor_author, GROK]
    result = lineup.propose([task()], LEAD, avail, GROK_SCORES, cfg(last_resort_clis=["cursor"]), yes)
    entry = result["lineup"]["T1"]
    assert _ids(entry["builder"]) == [(AVAIL[0].cli, AVAIL[0].id), ("cursor", cursor_author.id)]
    for slots in entry["reviewers"].values():
        assert _ids(slots) == [(AVAIL[3].cli, AVAIL[3].id), ("cursor", GROK.id)]


def test_only_last_resort_unchanged():
    # R1: preserve the ranked primary and fallbacks when every eligible reviewer is on Cursor.
    alternatives = [model("cursor-%s" % i, "cursor", "grok") for i in range(4)]
    scores = {"models": {**SCORES["models"],
                         **{m.id: row(80 - i) for i, m in enumerate(alternatives)}}}
    result = lineup.propose([task()], LEAD, [AVAIL[0], *alternatives], scores,
                            cfg(last_resort_clis=["cursor"]), yes)
    slots = result["lineup"]["T1"]["reviewers"]["requirements_logic"]
    assert _ids(slots) == [(m.cli, m.id) for m in alternatives[:1 + lineup.FALLBACKS]]
    assert "cursor used as last resort for reviewer" in result["notes"]


def test_only_last_resort_still_spreads_reviewer_primaries():
    cursor_gemini = model("cursor-gemini", "cursor", "gemini")
    cursor_claude = model("cursor-claude", "cursor", "claude")
    scores = {"models": {**SCORES["models"],
                         cursor_gemini.id: row(90), cursor_claude.id: row(40)}}
    result = lineup.propose(
        [task()], LEAD, [AVAIL[0], cursor_gemini, cursor_claude], scores,
        cfg(last_resort_clis=["cursor"]), yes)

    reviewers = result["lineup"]["T1"]["reviewers"]
    assert [reviewers[persona][0]["model"]
            for persona in ("requirements_logic", "tests_ci")] == [
                cursor_gemini.id, cursor_claude.id]


def test_reviewers_never_on_lead_cli():
    # R2: these regular and blind reviewer lists also supply the ranked plan review candidates.
    # A Claude-family model hosted by agy remains eligible.
    agy = model("claude-opus-5-5", "agy", "claude")
    avail = [AVAIL[0], AVAIL[2], agy, GROK]
    result = lineup.propose([task(risk="high")], LEAD, avail, GROK_SCORES,
                            cfg(last_resort_clis=["cursor"]), _real_can_enforce)
    entry = result["lineup"]["T1"]
    assert entry["builder"][0]["cli"] == "codex"
    for persona, slots in entry["reviewers"].items():
        assert _ids(slots) == [(agy.cli, agy.id), (GROK.cli, GROK.id)], persona


def test_no_reviewer_without_lead_cli_raises():
    # R2: the only independent reviewer is on the orchestrator's CLI.
    with pytest.raises(lineup.LineupError) as error:
        lineup.propose([task()], LEAD, [AVAIL[0], AVAIL[2]], SCORES, cfg(), yes)
    message = str(error.value).lower()
    assert "requirements_logic" in message and "orchestrator" in message


def test_lead_reviews_opt_in():
    # R2: the explicit opt-in permits lead CLI review for every persona, including blind.
    result = lineup.propose([task(risk="high")], LEAD, [AVAIL[0], AVAIL[2]], SCORES,
                            cfg(lead_reviews=True), yes)
    for slots in result["lineup"]["T1"]["reviewers"].values():
        assert _ids(slots) == [(AVAIL[2].cli, AVAIL[2].id)]


def test_last_resort_cli_never_first_when_alternative():
    # R3: cursor grok scores highest for a reviewer, but gemini is available. gpt and gemini
    # can both edit (not degraded), so the high-risk panel's family spread would otherwise
    # lead later personas with grok.
    def enforce(cli, role):
        return _real_can_enforce(cli, role) if cli == "cursor" else True

    avail = [AVAIL[0], AVAIL[3], GROK]
    plain = lineup.propose([task(risk="high")], LEAD, avail, GROK_SCORES,
                           cfg(pin={"builder": ["gpt-6.2-astra"]}), enforce)
    assert plain["lineup"]["T1"]["reviewers"]["requirements_logic"][0]["cli"] == "cursor"
    r = lineup.propose([task(risk="high")], LEAD, avail, GROK_SCORES,
                       cfg(last_resort_clis=["cursor"]), enforce)
    assert r["degraded"] is False
    assert r["lineup"]["T1"]["builder"][0]["model"] == "gpt-6.2-astra"
    for persona, slots in r["lineup"]["T1"]["reviewers"].items():
        assert _ids(slots) == [("agy", "gemini-4-neon"), ("cursor", "grok-5")], persona
    assert not any("used as last resort" in n for n in r["notes"])


@pytest.mark.parametrize("pin", [{}, {role: ["gpt-6.2-astra"] for role in
                                      ("builder", "test_writer", "reviewer", "blind_reviewer")}],
                         ids=["by-score", "pinned"])
def test_last_resort_slots_follow_all_others_in_every_role(pin):
    # R3: every role's list, including _final; neither score nor a pin puts it first.
    avail = [AVAIL[0], AVAIL[2], AVAIL[3]]
    r = lineup.propose([task(risk="high")], LEAD, avail, SCORES,
                       cfg(lead_writes=True, last_resort_clis=["codex"], pin=pin), yes)
    e = r["lineup"]["T1"]
    lists = [e["builder"], e["test_writer"], r["lineup"]["_final"]["test_writer"],
             *e["reviewers"].values()]
    for slots in lists:
        clis = [s["cli"] for s in slots]
        assert clis[0] != "codex", clis
        assert clis == sorted(clis, key=lambda c: c == "codex"), clis
    assert not any("used as last resort" in n for n in r["notes"])


def test_builder_family_is_not_an_alternative_to_last_resort_reviewer():
    # R3: family independence makes Cursor the only reviewer despite a regular
    # model from the builder's family being available through agy.
    agy_author = model("claude-opus-5-5", "agy", "claude")
    r = lineup.propose([task()], LEAD, [AVAIL[2], agy_author, GROK], GROK_SCORES,
                       cfg(lead_writes=True, last_resort_clis=["cursor"]), _real_can_enforce)
    assert r["degraded"] is False
    entry = r["lineup"]["T1"]
    assert entry["builder"][0]["family"] == "claude"
    assert entry["test_writer"][0]["cli"] == "cursor"
    for slots in r["lineup"]["T1"]["reviewers"].values():
        assert _ids(slots) == [("cursor", "grok-5")]
    assert "cursor used as last resort for reviewer" in r["notes"]


def test_last_resort_used_with_note_when_only_option():
    # R3: only cursor can fill the review roles here; the note names the CLI and the role.
    def enforce(cli, role):
        if cli == "claude" and role in ("reviewer", "blind_reviewer"):
            return False
        return _real_can_enforce(cli, role)

    r = lineup.propose([task(risk="high")], LEAD, [AVAIL[2], GROK], GROK_SCORES,
                       cfg(lead_writes=True, last_resort_clis=["cursor"]), enforce)
    for slots in r["lineup"]["T1"]["reviewers"].values():
        assert _ids(slots) == [("cursor", "grok-5")]
    assert "cursor used as last resort for reviewer" in r["notes"]
    assert "cursor used as last resort for blind_reviewer" in r["notes"]
    assert "cursor used as last resort for builder" not in r["notes"]
    assert "cursor used as last resort for test_writer" in r["notes"]


def test_quota_ordering_keeps_last_resort_last():
    # R2: last-resort placement overrides quota ordering for otherwise tied reviewers.
    lead = {"cli": "codex", "model": "gpt-6.2-astra", "effort": "high", "family": "gpt"}
    avail = [AVAIL[0], AVAIL[2], model("claude-opus-5-5", "agy", "claude")]
    r = lineup.propose([task(risk="high")], lead, avail, SCORES,
                       cfg(lead_writes=True, last_resort_clis=["agy"]), _real_can_enforce,
                       quota=_review_quota(1, 100))
    for slots in r["lineup"]["T1"]["reviewers"].values():
        assert _ids(slots) == [
            ("claude", "claude-opus-5-5"), ("agy", "claude-opus-5-5")]
    assert "agy used as last resort for reviewer" not in r["notes"]


# --- lead writer reserve (R1) and reviewer effort cap (R2) ---

LEAD_WRITER_NOTE = "lead CLI used as writer: no other CLI can write"


def test_lead_cli_not_writer_when_other_cli_can_write():
    """R1: Lead CLI never fills builder/fixer, test_writer, or _final.test_writer when another CLI can."""
    avail = [model("gpt-6.2-astra", "codex", "gpt"),
             model("claude-opus-5-5", "claude", "claude"),
             model("gemini-4-neon", "agy", "gemini"),
             GROK]
    scores = {"models": {"claude-opus-5.5": row(99), "gpt-6.2-astra": row(60),
                         "gemini-4-neon": row(70), "grok-5": row(50)}}
    pin = {"builder": ["claude-opus-5-5"], "test_writer": ["claude-opus-5-5"]}

    # Even with top score, pins on the lead CLI, and the only independent writer in last_resort_clis:
    r = lineup.propose([task(risk="high")], LEAD, avail, scores,
                       cfg(last_resort_clis=["cursor"], pin=pin), _real_can_enforce)
    e = r["lineup"]["T1"]
    assert _ids(e["builder"]) == [("codex", "gpt-6.2-astra")]
    assert _ids(e["test_writer"]) == [("cursor", "grok-5")]
    assert _ids(r["lineup"]["_final"]["test_writer"]) == [
        ("codex", "gpt-6.2-astra"), ("cursor", "grok-5")]
    for slots in (e["builder"], e["test_writer"], r["lineup"]["_final"]["test_writer"]):
        assert all(s["cli"] != LEAD["cli"] for s in slots)
    assert LEAD_WRITER_NOTE not in r["notes"]

    # When multiple non-lead CLIs can write, lead CLI is absent from fallbacks too.
    r_multi = lineup.propose([task()], LEAD, avail, scores, cfg(), yes)
    e_multi = r_multi["lineup"]["T1"]
    for slots in (e_multi["builder"], e_multi["test_writer"],
                  r_multi["lineup"]["_final"]["test_writer"]):
        assert all(s["cli"] != LEAD["cli"] for s in slots)
    assert LEAD_WRITER_NOTE not in r_multi["notes"]


def test_lead_cli_writer_only_as_last_option_with_note():
    """R1: Lead CLI is used for a writer slot only when no other CLI can fill it under family rules, with note."""
    # Codex builds (gpt), agy is read-only, so only lead CLI (claude) can write tests independently.
    r = lineup.propose([task(risk="high")], LEAD, AVAIL, SCORES, cfg(), _real_can_enforce)
    e = r["lineup"]["T1"]
    assert r["degraded"] is False
    assert [s["cli"] for s in e["builder"]] == ["codex", "codex"]
    assert _ids(e["test_writer"]) == [("claude", "claude-opus-5-5")]
    assert [s["cli"] for s in r["lineup"]["_final"]["test_writer"]] == ["codex", "codex"]
    assert LEAD_WRITER_NOTE in r["notes"]

    # When no other CLI can enforce edit roles at all, lead CLI fills every writer slot with the note.
    r_solo_writer = lineup.propose([task()], LEAD, [AVAIL[2], AVAIL[3]], SCORES,
                                   cfg(), _real_can_enforce)
    e_solo = r_solo_writer["lineup"]["T1"]
    assert r_solo_writer["degraded"] is True
    for slots in (e_solo["builder"], e_solo["test_writer"],
                  r_solo_writer["lineup"]["_final"]["test_writer"]):
        assert _ids(slots) == [("claude", "claude-opus-5-5")]
    assert r_solo_writer["notes"].count(LEAD_WRITER_NOTE) == 1


def test_lead_writes_config_restores_old_order(tmp_path):
    """R1: Config lead_writes (user or repo, default false) restores normal score/pin writer ordering."""
    assert DEFAULTS.get("lead_writes") is False
    user = tmp_path / "user.json"
    repo = tmp_path / "repo"
    repo_cfg = repo / ".lemma" / "config.json"
    repo_cfg.parent.mkdir(parents=True)

    loaded, problems = config_mod.load_config(repo, user)
    assert problems == [] and loaded["lead_writes"] is False

    for bad in ("true", 1, None):
        user.write_text(json.dumps({"lead_writes": bad}), encoding="utf-8")
        loaded, problems = config_mod.load_config(None, user)
        assert any("lead_writes" in p for p in problems)
        assert loaded["lead_writes"] is False

    # User config enables lead_writes; repo config can override either way.
    user.write_text(json.dumps({"lead_writes": False}), encoding="utf-8")
    repo_cfg.write_text(json.dumps({"lead_writes": True}), encoding="utf-8")
    cfg_on, problems = config_mod.load_config(repo, user)
    assert problems == [] and cfg_on["lead_writes"] is True

    user.write_text(json.dumps({"lead_writes": True}), encoding="utf-8")
    repo_cfg.write_text(json.dumps({"lead_writes": False}), encoding="utf-8")
    cfg_off, problems = config_mod.load_config(repo, user)
    assert problems == [] and cfg_off["lead_writes"] is False

    top_claude = {"models": {**SCORES["models"], "claude-opus-5.5": row(95)}}
    r_off = lineup.propose([task()], LEAD, AVAIL, top_claude, cfg_off, yes)
    assert r_off["lineup"]["T1"]["builder"][0]["cli"] == "codex"

    r_on = lineup.propose([task()], LEAD, AVAIL, top_claude, cfg_on, yes)
    assert _ids(r_on["lineup"]["T1"]["builder"]) == [("claude", "claude-opus-5-5")]
    assert LEAD_WRITER_NOTE not in r_on["notes"]

    # Standard SCORES (codex 90 > claude 80 > agy 70): claude returns ahead of agy on test_writer.
    r_order = lineup.propose([task()], LEAD, AVAIL, SCORES, cfg_on, yes)
    assert _ids(r_order["lineup"]["T1"]["test_writer"]) == [
        ("claude", "claude-opus-5-5"), ("agy", "gemini-4-neon")]
    assert LEAD_WRITER_NOTE not in r_order["notes"]


def test_reviewer_effort_capped_at_high_by_default():
    """R2: Default limits.max_reviewer_effort ('high') caps reviewer and blind_reviewer slots."""
    assert DEFAULTS["limits"].get("max_reviewer_effort") == "high"
    avail = [AVAIL[0], AVAIL[3], GROK]

    for risk, expected_builder, expected_reviewer in (
        ("trivial", "low", "medium"),
        ("routine", "medium", "high"),
        ("high", "high", "high"),
    ):
        r = lineup.propose([task(risk=risk)], LEAD, avail, GROK_SCORES,
                           cfg(pin={"builder": ["gpt-6.2-astra"]}), yes)
        e = r["lineup"]["T1"]
        assert e["builder"][0]["effort"] == expected_builder
        for persona, slots in e["reviewers"].items():
            assert all(s["effort"] == expected_reviewer for s in slots), (risk, persona, slots)
        assert r["notes"] == []
    assert "robustness_blind" in r["lineup"]["T1"]["reviewers"]


def test_reviewer_effort_cap_configurable_and_pin_lowered_with_note():
    """R2: limits.max_reviewer_effort is configurable; pins or overrides above it are lowered with a note."""
    avail = [AVAIL[0], AVAIL[3], GROK]
    base_pin = {"builder": ["gpt-6.2-astra"]}

    # Raising max_reviewer_effort to xhigh lets high-risk reviewers step up to xhigh.
    r_xhigh = lineup.propose(
        [task(risk="high")], LEAD, avail, GROK_SCORES,
        cfg(pin=base_pin, limits=dict(DEFAULTS["limits"], max_reviewer_effort="xhigh")), yes)
    for persona, slots in r_xhigh["lineup"]["T1"]["reviewers"].items():
        assert all(s["effort"] == "xhigh" for s in slots), persona
    assert r_xhigh["notes"] == []

    # Lowering max_reviewer_effort to medium caps reviewer and blind_reviewer slots, and lowers
    # an explicit -xhigh pin to medium with a lineup note while keeping the pinned model first.
    pinned_above = dict(base_pin, reviewer=["gemini-4-neon-xhigh"],
                        blind_reviewer=["gemini-4-neon-xhigh"])
    r_pin_ok = lineup.propose(
        [task(risk="routine")], LEAD, avail, GROK_SCORES,
        cfg(pin=pinned_above, limits=dict(DEFAULTS["limits"], max_reviewer_effort="xhigh")), yes)
    for persona, slots in r_pin_ok["lineup"]["T1"]["reviewers"].items():
        assert (slots[0]["model"], slots[0]["effort"]) == ("gemini-4-neon", "xhigh"), persona
        assert (slots[1]["model"], slots[1]["effort"]) == ("grok-5", "high"), persona
    assert r_pin_ok["notes"] == []

    r_pin = lineup.propose(
        [task(risk="high")], LEAD, avail, GROK_SCORES,
        cfg(pin=pinned_above, limits=dict(DEFAULTS["limits"], max_reviewer_effort="medium")), yes)
    e_pin = r_pin["lineup"]["T1"]
    assert e_pin["builder"][0]["effort"] == "high"
    assert e_pin["test_writer"][0]["effort"] == "high"
    for persona, slots in e_pin["reviewers"].items():
        assert slots[0]["model"] == "gemini-4-neon", persona
        assert all(s["effort"] == "medium" for s in slots), (persona, slots)
    assert r_pin["notes"]
    assert not any("not available" in n or "ignored" in n for n in r_pin["notes"]), r_pin["notes"]
    assert any("medium" in n and re.search(r"effort|cap|lower|max_reviewer_effort", n, re.I)
               for n in r_pin["notes"]), r_pin["notes"]

    # A risk-effort override above max_reviewer_effort keeps writers at xhigh but lowers reviewers with a note.
    r_override = lineup.propose(
        [task(risk="high")], LEAD, avail, GROK_SCORES,
        cfg(pin=base_pin, efforts={"trivial": "low", "routine": "medium", "high": "xhigh"}), yes)
    e_ov = r_override["lineup"]["T1"]
    assert e_ov["builder"][0]["effort"] == "xhigh"
    assert e_ov["test_writer"][0]["effort"] == "xhigh"
    for persona, slots in e_ov["reviewers"].items():
        assert all(s["effort"] == "high" for s in slots), (persona, slots)
    assert any("high" in n and re.search(r"effort|cap|lower|max_reviewer_effort", n, re.I)
               for n in r_override["notes"]), r_override["notes"]
