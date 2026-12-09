import json
from pathlib import Path

import pytest

from lemma.adapters import get_adapter
from lemma.adapters.base import (ROLE_EDIT, ROLE_READ_ONLY, RunStatus, classify_status)
from lemma.manifest import CLIS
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
    assert b[b.index("--tools") + 1] == "Read,Grep,Glob,Edit,Write,Bash"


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
    a, stdin = _argv("agy", "reviewer", slot)
    assert stdin is None
    assert a[a.index("--model") + 1] == "gemini-4-neon-low"
    assert a[a.index("--mode") + 1] == "plan" and "--sandbox" not in a
    assert a[a.index("--print-timeout") + 1] == "60s"
    # no read_dirs given: cwd only (reads outside need read_file(<dir>) rules, see below)
    assert json.loads(a[a.index("--settings") + 1]) == {"permissions": {"allow": []}}
    plain, _ = _argv("agy", "reviewer", dict(SLOT, model="gemini-3"))
    assert plain[plain.index("--model") + 1] == "gemini-3-high"  # R6


@pytest.mark.parametrize("cli", CLIS)
def test_no_bypass_flags_ever(cli):
    for role in ALL_ROLES:
        if cli == "agy" and role in ROLE_EDIT:
            with pytest.raises(ValueError, match="cannot enforce"):
                _argv(cli, role)
            continue
        a, _ = _argv(cli, role)
        assert not any("dangerously" in x or "bypass" in x.lower() for x in a)
        assert "danger-full-access" not in a
        if cli == "cursor":
            if role in ROLE_READ_ONLY:
                assert _values(a, "--mode") == ["ask"] and "--sandbox" not in a
            else:
                assert _values(a, "--sandbox") == ["enabled"] and "--mode" not in a
            assert not set(CURSOR_FORBIDDEN) & set(a)
            assert "disabled" not in _values(a, "--sandbox")


def test_plan_reviewer_is_read_only():
    assert "plan_reviewer" in ROLE_READ_ONLY and "plan_reviewer" in ALL_ROLES


def _settings(a):
    return json.loads(a[a.index("--settings") + 1])


def test_claude_edit_role_sandbox_settings():
    for role in sorted(ROLE_EDIT):
        a, _ = _argv("claude", role)
        sb = _settings(a)["sandbox"]
        assert sb["enabled"] is True
        assert sb["failIfUnavailable"] is True
        assert sb["allowUnsandboxedCommands"] is False
        assert sb["network"]["allowedDomains"] == []
        assert sb["network"]["strictAllowlist"] is True
        # no filesystem keys: Bash writes stay at the default scope, cwd plus a per-user temp dir
        assert "filesystem" not in sb
        assert a[a.index("--permission-mode") + 1] == "acceptEdits"
        assert a[a.index("--allowedTools") + 1] == "Read,Grep,Glob,Edit,Write,Bash"
        # host smoke (2.1.337): without --restricted, acceptEdits + prompts none still let the
        # Write tool create a file outside the worktree; --restricted confines file tools to
        # the working directory and needs --tools to keep Bash
        assert "--restricted" in a
        assert a[a.index("--tools") + 1] == "Read,Grep,Glob,Edit,Write,Bash"
        denied = a[a.index("--disallowedTools") + 1].split(",")
        assert {"Bash(git push:*)", "Bash(git remote:*)", "WebFetch", "WebSearch"} <= set(denied)
        assert "bypassPermissions" not in a


def test_claude_read_only_role_no_web():
    for role in sorted(ROLE_READ_ONLY):
        a, _ = _argv("claude", role)
        assert a[a.index("--tools") + 1] == "Read,Grep,Glob"
        assert set(a[a.index("--disallowedTools") + 1].split(",")) == {"WebFetch", "WebSearch"}
        assert "--permission-mode" not in a and "--allowedTools" not in a


