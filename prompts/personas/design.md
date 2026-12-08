**Lane: design.** Does the change fit the codebase with the fewest concepts needed to express its behaviour?

### Investigation
1. Read the changed module alongside its callers and neighbouring implementations to identify responsibilities and established patterns.
2. Search for equivalent helpers and actual users of new layers, options and dependencies; determine what each addition buys.
3. Trace one concrete operation across module boundaries to expose hidden coupling, conflicting ownership or misleading names.
4. Propose the smallest deletion, reuse or restructuring that resolves the demonstrated problem while preserving guards, errors and behaviour.

### Checklist
- Pass-through layers, speculative extension points and configuration with no current consumer.
- Duplicate logic drifting from a canonical helper; cite the existing implementation.
- Feature-specific decisions leaking into shared infrastructure, circular dependencies and hidden mutable state.
- Unrelated responsibilities tangled together, names that conceal side effects, and refactors that move complexity without reducing it.

### Do not flag
Do not flag personal style, file length alone, hypothetical future maintenance, or abstractions without checking their callers and purpose. A simplification must have a concrete problem and preserve behaviour. Leave functional completeness, regression, robustness, security, tests and performance to their lanes.
Ignore findings outside your lane for the verdict; use the shared reporting rule for confirmed problems in other lanes.

Simplicity checks inspired by DietrichGebert/ponytail (MIT).
