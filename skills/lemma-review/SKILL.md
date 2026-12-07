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

1. `"$LEMMA" discover > "$OUT_BASE/discovered.json"` where `OUT_BASE="$REPO/.lemma/reviews/<YYYYMMDD-HHMMSS>"` (create it; add `.lemma/` to `.git/info/exclude` if it is not there).
2. Write `$OUT_BASE/slots.json`: for each persona of the panel (`requirements_logic`, `tests_ci`, `regression`, `robustness_blind`, `security`), an ordered list of slots `{"cli", "model", "effort", "family"}` from signed-in CLIs, **never of the author family**, strongest first, spread across families where possible. Effort: `medium` for trivial/routine, `high` for high. Optionally `"$LEMMA" scores` to rank models by their LiveBench snapshot.
3. If no model outside the author family is available, tell the user a cross-family review is not possible and stop.

## 3. Run

`"$LEMMA" review --repo "$REPO" --base <base> --head <head> --panel <trivial|routine|high> --author-family <family> --slots "$OUT_BASE/slots.json" --out "$OUT_BASE"`

Run it in the foreground (or the host's long-running mode, tied to this session); it can take several minutes per persona.

- stdout: per persona `slot` (the slot that answered), `verdict` (`APPROVE`, `CHANGES` or null) and `report` path, plus `summary` (a Markdown table).
- Exit 0: every persona gave a verdict. Exit 1: at least one gave none (say which). Exit 2: bad input such as an unknown ref or a bad slots file (stderr says what).

## 4. Summarise

Read every report. Show the user:
- the table: persona, CLI / model / effort, verdict;
- overall: **APPROVE** only if every persona approved; otherwise **CHANGES**;
- the findings that matter, grouped by severity, each with file:line and the persona that raised it; drop duplicates across personas;
- where the full reports are (`$OUT_BASE`).

Do not fix anything unless the user asks.