def test_claude_no_user_layers_mcp_or_prompts_every_role():
    for role in ALL_ROLES:
        a, _ = _argv("claude", role)
        assert a[a.index("--setting-sources") + 1] == ""
        assert "--strict-mcp-config" in a and "--mcp-config" not in a
        assert a[a.index("--permission-prompts") + 1] == "none"


def test_codex_ignores_user_config_every_role():
    for role in ALL_ROLES:
        a, _ = _argv("codex", role)
        assert "--ignore-user-config" in a
        assert a.index("--ignore-user-config") < a.index("-")


def test_codex_edit_role_network_off():
    for role in sorted(ROLE_EDIT):
        a, _ = _argv("codex", role)
        assert a[a.index("-s") + 1] == "workspace-write"
        cs = [a[i + 1] for i, x in enumerate(a) if x == "-c"]
        assert "sandbox_workspace_write.network_access=false" in cs
        # host smoke (0.172.0): $TMPDIR and /tmp are writable by default, outside the worktree
        assert "sandbox_workspace_write.exclude_tmpdir_env_var=true" in cs
        assert "sandbox_workspace_write.exclude_slash_tmp=true" in cs
    for role in sorted(ROLE_READ_ONLY):
        a, _ = _argv("codex", role)
        assert a[a.index("-s") + 1] == "read-only"
        assert not any("network_access" in x for x in a)


def test_agy_plan_reviewer_is_plan_mode():
    a, _ = _argv("agy", "plan_reviewer")
    assert a[a.index("--mode") + 1] == "plan" and "--sandbox" not in a
    assert _settings(a) == {"permissions": {"allow": []}}


CAPS = {"read_only", "worktree_edits", "network_off", "per_run_grants"}


def test_capabilities_shape_and_values():
    for cli in CLIS:
        caps = get_adapter(cli).capabilities()
        assert set(caps) == CAPS and all(isinstance(v, bool) for v in caps.values())
    assert all(get_adapter("codex").capabilities().values())
    assert all(get_adapter("claude").capabilities().values())
    agy = get_adapter("agy").capabilities()
    assert agy["network_off"] is False
    # host smoke (1.5.25): sandboxed shell could still write to $TMPDIR, ~/Library/Caches
    assert agy["worktree_edits"] is False
    assert agy["read_only"] and agy["per_run_grants"]


@pytest.mark.parametrize("cli", CLIS)
def test_can_enforce_per_role(cli):
    ad = get_adapter(cli)
    for role in ALL_ROLES:
        want = not (cli == "agy" and role in ROLE_EDIT)
        assert ad.can_enforce(role) is want, (cli, role)


def test_can_enforce_follows_capabilities():
    from lemma.adapters.base import Adapter

    class NoEdits(Adapter):
        def capabilities(self):
            return {"read_only": True, "worktree_edits": False,
                    "network_off": True, "per_run_grants": True}

    class NoReadOnly(Adapter):
        def capabilities(self):
            return {"read_only": False, "worktree_edits": True,
                    "network_off": True, "per_run_grants": True}

    for role in ROLE_EDIT:
        assert NoEdits().can_enforce(role) is False
        assert NoReadOnly().can_enforce(role) is True
    for role in ROLE_READ_ONLY:
        assert NoEdits().can_enforce(role) is True
        assert NoReadOnly().can_enforce(role) is False
    assert NoEdits().can_enforce("unknown_role") is False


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


@pytest.mark.parametrize("cli", CLIS)
def test_run_with_fake_cli_ok(tmp_path, fake_path, cli):
    adapter = get_adapter(cli)
    env = fake_path([{"cli": adapter.binary or cli, "stdout": "hi"}])
    res = adapter.run(EnvSup(env), "reviewer", SLOT, _cwd(tmp_path), "prompt", 30)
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
    assert get_adapter("claude").detect(EnvSup(env)).installed is True


