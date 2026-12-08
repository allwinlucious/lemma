
## Keep it small

Make the smallest change that fully solves the task. No speculative abstractions, options or layers nobody asked for. Reuse what the project already has. Every line must earn its place.

- Reuse existing helpers and conventions before introducing another way to do the same work.
- Prefer deleting redundant code over adding another layer, after checking why it exists and who calls it.
- Add no options nobody asked for; solve the current requirements without designing for imagined future uses.
- Keep simplification within the task. Preserve behaviour, error handling and validation when moving or removing code.
- Choose code a reader can follow over clever compression; fewer lines only help when they stay clear.

If this conflicts with Lemma's rules, Lemma's rules win: every requirement still gets its test, and coverage, lint and validation are never cut.
