---
name: gac
description: >
  The agent's own context store: the persona it operates under, the
  operating protocol it follows, its daily memory of what happened, the
  daily synthesis of that memory, and the daily handover log of what it
  did. Use when you need to record an observation about the user's work,
  log a pass you ran, answer what you remember about a day, synthesise a
  day's story, or read/edit the persona or operating protocol. Also load
  when starting a session as a personal assistant or orchestrator —
  persona, yesterday's memory and the protocol are already injected and
  you should write to the journal as you work. Also load when performing
  end-of-day memory synthesis. Pairs with the `gac` CLI (on PATH after
  `uv tool install -e .` in the my-extensions repo).
---

# GAC — Genesis Agent Context

The agent's own context store. Five things live here:

- **Persona** — who this agent is.
- **Protocol** — how this agent is supposed to behave.
- **Memory** — what the agent observed, one entry per day.
- **Synthesis** — the day's story, distilled from that day's memory.
- **Handover** — the log of what the agent actually did that day.

Everything goes through the **`gac` CLI** on PATH. There are no
registered agent tools for it — the CLI, via the bash tool, is the only
interface.

```bash
gac memory append "the user chose the cheap path on the thesis again"
gac handover append "09:15 triaged the inbox, 3 tasks created"
gac synthesis write --date 2026-10-22 --content-file synthesis.md
```

## Setup

### Auth

`gac auth login --api-host <url> --ui-host <url> --user <name>`
(password prompted; `--host` still works as an alias for
`--api-host`). Tokens are persisted per workspace, and the token file
is also the config: it records **two** full URLs —

- `api_host` — the GAC API the tokens were issued against,
- `ui_host` — the browser GUI base (the Streamlit app).

Both are recorded in the tokens file, so subsequent commands don't need
`--api-host` / `--ui-host`. `gac auth login` asks for both when they
are not set yet. The CLI refreshes silently while the access token is
valid; when the refresh token expires, run `gac auth login --api-host
<url> --ui-host <url>` again. It never prompts for a password
mid-session.

The UI host is only an address the browser opens — it is not bound to
the tokens — so it can be changed without logging in again: `gac config
set-ui-host http://p3:3001`. The API host has no setter: a token
minted by one API is meaningless to another, so changing it means `gac
auth login`.

If tokens are missing, every command errors with:

```
Not authenticated. Run `gac auth login --host <URL>` to set up.
```

`gac auth status` reports the current state (both hosts + the token
expiry). `gac auth logout` clears the tokens (run it before switching
servers).

### Deep links

When you hand the user a memory entry, a synthesis or a handover entry,
give them the GUI link as well: `gac url handover <uid>` prints the
deep link for that entry (`http://p3:3001/memory?uid=<uid>`). The chat
summary stays orientation; the link is the document.

- `gac url <kind> [<id>]` — kinds: `memory`, `handover`, `synthesis`
  (all three live on the Memory page), plus the page kinds `persona`,
  `protocol`, `settings`. Without an id the link opens the page; with
  an id it opens the entry.
- The link is the configured `ui_host` verbatim plus the UI's path
  convention — no port arithmetic. `--ui-host <url>` overrides the
  configured value for one call.
- `--json` gives `kind`, `id`, `url`, `ui_host`, `note`. Read the
  `note`: it flags the cases where the page hosts several entity types
  (memory, synthesis and handover all live on the Memory page).
- If the workspace has no `ui_host` yet, the command says so in one
  line and names `gac config set-ui-host <url>`.

### Dates

`--date` is `YYYY-MM-DD` in **local** time and defaults to today
everywhere (`--date-start` / `--date-end` are inclusive bounds). There
are no time-of-day fields in this system — every entry belongs to one
calendar day.

### Output conventions

- Markdown by default; `--json` for machine-readable output (raw
  payload, no headers, no footer).