@pytest.mark.parametrize("cli", CLIS)
def test_large_prompt_reaches_cli_intact(tmp_path, fake_path, cli):
    big = "x" * (200 * 1024)
    adapter = get_adapter(cli)
    env = fake_path([{"cli": adapter.binary or cli, "stdout": "ok"}])
    cwd = _cwd(tmp_path)
    if cli == "cursor":
        # Capture stdin in the executable shim before the scenario fake runs.
        shim = Path(env["PATH"].split(":", 1)[0]) / adapter.binary
        shim.write_text("#!/bin/sh\ncat > cursor.stdin\n" + shim.read_text().split("\n", 1)[1])
    sup = EnvSup(env)
    res = adapter.run(sup, "reviewer", SLOT, cwd, big, 30)
    assert res.status == RunStatus.OK
    log = json.loads(Path(env["LEMMA_FAKE_LOG"]).read_text().splitlines()[0])
    if cli == "agy":
        assert sup.prompt_size == 200 * 1024
        assert "./.lemma-prompt.md" in log["argv"][log["argv"].index("-p") + 1]
        assert not (cwd / ".lemma-prompt.md").exists()
    elif cli == "cursor":
        assert (cwd / "cursor.stdin").read_bytes() == big.encode("utf-8")
        assert log["argv"][-2:] == ["--workspace", str(cwd)]
        assert _values(log["argv"], "--mode") == ["ask"]
    else:
        assert log["stdin_len"] == 200 * 1024


def test_auth_regex_ignores_ordinary_login_text():
    assert classify_status(R(1, "implemented the login page")) == RunStatus.ERROR


@pytest.mark.parametrize("msg", ["Please sign in", "Not logged in", "Invalid API key",
                                 "401 Unauthorized", "authentication failed"])
def test_auth_regex_matches_known_messages(msg):
    assert classify_status(R(1, "", msg)) == RunStatus.AUTH_ERROR


# --- review round 1: read scope, blind reviewer, goldfish TMPDIR --------------------------

def _argv_rd(cli, role, read_dirs):
    return get_adapter(cli).argv(role, SLOT, Path("/w"), "p", Path("/o/out.txt"), 60,
                                 read_dirs=read_dirs)


def _all(a, flag):
    return [a[i + 1] for i, x in enumerate(a) if x == flag]


def test_claude_reviewer_reads_only_cwd_and_read_dirs():
    for role in ("reviewer", "lead", "plan_reviewer"):
        a, _ = _argv_rd("claude", role, [Path("/run/T1")])
        assert "--restricted" in a  # file tools confined to cwd + --add-dir
        assert _all(a, "--add-dir") == ["/run/T1"]
        assert "--allowedTools" not in a  # no blanket Read anywhere
        assert a[a.index("--tools") + 1] == "Read,Grep,Glob"
    a, _ = _argv_rd("claude", "reviewer", [])
    assert "--add-dir" not in a and "--restricted" in a


def test_claude_blind_reviewer_ignores_read_dirs():
    a, _ = _argv_rd("claude", "blind_reviewer", [Path("/run/T1")])
    assert "--restricted" in a and "--add-dir" not in a and "--allowedTools" not in a


def test_agy_reviewer_reads_only_read_dirs():
    a, _ = _argv_rd("agy", "reviewer", [Path("/run/T1"), Path("/x")])
    assert _settings(a) == {"permissions": {"allow": ["read_file(/run/T1)", "read_file(/x)"]}}
    a, _ = _argv_rd("agy", "reviewer", [])
    assert _settings(a) == {"permissions": {"allow": []}}


def test_agy_blind_reviewer_ignores_read_dirs():
    a, _ = _argv_rd("agy", "blind_reviewer", [Path("/run/T1")])
    assert _settings(a) == {"permissions": {"allow": []}}


def test_codex_read_dirs_change_nothing():
    # codex read-only can read the whole disk anyway (sandbox: read-only, network off);
    # blindness for codex is prompt-level only (documented)
    assert _argv_rd("codex", "reviewer", [Path("/run/T1")]) == _argv("codex", "reviewer")


