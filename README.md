# Lemma

Lemma lets one AI session plan a change with you, then hands the work to fresh command-line models from other families. They write the tests, build the code, review it and fix it, without you in the loop. You approve once. Lemma merges only what passes.

Philosophy: one mind holds the plan, many independent hands do the work. Nobody grades their own work. Proof over trust.

Status: local mode works now. Remote mode (push, pull requests, CI as the gate) is coming in a later release.

## Requirements

- Python 3.9 or newer (standard library only).
- git.
- Supported model CLIs are Claude Code, Codex, Antigravity (agy), and Cursor (`cursor-agent`). Lemma runs Cursor reviewers in Ask mode (read-only) and Cursor writers (test writer, builder, fixer) with `--sandbox enabled`, which blocks the network and writes to your home folder; Lemma never passes `--force`. Known limits: Cursor's sandbox still allows writes under the system temp folders (even in Ask mode) and reads elsewhere on disk, looser than Lemma's Claude and Codex setups, so keep it in `last_resort_clis`. List Cursor in `last_resort_clis` to place its eligible models after models from other eligible CLIs.
- At least two supported model CLIs, each signed in. Two families are enough for full independence, if both can do editing work. Antigravity (agy) 1.5.25 cannot keep edits inside the worktree, so Lemma uses it only for read-only roles (reviewers, lead questions). A Claude Code + agy setup therefore runs degraded: one family writes both tests and code, and reviewers still come from the other family.

## Install

Lemma is a skill pack for Claude Code, Codex and Antigravity (agy). See [INSTALL.md](INSTALL.md) for each host and for the manual path.

## The three skills

- `lemma-plan`: write the brief and plan with you, propose the model lineup, get the plan reviewed, run preflight, take your single approval.
- `lemma-build`: run the approved plan hands-off, watch progress, report, resume or clean up.
- `lemma-review`: get an independent cross-family review of a branch or a commit range. It changes nothing.

## How models are chosen