- List commands end with a pagination footer:

  ```
  _Showing 20 of 401 total (limit=30, offset=0, has more=yes, type=memory)._
  ```

- Errors are one line on stderr, exit code 1. A missing entry or
  document comes with a recovery hint.

## The entities

| Entity | What it means | Written by | Cadence |
|---|---|---|---|
| **Persona** | Who this agent is — voice, judgment, stance, how it talks to this user. | rare edits | rewritten as the agent changes |
| **Protocol** | How this agent operates — delegation policy, session rules, boundaries, rituals. | rare edits | rewritten as the practice changes |
| **Memory** | The raw observation stream for a day: one append per thing noticed. | the agent, throughout the day | append-only |
| **Synthesis** | The day's story: the day's memory, rewritten dense. | the synthesis job, end of day | one per day, replaces itself |
| **Handover** | What the agent did: each pass, each job, timestamped. | whoever ran the pass | append-only, many per day |

Three properties worth internalising:

- **One entry per day** for memory, synthesis and handover. Appends
  accumulate into the day's single entry, separated by horizontal rules,
  so the day reads as a sequence of blocks.
- **Synthesis is a rewrite, not an append.** Writing it again replaces
  the day's synthesis — and the previous one is gone (its id changes).
  There is no append on synthesis.
- **Persona and protocol are versioned.** Every write takes a snapshot;
  `history` lists them newest-first and `restore` puts one back (the
  restore itself snapshots the current state first, so it's reversible).

### What auto-loads

On `session_start`, the assistant extension injects into the system
prompt: the **persona**, the **user's** profile (that one comes from the
genesis backend, not GAC), **yesterday's memory**, and the **protocol**
last. The memory block prefers the day's synthesis over its raw memory
and labels which you're reading; today is deliberately excluded, so use
`gac memory read` for today's notes and `gac memory search` for older
history.

## CLI surface

### `gac auth`

```
gac auth login --api-host <url> --ui-host <url> --user <name> [--password <pw>]
gac auth status
gac auth logout
```

### `gac config` / `gac url`

```
gac config show [--json]
gac config set-ui-host <url>
gac url <kind> [<id>] [--ui-host <url>] [--json]
```

### `gac persona` / `gac protocol`

```
gac persona read [--json] [--fresh]
gac persona write --content TEXT | --content-file PATH [--note TEXT | --note-file PATH] [--json]
gac persona edit --old TEXT | --old-file PATH --new TEXT | --new-file PATH [--global-replace] [--note TEXT | --note-file PATH] [--json]
gac persona history [--limit N] [--json]
gac persona restore --version TS [--note TEXT | --note-file PATH] [--json]
```

`gac protocol …` is the same set against the protocol document.

- Every text flag has a `-file` counterpart; `-` reads stdin.
- Exactly one of each pair is required (`--content` / `--content-file`,
  `--old` / `--old-file`, `--new` / `--new-file`, `--note` /
  `--note-file`).
- Use the file form whenever the text contains quotes, backticks, `$`,
  globs or newlines. The file is read verbatim as UTF-8, trailing
  newline included. A missing file or a non-UTF-8 file is a one-line
  error, never a silent empty string.
- `--old` must match exactly once unless `--global-replace` is given.
- `--version` accepts the full UTC timestamp, a unique prefix of it, or
  the bare snapshot filename.
- `--fresh` skips the local cache (see *Local cache* below).

### `gac memory`

```
gac memory append TEXT | --content-file PATH [--date YYYY-MM-DD] [--json]
gac memory read [--date YYYY-MM-DD] [--json] [--fresh]
gac memory list [--date-start D] [--date-end D] [--limit N] [--offset N] [--json]
gac memory search QUERY [--date-start D] [--date-end D] [--limit N] [--json]
gac memory edit --old TEXT | --old-file PATH --new TEXT | --new-file PATH [--date YYYY-MM-DD] [--json]
gac memory overwrite --content TEXT | --content-file PATH [--date YYYY-MM-DD] [--json]
gac memory delete [--date YYYY-MM-DD] [--json]
```

