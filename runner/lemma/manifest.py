"""run.json v1: loading, validation, task ordering."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

PERSONAS = ("requirements_logic", "regression", "robustness_blind", "security",
            "tests_ci", "design", "performance")
SLOT_KEYS = ("cli", "model", "effort", "family")
CLIS = ("claude", "codex", "agy")
DEFAULT_LIMITS = {"task_rounds": 2, "run_repairs": 2, "verdict_retries": 1,
                  "goldfish_timeout_s": 1800}


_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class ManifestError(Exception):
    pass


def safe_id(value) -> bool:
    """run/task ids become paths and branch names: no traversal, no '--' (task-branch separator)."""
    return (isinstance(value, str) and bool(_ID_RE.match(value))
            and "--" not in value and ".." not in value)


def limits(data):
    """The run's limits: the manifest's values over the defaults."""
    return dict(DEFAULT_LIMITS, **(data.get("limits") or {}))


def _check_limits(data, problems):
    if "limits" not in data:
        return
    lim = data["limits"]
    if not isinstance(lim, dict):
        problems.append("limits must be an object")
        return
    for k in DEFAULT_LIMITS:
        if k not in lim:
            continue
        low = 0 if k == "verdict_retries" else 1
        v = lim[k]
        if type(v) is not int or v < low:  # bool is an int subclass: excluded by type()
            problems.append("limits.%s must be an integer >= %d" % (k, low))


def _check_remote(data, problems):
    remote = data.get("remote")
    if not isinstance(remote, dict):
        problems.append("remote must be an object")
    else:
        name = remote.get("name")
        if not isinstance(name, str) or not name or "\0" in name:
            problems.append("remote.name must be a non-empty Git remote name")
        if remote.get("provider") not in ("github", "gitlab"):
            problems.append("remote.provider must be github or gitlab")

    ci = data.get("ci", {})
    if not isinstance(ci, dict):
        problems.append("ci must be an object")
        return
    for key, low in (("wait_timeout_s", 60), ("poll_s", 5)):
        value = ci.get(key, low)
        if type(value) is not int or value < low:
            problems.append("ci.%s must be an integer >= %d" % (key, low))
    if not isinstance(ci.get("owned", False), bool):
        problems.append("ci.owned must be true or false")
    _strs("ci.stages", ci.get("stages", []), problems)


def _slot_list(label, slots, problems):
    """Check a fallback list of slots; return its valid slots."""
    if not isinstance(slots, list) or not slots:
        problems.append("%s: must be a non-empty list of slots" % label)
        return []
    good = []
    for i, s in enumerate(slots):
        if not isinstance(s, dict) or any(not isinstance(s.get(k), str) or not s.get(k) for k in SLOT_KEYS):
            problems.append("%s[%d]: slot needs %s" % (label, i, ", ".join(SLOT_KEYS)))
        else:
            if s["cli"] not in CLIS:
                problems.append("%s[%d]: cli %r must be one of %s"
                                % (label, i, s["cli"], "|".join(CLIS)))
            eff = s.get("efforts", [])
            if not isinstance(eff, list) or not all(isinstance(e, str) for e in eff):
                problems.append("%s[%d]: efforts must be a list of strings" % (label, i))
            good.append(s)
    return good


def _find_cycle(deps):
    state = {}

    def visit(n):
        if state.get(n) == 1:
            return True
        if state.get(n) == 2:
            return False
        state[n] = 1
        for d in deps.get(n, []):
            if d in deps and visit(d):
                return True
        state[n] = 2
        return False

    return any(visit(n) for n in deps)


def _dicts(label, items, problems):
    """Return the dict entries of a list, reporting anything else."""
    if not isinstance(items, list):
        problems.append("%s must be a list" % label)
        return []
    out = []
    for i, x in enumerate(items):
        if isinstance(x, dict):
            out.append(x)
        else:
            problems.append("%s[%d] must be an object" % (label, i))
    return out


def _strs(label, items, problems):
    if not isinstance(items, list):
        problems.append("%s must be a list" % label)
        return []
    out = []
    for x in items:
        if isinstance(x, str):
            out.append(x)
        else:
            problems.append("%s: entries must be strings" % label)
    return out


def _check_lineup_task(tid, t, entry, problems, degraded=False):
    builders = []
    if "builder" in entry:
        builders = _slot_list("lineup.%s.builder" % tid, entry["builder"], problems)
    else:
        problems.append("lineup.%s.builder is missing" % tid)
    writers = []
    if "test_writer" in entry:
        writers = _slot_list("lineup.%s.test_writer" % tid, entry["test_writer"], problems)
    else:
        problems.append("lineup.%s.test_writer is missing" % tid)
    # degraded (one family does all writing): independence is relaxed, reported elsewhere
    bfam = builders[0]["family"] if builders and not degraded else None
    for s in writers:
        if s["family"] == bfam:
            problems.append("independence: lineup.%s.test_writer family %s equals builder family" % (tid, bfam))
    reviewers = entry.get("reviewers", {})
    if not isinstance(reviewers, dict):
        problems.append("lineup.%s.reviewers must be an object" % tid)
        reviewers = {}
    panel = t.get("panel", [])
    if not isinstance(panel, list):
        problems.append("task %s: panel must be a list" % tid)
        panel = []
    for p in panel:
        if not isinstance(p, str) or p not in PERSONAS:
            problems.append("task %s: unknown persona %s" % (tid, p))
        elif p not in reviewers:
            problems.append("lineup.%s.reviewers.%s is missing" % (tid, p))
    for p, slots in reviewers.items():
        if p not in PERSONAS:
            problems.append("lineup.%s.reviewers: unknown persona %s" % (tid, p))
        for s in _slot_list("lineup.%s.reviewers.%s" % (tid, p), slots, problems):
            if s["family"] == bfam:
                problems.append("independence: lineup.%s.reviewers.%s family %s equals builder family"
                                % (tid, p, bfam))


def validate(data):
    problems = []
    if data.get("schema") != 1:
        problems.append("schema must be 1")
    mode = data.get("mode")
    if mode == "remote":
        _check_remote(data, problems)
    elif mode != "local":
        problems.append("mode %r not supported (expected local or remote)" % mode)
    for key in ("run_id", "repo", "base_branch"):
        if not data.get(key):
            problems.append("%s is required" % key)
    if data.get("run_id") and not safe_id(data["run_id"]):
        problems.append("run_id %r must match [A-Za-z0-9][A-Za-z0-9_.-]* without '--' or '..'"
                        % (data["run_id"],))

    repo = data.get("repo")
    if repo and not (isinstance(repo, str) and os.path.isabs(repo)):
        problems.append("repo must be an absolute path, got %r" % (repo,))
    _check_limits(data, problems)

    checks = data.get("checks")
    if not checks:
        problems.append("checks must not be empty")
    else:
        _dicts("checks", checks, problems)
        for i, c in enumerate(checks if isinstance(checks, list) else []):
            if isinstance(c, dict) and any(not isinstance(c.get(k), str) or not c.get(k)
                                           for k in ("name", "cmd")):
                problems.append("checks[%d]: needs a non-empty string name and cmd" % i)

    lead = data.get("lead")
    lead_fam = None
    if isinstance(lead, dict) and _slot_list("lead", [lead], problems):
        lead_fam = lead["family"]
    elif not isinstance(lead, dict):
        problems.append("lead must be a slot object")

    reqs = [r.get("id") for r in _dicts("requirements", data.get("requirements", []), problems)]
    for r in reqs:
        if not isinstance(r, str):
            problems.append("requirement ids must be strings")
    reqs = [r for r in reqs if isinstance(r, str)]

    raw_tasks = data.get("tasks")
    tasks = _dicts("tasks", raw_tasks, problems)
    if not tasks:
        problems.append("tasks must not be empty")
    ids = []
    for t in tasks:
        tid = t.get("id")
        if not isinstance(tid, str) or not tid:
            problems.append("every task needs a string id")
        elif not safe_id(tid):
            problems.append("task id %s must match [A-Za-z0-9][A-Za-z0-9_.-]* without '--' or '..'"
                            % tid)
        elif tid in ids:
            problems.append("duplicate task id %s" % tid)
        else:
            ids.append(tid)
    covered = set()
    deps = {}
    for t in tasks:
        tid = t.get("id")
        if not isinstance(tid, str) or not tid:
            continue
        deps[tid] = _strs("task %s depends_on" % tid, t.get("depends_on", []), problems)
        for d in deps[tid]:
            if d not in ids:
                problems.append("task %s depends on unknown task %s" % (tid, d))
        for r in _strs("task %s requirements" % tid, t.get("requirements", []), problems):
            covered.add(r)
            if r not in reqs:
                problems.append("task %s requires unknown requirement %s" % (tid, r))
    for r in reqs:
        if r not in covered:
            problems.append("requirement %s has no task" % r)
    if _find_cycle(deps):
        problems.append("tasks have a dependency cycle")

    degraded = data.get("degraded", False)
    if not isinstance(degraded, bool):
        problems.append("degraded must be true or false")
        degraded = False

    lineup = data.get("lineup")
    if not isinstance(lineup, dict):
        problems.append("lineup must be an object")
        lineup = {}
    for t in tasks:
        tid = t.get("id")
        if not isinstance(tid, str) or not tid:
            continue
        entry = lineup.get(tid)
        if not isinstance(entry, dict):
            problems.append("lineup.%s is missing or not an object" % tid)
            continue
        _check_lineup_task(tid, t, entry, problems, degraded)
    if degraded:
        # degraded = one family does all writing: the edit roles (builders, so fixers, and
        # test writers incl. _final) span exactly one family; lead and reviewers may be any
        fams = set()
        for entry in lineup.values():
            if not isinstance(entry, dict):
                continue
            for slots in (entry.get("builder"), entry.get("test_writer")):
                for sl in slots if isinstance(slots, list) else []:
                    if isinstance(sl, dict):
                        fams.add(sl.get("family"))
        if len(fams) > 1:
            problems.append("degraded requires the edit roles to span one family, got %s"
                            % ", ".join(sorted(str(f) for f in fams)))
    final = lineup.get("_final")
    if not isinstance(final, dict) or "test_writer" not in final:
        problems.append("lineup._final.test_writer is required")
    else:
        for s in _slot_list("lineup._final.test_writer", final["test_writer"], problems):
            if s["family"] == lead_fam and not degraded:
                problems.append("independence: lineup._final.test_writer family %s equals lead family"
                                % lead_fam)
    return problems


def load_manifest(path):
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ManifestError("cannot read %s: %s" % (path, e))
    if not isinstance(data, dict):
        raise ManifestError("%s: top level must be an object" % path)
    problems = validate(data)
    if problems:
        raise ManifestError("invalid manifest:\n- " + "\n- ".join(problems))
    return data


def manifest_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def task_order(data):
    """Topological order; among ready tasks, file order."""
    remaining = [(t["id"], set(t.get("depends_on") or [])) for t in data["tasks"]]
    done, order = set(), []
    while remaining:
        for i, (tid, d) in enumerate(remaining):
            if d <= done:
                order.append(tid)
                done.add(tid)
                del remaining[i]
                break
        else:
            raise ManifestError("tasks have a dependency cycle")
    return order
