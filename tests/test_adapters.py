import json
from pathlib import Path

import pytest

from lemma.adapters import get_adapter
from lemma.adapters.base import (ROLE_EDIT, ROLE_READ_ONLY, RunStatus, classify_status)
from lemma.proc import Result, Supervisor

SLOT = {"cli": "x", "model": "m1", "effort": "high", "family": "f"}
ALL_ROLES = sorted(ROLE_READ_ONLY | ROLE_EDIT)


def _argv(cli, role, slot=SLOT, prompt="p", cwd=Path("/w")):
    return get_adapter(cli).argv(role, slot, cwd, prompt, Path("/o/out.txt"), 60)


def test_claude_argv_read_only_vs_edit():
    a, stdin = _argv("claude", "reviewer")
    assert a[:7] == ["claude", "-p", "--model", "m1", "--effort", "high", "--output-format"]
    assert "text" in a and stdin == "p"
    assert a[a.index("--tools") + 1] == "Read,Grep,Glob"
    assert "--permission-mode" not in a
    b, _ = _argv("claude", "builder")
    assert b[b.index("--permission-mode") + 1] == "acceptEdits"
    assert b[b.index("--allowedTools") + 1] == "Read,Grep,Glob,Edit,Write,Bash"
    assert "--tools" not in b


def test_codex_argv_uses_sandbox_and_out_file():
    a, stdin = _argv("codex", "lead")
    assert a[:3] == ["codex", "exec", "--skip-git-repo-check"]
    assert "--ephemeral" in a and a[-1] == "-" and stdin == "p"
    assert a[a.index("-C") + 1] == "/w"
    assert a[a.index("-o") + 1] == "/o/out.txt"
    assert a[a.index("-c") + 1] == "model_reasoning_effort=high"
    assert a[a.index("-s") + 1] == "read-only"
    b, _ = _argv("codex", "fixer")
    assert b[b.index("-s") + 1] == "workspace-write"


def test_agy_effort_suffix_replaced():
    slot = dict(SLOT, model="gemini-4-neon-high", effort="low")
    a, stdin = _argv("agy", "builder", slot)
    assert stdin is None
    assert a[a.index("--model") + 1] == "gemini-4-neon-low"
    assert a[a.index("--mode") + 1] == "accept-edits"
    assert "--sandbox" in a
    assert a[a.index("--print-timeout") + 1] == "60s"
    assert json.loads(a[a.index("--settings") + 1]) == {"permissions": {"allow": ["command(*)"]}}
    r, _ = _argv("agy", "reviewer", slot)
    assert r[r.index("--mode") + 1] == "plan" and "--sandbox" not in r
    assert json.loads(r[r.index("--settings") + 1]) == {"permissions": {"allow": []}}
    plain, _ = _argv("agy", "reviewer", dict(SLOT, model="gemini-3"))
    assert plain[plain.index("--model") + 1] == "gemini-3"


def test_no_bypass_flags_ever():
    for cli in ("claude", "codex", "agy"):
        for role in ALL_ROLES:
            a, _ = _argv(cli, role)
            assert not any("dangerously" in x for x in a)


def test_unknown_cli():
    with pytest.raises(ValueError):
        get_adapter("nope")


def R(code=0, out="", err="", to=False):
    return Result(code, out, err, to, 0.1)


def test_status_mapping():
    assert classify_status(R(to=True)) == RunStatus.TIMEOUT
    assert classify_status(R(0, "hi")) == RunStatus.OK
    assert classify_status(R(1, "", "Error 429 too many")) == RunStatus.RATE_LIMITED
    assert classify_status(R(1, "", "quota exceeded")) == RunStatus.RATE_LIMITED
    assert classify_status(R(1, "", "Not logged in")) == RunStatus.AUTH_ERROR
    assert classify_status(R(1, "", "401 Unauthorized")) == RunStatus.AUTH_ERROR
    assert classify_status(R(1, "", "boom")) == RunStatus.ERROR
    assert classify_status(R(0, "", "")) == RunStatus.ERROR


class EnvSup(Supervisor):
    """Supervisor that injects the fake env and records the agy prompt file at call time."""
    def __init__(self, env):
        super().__init__()
        self.env = env
        self.prompt_size = None

    def run(self, argv, cwd, timeout_s, stdin=None, env=None, replace_env=False):
        pf = Path(cwd) / ".lemma-prompt.md"
        if pf.exists():
            self.prompt_size = pf.stat().st_size
        return super().run(argv, cwd, timeout_s, stdin=stdin,
                             env=dict(env, PATH=self.env["PATH"]) if env is not None else self.env,
                             replace_env=replace_env)


def _cwd(tmp_path):
    cwd = tmp_path / "wd"
    cwd.mkdir()
    return cwd


@pytest.mark.parametrize("cli", ["claude", "codex", "agy"])
def test_run_with_fake_cli_ok(tmp_path, fake_path, cli):
    env = fake_path([{"cli": cli, "stdout": "hi"}])
    res = get_adapter(cli).run(EnvSup(env), "reviewer", SLOT, _cwd(tmp_path), "prompt", 30)
    assert res.status == RunStatus.OK and res.output == "hi"


def test_codex_out_file_outside_cwd_and_cleaned(tmp_path, fake_path):
    env = fake_path([{"cli": "codex", "stdout": "answer"}])
    cwd = _cwd(tmp_path)
    res = get_adapter("codex").run(EnvSup(env), "reviewer", SLOT, cwd, "x", 30)
    assert res.output == "answer"
    log = json.loads(Path(env["LEMMA_FAKE_LOG"]).read_text().splitlines()[0])
    out = Path(log["argv"][log["argv"].index("-o") + 1])
    assert not out.exists() and cwd not in out.parents


def test_detect(fake_path):
    env = fake_path([{"cli": "claude"}])
    assert get_adapter("claude").detect(EnvSup(env)) is True


@pytest.mark.parametrize("cli", ["claude", "codex", "agy"])
def test_large_prompt_reaches_cli_intact(tmp_path, fake_path, cli):
    big = "x" * (200 * 1024)
    env = fake_path([{"cli": cli, "stdout": "ok"}])
    cwd = _cwd(tmp_path)
    sup = EnvSup(env)
    res = get_adapter(cli).run(sup, "reviewer", SLOT, cwd, big, 30)
    assert res.status == RunStatus.OK
    log = json.loads(Path(env["LEMMA_FAKE_LOG"]).read_text().splitlines()[0])
    if cli == "agy":
        assert sup.prompt_size == 200 * 1024
        assert "./.lemma-prompt.md" in log["argv"][log["argv"].index("-p") + 1]
        assert not (cwd / ".lemma-prompt.md").exists()
    else:
        assert log["stdin_len"] == 200 * 1024


def test_auth_regex_ignores_ordinary_login_text():
    assert classify_status(R(1, "implemented the login page")) == RunStatus.ERROR


@pytest.mark.parametrize("msg", ["Please sign in", "Not logged in", "Invalid API key",
                                 "401 Unauthorized", "authentication failed"])
def test_auth_regex_matches_known_messages(msg):
    assert classify_status(R(1, "", msg)) == RunStatus.AUTH_ERROR
