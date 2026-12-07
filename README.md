# Lemma

Lemma lets one AI session plan a change with you, then hands the work to fresh command-line models from other families. They write the tests, build the code, review it and fix it, without you in the loop. You approve once. Lemma merges only what passes.

Philosophy: one mind holds the plan, many independent hands do the work. Nobody grades their own work. Proof over trust.

Status: local mode works now. Remote mode (push, pull requests, CI as the gate) is coming in a later release.

## Requirements

- Python 3 (standard library only).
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
2. The model and effort that fit the task's risk. Strong and high for hard work, mid and medium for routine, fast and low for trivial.
3. Among equals, the CLI with the least work so far, to spread usage across subscriptions.

The lineup is fixed at approval. Fallbacks only move to models that keep family independence.

## Safety

- Role contracts are enforced, not requested. Read-only roles cannot write. Edit roles write only inside their own worktree. Network is off where the CLI supports it. A CLI that cannot enforce a role is not used for it.
- Each goldfish gets an environment built from an allowlist. Your secrets stay out. A CLI's own credentials reach only that CLI.
- No orphans. If the parent session ends, every goldfish is killed.
- Lemma never touches your working tree. Work happens in separate worktrees.
- The runner never uses the network. Only the score refresh does, only at planning time.

## Contributing

See [AGENTS.md](AGENTS.md). Run the tests with `docker compose run --rm test`.

## License

Apache License 2.0. See LICENSE and NOTICE.
