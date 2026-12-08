from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterator, List, Optional, Sequence, Tuple

from lemma import NAME
from lemma.envpolicy import goldfish_env
from lemma.families import classify, load_families
from lemma.proc import Result, Supervisor

ROLE_READ_ONLY = {"reviewer", "blind_reviewer", "lead", "plan_reviewer"}
ROLE_EDIT = {"test_writer", "builder", "fixer"}
# Edit roles get TMPDIR inside their worktree (excluded from commits, removed after the run):
# the CLI sandboxes may write only there, so the default $TMPDIR is not writable for them.
GOLDFISH_TMP = ".%s-tmp" % NAME


class RunStatus(str, Enum):
    OK = "ok"
    AUTH_ERROR = "auth_error"
    RATE_LIMITED = "rate_limited"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    ERROR = "error"


@dataclass
class ModelInfo:
    id: str
    cli: str
    family: Optional[str]
    tier: Optional[str]
    base: str
    efforts: List[str]
    display: str = ""
    description: str = ""
    has_bare: bool = False


@dataclass
class DetectInfo:
    installed: bool
    version: str
    signed_in: bool


@dataclass
class RunResult:
    status: RunStatus
    output: str
    raw: Result


def write_failure_log(directory: Path, stem: str, stdout: str, stderr: str) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        path = directory / ("%s-%d.log" % (stem, n))
        try:
            stream = path.open("x", encoding="utf-8")
            break
        except FileExistsError:
            n += 1
    with stream:
        for label, data in (("stdout", stdout), ("stderr", stderr)):
            tail = data[-65536:].encode("utf-8")[-65536:]
            stream.write("%s:\n%s\n" % (label, tail.decode("utf-8", errors="ignore")))
    return path.name


_RATE = re.compile(
    r"^(?:(?:api )?error:[^\r\n]*\b(?:429|too many requests|resource_exhausted"
    r"|rate[ -]?limit(?:ed|s)?|quota|you['’]ve hit your usage limit)\b"
    r"|you['’]ve hit your usage limit\b"
    r"|(?:(?:error|http(?: error| status)?|unexpected status):?[ \t]+)?429\b"
    r"|rate[ -]?limit(?:ed|s)?\b|quota (?:exceeded|exhausted)\b|too many requests\b)[^\r\n]*",
    re.I | re.M)
_CREDIT_ERROR = re.compile(r"^error:[ \t]*insufficient_quota\b", re.I | re.M)
_CREDIT_NOTICE = re.compile(
    r"[\w.-]+(?: [\w.-]+)* requires usage credits"
    r"(?:\. Switch to another model, or manage usage credits at \S+, to continue)?\.?", re.I)
_AUTH = re.compile(r"please run /login|please sign in|not logged in|invalid api key|401 unauthorized"
                   r"|authentication (failed|required)|unauthori[sz]ed", re.I)
# stdout also carries project output (test runs, logs): only the CLIs' own sign-in messages
# count there; generic words like "401 Unauthorized" count on stderr only.
_AUTH_NOTICE = re.compile(
    r"^(?:(?:please sign in|not logged in|invalid api key|please run /login)\b"
    r"|(?:api )?error:[^\r\n]*\b401\b"
    r"|[^\r\n]* · please run /login[.!]?[ \t]*\r?$)", re.I | re.M)


def rate_limit_lines(text: str) -> Iterator[str]:
    for match in _RATE.finditer(text):
        yield match.group()


def diagnostic_stdout(stdout: str, output: str) -> str:
    # Codex can write its final message to a file alongside ordinary process output.
    if stdout and output and stdout != output:
        return stdout + "\n" + output
    return stdout or output


