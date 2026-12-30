# gac CLI — agent-facing client for Genesis Agent Context

Status: **design frozen 2026-10-22** (approved by Gen after two review passes).
Reference doc for the backend side: `/tmp/gac-investigation.md` (route map,
entry-type semantics, gaps) and the GAC repo's ADR-034.

## Purpose

One `gac` CLI on PATH, next to `genesis`, that is the agent's entire
interface to the GAC backend. Replaces, at cutover:

- the local markdown `memory` files + `memory` subpackage (daily memory),
- the `handover/<YYYY-MM-DD>.md` files written by the email-triage agent,
- ad-hoc profile/persona file handling.

Build order rule: the CLI ships first. Existing Pi extensions are left
untouched until cutover. No other gac CLI exists — the in-repo GAC CLI is
being purged (finalizer job, 2026-10-22).

## Home & packaging

`my-agent-skills/src/my_extensions/gac/` — same pattern as the `genesis`
subpackage: `uv tool install -e .` puts `gac` on PATH, a SKILL.md lives in
`skills/`. Transport: REST only. No local store.

## Auth

Mirrors the genesis CLI wholesale:

- `gac auth login --api-host <url> --ui-host <url> --user <name>`
  (password prompted; `--host` stays an alias for `--api-host`),
- tokens persist to `<cwd>/.pi/gac-tokens.json` (chmod 600); **both**
  hosts are recorded in the tokens file so subsequent commands don't
  need `--host` / `--ui-host`:
  - `api_host` — the API the tokens were issued against (the token is
    bound to it, so changing it means re-login),
  - `ui_host` — the Streamlit UI base (only an address, so it has its
    own credential-free setter: `gac config set-ui-host <url>`),
- silent refresh while the access token is valid (the refresh carries
  both hosts forward); on refresh expiry, re-login is required and the
  CLI says so,
- `gac auth status` (both hosts + expiry) / `gac auth logout`,
- unauthenticated commands error: `Not authenticated. Run \`gac auth
  login --host <URL>\` to set up.`

See `docs/adr/0002-two-host-cli-config.md` for the two-host decision
and the legacy `host` → `api_host` migration.

## Entities (backend journal types)

| CLI group | journal type | Anchoring | Uniqueness |
|---|---|---|---|
| `memory` | `memory` | day-anchored, `reference_date == date` | one per day; second create rejected |
| `synthesis` | `memory-synthesis` | day-anchored | one per day; **upsert** (new entry replaces old, new UID) |
| `handover` | `daily-handover` | day-anchored | one per day; second create rejected |

`persona` and `protocol` are the GAC profile-store targets (profile.md /
protocol.md, `.versions/` snapshot history). API: `/protocol` routes with
fallback to `/profile/{target}`; snapshot-on-write, history + restore,
same mechanics as `genesis profile`.

## Command tree (frozen)

```
gac
├── auth        login | status | logout
├── config      show | set-ui-host
├── url         <kind> [<id>]
├── persona     read | write | edit | history | restore
├── protocol    read | write | edit | history | restore
├── memory      append | read | list | search | edit | overwrite | delete
├── synthesis   read | write | edit | list | delete
└── handover    append | read | list | search | edit | overwrite | delete
```

35 commands (plus the `version` helper). No `--type` flag anywhere: the
type is pinned per command group.

> **Amendment (2026-11-06, t-gdh75u-gui-deeplink):** the frozen tree
> gained `url` and the `config` group — the GUI deep-link surface and
> the two-host config. `tests/gac/test_discovery.py` was amended in the
> same commit.

### config / url

| Command | Flags | Notes |
|---|---|---|
| `config show` | `--cwd`, `--json` | prints both hosts + the config file path |
| `config set-ui-host` | positional `<url>`, `--cwd` | writes the UI base; no re-auth |
| `url` | `<kind>` `[<id>]`, `--ui-host`, `--cwd`, `--json` | prints the GUI deep link; **no network call** |

`url` kinds: `memory`, `handover`, `synthesis` (all three live on the
Memory page — `?uid=<id>`), plus the page kinds `persona`,
`protocol`, `settings`. The link is the configured `ui_host` verbatim +
the path convention + the query — there is no port arithmetic.

### persona / protocol

Genesis `profile` flag shapes, target pinned per group:

| Command | Flags |
|---|---|
| `read` | `--json` |
| `write` | `--content` \| `--content-file` (mutually exclusive), `--note`, `--json` |
| `edit` | `--old`, `--new`, `--global-replace`, `--note`, `--json` (replace one occurrence unless global) |
| `history` | `--limit`, `--json` |
| `restore` | `--version <ts>`, `--note`, `--json` |

### memory

| Command | Flags | Notes |
|---|---|---|
| `append` | `--date` (default today), positional bullet text, `--json` | the fast path: one verbatim observation, no full-file edit. Auto-creates the day's entry if missing. |
| `read` | `--date` (default today), `--json` | |
| `list` | `--date-start`, `--date-end`, `--limit` (default 30), `--offset`, `--json` | day entries with first-line previews; pagination footer |
| `search` | positional query, `--date-start`, `--date-end`, `--limit`, `--json` | wraps `GET /journals/search` (dead-route fix required first) |
| `edit` | `--date`, `--old`, `--new` | surgical edit; `--old` must appear exactly once |
| `overwrite` | `--date`, `--content` \| `--content-file` | full replace of the day's entry |
| `delete` | `--date` | removes the day's entry |