### `gac synthesis`

```
gac synthesis read [--date YYYY-MM-DD] [--json] [--fresh]
gac synthesis write --content TEXT | --content-file PATH [--date YYYY-MM-DD] [--json]
gac synthesis edit --old TEXT | --old-file PATH --new TEXT | --new-file PATH [--date YYYY-MM-DD] [--json]
gac synthesis list [--date-start D] [--date-end D] [--limit N] [--offset N] [--json]
gac synthesis delete [--date YYYY-MM-DD] [--json]
```

### `gac handover`

```
gac handover append TEXT | --content-file PATH [--date YYYY-MM-DD] [--json]
gac handover read [--date YYYY-MM-DD] [--json]
gac handover list [--date-start D] [--date-end D] [--limit N] [--offset N] [--json]
gac handover search QUERY [--date-start D] [--date-end D] [--limit N] [--json]
gac handover edit --old TEXT | --old-file PATH --new TEXT | --new-file PATH [--date YYYY-MM-DD] [--json]
gac handover overwrite --content TEXT | --content-file PATH [--date YYYY-MM-DD] [--json]
gac handover delete [--date YYYY-MM-DD] [--json]
```

### Local cache

`gac persona read`, `gac protocol read`, `gac memory read` and
`gac synthesis read` cache what they fetched in
`.pi/gac-cache/` next to the resolved token file (one file per document; memory and synthesis are
keyed by day) and serve it for 24 hours, bound to the host in the resolved token file (`<cwd>/.pi/gac-tokens.json` when `--cwd` is given, else the nearest ancestor's, else the pi home's). A cached read costs no network at all — the
`assistant` extension runs these on every session start, and pi is
resumed per message, so a warm cache is what keeps a network blip from
flipping the system prompt.

- `--fresh` bypasses the cache and re-fetches, updating it on success.
- `write` / `edit` / `restore` (and `memory append` / `edit` /
  `overwrite` / `delete`) drop the entry they changed.
- `list` / `search` and `handover` are never cached: they are live
  queries, and `memory list` is the reachability probe.
- A read that is past the TTL and then fails **fails the command** — it
  does not fall back to the cached copy. A downed backend stays visible.
- The cache is per workspace: another workspace (another `--cwd`) has
  its own files, and re-running `gac auth login --host <other>` makes
  the old entries miss on the host check.

## Tasks

### Record an observation

`gac memory append "…"` — the fast path: one observation, no file edit,
and it never fails because the day hasn't started (the day's entry is
created automatically if missing).

Write when something is worth remembering across sessions:

