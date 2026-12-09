"""Command line: python -m lemma run|resume|clean|status and the planning subcommands
(discover, scores, quota, lineup, preflight, review-plan, review) used by the skills.

Planning subcommands print JSON to stdout only; human messages go to stderr."""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from . import NAME, gitops
from .adapters import get_adapter
from .adapters.base import DetectInfo, ModelInfo
from .manifest import ManifestError, ignore_run_repairs, load_manifest, validate
from .proc import Supervisor
from .report import write_report
from .resume import clean, reconcile
from .scheduler import Scheduler
from .state import LockHeld, StateStore

MANIFEST_COPY = "manifest.json"
EXIT_OK, EXIT_PARTIAL, EXIT_INVALID, EXIT_LOCKED = 0, 1, 2, 3

EPILOG = """exit codes: 0 complete; 1 partial or failed; 2 invalid or changed manifest,
existing run, or bad run dir; 3 run locked by another process.
planning subcommands: 0 ok; 1 problems found; 2 bad input.

testing hook: LEMMA_BACKOFF_S overrides the backoff (seconds, default 30) before
retrying a rate-limited or timed-out CLI call."""


PARENT_HELP = ("die when this PID dies, wherever it is in the process tree; 'auto' (default) "
               "is the nearest ancestor that is a claude, codex or agy session, else our "
               "parent; we also die if we are orphaned")
SESSION_CLIS = ("claude", "codex", "agy")
PANEL_NAMES = ("trivial", "routine", "high")


def _err(msg: str) -> None:
    sys.stderr.write("%s: %s\n" % (NAME, msg))


def _out(data) -> None:
    sys.stdout.write(json.dumps(data, indent=1, sort_keys=True) + "\n")