Lemma asks each installed CLI which models it offers. It scores them with LiveBench (CC BY 4.0, https://livebench.ai/). Scores ship in `data/livebench.json`. When the local copy is older than 7 days, or a model has no score, the lead refreshes it while planning. Nothing about you or your repo is sent.

Grok models, including those offered through Cursor, belong to the `grok` family for independence checks.

Picking order:

1. A family different from the author of the work. Test writers differ from builders. Reviewers differ from builders and fixers.
2. An eligible pin takes precedence. For an unpinned reviewer slot, a family unused by earlier reviewers in the panel is preferred over a higher score.
3. The model with the top score for the role (LiveBench, or its name-pattern tier when unscored). Effort scales with the task's risk: trivial low, routine medium, high high (config can change these). Reviewers run one effort step above the builder where the model offers it.
4. Among equal scores, the CLI with the most quota left for that model. Unknown quota counts as 50% left. If quota is also tied, prefer the CLI with the fewest slots assigned so far, then sort by CLI name and model ID.

Review panels follow risk: trivial gets 1 reviewer (requirements & logic), routine 2 (requirements & logic, tests & CI), high 5 (requirements & logic, regression, robustness (blind), security, tests & CI). A task marked performance-sensitive also gets a performance reviewer.

The built-in review personas cover security, regression, tests, robustness, performance and simplicity, so extra review skills are optional. Each persona investigates its own lane; findings need a concrete failure scenario, and Minor findings do not block approval.

Code, blind and plan reviewers (including fallbacks) exclude the lead's CLI, reserved for the orchestrator; set `"lead_reviews": true` in config to opt in (default false). Lead goldfish are unchanged.

Writers (including builder/fixer fallbacks and the final test writer) also reserve the lead's CLI: it is used only when no other CLI can fill the slot under the family rules, with the note `lead CLI used as writer: no other CLI can write`. This takes precedence over pins and `last_resort_clis`. Set `"lead_writes": true` in user or repo config to restore the usual writer ordering (default false).

Reviewer and blind-reviewer efforts, including fallbacks and the step above the builder, are capped by `limits.max_reviewer_effort` (default `"high"`). Valid caps are `low`, `medium`, `high`, `xhigh`, `max`, and `ultra`. Reviewer pins can request an effort with a suffix such as `model-xhigh`; pins and risk-effort overrides above the cap are lowered with a lineup note. Models offering only efforts above the cap cannot review. Configure these settings in `.lemma/config.json` or your user config (`$XDG_CONFIG_HOME/lemma/config.json`, default `~/.config/lemma/config.json`); repo values override user values.

For each slot, `last_resort_clis` moves eligible models from the listed CLIs behind other eligible models, even if a listed model is pinned. To use Cursor as a last resort, put this in `.lemma/config.json`:

```json
{"last_resort_clis": ["cursor"]}
```

The lineup is fixed at approval. Fallbacks only move to models that keep family independence.

## Safety

What Lemma enforces, and what it does not:

- Read-only roles cannot write. Edit roles can write inside their own worktree, and Claude Code edit roles can also write to Claude's own per-user temporary directory through Bash. Lemma uses each CLI's sandbox or permission flags and skips CLIs that cannot enforce the role. Network is off for Claude Code, Codex and Cursor edit roles. agy has no network switch.
- Reading is not confined everywhere. Codex's read-only sandbox blocks writes and network, not reads: a codex goldfish can read any file your user can read. Claude Code reviewers are confined to their directory plus the diff's directory; agy reviewers get the same through per-run read grants.
- agy goldfish run with your own agy configuration (settings, MCP servers, plugins): agy 1.5.25 has no flag to ignore it. Claude Code and Codex goldfish ignore your user config.
- Each goldfish gets the shared environment variables in `data/env_allow.json` and only its CLI's own entries. Claude Code gets `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` and `CLAUDE_CONFIG_DIR`. Codex gets `OPENAI_API_KEY`, `OPENAI_BASE_URL` and `CODEX_HOME`. agy gets `GEMINI_API_KEY`, `GOOGLE_API_KEY` and `GOOGLE_CLOUD_PROJECT`. Cursor gets `CURSOR_API_KEY` and `GROK_BUILD_API_KEY`. Lemma filters out other credential and provider variables, including Bedrock and Vertex switches and cloud credential file paths. Sign in through the CLI's own login.
- Proxy settings without credentials and shared CA settings can reach every CLI. CLI probes, goldfish and checks omit proxy settings that carry a username or password. Checks also omit variables containing a URL with userinfo, such as a username or password in `DATABASE_URL`. The `check_deny` patterns match names case-insensitively, with `check_allow` exceptions for CI context and AWS profile, region and endpoint settings. When a value is withheld because it contains userinfo, CLI warnings or check logs identify the variable by name.
- Checks run generated code as you. The checks you approve run in the task worktree, on code a goldfish wrote, with your user's file access and network. Lemma does not sandbox them. Review the plan's checks and only run Lemma on repos and tasks you would run that code for.
- No orphans. If the parent session ends, every goldfish is killed.
- Lemma never touches your working tree. Work happens in separate worktrees.
- At planning time, LiveBench score refreshes use the network. By default, `lemma lineup` asks `codex app-server` for quota and reports the least remaining quota across the five-hour and weekly windows. If the probe fails or returns no usable window, Lemma reads the newest quota record under `$CODEX_HOME/sessions` (default `~/.codex/sessions`), considering only files modified in the last seven days and treating expired session windows as full. Other CLIs use `agy usage --json` and one small Claude Code Haiku call that uses quota. Use `lemma quota` to run the probes directly. Pass `--no-quota` to lineup to skip the probes or `--quota FILE` to use saved readings.

## Contributing

See [AGENTS.md](AGENTS.md). Run the tests with `docker compose run --rm test`.

## License

Apache License 2.0. See LICENSE and NOTICE.
