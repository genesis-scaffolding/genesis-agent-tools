# ADR-002: Two-host CLI config (`api_host` + `ui_host`)

- **Status:** Accepted
- **Date:** 2026-11-06
- **Scope:** the `my-extensions` Python package (`src/my_extensions/**`),
  specifically the `genesis` and `gac` subpackages and their token files
  (`<cwd>/.pi/genesis-tokens.json`, `<cwd>/.pi/gac-tokens.json`)

## Context

The `genesis` and `gac` CLIs need two different network locations:

- the **API** the CLI talks to (`http://p3:8765` for genesis,
  `http://p3:8766` for gac) — the tokens are bound to it;
- the **UI** the user opens in a browser (the Streamlit apps on
  `http://p3:3000` / `http://p3:3001`) — the CLI only needs it to
  print a deep link to a journal entry, a task, a project, a context
  entry.

Until now the CLI had no notion of a UI location at all, so every
"here is the thing you just read" message in chat was prose with no
link. The first design for that feature derived the UI base from the
API base by swapping the port (`api_host` with the port replaced by
3000/3001). That derivation is wrong in every way that matters:

- it assumes the UI lives on the same host as the API — it does not
  have to (a proxy, a separate box, a domain name in front of both);
- it invents a port that the CLI has no way of knowing;
- it breaks the moment the deployment moves from `host:port` to a
  domain name, which is the direction the deployment is heading.

The CLI's config is not a separate file: the token file *is* the
config (see `genesis/_cli_helpers.py` — "Single source of truth: the
host lives inside the tokens file, set at login time"). So this ADR
also reshapes an on-disk format that existing workspaces already have.

## Decision

### 1. Two full URLs, no port arithmetic

The token file carries two fields, both **full URLs**:

| Field | Meaning | Changed by |
|---|---|---|
| `api_host` | the API the tokens were issued against | `auth login` |
| `ui_host` | the browser GUI base | `auth login` or `config set-ui-host` |

There is no port anywhere in the CLI's URL logic: no default ports, no
environment-variable fallbacks (`GENESIS_UI_PORT` and friends were
considered and dropped), and no derivation of one host from the
other. A deep link is literally:

```
ui_host (trailing slash stripped) + path convention + query
```

The path conventions live in one module per service
(`genesis/links.py`, `gac/links.py`) — one table, no host, no port.

### 2. `api_host` supersedes `host`, migrated on load

The old `host` key becomes `api_host`. A token file written before the
rename still loads: `TokenStore.load()` reads `api_host` and falls back
to the legacy `host` key, carrying the value over **verbatim**.

- No re-authentication. A config reshape is not an auth event: the
  tokens in a legacy file are still valid, and `host` → `api_host` is
  a rename, not a guess, so nothing needs to be re-established.
- No forced re-login for workspaces that are not at the keyboard —
  including the agent's own workspaces, which are exactly the ones
  that must keep working.
- The file heals itself: `asdict()` serialises only the dataclass
  fields, so the first write (a refresh, a login, a
  `config set-ui-host`) drops the legacy `host` key. The migration is
  lazy and self-completing; there is no migration command and no
  rewriting on read.
- A hard failure at load time would have an unacceptable blast radius:
  it would break `tasks list`, `journals read`, `overview` — the whole
  agent-facing surface — for a purely additive feature. Migration keeps
  the blast radius at zero.

### 3. `ui_host` is supplied once, never derived

`ui_host` is **not** derived from `api_host` — deriving it would
require exactly the port arithmetic this ADR removes, and a guess would
be wrong the moment the two live on different hosts. It is supplied
once by the operator:

- `genesis config set-ui-host http://p3:3000` (no re-auth), or
- the next `genesis auth login`, which prompts for it.

Until then, `genesis url …` fails with one actionable line naming
`config set-ui-host`. Every pre-existing command is unaffected.

### 4. The UI host gets a setter; the API host does not

The API host is bound to the tokens: a token minted by
`http://p3:8765` is meaningless to another API, so changing it
implies re-authenticating — that is what `auth login` is for. The UI
host is not touched by auth at all: it is only an address the browser
uses. So the UI host gets a cheap, credential-free setter
(`config set-ui-host`); the API host has none.

`auth status` and `config show` print both hosts side by side, so a
mismatch between them is visible at a glance.

### 5. Both hosts survive the token refresh

`AuthClient.refresh()` rebuilds the stored tokens from the refresh
response. Both hosts are threaded through explicitly, and a
regression test pins it: without that, the first silent refresh (which
happens on any command after the access token expires) would erase
the hosts — the API calls would go to the wrong place and every deep
link would break with no visible cause.

The same holds for the re-login path. A failed refresh clears the
token file, and the password-grant login that follows used to read the
hosts *after* the clear — so the configured `ui_host` was wiped,
silently. Both hosts are therefore captured **before** the clear and
threaded into the login; the host the login posts to is the host it
persists (the tokens are bound to it).

### 6. The public `--host` flag is untouched

The rename is confined to the config layer, the two clients'
attributes and the two private helpers. Every non-login command keeps
its `--host` flag, meaning the API host, exactly as before. No script,
skill line or muscle memory breaks.

`auth login` gains the canonical `--api-host` spelling and keeps
`--host` as an alias (`typer.Option(None, "--api-host", "--host")`).

## Consequences

- The CLI can hand out a clickable GUI link for any entity, and the
  link keeps working when the deployment moves from `host:port` to a
  domain name — one configured URL changes, every link follows.
- A workspace that has never been migrated keeps working untouched;
  the only thing missing is the UI host, and the one command that
  needs it says exactly how to set it.
- Two hosts can drift apart (the UI moves, the API does not). Nothing
  in the CLI can detect that — they point at different services — so
  both are printed together wherever the config is shown.
- The token file format changed. It is a per-workspace file that the
  CLI rewrites on every write, so the migration window is one command
  long.

## Alternatives considered

- **Derive the UI base from the API base** (swap the port). Rejected:
  it assumes co-location, invents a port, and breaks on a domain
  deployment. This was the round-1 design.
- **Store a UI port next to the API host.** Rejected: same assumption
  problem, plus a second thing to get wrong, and it cannot express a
  UI served under a path prefix.
- **Force a re-login for every existing workspace.** Rejected: a
  config reshape is not an auth event, and it would break every
  workspace that is not at the keyboard — for a purely additive
  feature.
- **A separate config file (TOML) for the two hosts.** Rejected: it
  re-introduces the layering that was deliberately removed (two
  sources of truth that drift). The token file stays the single
  source of truth.
- **Derive `ui_host` from `api_host` with a configurable port.** Same
  as the first alternative — the CLI would be guessing a deployment
  fact.