def _ps(pid: int) -> Optional[Tuple[int, str]]:
    """(parent pid, command) of pid, or None."""
    try:
        p = subprocess.run(["ps", "-o", "ppid=,comm=", "-p", str(pid)], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    parts = p.stdout.strip().split(None, 1)
    if p.returncode != 0 or len(parts) != 2:
        return None
    try:
        return int(parts[0]), parts[1].strip()
    except ValueError:
        return None


def session_pid(ps: Callable[[int], Optional[Tuple[int, str]]] = _ps) -> int:
    """The nearest ancestor whose command is a claude, codex or agy session (and whose own
    parent is not init); else our parent."""
    pid, seen = os.getppid(), set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        info = ps(pid)
        if info is None:
            break
        ppid, comm = info
        # a session whose parent is init is a daemon that outlives sessions: not ours
        if os.path.basename(comm) in SESSION_CLIS and ppid > 1:
            return pid
        pid = ppid
    return os.getppid()


def _parent_pid(value: str):
    if value == "auto":
        return value
    try:
        return int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be 'auto' or a PID, got %r" % value)


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=NAME, epilog=EPILOG,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def parent(p):
        p.add_argument("--parent-pid", type=_parent_pid, default="auto", help=PARENT_HELP)

    r = sub.add_parser("run", help="start a run from a manifest")
    r.add_argument("--manifest", required=True, type=Path)
    parent(r)
    s = sub.add_parser("resume", help="continue a run after a crash or stop")
    s.add_argument("--run-dir", required=True, type=Path)
    parent(s)
    c = sub.add_parser("clean", help="remove a run's worktrees and branches")
    c.add_argument("--run-dir", required=True, type=Path)
    c.add_argument("--all", action="store_true", help="also failed/blocked task worktrees")
    st = sub.add_parser("status", help="JSON: run result, task states and rounds, final gate")
    st.add_argument("--run-dir", required=True, type=Path)

    dc = sub.add_parser("discover", help="JSON: installed CLIs, sign-in state, models")
    parent(dc)
    sc = sub.add_parser("scores", help="JSON: LiveBench snapshot in use (refreshes if stale)")
    sc.add_argument("--need", nargs="+", action="extend", default=[], metavar="NAME",
                    help="model names that should be scored (missing ones trigger a refresh)")
    parent(sub.add_parser("quota", help="JSON: remaining quota by CLI and model group"))
    ln = sub.add_parser("lineup", help="fill a draft run.json's lineup, panels and degraded")
    ln.add_argument("--draft", required=True, type=Path)
    ln.add_argument("--out", required=True, type=Path)
    ln.add_argument("--discovered", type=Path, help="discover output to use instead of probing")
    quota = ln.add_mutually_exclusive_group()
    quota.add_argument("--quota", type=Path, metavar="FILE", help="use saved quota readings")
    quota.add_argument("--no-quota", action="store_true", help="skip quota probes")
    parent(ln)
    pf = sub.add_parser("preflight", help="JSON: problems that block a run (empty = ready)")
    pf.add_argument("--manifest", required=True, type=Path)
    pf.add_argument("--discovered", type=Path, help="discover output to use instead of probing")
    parent(pf)
    rp = sub.add_parser("review-plan", help="cross-family plan review (JSON verdicts)")
    rp.add_argument("--plan", required=True, type=Path)
    rp.add_argument("--repo", required=True, type=Path)
    rp.add_argument("--lead-family", required=True)
    rp.add_argument("--slots", required=True, type=Path, help="JSON: persona -> slot list")
    rp.add_argument("--out", required=True, type=Path)
    parent(rp)
    rv = sub.add_parser("review", help="cross-family code review of base..head (JSON verdicts)")
    rv.add_argument("--repo", required=True, type=Path)
    rv.add_argument("--base", required=True)
    rv.add_argument("--head", required=True)
    rv.add_argument("--panel", required=True, choices=PANEL_NAMES)
    rv.add_argument("--author-family", required=True)
    rv.add_argument("--slots", required=True, type=Path, help="JSON: persona -> slot list")
    rv.add_argument("--out", required=True, type=Path)
    parent(rv)
    return ap


def _execute(m: dict, store: StateStore, run_dir: Path, parent_pid: int) -> int:
    with _supervisor(parent_pid) as sup:
        backoff = float(os.environ.get("LEMMA_BACKOFF_S", "30"))
        result = Scheduler(m, store, sup, run_dir, backoff_s=backoff).run()
        print(write_report(m, store.load(), run_dir))
    return EXIT_OK if result == "complete" else EXIT_PARTIAL


def _approved_manifest(path: Path):
    """Hash, parse and snapshot one read of the approved run.json."""
    try:
        raw = path.read_bytes()
        with (path.parent / "approved.sha256").open("rb") as f:
            approval = f.read(1025)
    except OSError as e:
        raise _BadInput("cannot verify manifest approval: %s" % e)
    token = approval.strip()
    if len(approval) > 1024 or not re.fullmatch(rb"[0-9a-fA-F]{64}", token):
        raise _BadInput("malformed approved.sha256: expected one 64-digit hex digest")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != token.decode("ascii").lower():
        raise _BadInput("manifest changed: %s does not match approved.sha256" % path)
    m = load_manifest(path, raw=raw)
    run_dir = Path(m["repo"]) / ("." + NAME) / "runs" / m["run_id"]
    if path.parent.resolve() != run_dir.resolve() or path.name != "run.json":
        raise _BadInput("approved manifest must be %s" % (run_dir / "run.json"))
    return m, raw, digest


def _run(args, parent_pid: int) -> int:
    m, raw, digest = _approved_manifest(args.manifest)
    repo = Path(m["repo"])
    try:
        gitops.ensure_excluded(repo)  # keep .lemma/ out of the user's status
    except gitops.GitError as e:
        _err("repo %s: %s" % (repo, e))
        return EXIT_INVALID
    run_dir = args.manifest.parent.resolve()
    store = StateStore(run_dir)
    try:
        store.acquire_lock()
    except LockHeld as e:
        _err(str(e))
        return EXIT_LOCKED
    try:
        if store.path.exists():
            _err("run already exists; use resume or clean (%s)" % run_dir)
            return EXIT_INVALID
        (run_dir / MANIFEST_COPY).write_bytes(raw)
        store.init(m, digest)
        return _execute(m, store, run_dir, parent_pid)
    finally:
        store.release_lock()


def _run_dir(path: Path) -> Optional[Path]:
    """A run dir is <repo>/.lemma/runs/<run_id> holding a state.json."""
    rd = Path(path).resolve()
    if (rd.parent.name != "runs" or rd.parent.parent.name != "." + NAME
            or not (rd / "state.json").is_file()):
        _err("%s is not a %s run dir (<repo>/.%s/runs/<run_id>)" % (path, NAME, NAME))
        return None
    return rd


def _resume(args, parent_pid: int) -> int:
    m, _, digest = _approved_manifest(args.run_dir / "run.json")
    run_dir = _run_dir(args.run_dir)
    if run_dir is None:
        return EXIT_INVALID
    store = StateStore(run_dir)
    try:
        store.acquire_lock()
    except LockHeld as e:
        _err(str(e))
        return EXIT_LOCKED
    try:
        if digest != store.load().get("manifest_hash"):
            _err("manifest changed since the run started (%s); start a new run instead" % run_dir)
            return EXIT_INVALID
        reconcile(m, store)
        return _execute(m, store, run_dir, parent_pid)
    finally:
        store.release_lock()


def _clean(args) -> int:
    run_dir = _run_dir(args.run_dir)
    if run_dir is None:
        return EXIT_INVALID
    store = StateStore(run_dir)
    try:
        store.acquire_lock()
    except LockHeld as e:
        _err("refusing to clean while the run is active: %s" % e)
        return EXIT_LOCKED
    try:
        removed = clean(run_dir.parents[2], run_dir.name, everything=args.all)
    except (ValueError, gitops.GitError) as e:
        _err(str(e))
        return EXIT_INVALID
    finally:
        store.release_lock()
    for p in removed:
        print("removed %s" % p)
    return EXIT_OK


def _status(args) -> int:
    run_dir = _run_dir(args.run_dir)
    if run_dir is None:
        return EXIT_INVALID
    st = StateStore(run_dir).load()
    _out({"result": st.get("result"),
          "tasks": {tid: {"state": t.get("state"), "rounds": t.get("rounds", 0)}
                    for tid, t in (st.get("tasks") or {}).items()},
          "final": st.get("final") or {}})
    return EXIT_OK


# --- planning subcommands ------------------------------------------------------------------

class _BadInput(Exception):
    pass


def _read_json(path: Path, what: str):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise _BadInput("cannot read %s %s: %s" % (what, path, e))


def _discovered_json(found: Dict[str, Tuple[DetectInfo, List[ModelInfo]]]) -> dict:
    return {c: dict(dataclasses.asdict(info), models=[dataclasses.asdict(m) for m in models])
            for c, (info, models) in found.items()}


def _discovered_from(path: Optional[Path], parent_pid: int
                     ) -> Dict[str, Tuple[DetectInfo, List[ModelInfo]]]:
    """Signed-in CLIs, probed (under a supervisor tied to the session) or from a file."""
    from . import discovery
    if path is None:
        with _supervisor(parent_pid) as sup:
            return discovery.discover(sup)
    data = _read_json(path, "discovered")
    try:
        return {c: (DetectInfo(bool(d["installed"]), str(d["version"]), bool(d["signed_in"])),
                    [ModelInfo(**m) for m in d["models"]])
                for c, d in data.items() if d["installed"] and d["signed_in"]}
    except (AttributeError, KeyError, TypeError) as e:
        raise _BadInput("discovered %s: not discover output (%s)" % (path, e))


def _discover(args, parent_pid: int) -> int:
    from . import discovery
    with _supervisor(parent_pid) as sup:
        _out(_discovered_json(discovery.discover(sup, include_signed_out=True)))
    return EXIT_OK


def _scores(args, parent_pid=None) -> int:
    from .scores import load_scores
    sc = load_scores(need=frozenset(args.need))
    _out({"release": sc.get("release", ""), "origin": sc.get("origin"),
          "fetched": sc.get("fetched")})
    return EXIT_OK


def _quota(args, parent_pid: int) -> int:
    from .quota import read_quota
    with _supervisor(parent_pid) as sup:
        _out(read_quota(sup, SESSION_CLIS))
    return EXIT_OK


def _quota_file(path: Path) -> dict:
    data = _read_json(path, "quota")
    try:
        for readings in data.values():
            if "error" in readings:
                if len(readings) != 1 or not isinstance(readings["error"], str):
                    raise ValueError
                continue
            for reading in readings.values():
                left = reading["left"]
                if type(left) not in (int, float) or not 0 <= left <= 100:
                    raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise _BadInput("quota %s: expected quota readings by CLI and group" % path)
    return data


def _lineup(args, parent_pid: int) -> int:
    from .config import load_config
    from .lineup import LineupError, propose
    from .quota import read_quota
    from .scores import load_scores
    draft = _read_json(args.draft, "draft")
    if not isinstance(draft, dict) or not isinstance(draft.get("tasks"), list) \
            or not isinstance(draft.get("lead"), dict) or not draft.get("repo"):
        raise _BadInput("draft %s needs repo, lead and tasks" % args.draft)
    config, problems = load_config(Path(draft["repo"]))
    if problems:
        raise _BadInput("config: " + "; ".join(problems))
    quota = _quota_file(args.quota) if args.quota else None
    found = _discovered_from(args.discovered, parent_pid)
    if found and not (args.quota or args.no_quota):
        with _supervisor(parent_pid) as sup:
            quota = read_quota(sup, found)
    available = [m for _, models in found.values() for m in models]
    scores = load_scores(need=frozenset(m.base for m in available),
                         max_age_days=config["score_max_age_days"])
    try:
        res = propose(draft["tasks"], draft["lead"], available, scores, config,
                      lambda c, role: get_adapter(c).can_enforce(role), quota=quota)
    except LineupError as e:
        _err(str(e))
        result = {"error": str(e)}
        if e.notes:
            result["notes"] = e.notes
        _out(result)
        return EXIT_PARTIAL
    run = dict(draft, lineup=res["lineup"], degraded=res["degraded"])
    # run settings the draft (the run approval) leaves out come from the config
    run.setdefault("ponytail", config["ponytail"])
    run.setdefault("merge", config["merge"])
    run["limits"] = dict(config["limits"], **(draft.get("limits") or {}))
    ignore_run_repairs(run["limits"], args.draft)
    run["tasks"] = [dict(t, panel=res["panels"][t["id"]]) for t in draft["tasks"]]
    problems = validate(run)
    if problems:
        raise _BadInput("draft %s: invalid run.json:\n- %s" % (args.draft, "\n- ".join(problems)))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(run, indent=2) + "\n", encoding="utf-8")
    _out({"degraded": res["degraded"], "notes": res["notes"],
          "scores": {"release": scores.get("release", ""), "origin": scores.get("origin")}})
    return EXIT_OK