- Decisions the user made that change future behaviour
- Context you may need again (people, projects, things in flight)
- Promises or follow-ups to track
- Errors that took a long time to resolve (so you don't pay twice)
- Patterns you noticed in how the user works

Skip when the user already knows it, when it's only relevant inside this
session, when it's pure task execution with no surprises, or when you can
already grep the workspace and find it. Err toward fewer, denser entries —
a signal-dense journal stays useful, a noisy one becomes grep-treacle.

**Format:** the CLI writes verbatim — no timestamp, no prefix, no
formatting. You supply the whole bullet.

```
Good:
- 14:23 — helped the user draft a thank-you email to the landlord re: plumber no-show. Tone: polite, brief.

Bad (too verbose):
At 14:23, I worked with the user to draft an email. The user's property manager had been chasing...

Bad (no timestamp, no title):
helped draft landlord email
```

If the bullet is more than two lines, you're writing a transcript instead
of a journal. Cut it.

When the bullet starts with `-`, put `--` before it so typer doesn't read
the dash as a flag:

```
gac memory append -- "- 14:23 — helped the user draft a thank-you email."
```

### Log a pass

`gac handover append "09:15 triaged the inbox, 3 tasks created"` —
what you *did*, not what you noticed. Timestamps are yours to add; the CLI
writes the text verbatim. Many passes per day all land in the same day's
entry.

### Recall something

`gac memory search "gym rebuild"` is a token-scored full-text search
across days. More forgiving than grep:

- Whole-word matches rank highest.
- Plural / suffix variants match at the word tier — `task` finds `tasks`.
- Substring fallback catches partials like `mail` → `email`.

Use the root form and don't worry about plurals. Search **memory**, not
synthesis: synthesis is a lossy rewrite, raw is where the actual wording
lives. `--date-start` / `--date-end` bound the range; `--limit` caps hits.

To read one specific day: `gac memory read --date 2026-10-19`. To see
which days you have: `gac memory list`.

### Synthesise a day

The synthesis job rewrites a day into a story. Read **both** streams —
the day's observations *and* what the system actually did — then write one
coherent account.

1. `gac memory read --date <day>` — the raw observations. (This returns
   raw memory, never the synthesis; synthesis has its own reader.)
2. `gac handover read --date <day>` — the passes other agents ran: what
   was triaged, dispatched, failed. A day of memory without the handover
   reads as if nothing happened but thinking; a day without both says
   nothing about what actually ran.
3. Write the narrative as **1–3 dense bullets**. One bullet per thread
   that actually happened on the day, not one per source entry.
4. `gac synthesis write --date <day> --content-file <file>` — this
   replaces the day's synthesis if one exists (new id).
5. For incremental corrections: `gac synthesis edit --date <day> --old
   "…" --new "…"` — patches in place and keeps the id.

**Deduplicate, do not concatenate.** Raw memory is append-only, so the
same thread appears many times: the observation, the follow-up, the
correction. One bullet per thread, carrying the whole arc. Twenty raw
entries about one thing become one bullet, not twenty.

**Keep the trajectory where things changed.** When entries disagree on
the final state, do *not* silently keep the latest. Capture the movement
with "still", "but", "however", "later" — e.g. "plumber came at 3 but the
drain was still not fixed by EOD." A summary that hides a change of state
is wrong; the next day's agent needs to see that the day's understanding
moved.

**Separate what happened from what was observed.** If a handover pass
failed (an expired token, a crashed job), say so — a day that reads as
smooth because a pass silently failed is a lie the next agent inherits.

**Lead with what a future agent needs.** What decision is pending, what
is in flight, what the user cares about right now. Chronological recapping
of a day's raw log is a transcript, not a synthesis.

Never modify the raw memory of a day to "tidy it up". Raw memory is the
source of truth; synthesis is a derived view.

Synthesis does *not* do cross-day storylines, monthly rollups, or extract
into a knowledge base.

### Change how the agent behaves

When the user says something like "that's not how you should be working"
or asks to codify a practice: it belongs in the **protocol**, not memory.

```
gac protocol edit --old "…" --new "…"
gac protocol read
gac protocol history
```

If they ask you to change *who you are* — tone, voice, judgment — that's
the **persona**. Keep them distinct: the protocol is procedure, the
persona is character.

## Append vs edit vs overwrite

**Append** is the default for memory and handover. It never fails because
the day hasn't started.

**Edit** corrects one specific piece of existing content. The old text
must appear exactly once — if it appears more than once, refine `--old` or
fall back to overwrite.

**Overwrite** replaces the whole day's entry. Use it only when the day is a
single document being rewritten, not a log being accumulated.

**Never** rewrite a day of memory to tidy it. Memory and handover are
append-only logs; the history is the value.

## What does not belong in the journal

- Persona or operating protocol — those are documents (`gac persona`,
  `gac protocol`).
- The **user's** profile and life story — those live on the genesis
  backend. Read them with `genesis profile read …`.
- Project code conventions (commit them or put them in AGENTS.md).
- One-off confirmation that something ran.
- The user's personal data that belongs in their knowledge base.