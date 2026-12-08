# Install

You need Python 3.9 or newer, git, and at least two signed-in model CLIs. Lemma supports Claude Code, Codex, Antigravity (agy), and Cursor.

## Claude Code

```
/plugin marketplace add allwinlucious/lemma
/plugin install lemma@lemma
```

## Codex

Link each folder in `skills/` into `~/.agents/skills/`. The loop replaces existing symlinks and reports other collisions.

```sh
git clone https://github.com/allwinlucious/lemma
mkdir -p "$HOME/.agents/skills"
for skill in "$PWD/lemma/skills/"*; do
    [ -d "$skill" ] || continue
    dest="$HOME/.agents/skills/${skill##*/}"
    if [ -L "$dest" ]; then
        ln -sfn "$skill" "$dest"
    elif [ -e "$dest" ]; then
        printf 'Skipping existing path: %s\n' "$dest" >&2
    else
        ln -s "$skill" "$dest"
    fi
done
```

## Antigravity (agy)

```
agy plugin install https://github.com/allwinlucious/lemma
```

## Cursor

Install `cursor-agent` on your PATH and sign in. Lemma runs Cursor reviewers in Ask
mode (read-only). Cursor edit roles (test writer, builder and fixer) use
`--sandbox enabled`, which blocks network access and writes to your home folder; Lemma never passes `--force`.
Known limits: Cursor's sandbox still allows writes under the system temp folders, even in
Ask mode, and reads elsewhere on disk. That is looser than Lemma's Claude and Codex setups,
so keep Cursor in `last_resort_clis`.

Grok models offered by Cursor belong to the `grok` family for independence checks.

To try eligible models from other CLIs before Cursor, set `last_resort_clis` in your repository's `.lemma/config.json`:

```json
{"last_resort_clis": ["cursor"]}
```

## Manual

```
git clone https://github.com/allwinlucious/lemma
lemma/bin/lemma --help
```

`bin/lemma` runs from any directory, also through a symlink.
