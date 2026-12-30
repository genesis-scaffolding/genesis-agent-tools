# genesis-agent-tools

Pi agent extensions, Agent Skills, and CLI tools for the genesis pi
stack. This repo is the source of truth for everything the pi agent
gets when it runs in a genesis deployment: the extensions it loads at
startup, the skills it loads on demand, and the utility CLIs it calls
through `bash`.

- **Extensions** (`extensions/`) — TypeScript code that registers tools
  and hooks for pi. Installed to `~/.pi/agent/extensions/`.
- **Skills** (`skills/`) — Markdown instructions the agent loads on
  demand. Installed to `~/.agents/skills/`.
- **CLI helpers** (`bin/`) — Bash scripts on PATH, installed to
  `~/.local/bin/`.
- **Python utility package** (`src/my_extensions/`) — A
  `uv tool install -e .`-deployable package that puts one CLI per
  subpackage on PATH: `genesis`, `gac`, `web`, `arxiv`, `gmail`,
  `subagent`, `pisess`, `markitdown`, `youtube-transcript`,
  `personalize`, `external`, `piext`, plus the `my-extensions`
  umbrella. The bootstrap extension calls `my-extensions info` at
  `session_start` and embeds the result in the agent's system prompt,
  so every utility is reached via `bash`.

Extensions and skills are bucketed into `global/` (auto-loaded in every
pi session) and `opt-in/` (installed but excluded by default; enable
per project, per session, or globally). See
[`CLAUDE.md`](./CLAUDE.md) for the full development guide.

## Install

```bash
bash install.sh                # safe install: skip anything that already exists
bash install.sh --update all   # also overwrite existing destinations
bash install.sh --dry-run      # preview without copying
```

`install.sh` syncs the repo into the global install locations, runs
`npm install` for each extension, runs `uv tool install -e .` to install
the Python utility package (idempotent: re-running reinstalls in
place), writes default exclusions for opt-in items into
`~/.pi/agent/settings.json`, and copies the CLI helpers under `bin/`
to `~/.local/bin/`.

By default the install is additive: it copies fresh content and, with
`--update`, overwrites existing destinations, but never removes
anything deleted from the source tree. To reconcile the install to
match the source tree, pass `--clean`:

```bash
bash install.sh --clean                    # remove obsolete extensions + prune
                                          # stale settings.json exclusions
bash install.sh --clean --clean-skills     # also remove skills not in source
                                          # tree (~/.agents/skills/ may carry
                                          # foreign skills; --clean-skills is
                                          # opt-in and destructive by design)
bash install.sh --dry-run --clean --clean-skills   # preview both cleanups
```

`--clean` only touches `~/.pi/agent/extensions/` (exclusive to this
repo) and the exclusion entries in `~/.pi/agent/settings.json`. It does
not touch `defaults/` (user-authored config) or `~/.local/bin/`
(PATH). `--clean-skills` additionally touches `~/.agents/skills/`, the
Agent Skills standard shared location, so it is opt-in.

## Develop

See [`CLAUDE.md`](./CLAUDE.md) for the full guide: repository layout,
hard rules, development workflow (including the Python subpackage
workflow), testing convention, commit policy, and what not to do.