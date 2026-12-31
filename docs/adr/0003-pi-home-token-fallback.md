# ADR-003: Pi-home token fallback — walk up, then the pi home

- **Status:** Accepted
- **Date:** 2026-12-31
- **Scope:** the `my-extensions` Python package (`src/my_extensions/**`),
  specifically the `genesis`, `gac`, and `gmail` subpackages and their
  token/config files (`<cwd>/.pi/genesis-tokens.json`,
  `<cwd>/.pi/gac-tokens.json`, `<cwd>/.pi/gmail-config.json` /
  `gmail-tokens.json`)

## Context

All three CLIs resolved their token files at exactly one place:
`<cwd>/.pi/<name>-tokens.json` (gmail also `<cwd>/.pi/gmail-config.json`).
The docstrings asserted this deliberately — "project-scoped", "no XDG
redirection", "no implicit global fallback". The consequence was that
every command had to be run from the directory that held the login:
running from a subdirectory missed the parent's file, and running
from any unrelated directory reported "Not authenticated" even after
a successful `auth login` elsewhere. One login should cover the box;
per-workspace isolation should remain available as an override, not
be the only mode.

## Decision

### 1. One resolution rule, shared by all three CLIs

Each package's `token_paths` delegates to
`my_extensions.utils.pi_paths.resolve_pi_dir`. Resolution:

1. **Explicit `--cwd` is a hard pin.** The files live at
   `<cwd>/.pi/` and nowhere else — no walk up, no pi home. A pin is a
   human decision, so it must not silently escalate.
2. **Implicit (no `--cwd`) walks up** from the process cwd. The first
   ancestor whose `.pi/` already holds one of the wanted files wins.
   Existence is the anchor, not parseability: a corrupt local file
   still anchors the directory, so the caller reports the unreadable
   file instead of silently escalating.
3. **Pi-home fallback.** When no ancestor holds a file, the files live
   in the pi home: `$PI_CODING_AGENT_DIR` when set and non-empty,
   otherwise `$HOME/.pi/agent`. The file sits *directly* under the pi
   home (`$PI_CODING_AGENT_DIR/<name>-tokens.json`), mirroring the
   workspace layout (`<workspace>/.pi/<name>-tokens.json`).

`~/.pi` was explicitly rejected as the fallback location: it is pi's
root, not the agent home; every home-based path in the repo lives
under `~/.pi/agent`; and when `PI_CODING_AGENT_DIR` is set to
something else, `~/.pi` would be plain wrong.

### 2. Writes follow reads

`token_paths` returns the write target, so `auth login` from a bare
directory writes the pi home, and `auth login` from inside a project
with an existing token file updates that file in place. File mode
stays 0600. (Consequence, flagged for users: logging in from a
*subdirectory* of a project that already has a token file now updates
the ancestor's file instead of creating a subdirectory-local one.
`auth logout` likewise clears the resolved file — from a bare
directory, the pi-home grant.)

### 3. Gmail pair anchoring

The gmail config and tokens resolve as a **pair**: the walk-up is
anchored on *either* file, so a half-configured workspace (config
present, tokens deleted) re-authenticates locally instead of
splitting config and tokens across two directories.

### 4. Caches follow the token file

`_cache_root` in both `_cli_helpers.py` modules returns the parent
of the `.pi/` directory holding the resolved token file
(`pi_cache_root`), so `genesis-cache/` and `gac-cache/` live next to
the token file — project-local when a local file exists, in the pi
home otherwise. Cache entries are already bound to the backend host
(`host` field), so a shared home cache cannot serve another server's
documents; one warm cache per box beats one cold cache per directory.

### 5. Multi-account preservation

A project-local file always wins over the pi home, so workspaces
keep their isolation: two workspaces with different accounts still
work. The home file is only a last resort, never a shadow. The
premise that changes is the *default* account — one user per box is
now assumed; two OS users still get separate `$HOME`s (and separate
`PI_CODING_AGENT_DIR`s if exported).

## Consequences

- Existing project-local token files keep working untouched — no
  migration, no deletion. Running from a subdirectory now finds the
  parent project's file (the intended fix).
- `auth login` from anywhere with no local file on the walk writes
  the pi home, so one login covers the whole box.
- `--cwd` changes meaning: it is a pin, not a default. Callers must
  pass the raw optional cwd through to `token_paths` — materialising
  `cwd or Path.cwd()` at the call site would turn every lookup into a
  pin and defeat the walk-up. This is the subtlety the implementation
  most depends on.
- The TS `assistant` extension's host hints
  (`extensions/assistant/index.ts`, `extensions/assistant/tools/gac.ts`)
  still read `<cwd>/.pi/<name>-tokens.json` directly; they degrade to
  `null` for home-only installs. Cosmetic (system-prompt hint only);
  follow-up, not part of this change.

## Alternatives considered

- **Per-file independent resolution for gmail** — simpler, but can
  split config and tokens across directories. Rejected; pair
  anchoring (decision 3) instead.
- **Leaving caches cwd-scoped** — allowed by the task. Rejected:
  host-binding makes a shared home cache safe, and the token-anchored
  root keeps the cache next to the state it is derived from.
- **Pin with home fallback** — an explicit `--cwd` that also fell
  back would be indistinguishable from the default. Rejected; the
  pin is hard.