@pytest.mark.parametrize("cli", CLIS)
def test_edit_role_tmpdir_inside_worktree(tmp_path, fake_path, cli):
    dump = tmp_path / "env.json"
    adapter = get_adapter(cli)
    env = fake_path([{"cli": adapter.binary or cli, "stdout": "ok", "dump_env": str(dump)}])
    cwd = _cwd(tmp_path)
    if cli == "agy":
        with pytest.raises(ValueError, match="cannot enforce"):
            adapter.run(EnvSup(env), "builder", SLOT, cwd, "p", 30)
        assert not dump.exists() and not (cwd / ".lemma-tmp").exists()
        return
    adapter.run(EnvSup(env), "builder", SLOT, cwd, "p", 30)
    got = json.loads(dump.read_text())
    assert got["TMPDIR"] == str(cwd / ".lemma-tmp")
    assert not (cwd / ".lemma-tmp").exists()  # removed after the run


def test_read_only_role_keeps_tmpdir(tmp_path, fake_path, monkeypatch):
    monkeypatch.setenv("TMPDIR", "/somewhere/tmp")
    dump = tmp_path / "env.json"
    env = fake_path([{"cli": "claude", "stdout": "ok", "dump_env": str(dump)}])
    cwd = _cwd(tmp_path)
    get_adapter("claude").run(EnvSup(env), "reviewer", SLOT, cwd, "p", 30)
    assert json.loads(dump.read_text())["TMPDIR"] == "/somewhere/tmp"
    assert not (cwd / ".lemma-tmp").exists()


def test_run_passes_read_dirs_to_argv(tmp_path, fake_path):
    env = fake_path([{"cli": "claude", "stdout": "ok"}])
    get_adapter("claude").run(EnvSup(env), "reviewer", SLOT, _cwd(tmp_path), "p", 30,
                              read_dirs=[tmp_path / "rd"])
    log = json.loads(Path(env["LEMMA_FAKE_LOG"]).read_text().splitlines()[0])
    assert _all(log["argv"], "--add-dir") == [str(tmp_path / "rd")]


def test_agy_read_dirs_resolved(tmp_path, monkeypatch):
    # R3: agy matches read_file grants against resolved absolute paths.
    monkeypatch.chdir(tmp_path)
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    a, _ = _argv_rd("agy", "reviewer", [Path("link")])
    assert _settings(a) == {"permissions": {"allow": ["read_file(%s)" % real.resolve()]}}


def test_tracked_lemma_tmp_dir_is_left_alone(tmp_path, fake_path):
    env = fake_path([{"cli": "codex", "stdout": "ok"}])
    cwd = _cwd(tmp_path)
    (cwd / ".lemma-tmp").mkdir()
    (cwd / ".lemma-tmp" / "keep.txt").write_text("user file\n")
    get_adapter("codex").run(EnvSup(env), "builder", SLOT, cwd, "p", 30)
    assert (cwd / ".lemma-tmp" / "keep.txt").read_text() == "user file\n"


def test_no_out_dir_leak_when_tmp_setup_fails(tmp_path, fake_path, monkeypatch):
    import tempfile as tf
    made = []
    real = tf.mkdtemp

    def spy(*a, **kw):
        made.append(real(*a, **kw))
        return made[-1]

    monkeypatch.setattr("lemma.adapters.base.tempfile.mkdtemp", spy)
    env = fake_path([{"cli": "codex", "stdout": "ok"}])
    missing = tmp_path / "no-such-dir"
    with pytest.raises(OSError):
        get_adapter("codex").run(EnvSup(env), "builder", SLOT, missing, "p", 30)
    assert made and not any(Path(d).exists() for d in made)


# --- final review: agy effort, auth classification ----------------------------------------

