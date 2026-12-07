# Install

You need Python 3.9 or newer, git, and at least two signed-in model CLIs.

## Claude Code

```
/plugin marketplace add allwinlucious/lemma
/plugin install lemma@lemma
```

## Codex

Copy or link each folder in `skills/` into `~/.agents/skills/`:

```
git clone https://github.com/allwinlucious/lemma
mkdir -p ~/.agents/skills
ln -sfn "$PWD/lemma/skills/"* ~/.agents/skills/
```

## Antigravity (agy)

```
agy plugin install https://github.com/allwinlucious/lemma
```

## Manual

```
git clone https://github.com/allwinlucious/lemma
lemma/bin/lemma --help
```

`bin/lemma` runs from any directory, also through a symlink.
