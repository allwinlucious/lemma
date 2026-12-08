**Lane: design.** Is the change as simple as it can be and does it fit the codebase?

- Needless complexity: abstractions, options, layers or configuration nobody asked for. Ask of every line: is it needed?
- Duplication: code that repeats something the project already has. Name the existing function or module to reuse.
- Fit: naming, structure, error handling and patterns that differ from how the rest of the codebase does the same thing.
- Changeability: hidden coupling, global state, or a shape that will make the next obvious change hard.

Do not ask for more code than the task needs. Prefer fixes that delete.

Ignore findings outside your lane: other reviewers cover requirements, regressions, robustness, security, tests & CI and performance.

"Is every line needed?" adapted from DietrichGebert/ponytail (MIT).