def _preflight(args, parent_pid: int) -> int:
    from .preflight import preflight
    m = load_manifest(args.manifest)
    if args.discovered:  # nothing to probe
        problems = preflight(m, None, _discovered_from(args.discovered, parent_pid))
    else:
        with _supervisor(parent_pid) as sup:
            problems = preflight(m, sup)
    _out(problems)
    return EXIT_PARTIAL if any(not p.startswith("warning:") for p in problems) else EXIT_OK


def _review_out(results: Dict[str, dict], out_dir: Path) -> int:
    _out({"personas": {p: {"slot": r["slot"], "verdict": r["verdict"],
                           "report": str(r["report"])} for p, r in results.items()},
          "summary": str(Path(out_dir) / "summary.md")})
    return EXIT_OK if all(r["verdict"] for r in results.values()) else EXIT_PARTIAL


def _slots_file(path: Path) -> Dict[str, List[dict]]:
    slots = _read_json(path, "slots")
    if not isinstance(slots, dict) or not all(isinstance(v, list) for v in slots.values()):
        raise _BadInput("slots %s must map persona -> list of slots" % path)
    return slots


@contextmanager
def _supervisor(parent_pid: int):
    sup = Supervisor(parent_pid=session_pid() if parent_pid == "auto" else parent_pid)
    sup.install()
    try:
        yield sup
    finally:
        sup.close()


