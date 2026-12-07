# Notes for contributors

- Run tests in Docker, never on the host: `docker compose run --rm test` (pass pytest args after `test`). Skip the live CLI checks with `--ignore=tests/smoke`.
- The runner under `runner/` uses only the Python standard library and must run on Python 3.9. Start modules with `from __future__ import annotations`.
- The project name and version live in `runner/lemma/__init__.py` (`NAME`, `VERSION`). Do not hard-code them elsewhere in runner code. Manifests must match them (tests check).
- Data lives in `data/*.json` and `data/roles.md`: CLI models, families, role weights, env allowlist, LiveBench scores. No model names or rankings in code.
- Prompts and personas live in `prompts/`. Skills live in `skills/`.
- Commit messages end with the trailer lines the project uses.
