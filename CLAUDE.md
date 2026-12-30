# Agent Skills and Extensions

A monorepo for **pi agent extensions**, **Agent Skills standard skills**, and a few **CLI helpers** on PATH. Targets the [pi coding agent](https://github.com/badlogic/pi-mono) primarily; the skills also work in Claude Code and any other Agent Skills–compliant harness.

## Purpose

Version-controlled source for three kinds of agent resources, injected into pi via `install.sh`:

- **Extensions** — TypeScript code that loads at startup, registers tools, and hooks lifecycle events.
- **Skills** — Markdown instructions the agent loads on-demand for specific tasks.
- **CLI helpers** — Bash scripts installed to `~/.local/bin/` so they're on PATH for both interactive shells and invocation from within a pi session (e.g. `optin`, `agent-workspace`).

It used to target Claude Code too; pi-only now. If you migrate to your own agent later, the layout still works as long as the agent understands the same primitives.

## Your role

Help the user **write, debug, and deploy** the extensions, skills, and CLI helpers in this repo. Concretely:

- Scaffold new extensions (`index.ts` + `tools/` + `package.json`).
- Write or refine `SKILL.md` content (YAML frontmatter + markdown body).
- Add or update CLI helpers in `bin/`.
- Debug tool registration, skill triggering, and install issues.
- Keep tool implementations in sync with the `SKILL.md` that documents them (no doc drift).

When the user says "make a skill" or "add a tool" or "write a script", first decide which primitive they actually need — see the table below.

## The four primitives

**Extensions** are TypeScript code that pi loads at startup from `~/.pi/agent/extensions/`. They can register tools, hook events, and run arbitrary code.

A directory contains:
- `index.ts` — exports `export default function (pi: ExtensionAPI) { ... }`. Call `pi.registerTool()` to expose tools.
- `package.json` — npm dependencies (`playwright`, `cheerio`, etc.).
- `tools/` — implementation files, one per tool.
- **No `SKILL.md`.** Extensions are pure code.

**Skills** are pure prompt instructions following the [Agent Skills standard](https://agentskills.io/specification). They live in `SKILL.md` files and are loaded on-demand by description matching. pi discovers them from `~/.pi/agent/skills/` and `~/.agents/skills/`.

A directory contains:
- `SKILL.md` — YAML frontmatter (`name`, `description`) + markdown body.
- **No `index.ts`, no `package.json`, no `tools/`.** Skills don't execute code.

**The pairing pattern.** A skill that documents a toolset should reference the extension that provides it in its Setup section. The skill is the *trigger and the docs*; the extension is the *implementation*. Example: `skills/youtube-transcript/SKILL.md` points to `~/.pi/agent/extensions/youtube-transcript/` for installation.

**If a skill needs to execute code, register a tool instead of running a script.** Per the user's standing preference: avoid ad-hoc script execution from skills because of dependency drift and inconsistent runtime environments.

**CLI helpers** are bash scripts under `bin/` that get copied to `~/.local/bin/` by `install.sh`. They're for things the user (or a pi session) invokes directly from a shell — not things the agent loads at startup. Examples: `optin` (toggle opt-in items per-project), `agent-workspace` (boot a multi-agent tmux session).

A CLI helper is a single file at `bin/<name>`. No subdirectory, no `package.json`. It should:
- Be standalone (deps installed via the host package manager, not bundled).
- Use `set -euo pipefail` and a `usage()` function.
- Use Node for JSON manipulation when needed (always available since extensions need it).
- Be idempotent and respect `--force` / `--dry-run` conventions where applicable.

**Use `bin/` for things that go on PATH. Don't put bash scripts at the repo root.**

### Python utility package (the fourth primitive)

A `uv tool install -e .`-deployable Python package that puts utility CLIs on PATH and is invoked by the agent via `bash`. This is the long-term direction for utilities that used to be TS extensions — retire the TS tools, expose the same capability through a Python CLI, and let the bootstrap extension advertise it in the system prompt. **No per-utility TS tools means no context-window bloat as the utility set grows.**

Layout:

```
src/my_extensions/                       # the umbrella Python package
├── __init__.py                          # SUBPACKAGES registry + list_subpackages()
├── cli.py                               # top-level typer app; `my-extensions info` lives here
└── <subpackage>/                        # one subpackage per utility domain
    ├── __init__.py                      # METADATA dict + cli_app typer object
    ├── cli.py                           # the subpackage's commands
    ├── api/                             # HTTP client + auth + config
    ├── models.py                        # pydantic models
    └── ...                              # any other modules

pyproject.toml                           # package metadata + [project.scripts]: my-extensions + per-subpackage binaries
uv.lock                                  # uv lockfile; commit it
tests/                                   # pytest; `uv run pytest` from repo root
```

**The METADATA contract.** Every subpackage's `__init__.py` exposes a `METADATA: dict` plus a `cli_app: typer.Typer`. The top-level `my-extensions info` reads `SUBPACKAGES[<name>].METADATA` and introspects `SUBPACKAGES[<name>].cli_app` to build its discovery output — no per-subpackage code in the umbrella. Required keys:

- `name` — short identifier (matches the typer group name and the on-PATH CLI binary).
- `description` — one-line plain-text summary; appears in the system-prompt snapshot.
- `skills` — list of skill directory names under `~/.agents/skills/` that pair with this subpackage (rendered as a "Pair with skill(s): …" hint so the agent loads the matching skill first).
- `cli_command` — the on-PATH executable name; used for re-discovery via `<cli_command> --help`.

The introspection helper (`_commands_with_descriptions` in `src/my_extensions/__init__.py`) walks the typer app recursively, takes the first non-empty line of each `@app.command("...")` function's docstring as its one-line description, and produces a flat `[{name, description}, ...]` list. **Use spaces in command names, not dots** — typer subcommands are space-separated at the shell, and a dotted form like `journals.list` would trick the agent into invoking the invalid `genesis journals.list`.

**Adding a new subpackage is two lines of glue:**

```python
# src/my_extensions/<name>/__init__.py
METADATA = {
    "name": "<name>",
    "description": "...",
    "skills": ["<name>"],
    "cli_command": "<name>",
}
from .cli import app as cli_app

# src/my_extensions/__init__.py — register it
from . import <name>
SUBPACKAGES[<name>.METADATA["name"]] = <name>
```

`my-extensions info` picks it up automatically. No changes to `install.sh`, the bootstrap extension, or the agent's system prompt block — just two import lines.

## Documentation

Long-form docs live in `docs/`. Both new contributors and agents
working in this repo should know:

- [`docs/agent-workspace.md`](docs/agent-workspace.md) — multi-agent pi
  workspaces backed by tmux; how `agent-workspace`-aware peers
  discover each other.
- [`docs/external-clis.md`](docs/external-clis.md) — schema reference
  for `external-clis.yaml`; the catalog of third-party CLIs adopted
  by this repo.
- [`docs/pi-extensions.md`](docs/pi-extensions.md) — schema reference
  for `pi-extensions.yaml`; the catalog of version-pinned pi packages
  (npm/git) installed on best-effort by `install.sh` via `piext`.
- [`docs/external-clis-design.md`](docs/external-clis-design.md) —
  architecture, the `as_env` vs `as_client_yml` decision, and the
  trade-offs of the external-CLI mechanism.
- [`docs/integrating-a-new-cli.md`](docs/integrating-a-new-cli.md) —
  tutorial for adding a new entry to `external-clis.yaml`. Walk through
  before touching the catalog. **Start here if you need to integrate a
  new third-party CLI.**
- [`docs/game-layer-integration.md`](docs/game-layer-integration.md) —
  how the gamification layer (XP / stat-focused days) sits on top of
  Genesis.
- [`docs/adr/`](docs/adr/) — architecture decision records. Read the
  ADR before changing how the CLIs take input, or before adding a new
  text flag, so the file-input convention stays consistent.
  - [`docs/adr/0001-file-backed-text-input.md`](docs/adr/0001-file-backed-text-input.md)
    — which CLI flags get a `--<flag>-file` counterpart, and the pair
    contract (mutual exclusion, `-` for stdin, verbatim UTF-8 read).
  - [`docs/adr/0002-two-host-cli-config.md`](docs/adr/0002-two-host-cli-config.md)
    — the `genesis` / `gac` config is two full URLs (`api_host` +
    `ui_host`) in the token file, why there is no port arithmetic, and
    how the legacy `host` key migrates on load.

## Repository layout

The source tree mirrors the deployed tree exactly, so relative paths in `package.json` work identically in source and production. **Opt-in is metadata, not filesystem layout.** Every opt-in item is listed in `optin-catalog.json` at the repo root with its extension and/or skill paths. Items NOT in the catalog are auto-loaded as global.

```
extensions/                  # one subdirectory per TS extension
├── agent-workspace/         # opt-in (see optin-catalog.json)
├── assistant/                # opt-in
├── my-extensions/            # opt-in: the bootstrap that injects the <my_extensions> system-prompt block
├── permission-gate/          # global (always loaded)
└── subagent/                 # [RETIRED 2026-10-21] TypeScript extension deleted; replaced by `src/my_extensions/subagent/` (Python CLI) + `skills/subagent/SKILL.md`

src/my_extensions/           # Python utility package (uv tool install -e .)
├── __init__.py               # SUBPACKAGES registry + discovery snapshot
├── cli.py                    # my-extensions top-level CLI (info, list)
├── utils/                    # internal shared helpers (no CLI, not in SUBPACKAGES)
│   ├── http.py               # polite_fetch wrapper around httpx (retries, UA, throttle)
│   ├── fs.py                 # atomic JSON writes + chmod 600
│   ├── paths.py              # XDG-aware directory resolution
│   ├── render.py             # pagination footers + id_label + no_results_message
│   └── errors.py             # NotConfiguredError, AuthRequiredError, RateLimitError
├── genesis/                  # subpackage: tasks, projects, journals, time logs
├── gac/                      # subpackage: agent context (persona, protocol, memory, synthesis, handover)
├── arxiv/                    # subpackage: arxiv search/fetch/download-pdf
├── gmail/                    # subpackage: gmail auth/list/get/mark-read/status
├── markitdown/               # subpackage: markitdown convert
├── memory/                   # subpackage: append/read/search/location/compaction
├── personalize/              # subpackage: persona/profile/info-hierarchy/life-story read+write+history+restore
├── web/                      # subpackage: search/read/fetch/screenshot (crawl4ai + ddgs)
├── external/                 # subpackage: per-workspace config for external-clis.yaml entries
├── piext/                    # subpackage: piext install/list for pi-extensions.yaml (pinned pi packages)
└── youtube_transcript/       # subpackage: youtube-transcript fetch (note: underscore in dir, hyphen in binary)

skills/                      # one subdirectory per skill
├── agent-workspace/
├── genesis/
├── gac/                      # the gac CLI: agent context data model + grammar
├── gmail/
├── jekyll-landing-page/      # standalone skill, no extension
├── memory/
├── slidev/                   # standalone skill, no extension
├── web-fetch/                # standalone skill, no extension
└── youtube-transcript/

lib/                         # shared library code, imported by extensions via file: deps
└── safe-content/            # sanitization + external_content wrapping for prompt-injection defense

bin/                         # bash scripts → ~/.local/bin/ on install
├── optin
└── agent-workspace

src/                         # the my-extensions Python utility package (4th primitive)
└── my_extensions/           # umbrella + one subpackage per utility domain
    ├── __init__.py          # SUBPACKAGES registry, list_subpackages(), cli_app discovery
    ├── cli.py               # `my-extensions info` (text + --json), `my-extensions version`
    └── genesis/             # example subpackage: tasks/projects/journals/time-log
        ├── __init__.py      # METADATA + cli_app
        ├── cli.py           # the typer commands
        └── ...              # api/, auth.py, models.py, etc.

pyproject.toml               # my-extensions package metadata + [project.scripts]
uv.lock                      # uv lockfile; commit it
tests/                       # pytest for the Python package (uv run pytest)

defaults/                    # config files dropped into ~/.pi/agent/  (PERSONA.md, PROFILE.md, etc.)

docs/                        # long-form docs for major features
├── agent-workspace.md
├── external-clis.md          # schema reference for external-clis.yaml
├── external-clis-design.md   # architecture + trade-offs for the external-CLI mechanism
├── game-layer-integration.md # how the gamification layer uses Genesis
├── integrating-a-new-cli.md  # tutorial for adding entries to external-clis.yaml
├── pi-extensions.md          # schema reference for pi-extensions.yaml
└── adr/                      # architecture decision records (one decision per file)

optin-catalog.json           # source of truth for opt-in items. Copied (not regenerated)
                             # to ~/.pi/agent/optin-catalog.json by install.sh

pi-extensions.yaml           # pinned pi package catalog (npm/git, enforced pins);
                             # installed by install.sh via `piext install` (best effort).
                             # Schema: docs/pi-extensions.md

external-clis.yaml           # third-party CLI catalog (install + wrappers + per-workspace
                             # config); installed by install.sh via `external install`.
                             # Schema: docs/external-clis.md
```

`install.sh` is the single entry point for syncing this repo into the global install locations. Every extension under `extensions/` is copied to `~/.pi/agent/extensions/`, every skill under `skills/` to `~/.agents/skills/`, every library under `lib/` to `~/.pi/agent/lib/`. If `pyproject.toml` exists at the repo root and `uv` is on PATH, `install.sh` also runs `uv tool install -e .` to deploy the Python utility package (idempotent — re-running reinstalls in place; non-fatal if `uv` is missing). For each entry in `optin-catalog.json`, `install.sh` writes exclusion entries to `~/.pi/agent/settings.json` so opt-in items stay off by default. See **Enabling opt-in items** below.

## install.sh

```bash
bash install.sh                              # safe install: skip everything that exists
bash install.sh --update extensions          # also overwrite existing extensions
bash install.sh --update skills              # also overwrite existing skills
bash install.sh --update lib                 # also overwrite existing shared libraries
bash install.sh --update scripts             # also overwrite existing bin scripts
bash install.sh --update defaults            # also overwrite default config files
bash install.sh --update all                 # overwrite everything
bash install.sh --update extensions --update scripts   # compose
bash install.sh --clean                      # remove obsolete extensions + prune
                                            # stale settings.json exclusions
bash install.sh --clean --clean-skills       # also remove skills not in source
                                            # (destructive; see Syncing & cleaning)
bash install.sh --dry-run                    # preview without writing
bash install.sh --help                       # usage
```

**Default behavior is strict-skip**: any destination that already exists is left alone. This protects customised config files in `~/.pi/agent/` (e.g. a `PERSONA.md` the user has actually written) from being clobbered. To push a refreshed default config, pass `--update defaults`. To push new extension code, pass `--update extensions`. There's no `--force` — figure out which category you actually mean to overwrite. To *remove* deleted extensions/skills (additive-only would leave them), use `--clean` — see [Syncing & cleaning](#syncing--cleaning) below.

**Categories** (each is a flag value, repeatable; `all` is a shorthand):
- `extensions` — code in `~/.pi/agent/extensions/`
- `skills` — prompt files in `~/.agents/skills/`
- `lib` — shared libraries in `~/.pi/agent/lib/`
- `scripts` — bash helpers in `~/.local/bin/`
- `defaults` — config files in `defaults/` (e.g. `PERSONA.md`, `PROFILE.md`, `WORKSPACE.md`), dropped into `~/.pi/agent/`
- `all` — all of the above

**Skip messages name the right flag.** When a destination is skipped, the message points at the exact `--update` value to use, e.g. `Skipping agent-workspace (already installed, use --update extensions to overwrite)`. Read the message — don't blindly run `--update all`.

**Dry-run** works against the real destination, so `bash install.sh --dry-run --update defaults` accurately previews which customised config files would be overwritten before you do it for real.

Copies:
- `skills/*/` → `~/.agents/skills/`
- `extensions/*/` → `~/.pi/agent/extensions/`
- `lib/*/` → `~/.pi/agent/lib/`
- `bin/*` → `~/.local/bin/` (with `chmod +x`)
- `defaults/*` → `~/.pi/agent/`
- `optin-catalog.json` → `~/.pi/agent/optin-catalog.json` (copied, not regenerated)

For each extension copied, runs `npm install` (and `npx playwright install chromium` if `playwright` is in its deps).

After install, every entry in `optin-catalog.json` that has an extension or skill path gets an exclusion written to `~/.pi/agent/settings.json` (`-extensions/<name>/index.ts` and/or `-skills/<name>`). The script is idempotent: re-running won't duplicate entries, and it leaves any pre-existing user entries alone. `bin/*` and `defaults/*` deploys use `cmp -s` to skip files that already match the source; `--update scripts` / `--update defaults` is required to push a changed file.

**Drift detection.** After installing, `install.sh` compares the on-disk filesystem to `optin-catalog.json` and prints warnings for:
- Items on disk but not in the catalog — will be deployed as global (auto-loaded). Add them to `optin-catalog.json` to make them opt-in.
- Items in the catalog but not on disk — will be skipped silently. Restore the source or remove them from the catalog.

Warnings do not fail the install.

**Bundled-pi guard.** Before installing extensions, `install.sh` checks whether the active `pi` is a bundled SEA binary (which mise installs). If so, it prints a warning explaining the runtime issue described in *Known runtime gotchas → pi SEA binary breaks trailing-slash CJS requires* below. The warning is non-fatal — extensions still deploy — but the affected ones won't load until pi is replaced.

## Syncing & cleaning

`install.sh` is **additive by default** — it pushes fresh content and (with `--update`) overwrites existing destinations, but never removes anything. This is the right default for day-to-day work: the user might intentionally keep artifacts this repo doesn't manage.

Reconciling the install to match the source tree is a separate, **opt-in** step:

```bash
bash install.sh --clean                    # remove obsolete extensions +
                                          # prune stale settings.json exclusions
bash install.sh --clean --clean-skills     # also remove skills not in source
bash install.sh --dry-run --clean          # preview without writing
```

### What `--clean` does

1. **Prune extensions.** For every directory in `~/.pi/agent/extensions/` whose name is not in the repo's `extensions/` tree, `rm -rf` it. This is **always safe** because `~/.pi/agent/extensions/` is exclusive to this repo — nothing else writes there.

2. **Prune stale settings.json exclusions.** For every `-extensions/<name>/index.ts` and `-skills/<name>` entry in `~/.pi/agent/settings.json`, if the corresponding directory is missing from both the source tree and the post-cleanup disk, remove the entry. Other settings.json content (your `+` inclusions, unrelated project entries) is preserved.

3. **(with `--clean-skills`) Prune skills.** For every directory in `~/.agents/skills/` whose name is not in the repo's `skills/` tree, `rm -rf` it. **Dangerous by design** — `~/.agents/skills/` is the Agent Skills standard shared location and may contain skills installed by other tools. `--clean-skills` is a separate explicit flag so a casual `bash install.sh --clean` doesn't wipe foreign skills.

### What `--clean` does NOT do

- **`defaults/`** (e.g. `~/.pi/agent/PERSONA.md`) is **never pruned**. The user may have customized these files; remove them by hand if you really want to.
- **`~/.local/bin/`** scripts are never pruned. `install.sh` only adds from `bin/`; other PATH scripts are yours.
- **`lib/`** is never pruned (shared libraries; harmless to keep).
- **Loose files** like `~/.pi/agent/extensions/omarchy-system-theme.ts` are not touched — `--clean` only operates on directories, since extensions and skills are always directories.

### Dry-run accuracy

`bash install.sh --dry-run --clean` is faithful to a real run: it copies nothing, writes nothing, and writes the preview settings file from a copy of the real one (so user-configured entries are still considered). The cleanup phase also tracks which extension/skill directories *would* be removed (without actually removing them in dry-run) and uses that set to compute stale settings exclusions — so the dry-run's "would remove N entries" matches what a real run would actually prune.

### Use `--clean` after every port

When a port retires an old TS extension in favor of a Python subpackage, plain `--update all` deploys the new code but leaves the obsolete TS extension on disk and its exclusion entry in `settings.json`. Run `bash install.sh --clean` after the port to reconcile. The arxiv/gmail/markitdown/memory/youtube-transcript port earlier in this repo's history is an example (use `--dry-run` first if you're unsure what'll change).

## Known runtime gotchas

### pi SEA binary breaks trailing-slash CJS requires

**Symptom.** An extension fails to load with:

```
Error: Failed to load extension ".../<name>/index.ts": Failed to load extension:
ResolveMessage: Cannot find module 'punycode/' from '.../node_modules/tr46/index.js'
```

Other extensions load fine; only the broken one's tools are missing. The error mentions a third-party package (`punycode/`, `webidl-conversions/`, `tough-cookie/`, etc.) that you didn't import directly.

**Cause.** The bundled pi that mise installs (`~/.local/share/mise/installs/pi/*/pi/pi`) is a Node SEA binary. It sets `PI_BUNDLED_NODE=true`, which forces jiti to use Node's **ESM resolver** for every transitive CJS require. ESM rejects the trailing-slash directory-import pattern (`require("X/")`) that some CJS packages use. The most common offender is `tr46` (a jsdom dependency), which does `require("punycode/")` on its first line. Source-dist pi (the npm registry version) is not a SEA binary, so jiti falls back to CJS resolution and the require works.

**Fix.**

```bash
rm -rf ~/.local/share/mise/installs/pi
npm install -g @earendil-works/pi-coding-agent
```

The source-dist version lives at `~/.local/lib/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js`. No more `PI_BUNDLED_NODE`, no more jiti ESM fallback, no more trailing-slash failures.

**Detection.** Three fingerprints:

- Path contains `/.local/share/mise/installs/pi/`
- `file $(which pi)` reports `ELF`
- Inside a Node process: `typeof process.env.PI_BUNDLED_NODE !== "undefined"`

`install.sh`'s `check_bundled_pi()` function uses the first two and prints a warning if either matches. The fix is the same in every case.

**Why we don't try to work around it in extensions.** The trailing-slash require is in `tr46`/`punycode`/etc. — third-party packages we don't control. Vendoring them or patching them would be brittle and would need to be re-done every time the upstream package updates. Replacing the runtime is one command and fixes everything.

**Don't file it as an extension bug.** If a user reports "extension X doesn't load", first check `which pi` and `file $(which pi)`. If pi is the SEA binary, the fix is on their side, not yours.

## Enabling opt-in items

Opt-in extensions and skills are installed on disk but excluded from pi's auto-loading. Use the **`optin`** helper for the common case; the manual paths below are for scripting or one-offs.

### `optin` (project-local)

A bash script installed to `~/.local/bin/optin` by `install.sh`. Reads the opt-in catalog and lets you multi-select which items to enable for the **current project** (writes `<cwd>/.pi/settings.json`).

```bash
optin              # multi-select picker; pre-selects items already enabled
optin --list       # print catalog as a table, no writes
optin --target PATH  # write to a specific .pi/settings.json
optin --help
```

Picker keys: type numbers to toggle (e.g. `1 3` or `1,3`), `a` to select all, `n` to deselect all, blank Enter to confirm, `q` to quit without changes. The picker uses plain bash + `tput` colors — no TUI library, no fzf dependency.

The script is project-only by design. To change the global set of opt-ins (the exclusions in `~/.pi/agent/settings.json`), use `pi config` instead.

### Manual paths (any scope)

| Scope | Extensions | Skills |
|---|---|---|
| **One session** | `pi -e ~/.pi/agent/extensions/<name>` | `pi --skill ~/.agents/skills/<name>` |
| **One project** | add `"~/.pi/agent/extensions/<name>"` to `<project>/.pi/settings.json` (plain path, like `Commonplace-Knowledgebase/.pi/settings.json`) | add `"~/.agents/skills/<name>"` |
| **All projects, forever** | `pi config` (toggle the exclusion off) | same |

### Catalog

`optin-catalog.json` at the repo root is the source of truth. Each entry has `name`, `description`, `extension` (path or null), and `skill` (path or null). Items where both exist are paired: opting in via `optin` toggles both sides at once. Items with only one side toggle that side only.

`install.sh` copies the repo's `optin-catalog.json` to `~/.pi/agent/optin-catalog.json` (no regeneration — the catalog is committed to git, so it has version control history). The `optin` script reads the installed copy. To add or remove an opt-in item: edit `optin-catalog.json`, commit, then re-run `bash install.sh` to refresh the deployed copy.

### Promoting an item to global (or vice versa)

Edit `optin-catalog.json` to add or remove the entry, commit, and re-run `bash install.sh`. Items removed from the catalog become global (auto-loaded) on the next install; items added to it become opt-in (excluded by default).

## Hard rules (enforced by this repo)

1. **No `SKILL.md` inside `extensions/<name>/`.** Extensions are pure code; skills live in `skills/`.
2. **No `index.ts` / `tools/` / `package.json` inside `skills/<name>/`.** Skills are pure prompts.
3. **No code duplication between an extension and the skill that documents it.** The skill's body is the docs; the extension's `index.ts` is the implementation. If you find yourself writing the same code in both, you've got the layout wrong.
4. **Tool params in `index.ts` must match what `SKILL.md` documents.** If you add a parameter to a tool, update the skill; if you remove one, update the skill. Drift here is a bug.
5. **Every new extension or skill must be listed in `optin-catalog.json` consciously if it's opt-in.** Items in `extensions/` and `skills/` are deployed automatically; the catalog decides which are excluded by default. Default to adding the entry (opt-in): a small global footprint keeps every pi session fast. To promote to global, just don't list it in the catalog.
6. **Bash scripts that should be on PATH go in `bin/`, never at the repo root.** `install.sh` globs `bin/*` and copies each to `~/.local/bin/`. Anything outside `bin/` won't deploy.
7. **Shared library code goes in `lib/<name>/`.** The directory is copied to `~/.pi/agent/lib/<name>/`. Extensions reference it via `file:../../lib/<name>` (works identically in source and deployed layout because they mirror each other).
8. **Python subpackages must export `METADATA` + `cli_app`.** `src/my_extensions/<name>/__init__.py` exposes a `METADATA: dict` (keys: `name`, `description`, `skills`, `cli_command`) and a `cli_app: typer.Typer`. The top-level `my-extensions info` reads these — if they're missing, the subpackage is invisible in the system-prompt snapshot and the agent can't discover it. Register the subpackage in `src/my_extensions/__init__.py`'s `SUBPACKAGES` dict or it stays invisible.
9. **`utils/` is internal only.** Code under `src/my_extensions/utils/` is shared across subpackages and has **no** METADATA, **no** CLI, and is **not** in SUBPACKAGES. Adding it to SUBPACKAGES would make it appear in `my-extensions info` as a fake subpackage with no commands, confusing the agent. Subpackages import helpers via `from my_extensions.utils.http import polite_fetch` etc.
10. **Pyproject `[project.scripts]` + optin-catalog must both be updated.** Adding a subpackage requires both `pyproject.toml` entry (`<name> = "my_extensions.<name>.cli:main"`) AND a `optin-catalog.json` entry if there's a paired skill. Forgetting either means `my-extensions info` lists the subpackage but the binary isn't on PATH, or the binary exists but the user can't opt-in to the skill.

## Development workflow

The user will often say "make a new extension", "add a tool", "write a script", or "fix X". Follow this exact sequence every time. **Do not skip steps.**

### A. New or modified extension

1. **Decide opt-in status.** Default to opt-in (add to `optin-catalog.json`). Promotion to global is "remove from the catalog"; demotion is "add to the catalog".
2. **Scaffold or open** `extensions/<name>/`:
   - `index.ts` — exports `default function (pi: ExtensionAPI) { ... }`, registers tools with `pi.registerTool()`.
   - `package.json` — `type: "module"`, `name`, `description`, optional scripts.
   - `tools/` — pure logic (parsing, formatting, ID validation, rendering). One file per concern. Keep `index.ts` thin: wire pure logic + tools.
3. **For network/filesystem-touching tools, separate the I/O from the logic.** Extract the pure part to `tools/<x>.ts` and accept the I/O surface as a parameter (e.g. `fetchImpl?: typeof fetch`). This is what makes the unit tests possible.
4. **Write tests** for the pure parts (see *Testing convention* below). Run them until green:
   ```bash
   cd extensions/<name>
   npx tsx --test tools/*.test.ts
   ```
5. **Smoke-test the extension loads.** Use the template in *Testing and verifying extensions* to write a quick verify script. Run it from the repo root with `npx tsx /tmp/verify-<name>.mjs`. Confirm the extension registers its handlers and tools without throwing. See *The virtualModules gotcha* for why "from the repo root" is non-negotiable.
6. **Type-check the whole repo** to catch downstream breakage:
   ```bash
   cd <repo root>
   npx tsc --noEmit -p tsconfig.json
   ```
7. **Install locally** to deploy the extension and refresh exclusions. For a new extension, plain `bash install.sh` works (the new directory is created). For a modified existing extension, use `bash install.sh --update extensions` so the change is actually pushed:
   ```bash
   bash install.sh                       # new extension
   bash install.sh --update extensions   # modified existing extension
   ```
8. **Stop and hand off.** Ask the user to test in a real pi session. They open another session, exercise the tools, and paste back any issues. Don't run `pi` yourself to "verify" — that won't catch UI/timing issues and may pollute their workspace state.
9. **Iterate** based on their feedback. Go back to step 3/4/5.
10. **Update `SKILL.md`** if you added/changed tool parameters, and re-run `bash install.sh --update skills` to sync the skill file.
11. **Do not commit.** Wait for explicit approval.
12. **On approval**, commit with a one-line message and push.

### B. New or modified skill

1. **Decide opt-in status.** Default to opt-in (add an entry to `optin-catalog.json` whose `skill` field points to this skill). Skills paired with extensions share the same entry as the extension.
2. **Open `skills/<name>/SKILL.md`.** YAML frontmatter (`name`, `description`) + markdown body.
3. **Frontmatter `description` is the trigger.** Write it specific to *when* the agent should load the skill. Vague descriptions don't trigger. Include the key phrases the user actually says.
4. **No code in skills.** If you need a tool, register it in an extension instead.
5. **Cross-check tool params.** The skill's docs and the extension's `index.ts` must agree.
6. **Install locally** (`bash install.sh`) to sync to `~/.agents/skills/`.
7. **Stop and hand off** for the user to test.
8. **Do not commit.** Wait for approval.

### C. New or modified CLI helper

1. **Drop the script in `bin/<name>`.** No subdirectory, no `package.json`.
2. **Style**:
   - `#!/usr/bin/env bash` shebang, `set -euo pipefail`.
   - Top-of-file comment block describing purpose + usage.
   - `usage()` function for `--help`.
   - Subcommand dispatch (or flag dispatch) at the bottom.
   - Use Node for JSON manipulation when needed (it's always available since extensions need it).
   - Color codes only when stdout is a TTY (so piped/redirected output is clean).
3. **Install locally** to deploy to `~/.local/bin/`. For a new script, plain `bash install.sh` works; for a modified existing script, use `bash install.sh --update scripts` so the change is actually pushed.
4. **Smoke-test** the binary directly:
   ```bash
   bash install.sh --update scripts
   ~/.local/bin/<name> --help
   ~/.local/bin/<name> <typical-args>
   ```
5. **Stop and hand off** for the user to test in a real session.
6. **Do not commit.** Wait for approval.

### D. Anything else (docs, refactors)

Same last three steps: install if relevant, hand off, wait for approval, then commit on approval.

### E. New or modified Python subpackage

Use this for utilities that used to be (or could have been) a TS extension with `pi.registerTool()`. The Python package is the long-term direction — it keeps the system prompt compact, exposes capability through `bash` instead of a registered tool, and lets each utility ship its own CLI on PATH via `uv tool install`.

1. **Scaffold** `src/my_extensions/<name>/`:
   - `__init__.py` — exports `METADATA: dict` (`name`, `description`, `skills`, `cli_command`) and `cli_app: typer.Typer`. These two exports are the contract; missing either = invisible in `my-extensions info`.
   - `cli.py` — the typer commands. Each `@app.command("...")` function MUST have a one-line docstring (first line becomes the description in the discovery snapshot).
   - `api/`, `auth.py`, `models.py`, `…` — split pure logic from I/O the same way TS extensions do (`fetchImpl?: typeof fetch` style DI).
2. **Register in `SUBPACKAGES`.** Add `from . import <name>` + one line to `SUBPACKAGES` in `src/my_extensions/__init__.py`. Without this, `my-extensions info` doesn't see the subpackage.
3. **Add tests** for the discovery contract + the command logic:
   ```bash
   uv run pytest -q                       # all tests
   uv run pytest tests/test_discovery.py  # just the SUBPACKAGES / METADATA / info tests
   ```
   Discovery tests should pin: METADATA shape, subcommand tree (first line of each docstring), `info` rendering (text + `--json`), empty-registry edge case.
4. **Reinstall** to deploy the new binary:
   ```bash
   uv tool install -e . --force           # force-reinstall so the new binary is picked up
   ```
   `bash install.sh` also runs this step, so a normal install works too.
5. **Pair with a skill if appropriate.** If the subpackage has workflows the agent should follow, add a `skills/<name>/SKILL.md` (Agent Skills standard format, frontmatter `name` + `description`, on-demand). Add an entry to `optin-catalog.json` whose `skill` field points to it. The subpackage's METADATA `skills` field lists the skill directory name so the discovery snapshot hints at the pairing.
6. **Smoke-test** end-to-end:
   ```bash
   my-extensions info
   my-extensions <name> --help
   my-extensions <name> <command> --help
   bash <name> <command> <subcommand>     # direct invocation (no umbrella)
   ```
7. **Stop and hand off** for the user to test in a real pi session — restart pi so the bootstrap re-runs `my-extensions info` at session_start.
8. **Do not commit.** Wait for explicit approval.

## Testing convention

Tools that touch the network or filesystem are hard to unit-test, but their **pure logic** (parsing, transformation, ID validation, markdown rendering) should be tested. The convention is:

- Use Node's built-in `node:test` + `node:assert`. Zero extra deps.
- Tests live alongside the code: `extensions/<name>/tools/<tool>.test.ts`.
- **Mock via dependency injection**, not by monkey-patching globals. If a tool needs `fetch`, accept it as a parameter (or import a wrapper you control), then pass a stub in tests.
- Run with `npx tsx --test extensions/<name>/tools/*.test.ts` from the repo root, or add `"test": "tsx --test tools/*.test.ts"` to the extension's `package.json` and run `npm test`.

**Python subpackage tests** (in `tests/`):

- Use `pytest` with `pytest-mock` and `httpx.MockTransport` (or the `responses` library — pick one and stay consistent). Test deps live in `[project.optional-dependencies]` or `[dependency-groups]` in `pyproject.toml`.
- Test the **discovery contract** (`tests/test_discovery.py`): `METADATA` shape, `SUBPACKAGES` contents, subcommand tree introspection, `my-extensions info` text + `--json` rendering, empty-registry edge case.
- Test the **CLI commands** (`tests/genesis/test_*.py`): pure logic in `*.py` modules, typer CLI flows via `typer.testing.CliRunner`, HTTP client with a stub `httpx.Client` (don't hit the real API in tests).
- Run with `uv run pytest -q` from the repo root.

Minimal example — pure logic, no mocks needed:

```ts
// extensions/foo/tools/parse.ts
export function parseId(s: string): { ok: true; id: string } | { ok: false; error: string } {
  const id = s.trim();
  if (!/^\d{4}\.\d{4,5}$/.test(id)) return { ok: false, error: "bad format" };
  return { ok: true, id };
}

// extensions/foo/tools/parse.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { parseId } from "./parse.js";

test("accepts well-formed id", () => {
  assert.deepEqual(parseId("2401.01234"), { ok: true, id: "2401.01234" });
});

test("rejects malformed id", () => {
  assert.deepEqual(parseId("nope"), { ok: false, error: "bad format" });
});
```

Minimal example — with injected dependency for mocking:

```ts
// extensions/foo/tools/lookup.ts
export interface LookupOpts { fetchImpl?: typeof fetch; }
export async function lookup(id: string, opts: LookupOpts = {}) {
  const f = opts.fetchImpl ?? fetch;
  const res = await f(`https://example.com/${id}`);
  // ... parse and return
}

// extensions/foo/tools/lookup.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { lookup } from "./lookup.js";

test("returns parsed result", async () => {
  const stub = async () =>
    new Response("<ok>hello</ok>", { headers: { "content-type": "application/xml" } });
  const r = await lookup("x", { fetchImpl: stub as any });
  assert.equal(r.ok, true);
});
```

If a tool has no extractable pure logic (it's just a `fetch` + render wrapper), skip the test rather than test the wrapper.

## Testing and verifying extensions

Two layers of testing:

1. **Unit tests** for the pure logic in `tools/` (the *Testing convention* section above). These run inside the extension's own world and only import from `./<tool>.js`, so they sidestep every pitfall in this section.
2. **A smoke test** that loads the full extension and confirms it registers what it should with pi. This is the step that catches "I shipped a typo in `index.ts`" and "I forgot to call `pi.registerTool`" before the user finds them in a real session.

### The virtualModules gotcha

Pi's loader bundles a small set of packages that extensions can import directly, without listing them in their own `package.json`. These are:

- `typebox`, `typebox/compile`, `typebox/value` (and the `@sinclair/typebox` aliases)
- `@earendil-works/pi-coding-agent` (for the `ExtensionAPI` type)
- `@earendil-works/pi-agent-core`, `@earendil-works/pi-tui`, `@earendil-works/pi-ai`, `@earendil-works/pi-ai/oauth`
- Plus the `@mariozechner/pi-*` aliases

Pi injects them at load time. That's why every extension's `package.json` has empty `dependencies` — the runtime is provided by pi, not npm. The trade-off: **Node's standard ESM resolution cannot import the extension from outside pi** — `import "/path/to/extensions/<name>/index.ts"` fails with `Cannot find package 'typebox'`.

The fix: run the smoke test from the **repo root** with `npx tsx`. The repo's dev `node_modules` has `@earendil-works/pi-coding-agent` as a devDep, which transitively pulls in `typebox`; tsx walks up `node_modules` from the importing file, so the resolution succeeds. Run from anywhere else and the same import fails.

### Smoke-test template

Drop this in `/tmp/verify-<name>.mjs` and run it from the repo root. Adjust the expected handlers and tools per extension:

```ts
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

// Sandbox HOME so any global lookups (e.g. ~/.pi/agent/<file>) don't touch the real host.
const sandboxHome = mkdtempSync(join(tmpdir(), "verify-home-"));
process.env.HOME = sandboxHome;
process.env.USERPROFILE = sandboxHome;  // Windows safety, harmless on Linux

// Import the extension source. Works because we ran tsx from the repo root.
const ext = await import(
  "/abs/path/to/extensions/<name>/index.ts"
);
const init = ext.default;
if (typeof init !== "function") {
  console.error("FAIL: default export is not a function");
  process.exit(1);
}

// Build a minimal pi stub. The extension calls pi.on() and pi.registerTool().
const handlers = {};
const tools = {};
let widget = undefined;
const pi = {
  on(event, handler) { handlers[event] = handler; },
  registerTool(tool) { tools[tool.name] = tool; },
  ui: { setWidget: (_k, content) => { widget = content; } },
};

init(pi);

// Assert what you expect. Edit this list per extension.
const expectedHandlers = ["session_start", "before_agent_start"];
for (const e of expectedHandlers) {
  if (!handlers[e]) { console.error(`FAIL: missing handler ${e}`); process.exit(1); }
}
const expectedTools = ["tool_a", "tool_b"];  // [] if the extension has no tools
for (const t of expectedTools) {
  if (!tools[t]) { console.error(`FAIL: missing tool ${t}`); process.exit(1); }
}

// Exercise session_start in a sandbox cwd so the extension can't reach the host.
const cwd = mkdtempSync(join(tmpdir(), "verify-cwd-"));
const ctx = { cwd, ui: pi.ui };
await handlers.session_start({ type: "session_start", reason: "startup" }, ctx);

// Optional: exercise before_agent_start and each tool with stub args.
// For tools, build the params shape from the tool's TypeBox schema and
// assert ok=true on the happy path.

rmSync(cwd, { recursive: true, force: true });
rmSync(sandboxHome, { recursive: true, force: true });
console.log("PASS");
```

Run it from the repo root:

```bash
npx tsx /tmp/verify-<name>.mjs
```

This isn't a replacement for user-driven testing in a real pi session — it's a fast check that the extension loads, registers what it should, and survives at least one `session_start` round-trip without throwing. Save the deep tool-by-tool testing for the user-verify step.

## Wording convention for system-prompt content

When writing content that goes into the system prompt — extension injections (`assistant`, `agent-workspace`, future extensions), persona/profile content authored by the user, journal framing, skill examples — apply this convention consistently. The system prompt is the runtime talking to the agent, so pronouns have specific meanings:

- **`you`** = the agent. Use second person when the runtime is telling the agent what to do or how to behave. Example: "Treat this journal as your own observations."
- **`the user`** (or "the human") = the human the agent is interacting with. Use third person, never "you", when describing the user from outside. Example: "This is the profile of the user you are working with."
- **`I / my / mine`** does not appear in instructional framing. The system prompt is not a first-person narrator; if it uses "I", it would be the runtime referring to itself, which has no useful meaning.

Two carve-outs where "I/my" is fine and expected:

1. **Role and identity definitions.** `"Your name is Max. When you speak to the user, you refer to yourself as 'I'."` — here "I" defines how the agent should later speak, not how the system prompt itself narrates.
2. **Quoted content.** Journal bullets (`- 14:23 — I helped the user draft thank-you email to landlord.`) are first-person by design because the journal is the agent quoting itself. The framing around them follows the convention; the bullets themselves can use "I" freely.

When in doubt: read your proposed injection aloud and ask "is the system talking to the agent, or is the agent quoting itself?" Instructions → second person. Quoted content or role definitions → first person is OK.

## Loading optional markdown files into the system prompt

Several extensions load markdown files from disk and inject their content into the system prompt as structured blocks. This convention has stabilised across `assistant` and `agent-workspace`. New extensions that need to surface file-backed content should follow the same shape — don't reinvent it.

### The wrapper shape

Every injected block has the same structure: leading `\n\n` (for clean concatenation), an XML-style opening tag, a **clarifier line** (one sentence telling the LLM what the block is and how to treat it), the content verbatim, the closing tag, and a trailing `\n`:

```
\n\n<tag_name>\n
{clarifier line}\n
{content}\n
</tag_name>\n
```

The clarifier line is the load-bearing piece — without it, the model has to guess at the role of an unlabeled markdown blob. Follow the [wording convention](#wording-convention-for-system-prompt-content): second person for instructions to the agent, third person for information about the user.

The output must be **byte-identical for a given input** (no timestamps, no random whitespace) so provider prompt caches hit on the system-prompt block. This means: cache the loaded file content at `session_start`, and the formatted string is built once and re-used every turn.

### The three-scope selector

Optional context files are loaded from one of three scopes, in precedence order:

1. **`cwdRoot`** — `<cwd>/<file>.md` — at the top of the project tree. Easiest to spot and edit. Recommended for user-authored customisations.
2. **`project`** — `<cwd>/.pi/<file>.md` — same project, hidden directory. Useful when the file is managed by tooling (e.g. seeded by an `init` command).
3. **`global`** — `~/.pi/agent/<file>.md` — fallback shared across projects. This is where `defaults/` files deploy to via `install.sh --update defaults`.

Within a scope, try lowercase first (`workspace.md`), then uppercase (`WORKSPACE.md`) — same file can have either name; lowercase wins ties. Empty file (after `trim()`) is treated as absent.

Implement the selector as a **pure function** taking three `ReadonlySet<string>`s of candidate filenames (one per scope) and returning `{ filename, scope } | null`. Keep the I/O (directory walks, `existsSync`, `readFileSync`) in a separate `tryLoadXxx()` wrapper so the selection logic is unit-testable without touching disk.

### The layered base / user-overlay model

When a context file has both **code-controlled rules that should always apply** and **user-authored customisations that should overlay them**, split it into two injection blocks:

- **`<base_tag>`** — always injected. Built from a string constant in `tools/base-instructions.ts` (or similar). The base covers the generic / non-negotiable rules (role definition, decision framework, don'ts).
- **`<user_tag>`** — injected only when the user file exists and is non-empty. Built from the user's file content verbatim (wrapped, never edited).

The base comes **before** the user overlay so the visual reading order makes "overlay on top of base" obvious. This pattern is used by `agent-workspace` (`<workspace_base>` + `<workspace_user>` for `WORKSPACE.md`). The `assistant` extension uses three parallel user-overlay blocks (`<persona>`, `<user_profile>`, `<info_hierarchy>`, plus `<life_story>`) — no base, since each file is independently meaningful.

### When to inject

Two patterns, depending on whether the content is needed every turn or only in specific moments:

- **Every turn** — append to `event.systemPrompt` in a `before_agent_start` hook. Content was loaded once at `session_start`, so the appended string is byte-identical and prompt-cache friendly.
- **At specific moments** — splice into the message at the moment it's relevant. Avoids polluting every turn with task-specific content. (The `worker` extension used this pattern for `<scheduled>` blocks; it's now historical — see the "Existing implementations" table.)

If the content changes mid-session (e.g. user edits a file), the next injection point re-reads it. Edits take effect at the next relevant moment — no session restart needed for message-time injections; `session_start`-cached content needs a restart.

### Existing implementations to study

| Extension | Tag(s) | Source file | Layered? |
|---|---|---|---|
| `agent-workspace` | `<workspace_base>` + `<workspace_user>` | `extensions/agent-workspace/tools/base-instructions.ts` + `tools/workspace-md.ts` | Yes — code base + user overlay |
| `assistant` | `<persona>`, `<user_profile>`, `<info_hierarchy>`, `<memory>`, `<protocol>` | `extensions/assistant/tools/format-block.ts` | No — parallel overlays from three sources (GAC CLI, genesis CLI, local file), includes per-target `*_via` hints pointing the agent at the right CLI |

The selector pattern (`selectXxxMd(cwdRootFiles, projectFiles, globalFiles)`) is implemented in `workspace-md.ts` and `format-block.ts` — copy-paste that shape when adding a new file.

## Commit policy

- **One-line commit messages.** No body, no description, no bullet list.
- **Only commit after explicit user approval.** Phrases like "looks good, commit", "ship it", "OK to commit", "commit it" count as approval. Silence or "fix X first" does not.
- **Never auto-commit** on your own initiative, even after the work is done — wait for the go signal.

## Debugging

| Symptom | Likely cause | Fix |
|---|---|---|
| Tool doesn't appear in agent's tool list | Extension not in `~/.pi/agent/extensions/<name>/` | `bash install.sh` |
| Extension loads but errors at startup | Missing `node_modules` | Re-run `install.sh` (it runs `npm install`) |
| Playwright tool (`inspect_url` / `render_url`) fails with Playwright error | Chromium not installed | `npx playwright install chromium` inside the extension dir |
| Skill never triggers | `description` in frontmatter is too vague | Make it specific about *when* the agent should load the skill |
| Skill triggers but docs are wrong | Implementation has drifted from `SKILL.md` | Update the `SKILL.md` to match the tool's actual schema (or vice versa) |
| `install.sh` says "Skipping" | Destination already exists | Re-run with `--update <category>` — the message itself names the right category (e.g. `use --update extensions to overwrite`). |
| Extension import fails with `Cannot find package 'typebox'` | `tsx` / `node` invoked outside the repo, so the virtualModules fallback doesn't apply | Re-run from the repo root (see *The virtualModules gotcha*). Or import from the source path inside the repo, not from the deployed copy in `~/.pi/agent/extensions/`. |
| Tool is registered but takes a long time on first call | Cold-start (e.g., Playwright browser launch) | Expected; subsequent calls are fast |
| Opt-in item still loads despite being excluded | User re-enabled it (or settings.json has a `+` override) | Check both global and project `.pi/settings.json` for `+<path>` entries |
| New extension or skill doesn't install | It's at the repo root, not under `extensions/` or `skills/` | Move it into `extensions/<name>/` or `skills/<name>/` |
| `optin` says catalog not found | install.sh hasn't run yet, or catalog was deleted | Run `bash install.sh` |
| `optin` picker is missing items | Catalog is stale (new opt-in added but install.sh not re-run) | `bash install.sh` to refresh `~/.pi/agent/optin-catalog.json` from the repo's `optin-catalog.json` |
| `optin` writes don't take effect | Forgot to restart pi in the project | Restart the pi session; `.pi/settings.json` is read at startup |
| New opt-in item auto-loads as global | Catalog entry was added to `optin-catalog.json` but `bash install.sh` not re-run | Re-run install.sh to refresh the deployed catalog |
| Existing opt-in item auto-loads after editing | Item was removed from `optin-catalog.json` | Re-add to the catalog (opt-in is opt-out, not opt-in) |
| Bootstrap extension loads but `<my_extensions>` block never appears in the agent's system prompt | `before_agent_start` handler mutates `event.systemPrompt` in place instead of `return { systemPrompt: <new> }` — pi silently discards in-place mutations | Return the new prompt as `{ systemPrompt: event.systemPrompt + appended }`. See `extensions/my-extensions/index.ts` for the correct pattern. |
| `my-extensions info` doesn't list a subpackage | Subpackage not registered in `src/my_extensions/__init__.py`'s `SUBPACKAGES` dict, OR missing `METADATA` / `cli_app` exports | Add the import + registration line; both exports are required |
| Agent tries `genesis journals.list` and gets "no such command" | Command name in the snapshot uses dot separator instead of space | Use spaces in `name` (`journals list`, not `journals.list`) — typer subcommands are space-separated at the shell |

## Skills vs extensions — quick reference

| Concern | Extension | Skill |
|---|---|---|
| Can register tools? | Yes (via `pi.registerTool()`) | No |
| Runs at startup? | Yes | No (loaded on demand) |
| Executes arbitrary code? | Yes | No (just prompt text) |
| Cross-harness? | No (pi only) | Yes (pi, Claude Code, Codex, etc.) |
| Triggers via | Tool name + description in the tool list | `description` in frontmatter |
| Pi install location | `~/.pi/agent/extensions/<name>/` | `~/.pi/agent/skills/<name>/` and `~/.agents/skills/<name>/` |
| Has npm deps? | `package.json` | None |
| Contains a `SKILL.md`? | **No** | Yes (required) |
| Contains `index.ts`? | Yes (required) | **No** |
| Listed in `optin-catalog.json`? | Yes for opt-in, no for global | Yes for opt-in, no for global |
| Auto-loaded by default? | Only if NOT in `optin-catalog.json` | Only if NOT in `optin-catalog.json` |

## Python subpackages — quick reference

| Concern | Python subpackage (in `src/my_extensions/<name>/`) |
|---|---|
| Can register tools? | **No** — invoked via `bash` from the agent |
| Runs at startup? | No — only when the agent explicitly invokes `<cli_command>` |
| Executes arbitrary code? | Yes (it's a Python package) |
| Cross-harness? | Yes — any agent or shell that can call `bash` |
| Triggers via | The system-prompt snapshot injected by the bootstrap extension |
| Install location | `~/.local/bin/<cli_command>` (from `uv tool install -e .`) |
| Has npm deps? | No — uses `pyproject.toml` for Python deps (`uv add <pkg>`) |
| Contains `METADATA`? | Yes (required) — `name`, `description`, `skills`, `cli_command` |
| Contains `cli_app`? | Yes (required) — `typer.Typer` for subcommand introspection |
| Has unit tests? | Yes — `tests/` (pytest via `uv run pytest`) |
| Registered in `SUBPACKAGES`? | Yes (required) — without it the subpackage is invisible |
| Auto-discovered by `my-extensions info`? | Only if registered in `SUBPACKAGES` |

## What NOT to do

- **Do not write into pi's own source/install directories.** `~/.local/share/mise/.../pi-coding-agent/` and similar are pi's package code, not scratch space. Test scripts live in `/tmp/` (ephemeral) or inside the extension's own dev dir.
- **Do not modify `~/.pi/agent/extensions/<name>/` directly** to "fix" something. Edit the source in this repo and re-run `install.sh` to sync.
- **Do not put code, scripts, or `package.json` inside a skill directory.** Skills are pure prompts.
- **Do not drop extensions or skills at the repo root.** `install.sh` only scans `extensions/` and `skills/`. Items outside those buckets won't install.
- **Do not drop bash scripts at the repo root.** They belong in `bin/`. `install.sh` globs `bin/*` and nothing else.
- **Do not commit** anything without explicit user approval.
- **Do not bypass the user-verify step.** After `install.sh`, stop and ask the user to test in a real pi session.
- **Do not modify `install.sh` casually.** It controls the install contract for the whole repo.
- **Do not write multi-line commit messages.** One line. Always.
- **Do not mutate `event.systemPrompt` in place** in a `before_agent_start` handler — pi silently discards in-place mutations. Return the new prompt as `{ systemPrompt: ... }` instead.
- **Do not use dot separators** in typer command names in the discovery snapshot (`journals.list`). Typer subcommands are space-separated at the shell; the agent would try `genesis journals.list` and fail.
- **Do not register a Python subpackage without exporting `METADATA` and `cli_app`.** Without them the subpackage is invisible in `my-extensions info` and the agent can't discover it. Also register it in `SUBPACKAGES` in `src/my_extensions/__init__.py`.

## References

- pi coding agent: <https://github.com/badlogic/pi-mono>
- Agent Skills standard: <https://agentskills.io/specification>
- Locally-installed pi docs (`skills.md`, `extensions.md`): inside the `@earendil-works/pi-coding-agent` npm package. Locate via `npm root -g` (or your package manager's equivalent) and look under `docs/`.