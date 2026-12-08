# Lemma

Lemma lets one AI session plan a change with you, then hands the work to fresh command-line models from other families. They write the tests, build the code, review it and fix it, without you in the loop. You approve once. Lemma merges only what passes.

Philosophy: one mind holds the plan, many independent hands do the work. Nobody grades their own work. Proof over trust.

Status: local mode works now. Remote mode (push, pull requests, CI as the gate) is coming in a later release.

## Requirements

- Python 3.9 or newer (standard library only).
- git.
- At least two supported model CLIs, each signed in. Two families are enough for full independence, if both can do editing work. Antigravity (agy) 1.5.25 cannot keep edits inside the worktree, so Lemma uses it only for read-only roles (reviewers, lead questions). A Claude Code + agy setup therefore runs degraded: one family writes both tests and code, and reviewers still come from the other family.

## Install

Lemma is a skill pack for Claude Code, Codex and Antigravity (agy). See [INSTALL.md](INSTALL.md) for each host and for the manual path.

## The three skills

- `lemma-plan`: write the brief and plan with you, propose the model lineup, get the plan reviewed, run preflight, take your single approval.
- `lemma-build`: run the approved plan hands-off, watch progress, report, resume or clean up.
- `lemma-review`: get an independent cross-family review of a branch or a commit range. It changes nothing.

## How models are chosen

Lemma asks each installed CLI which models it offers. It scores them with LiveBench (CC BY 4.0, https://livebench.ai/). Scores ship in `data/livebench.json`. When the local copy is older than 7 days, or a model has no score, the lead refreshes it while planning. Nothing about you or your repo is sent.

Picking order:

1. A family different from the author of the work. Test writers differ from builders. Reviewers differ from builders and fixers.
2. The model with the top score for the role (LiveBench, or its name-pattern tier when unscored). Effort scales with the task's risk: trivial low, routine medium, high high (config can change these). Reviewers run one effort step above the builder where the model offers it.
3. Among equals, the CLI with the least work so far, to spread usage across subscriptions.

Review panels follow risk: trivial gets 1 reviewer (requirements & logic), routine 2 (requirements & logic, tests & CI), high 5 (requirements & logic, regression, robustness (blind), security, tests & CI). A task marked performance-sensitive also gets a performance reviewer.

The lineup is fixed at approval. Fallbacks only move to models that keep family independence.

## Safety

What Lemma enforces, and what it does not:

- Read-only roles cannot write, and edit roles write only inside their own worktree, through each CLI's own sandbox or permission flags. A CLI that cannot enforce a role is not used for it. Network is off for edit roles where the CLI supports it (Claude Code, Codex); agy has no network switch.
- Reading is not confined everywhere. Codex's read-only sandbox blocks writes and network, not reads: a codex goldfish can read any file your user can read. Claude Code reviewers are confined to their directory plus the diff's directory; agy reviewers get the same through per-run read grants.
- agy goldfish run with your own agy configuration (settings, MCP servers, plugins): agy 1.5.25 has no flag to ignore it. Claude Code and Codex goldfish ignore your user config.
- Environment secrets are withheld. Each goldfish gets an environment built from the allowlist in `data/env_allow.json`. A CLI's own credential variables reach only that CLI. CLI probes, goldfish and checks omit proxy settings that carry a username or password, so authenticated proxies are unavailable through those settings. Checks also omit variables containing a URL with userinfo, such as a username or password in `DATABASE_URL`. The `check_deny` patterns match names case-insensitively, with `check_allow` exceptions for CI context and AWS profile, region and endpoint settings. When a value is withheld because it contains userinfo, CLI warnings or check logs identify the variable by name.
- Checks run generated code as you. The checks you approve run in the task worktree, on code a goldfish wrote, with your user's file access and network. Lemma does not sandbox them. Review the plan's checks and only run Lemma on repos and tasks you would run that code for.
- Cloud-provider sign-in (Bedrock, Vertex, AWS or Google credential files) is not passed through: sign the CLI in with its own login.
- No orphans. If the parent session ends, every goldfish is killed.
- Lemma never touches your working tree. Work happens in separate worktrees.
- The runner never uses the network. Only the score refresh does, only at planning time.

## Contributing

See [AGENTS.md](AGENTS.md). Run the tests with `docker compose run --rm test`.

## License

Apache License 2.0. See LICENSE and NOTICE.