def test_agy_discovered_model_gets_effort_suffix():
    # discovery stores bare ids; the lineup slot carries the listed efforts; argv appends
    # -<effort> for the selected combination
    from lemma.config import DEFAULTS
    from lemma.lineup import propose
    ad = get_adapter("agy")
    listing = (Path(__file__).parent / "fixtures" / "discovery" / "agy_models.txt").read_text()
    ad._cached = (Result(0, listing, "", False, 0.1), True)
    agy_models = ad.models(None)
    neon = next(m for m in agy_models if m.id == "gemini-4-neon")
    assert (neon.family, neon.tier) == ("gemini", "strong")
    from lemma.adapters.base import ModelInfo
    claude = ModelInfo("claude-opus-5-5", "claude", "claude", "strong", "claude-opus-5-5",
                       ["low", "medium", "high", "xhigh", "max"])
    task = {"id": "T1", "risk": "routine", "panel": []}
    res = propose([task], {"cli": "claude", "model": "opus", "effort": "high",
                           "family": "claude"},
                  [claude] + [m for m in agy_models if m.family == "gemini"],
                  {"models": {}}, dict(DEFAULTS),
                  lambda c, role: get_adapter(c).can_enforce(role))
    rev = res["lineup"]["T1"]["reviewers"]["requirements_logic"][0]
    assert rev["cli"] == "agy" and rev["effort"] in rev["efforts"]
    a, _ = get_adapter("agy").argv("reviewer", rev, Path("/w"), "p", Path("/o"), 60)
    assert a[a.index("--model") + 1] == "%s-%s" % (rev["model"], rev["effort"])


@pytest.mark.parametrize("metadata", [{}, {"efforts": []}, {"efforts": ["low"]}])
def test_agy_bare_model_gets_effort_suffix(metadata):
    # R6: hand-written and stale slots still invoke the requested effort.
    argv, _ = _argv("agy", "reviewer", dict(SLOT, model="gemini-4-neon", **metadata))
    assert argv[argv.index("--model") + 1] == "gemini-4-neon-high"


def test_agy_suffixed_model_effort_swapped():
    # R6
    argv, _ = _argv("agy", "reviewer", dict(SLOT, model="gemini-4-neon-low"))
    assert argv[argv.index("--model") + 1] == "gemini-4-neon-high"


def test_agy_max_suffix_swapped():
    a, _ = _argv("agy", "reviewer", dict(SLOT, model="gemini-4-neon-max", effort="low"))
    assert a[a.index("--model") + 1] == "gemini-4-neon-low"


def test_auth_words_in_project_output_on_stdout_are_not_auth():
    out = "FAILED tests/test_api.py::test_login - 401 Unauthorized\n1 failed\n"
    assert classify_status(R(1, out)) == RunStatus.ERROR
    assert classify_status(R(1, "401 Unauthorized")) == RunStatus.ERROR
    assert classify_status(R(1, "", "401 Unauthorized")) == RunStatus.AUTH_ERROR


def test_auth_on_stderr():
    # R7
    assert classify_status(R(1, err="Please run /login")) == RunStatus.AUTH_ERROR


@pytest.mark.parametrize("message", ["Please run /login", "Please sign in",
                                     "Not logged in", "Invalid API key"])
def test_auth_line_on_stdout(message):
    # R7: the CLI message can occur after other output.
    assert classify_status(R(1, "Starting reviewer\n" + message + "\n")) == RunStatus.AUTH_ERROR


def test_auth_phrase_inside_test_output_is_error():
    # R7
    assert classify_status(R(1, 'AssertionError: expected "Please sign in"')) == RunStatus.ERROR


def test_codex_usage_limit_is_rate_limited_not_auth():
    # R15
    stderr = "ERROR: You’ve hit your usage limit. Upgrade to Pro (...) or try again at 10:42 PM."
    assert classify_status(R(1, err=stderr)) == RunStatus.RATE_LIMITED


CLAUDE_CREDITS = ("Fable 5.2 requires usage credits. Switch to another model, or manage "
                  "usage credits at https://claude.ai/settings/usage?from=cc_cli_limit_message, "
                  "to continue.")


def test_claude_requires_credits_unavailable():
    # R15: the CLI returns success for this refusal.
    assert classify_status(R(0, CLAUDE_CREDITS)) == RunStatus.UNAVAILABLE