def classify_status(result: Result, output: Optional[str] = None) -> RunStatus:
    if result.timed_out:
        return RunStatus.TIMEOUT
    text = output if output is not None else result.stdout
    if result.exit_code == 0 and text.strip():
        if _CREDIT_NOTICE.fullmatch(text.strip()):
            return RunStatus.UNAVAILABLE
        return RunStatus.OK
    stdout = diagnostic_stdout(result.stdout, text)
    blob = "%s\n%s" % (result.stderr, stdout)
    if _CREDIT_ERROR.search(blob) or any(
            s.strip().lower() == "insufficient_quota" or _CREDIT_NOTICE.fullmatch(s.strip())
            for s in (result.stdout, result.stderr, text)):
        return RunStatus.UNAVAILABLE
    if any(rate_limit_lines(blob)):
        return RunStatus.RATE_LIMITED
    if _AUTH.search(result.stderr) or _AUTH_NOTICE.search(blob):
        return RunStatus.AUTH_ERROR
    return RunStatus.ERROR


class Adapter:
    cli = ""
    binary = ""

    def capabilities(self) -> dict:
        """What this CLI can enforce: read_only, worktree_edits, network_off, per_run_grants."""
        return {"read_only": False, "worktree_edits": False,
                "network_off": False, "per_run_grants": False}

    def can_enforce(self, role: str) -> bool:
        caps = self.capabilities()
        if role in ROLE_READ_ONLY:
            return bool(caps.get("read_only"))
        if role in ROLE_EDIT:
            return bool(caps.get("worktree_edits"))
        return False

    def argv(self, role: str, slot: dict, cwd: Path, prompt: str, out_file: Path,
             timeout_s: int, read_dirs: Sequence[Path] = ()) -> Tuple[List[str], Optional[str]]:
        """read_dirs: directories outside cwd a read-only role may read (e.g. the one
        holding the diff); a blind reviewer ignores them."""
        raise NotImplementedError

    def read_output(self, raw: Result, out_file: Path) -> str:
        return raw.stdout

    def run(self, sup: Supervisor, role: str, slot: dict, cwd: Path, prompt: str,
            timeout_s: int, read_dirs: Sequence[Path] = ()) -> RunResult:
        tmp = Path(tempfile.mkdtemp(prefix="lemma-out-"))
        gtmp, made = Path(cwd) / GOLDFISH_TMP, False
        try:
            out_file = tmp / "out.txt"
            env = goldfish_env(self.cli)
            if role in ROLE_EDIT:
                if not gtmp.exists():
                    gtmp.mkdir()
                    made = True  # only a dir we created is removed afterwards
                env["TMPDIR"] = str(gtmp)
            argv, stdin = self.argv(role, slot, cwd, prompt, out_file, timeout_s,
                                    read_dirs=read_dirs)
            raw = sup.run(argv, cwd, timeout_s, stdin=stdin, env=env, replace_env=True)
            output = self.read_output(raw, out_file)
        finally:
            shutil.rmtree(str(tmp), ignore_errors=True)
            if made:
                shutil.rmtree(str(gtmp), ignore_errors=True)
            self.cleanup(cwd)
        return RunResult(classify_status(raw, output), output, raw)

    def cleanup(self, cwd: Path) -> None:
        pass

    def probe(self, sup: Supervisor, argv: List[str]) -> Result:
        """Run a read-only probe with the allowlisted goldfish env (30 s)."""
        return sup.run(argv, Path.cwd(), 30, env=goldfish_env(self.cli), replace_env=True)

    def signed_in(self, sup: Supervisor) -> bool:
        return False

    def detect(self, sup: Supervisor) -> DetectInfo:
        try:
            r = self.probe(sup, [self.binary or self.cli, "--version"])
        except OSError:
            return DetectInfo(False, "", False)
        if r.exit_code != 0:
            return DetectInfo(False, "", False)
        try:
            ok = self.signed_in(sup)
        except Exception:
            ok = False
        return DetectInfo(True, r.stdout.strip(), ok)

    def models(self, sup: Supervisor) -> List[ModelInfo]:
        return []

    def make_model(self, mid: str, base: str, efforts: List[str], display: str = "",
                   description: str = "", *, has_bare: bool = False) -> ModelInfo:
        fam = classify(base, load_families())
        return ModelInfo(mid, self.cli, fam[0] if fam else None, fam[1] if fam else None,
                         base, efforts, display, description, has_bare)