def _backoff() -> float:
    return float(os.environ.get("LEMMA_BACKOFF_S", "30"))


def _review_plan(args, parent_pid: int) -> int:
    from .planreview import review_plan
    slots = _slots_file(args.slots)
    if not args.plan.is_file():
        raise _BadInput("plan %s not found" % args.plan)
    if not args.repo.is_dir():
        raise _BadInput("repo %s not found" % args.repo)
    try:
        with _supervisor(parent_pid) as sup:
            res = review_plan(args.plan, args.repo, args.lead_family, slots,
                              sup, args.out, backoff_s=_backoff())
    except gitops.GitError as e:
        raise _BadInput("repo %s: %s" % (args.repo, e))
    return _review_out(res, args.out)


def _review(args, parent_pid: int) -> int:
    from .codereview import review_branch
    slots = _slots_file(args.slots)
    if not args.repo.is_dir():
        raise _BadInput("repo %s not found" % args.repo)
    for ref in (args.base, args.head):
        if not gitops.git(args.repo, "rev-parse", "-q", "--verify", ref + "^{commit}",
                          check=False):
            raise _BadInput("repo %s: unknown ref %s" % (args.repo, ref))
    try:
        with _supervisor(parent_pid) as sup:
            res = review_branch(args.repo, args.base, args.head, args.panel, args.author_family,
                                slots, sup, args.out, backoff_s=_backoff())
    except gitops.GitError as e:
        raise _BadInput("repo %s: %s" % (args.repo, e))
    return _review_out(res, args.out)


COMMANDS = {"run": _run, "resume": _resume, "review-plan": _review_plan, "review": _review,
            "discover": _discover, "scores": _scores, "quota": _quota, "lineup": _lineup,
            "preflight": _preflight}


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    if args.cmd == "clean":
        return _clean(args)
    if args.cmd == "status":
        return _status(args)
    parent_pid = getattr(args, "parent_pid", None)
    try:
        return COMMANDS[args.cmd](args, parent_pid)
    except (_BadInput, ManifestError) as e:
        _err(str(e))
        return EXIT_INVALID
