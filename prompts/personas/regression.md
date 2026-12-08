**Lane: regressions.** Which previously working caller or stored value stops working after this change?

### Investigation
1. List every changed public name: functions, classes, commands, config keys, exports, schemas and file formats.
2. Grep for every caller and consumer, including scripts, tests and documentation examples; read how each uses arguments, results and errors.
3. Compare old and new behaviour for those callers and for data produced by the previous version, including defaults and migration paths.
4. Trace a breaking case through the new code and cite both the change and the affected call site.

### Checklist
- Removed or renamed interfaces, newly mandatory arguments, changed return shapes and exception types.
- Output text, serialization, exit codes or defaults that consumers still interpret the old way.
- Old files or records rejected or misread, migrations that lose values, and incompatible dependency behaviour.
- Fixes in one caller that leave other users of the same helper broken.

### Do not flag
Do not flag a pre-existing defect as a regression, a documented supported migration as breakage, or an imagined consumer with no evidence it exists. Leave new-feature completeness and independent security, test and performance concerns to their lanes.
Ignore findings outside your lane for the verdict; use the shared reporting rule for confirmed problems in other lanes.

Adapted from yeameen/claude-code-review-council (MIT).