def test_successful_report_quoting_credit_message_is_ok():
    # R15
    assert classify_status(R(0, "I documented this error:\n" + CLAUDE_CREDITS)) == RunStatus.OK


@pytest.mark.parametrize("message", ["Error: insufficient_quota", "Model requires usage credits"])
def test_credit_failure_on_stderr_marks_model_unavailable(message):
    assert classify_status(R(1, err=message)) == RunStatus.UNAVAILABLE


@pytest.mark.parametrize(("stdout", "output", "status"), [
    ("progress", "insufficient_quota", RunStatus.UNAVAILABLE),
    ("progress", "429 too many requests", RunStatus.RATE_LIMITED),
    ("progress", "Please run /login", RunStatus.AUTH_ERROR),
    ("Please run /login", "closing", RunStatus.AUTH_ERROR),
    ("progress", 'AssertionError: expected "Please sign in"', RunStatus.ERROR),
])
def test_failure_diagnostics_use_stdout_and_output_file(stdout, output, status):
    assert classify_status(R(1, stdout), output) == status


CURSOR_SLOT = {"cli": "cursor", "model": "grok-4.7", "effort": "high", "family": "grok",
               "efforts": ["low", "medium", "high", "xhigh"]}
CURSOR_FORBIDDEN = ("--force", "-f", "--yolo", "--approve-mcps", "--sandbox=disabled")


def _cursor_argv(role, slot=CURSOR_SLOT, read_dirs=(), prompt="the prompt"):
    return get_adapter("cursor").argv(role, slot, Path("/w"), prompt, Path("/o/out.txt"), 60,
                                      read_dirs=read_dirs)


def _values(a, flag):
    return [a[i + 1] for i, x in enumerate(a) if x == flag]


def test_cursor_reviewer_argv_read_only():
    """R1: read-only roles run in ask mode, prompt last, never with a bypass flag."""
    for role in sorted(ROLE_READ_ONLY):
        a, stdin = _cursor_argv(role)
        assert a[0] == "cursor-agent" and "-p" in a and "--trust" in a
        assert _values(a, "--output-format") == ["text"]
        assert _values(a, "--model") == ["grok-4.7-high"]
        assert _values(a, "--mode") == ["ask"]
        assert _values(a, "--workspace") == ["/w"]
        assert a[-1] == "the prompt" and a.count("the prompt") == 1 and stdin is None
        assert not set(CURSOR_FORBIDDEN) & set(a)
        assert "disabled" not in _values(a, "--sandbox")
        assert "--add-dir" not in a


def test_cursor_argv_bare_model_has_no_effort_suffix():
    """R1: a bare id (efforts []) is passed as offered, marked by bare_model as for agy."""
    slot = dict(CURSOR_SLOT, model="gpt-5.2", bare_model="gpt-5.2", family="gpt", efforts=[])
    a, _ = _cursor_argv("reviewer", slot)
    assert _values(a, "--model") == ["gpt-5.2"]


def test_cursor_workspace_and_add_dir_absolute_for_relative_cwd(tmp_path, monkeypatch):
    # R3: cursor-agent receives canonical paths even when invoked through a relative symlink.
    monkeypatch.chdir(tmp_path)
    real = tmp_path / "run"
    for name in ("worktree", "diffs", "reports"):
        (real / name).mkdir(parents=True)
    link = Path("current")
    link.symlink_to(real, target_is_directory=True)
    argv, _ = get_adapter("cursor").argv(
        "reviewer", CURSOR_SLOT, link / "worktree", "p", Path("out"), 60,
        read_dirs=[link / "diffs", link / "reports"])
    assert _values(argv, "--workspace") == [str(real.resolve() / "worktree")]
    assert _values(argv, "--add-dir") == [str(real.resolve() / d) for d in ("diffs", "reports")]


