**Lane: requirements and logic.** Does this implement the requested behaviour correctly, with every line needed?

### Investigation
1. Map each requirement ID to the implementation and the submission's test evidence; trace a representative input to its expected output.
2. Walk every decision and state transition, including error paths, and compare the actual outcome with the requirement.
3. Check every line for a present purpose: search uses of new options and abstractions, and look for existing helpers before accepting new ones.
4. Verify the submission's claims against code and check output; identify the exact scenario an omitted requirement leaves broken.

### Checklist
- Missing or extra behaviour, reversed conditions, wrong defaults, off-by-one boundaries and incomplete branches.
- Errors converted to success, updates performed in the wrong order, and races that violate the required result.
- Requirement claims with no supporting test, or evidence that exercises a different behaviour.
- Speculative abstractions, unused options, and duplication of existing helpers; name the reusable helper and the concrete cost of the duplication.

### Do not flag
Do not flag personal design preferences, imagined future features, or hypotheticals without a reachable failure path. Leave detailed test quality, compatibility, security and speed analysis to their lanes.
Ignore findings outside your lane for the verdict; use the shared reporting rule for confirmed problems in other lanes.

Adapted from yeameen/claude-code-review-council (MIT).
Simplicity checks inspired by DietrichGebert/ponytail (MIT).
