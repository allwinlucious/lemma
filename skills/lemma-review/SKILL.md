---
name: lemma-review
description: Use when the user wants an independent cross-family code review of the current branch or a given base..head range, by fresh reviewers from model families other than the code's author. Changes nothing; summarises verdicts and findings.
license: Apache-2.0
---

# Lemma: review

A standalone review. Fresh goldfish from other model families review committed code read-only, each in one persona lane. Nothing in the repo or the user's working tree changes.

## 1. Setup

1. Resolve the runner once: `LEMMA="<this skill's directory>/../../bin/lemma"` (absolute path). Every command below is `"$LEMMA" <subcommand>`.
2. `REPO=$(git rev-parse --show-toplevel)` (absolute).
3. Range: use the user's `base..head` if given. Otherwise head is the current branch and base is the branch it came from (usually the default branch, e.g. `main`); confirm with the user if unclear. Only commits are reviewed: if there are uncommitted changes, say they are not included.
4. Author family: the family of the model that wrote the code (ask if unknown; if you wrote it, your own family; for code written by hand use `human`). No reviewer comes from this family.
5. Panel, by size and risk of the change: `trivial` (requirements & logic), `routine` (requirements & logic, tests & CI, the default), `high` (requirements & logic, regression, robustness (blind), security, tests & CI). Tell the user `high` costs more usage.

## 2. Pick reviewers

Reuse the lineup proposer to get ranked slots; it never touches the repo.

1. `OUT_BASE="$REPO/.lemma/reviews/<YYYYMMDD-HHMMSS>"`; create it and add `.lemma/` to `.git/info/exclude` if it is not there.
2. `"$LEMMA" discover > "$OUT_BASE/discovered.json"`. You need a signed-in CLI with a model outside the author family; if there is none, tell the user a cross-family review is not possible and stop.
3. Write a throwaway `$OUT_BASE/draft.json` with one task whose `risk` equals the panel (`trivial`, `routine` or `high`). `lead` is the author's slot (for `human`, use your own slot); the check is never run:
   ```json
   {"schema": 1, "run_id": "review-<YYYYMMDD-HHMMSS>", "repo": "<REPO absolute>",
    "base_branch": "<base>", "mode": "local",
    "lead": {"cli": "<cli>", "model": "<model>", "effort": "high", "family": "<family>"},
    "requirements": [{"id": "R1", "text": "review"}],
    "checks": [{"name": "none", "cmd": "true"}],
    "tasks": [{"id": "T1", "title": "review", "depends_on": [], "requirements": ["R1"],
               "risk": "<panel>"}]}
   ```
4. `"$LEMMA" lineup --draft "$OUT_BASE/draft.json" --out "$OUT_BASE/lineup.json" --discovered "$OUT_BASE/discovered.json"` (exit 1: no usable model, stop; exit 2: fix the draft per stderr).
   Lineup checks each available CLI's quota. The Claude check makes one small Haiku call that uses quota. Use `--no-quota` to skip the probes or `--quota FILE` to use saved readings.
5. Write `$OUT_BASE/slots.json`: for each persona in `lineup.T1.reviewers` of `lineup.json`, its ordered slot list **with every slot of the author family removed**. If a persona's list becomes empty, fill it from the remaining non-author slots of the other personas, then of `lineup.T1.test_writer` and `lineup.T1.builder`.

6. If the code under review is untrusted (from outside contributors, an unknown branch) and any slot in `slots.json` uses `codex`, warn the user first: codex's read-only sandbox blocks writes and network but not reads, so a codex reviewer can read any file the user can, and a prompt injection in the code could steer what it reads into its report. Offer to drop the codex slots.

## 3. Run

`"$LEMMA" review --repo "$REPO" --base <base> --head <head> --panel <trivial|routine|high> --author-family <family> --slots "$OUT_BASE/slots.json" --out "$OUT_BASE"`

Run it in the foreground (or the host's long-running mode, tied to this session); it can take several minutes per persona.

- stdout: `personas` maps each persona to `slot` (the slot that answered), `verdict` (`APPROVE`, `CHANGES` or null) and `report` (path); `summary` is the path of `summary.md`, a Markdown table of them.
- Exit 0: every persona gave a verdict. Exit 1: at least one gave none (say which). Exit 2: bad input such as an unknown ref or a bad slots file (stderr says what).

## 4. Summarise

Read every report. Show the user:
- the table: persona, CLI / model / effort, verdict;
- overall: **APPROVE** only if every persona approved; otherwise **CHANGES**;
- the findings that matter, grouped by severity, each with file:line and the persona that raised it; drop duplicates across personas;
- where the full reports are (`$OUT_BASE`).

Do not fix anything unless the user asks.
