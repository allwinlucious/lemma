"""Process supervisor: every child runs in its own process group that we kill.

Nothing may outlive the session that started the runner, so:
- each child gets `start_new_session=True` (own process group, killed with killpg);
- `install()` turns SIGTERM/SIGHUP/SIGINT into kill_all() + exit 143;
- a daemon thread polls (portable; macOS has no PR_SET_PDEATHSIG) and does the same
  when the watched PID (parent_pid, any ancestor) is gone or our own parent changes.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

GRACE_S = 5.0
EXIT_KILLED = 143


@dataclass
class Result:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_s: float


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # exists, owned by someone else
        return True
    return True


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):
        pass


class Supervisor:
    def __init__(self, parent_pid: Optional[int] = None, poll_s: float = 1.0):
        self.parent_pid = os.getppid() if parent_pid is None else parent_pid
        self.poll_s = poll_s
        # RLock: a signal handler runs on the main thread and may interrupt
        # code that already holds the lock there.
        self._lock = threading.RLock()
        self._live: Dict[int, subprocess.Popen] = {}
        self._closed = False
        self._stop_watch = threading.Event()
        self._watcher: Optional[threading.Thread] = None
        self._handlers = {}
        # Invariant: while a thread is spawning, a child may exist that is not yet
        # in _live. A signal handled on that same thread in that window is deferred
        # (_pending_exit) and acted on by run() right after registration, so
        # kill_all() never misses it. (Other threads' spawns hold the lock, so
        # kill_all() simply waits for them to register.)
        self._spawning: Optional[int] = None  # thread ident of the spawner
        self._pending_exit = False

    # --- group killing -------------------------------------------------

    def _terminate(self, groups: Dict[int, subprocess.Popen]) -> None:
        """SIGTERM every group, wait up to GRACE_S for them to empty, then SIGKILL."""
        for pgid in groups:
            _signal_group(pgid, signal.SIGTERM)
        end = time.monotonic() + GRACE_S
        pending = dict(groups)
        while pending and time.monotonic() < end:
            for pgid, proc in list(pending.items()):
                proc.poll()  # reap our own child so it doesn't keep the group alive
                if not _group_alive(pgid):
                    del pending[pgid]
            if pending:
                time.sleep(0.05)
        for pgid in pending:
            _signal_group(pgid, signal.SIGKILL)

    def kill_all(self) -> None:
        """Kill every live group. Safe from signal handlers and threads, idempotent."""
        with self._lock:
            self._closed = True
            groups = dict(self._live)
        self._terminate(groups)

    # --- running ---------------------------------------------------------

    def _spawn(self, argv, cwd, env, stdin, stderr):
        try:
            with self._lock:
                if self._closed:
                    raise RuntimeError("supervisor is shutting down")
                self._spawning = threading.get_ident()
                try:
                    proc = subprocess.Popen(
                        argv, cwd=str(cwd), env=env, stdin=stdin,
                        stdout=subprocess.PIPE, stderr=stderr,
                        start_new_session=True)
                    pgid = proc.pid  # session leader: pgid == pid
                    self._live[pgid] = proc
                finally:
                    self._spawning = None
        finally:
            if self._pending_exit:  # a signal was deferred during spawn
                self.kill_all()
                sys.exit(EXIT_KILLED)
        return proc

    def _forget(self, pgid: int) -> None:
        with self._lock:
            self._live.pop(pgid, None)
            closed = self._closed
        if closed:
            # A caller must not act on a result from a child we killed on shutdown.
            self.kill_all()
            sys.exit(EXIT_KILLED)

    @contextmanager
    def piped(self, argv: List[str], cwd: Path, env: dict):
        """Supervise a stdin/stdout exchange; the caller sets its deadline."""
        proc = self._spawn(argv, cwd, env, subprocess.PIPE, subprocess.DEVNULL)
        try:
            yield proc
        finally:
            try:
                self._terminate({proc.pid: proc})
                proc.wait()
                proc.stdin.close()
                proc.stdout.close()
            finally:
                self._forget(proc.pid)

    def run(self, argv: List[str], cwd: Path, timeout_s: float,
            stdin: Optional[str] = None, env: Optional[dict] = None,
            replace_env: bool = False) -> Result:
        """Run argv in its own process group. `env` is merged over os.environ, or is the
        whole environment when `replace_env`."""
        full_env = env if replace_env else (None if env is None else {**os.environ, **env})
        start = time.monotonic()
        proc = self._spawn(argv, cwd, full_env,
                           subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                           subprocess.PIPE)
        pgid = proc.pid
        timed_out = False
        try:
            data = stdin.encode() if stdin is not None else None
            try:
                out, err = proc.communicate(data, timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                self._terminate({pgid: proc})
                try:
                    out, err = proc.communicate(timeout=GRACE_S)
                except subprocess.TimeoutExpired:
                    # Pipe held open by something that left our group; give up on it.
                    proc.kill()
                    out, err = b"", b""
                    for f in (proc.stdout, proc.stderr):
                        if f:
                            f.close()
                    proc.wait()
            if not timed_out and _group_alive(pgid):
                self._terminate({pgid: proc})  # stragglers left in the group
        finally:
            self._forget(pgid)
        return Result(
            exit_code=proc.returncode,
            stdout=(out or b"").decode("utf-8", errors="replace"),
            stderr=(err or b"").decode("utf-8", errors="replace"),
            timed_out=timed_out,
            duration_s=time.monotonic() - start)

    def shell(self, cmd: str, cwd: Path, timeout_s: float,
              env: Optional[dict] = None) -> Result:
        """Run cmd with /bin/sh; env, when given, is the whole environment."""
        return self.run(["/bin/sh", "-c", cmd], cwd, timeout_s, env=env,
                        replace_env=env is not None)

    # --- lifetime ----------------------------------------------------------

    def _on_signal(self, signum, frame) -> None:
        if self._spawning == threading.get_ident():  # child may be unregistered: defer to run()
            self._pending_exit = True
            return
        self.kill_all()
        sys.exit(EXIT_KILLED)

    def install(self) -> None:
        """Kill all children on SIGTERM/SIGHUP/SIGINT, when parent_pid dies (wherever it is
        in the process tree) or when our own parent changes (we were orphaned).

        Must be called from the main thread (signal handlers live there).
        """
        if self._watcher is not None:
            return
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            self._handlers[sig] = signal.signal(sig, self._on_signal)
        getppid = os.getppid
        ppid = getppid()

        def watch():
            while not self._stop_watch.is_set():
                if getppid() != ppid or not _pid_alive(self.parent_pid):
                    self.kill_all()
                    os._exit(EXIT_KILLED)  # sys.exit would only end this thread
                self._stop_watch.wait(self.poll_s)

        self._watcher = threading.Thread(target=watch, name="lemma-parent-watch", daemon=True)
        self._watcher.start()

    def close(self) -> None:
        """Stop an installed watcher and restore signal handlers on the main thread."""
        if self._watcher is None:
            return
        self._stop_watch.set()
        self._watcher.join()
        try:
            self.kill_all()
        finally:
            for sig, handler in self._handlers.items():
                signal.signal(sig, handler)
            self._watcher = None
            self._handlers.clear()
