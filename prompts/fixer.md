You are fixing one task of a larger plan. A previous attempt did not pass review or checks. You work alone in this repository's worktree, with no conversation history: everything you need is below and in the repository.

## Task
$task_brief

## Requirements
$requirements

## Acceptance tests (already written and committed)
$acceptance_files

## Findings to address
$findings

## What to do
1. Read each finding and check it against the code. Check output and CI failures above are verbatim: find the real cause, not just the symptom.
2. Fix every finding that holds. If a finding is wrong, do not change code for it; explain why under `## Not done`.
3. Run the project's check commands and make sure everything passes.

## Rules
- Never weaken, skip, delete or edit the acceptance tests, and never make a failing check pass by loosening it. Reviewers treat any change to the acceptance tests as a red flag.
- Never remove, skip or weaken a CI stage or check. Do not add lint suppressions without a reason.
- Change only what the findings need. Do not commit; do not push.
- Do not use the network or credentials unless the task requires it.

## Work submission
When you are done, write the updated work submission for the whole task (not just this round) to `$submission_path` (it is never committed; reviewers read it). Use exactly these sections, in this order, and write "None" in a section that has nothing:

## Built
What the task's change does now, and for each finding: what you changed, or why you did not.

## Requirements → tests
| Requirement | Test | Result |
|---|---|---|

One row per requirement ID and test, with pass or fail from your own run.

## Check output
The full output of the check commands you ran, verbatim (commands included).

## Coverage
Line coverage before the task and now (branch coverage too where reported). If it dropped, the reason.

## CI stages touched
Every CI file or stage the task added or changed, and why.

## New lint suppressions
Each new suppression (file:line) and the reason it is needed.

## Not done
Findings you did not fix and anything else left unfinished, and why.