def test_cursor_reviewer_adds_each_read_dir():
    """R1: one --add-dir per read_dirs entry, before the prompt."""
    a, _ = _cursor_argv("reviewer", read_dirs=[Path("/d/one"), Path("/d/two")])
    assert _values(a, "--add-dir") == ["/d/one", "/d/two"]
    assert a[-1] == "the prompt"


def test_cursor_blind_reviewer_no_add_dir():
    """R1: a blind reviewer ignores read_dirs."""
    a, _ = _cursor_argv("blind_reviewer", read_dirs=[Path("/d/one")])
    assert "--add-dir" not in a and "/d/one" not in a
    assert _values(a, "--mode") == ["ask"] and _values(a, "--workspace") == ["/w"]


def test_cursor_capabilities_sandboxed_edits():
    """Edit roles run in Cursor's sandbox (verified on the host), so every role is enforceable."""
    ad = get_adapter("cursor")
    assert ad.cli == "cursor"
    caps = ad.capabilities()
    assert set(caps) == CAPS and all(isinstance(v, bool) for v in caps.values())
    assert caps["read_only"] is True and caps["worktree_edits"] is True
    assert caps["network_off"] is True
    for role in ALL_ROLES:
        assert ad.can_enforce(role) is True, role


def test_cursor_edit_roles_use_sandbox_not_ask_mode():
    for role in ("builder", "fixer", "test_writer"):
        a, _ = _cursor_argv(role)
        assert _values(a, "--sandbox") == ["enabled"], role
        assert "--mode" not in a and not set(CURSOR_FORBIDDEN) & set(a), role
        assert _values(a, "--workspace") == ["/w"], role


def test_cursor_edit_contract_is_covered_by_host_smoke():
    root = Path(__file__).resolve().parent.parent
    script = (root / "tests/smoke/enforce.sh").read_text(encoding="utf-8")
    models = script.split("MODELS =", 1)[1].split("ONLY =", 1)[0]
    assert '"cursor":' in models, "the smoke matrix must include Cursor"
    loop = script.rsplit("for cli in MODELS:", 1)[1]
    assert "cursor" not in loop.lower(), "the smoke loop must not special-case Cursor"
    assert 'else:\n        check_escape(cli)\n        check_network(cli)' in loop

    readme = (root / "tests/smoke/README.md").read_text(encoding="utf-8").lower()
    results = readme.split("## host enforcement results", 1)[1]
    cursor_rows = []
    for line in results.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 3 and cells[0].partition(" ")[0] in ("cursor", "cursor-agent"):
            cursor_rows.append((cells[1], cells[2]))
    for check in ("builder edit inside worktree", "builder temp files", "builder network"):
        assert any(check in name and result == "pass" for name, result in cursor_rows), (
            f"missing recorded Cursor PASS row for {check}")
    # Known, documented exception: Cursor's sandbox allows writes under the system temp
    # folders. The row must say so; it must never be recorded as a plain PASS.
    outside = [result for name, result in cursor_rows if "builder write outside worktree" in name]
    assert outside and all(r.startswith("known exception") and "temp" in r for r in outside)


def test_cursor_run_invokes_cursor_agent(tmp_path, fake_path):
    """R1: the cli is `cursor`, the binary run is `cursor-agent`."""
    env = fake_path([{"cli": "cursor-agent", "stdout": "hi"}])
    res = get_adapter("cursor").run(EnvSup(env), "reviewer", CURSOR_SLOT, _cwd(tmp_path),
                                    "prompt", 30)
    assert res.status == RunStatus.OK and res.output == "hi"
    log = json.loads(Path(env["LEMMA_FAKE_LOG"]).read_text().splitlines()[0])
    assert log["argv"][0] == "cursor-agent" and log["argv"][-1] == "prompt"


def test_cursor_effort_suffix_replaced():
    slot = dict(CURSOR_SLOT, model="grok-4.7-high", effort="low")
    a, _ = _cursor_argv("reviewer", slot)
    assert _values(a, "--model") == ["grok-4.7-low"]