### synthesis

Persona/protocol-shaped verbs + `--date` (day-anchored). No `append`
(synthesis is a rewrite of the day's story, not a stream). No `overwrite`
— `write` upserts.

| Command | Flags | Notes |
|---|---|---|
| `read` | `--date` (default today), `--json` | |
| `write` | `--date`, `--content` \| `--content-file`, `--json` | upserts the day's synthesis entry |
| `edit` | `--date`, `--old`, `--new` | must appear exactly once |
| `list` | `--date-start`, `--date-end`, `--limit` (default 30), `--offset`, `--json` | day entries with first-line previews; pagination footer (added 2026-10-22 for migration verification + the synthesis agent's need to see prior days) |
| `delete` | `--date` | |

Background synthesis agent workflow (documented in the SKILL.md):
`gac memory read --date <day>` (raw entries) → synthesize → `gac
synthesis write --date <day>` → incremental corrections via `gac synthesis
edit`.

### handover

Same seven verbs as `memory`, same flags, same semantics. `handover` is
the day-anchored log of agent passes and inbound items; `memory` is the
day-anchored raw observation stream. Only the pinned journal type
(`daily-handover` vs `memory`) and the wording differ.

| Command | Flags | Notes |
|---|---|---|
| `append` | `--date` (default today), positional text, `--json` | auto-creates the day's entry if missing; email-triage passes append timestamped blocks |
| `read` | `--date` (default today), `--json` | |
| `list` | `--date-start`, `--date-end`, `--limit` (default 30), `--offset`, `--json` | day entries with first-line previews; pagination footer |
| `search` | positional query, `--date-start`, `--date-end`, `--limit`, `--json` | wraps `GET /journals/search` |
| `edit` | `--date`, `--old`, `--new` | surgical edit; `--old` must appear exactly once |
| `overwrite` | `--date`, `--content` \| `--content-file` | full replace of the day's entry |
| `delete` | `--date` | removes the day's entry |

### Why a shared factory

Parity between `memory` and `handover` is **structural, not
conventional**. Both groups are the same facade over a day-anchored
journal type, so the CLI builds them from one factory,
`_make_day_group(...)` in `src/my_extensions/gac/cli.py` — the same
pattern as `_make_document_group(...)` for `persona` / `protocol`. The
factory pins the journal type and the entity-specific strings (the
noun in the error hints, the recovery-hint command group, the
empty-list message) and defines all seven verbs once.

Consequences:

- A verb added to one group is added to both by construction.
- `tests/gac/test_discovery.py` pins the two groups to an *identical*
  command-name set, so a future drift fails in CI rather than in the
  field.
- `synthesis` deliberately does **not** use this factory: it is a
  rewrite of the day's story (upsert, no `append`/`overwrite`), not a
  stream. Its surface differs on purpose.

## Conventions (copied from genesis)

- Markdown default output; `--json` machine-readable, no headers.
- Pagination footer on list: `_Showing N of M total (limit=L, offset=O,
  has more=yes|no, ...)._`
- Datetime conventions: `--date` is `YYYY-MM-DD` local; naive inputs
  assumed local TZ.
- Error shape identical to genesis (auth, 409 on duplicate create with
  the existing UID surfaced, 404 with one-line recovery hint).
- Append auto-create: if the target day's entry is missing, `memory
  append` and `handover append` create it — seeded with the day's
  header template (H1 with the day's name and date, plus one
  describing line) — then append. The template keeps the server's
  `\n\n---\n\n` separator from dangling at the head of the entry. The
  fast path must never fail because the day hasn't started yet.

## SKILL.md (`skills/gac/SKILL.md`)

Mirrors the genesis-productivity skill: data model (4 entities,
day-anchoring, uniqueness/upsert semantics), CLI surface tables, the
memory-append fast-path guidance (when to append vs edit vs overwrite),
the synthesis workflow, and the cutover note (local markdown memory +
handover dir retired; the `memory` skill and subpackage retired, folded into the `gac` skill).

## Build order

1. Skeleton: package + `auth` (genesis port) + REST client + `version`.
2. `persona` + `protocol` groups.
3. `memory` group (append/read/list/search/edit/overwrite/delete).
4. `synthesis` group.
5. `handover` group.
6. SKILL.md + tests against a dev GAC instance.

## Prerequisites (GAC backend, being finalised 2026-10-22)

- Dead routes fix: `GET /journals/resolve` and `GET /journals/search`
  currently 404 (declared after `GET /journals/{uid}`) — `memory search`
  blocks on this.
- `/protocol` routes (feature/protocol-exposure branch → master).
- In-repo CLI purged.

## Out of scope (v1)

- Cutover work: retiring the `memory` subpackage + markdown files,
  retiring the memory skill and subpackage (folded into the `gac` skill),
  switching email-triage to `gac handover`.
  Happens after the CLI is proven against the dev instance.
- Scope fields (project/global): no longer applicable — GAC memory is
  account-scoped, single brain.
- Self-callback / wake mechanism (t-sy1nwx): separate design, must not
  depend on cptr.
