---
name: pisess
description: >
  Review or inspect pi agent session transcripts. Use when you need to read
  back what a pi session in a given directory actually said and did: list
  the sessions recorded for a working directory, read one session's
  conversation, or search across sessions for a phrase. Triggers on:
  "review today's sessions", "what did the agent do in <dir> today",
  "list pi sessions", "session transcript", "end of day session review",
  "what did I ask the agent", "search pi sessions", "pisess".
---

# Pi sessions CLI

Read-only access to pi coding-agent conversations. `pisess` lists, finds,
and renders the session transcripts pi stores under `~/.pi/agent/sessions`,
one directory per working directory. The CLI ships via the my-extensions
Python package and is invoked through the bash tool.

Nothing here writes to the store. Sessions are read as they are on disk.

## Command Overview

| Command | Purpose | Use When |
|---------|---------|----------|
| `pisess list` | Sessions recorded for a working directory | "what sessions ran in this repo?" |
| `pisess show <id>` | One session's conversation | "read what that session said" |
| `pisess find QUERY` | Search sessions for a phrase | "where did we mention X?" |

All three accept `--json` for machine-readable output.

## Setup (one-time)

```bash
uv tool install -e .   # from the my-agent-skills repo root
```

`install.sh` runs this automatically. The session store lives at
`~/.pi/agent/sessions`; set `PI_SESSIONS_ROOT` to point at a different store.

## Command Reference

### list

```
pisess list [--cwd DIR] [--since YYYY-MM-DD] [--limit N] [--json]
```

Sessions for a working directory (default: the current directory), newest
first. One row per session: id, local start time, message count, and the
first user message (truncated to ~80 characters).

| Flag | Default | Notes |
|------|---------|-------|
| `--cwd DIR` | current directory | The working directory whose sessions to list |
| `--since YYYY-MM-DD` | none | Keep sessions **started** on or after this local date |
| `--limit N` | 20 | Maximum rows to show; the footer reports the true total |
| `--json` | off | `[{id, start, cwd, messages, first_user_text}, ...]` |

```
$ pisess list --cwd ~/Documents/my-agent-skills
s-gqhuy      2026-10-23 17:22    115 msgs  Implement the `subagent resume <id> ...` command ...
s-5xjug      2026-10-23 16:31    142 msgs  CONTINUATION job: finish Phase 2 of the fault-tolerance ...
_Showing 20 of 70 total (limit=20, offset=0, has more=yes)._
```

When the directory has no sessions at all, the command prints one line
(`No pi sessions for <dir>.`) and exits 0. That is a normal answer, not an
error.

### show

```
pisess show <id> [--full] [--since YYYY-MM-DD] [--output FILE] [--json]
```

`<id>` is a session id (`s-gqhuy`) or the path of a session `.jsonl` file.
The current directory's sessions are searched first; if the session is not
there, every other directory in the store is searched and a one-line note on
stderr says which directory it belongs to.

| Flag | Default | Notes |
|------|---------|-------|
| `--full` | off | Render every message: thinking, tool calls, tool results |
| `--since YYYY-MM-DD` | none | Keep only messages **at or after** this local date |
| `--output FILE` | none | Write the rendered transcript to FILE; stdout only confirms |
| `--json` | off | `{id, cwd, start, messages: [...]}` |

**Short transcript** (default) keeps only the conversation: user text and
assistant text. System messages, assistant thinking, tool calls and tool
results are left out.

```
=== session s-gqhuy (2026-10-23 17:22, cwd /home/gentran/Documents/my-agent-skills) ===

[2026-10-23 17:22] USER
Implement the `subagent resume <id> --message "..."` command ...

[2026-10-23 17:31] ASSISTANT (MiniMax-M3.1-Flash)
Done. Here's the report. ...
```

**Full transcript** (`--full`) adds the machinery:

```
[2026-10-23 17:22] ASSISTANT (MiniMax-M3.1-Flash)
[thinking] Now let's read the current state of the ...
[tool] read({"path": "/home/gentran/Documents/my-agent-skills/src/..."})
[2026-10-23 17:22] [toolResult read ok] """Job store: create, read, patch, ...
```

Tool-call arguments are cut at 200 characters, tool results at 500.

**Dump pattern.** `--output` sends the rendered transcript to a file and
leaves stdout with a one-line confirmation, so a long transcript does not
flood the context window:

```bash
pisess show s-gqhuy --output /tmp/pisess-dump.md
# Wrote 115 message(s) to /tmp/pisess-dump.md.
```

Read the file back in slices (`head`, `sed -n '20,60p'`, `wc -l`) instead of
dumping the whole thing.

### find

```
pisess find QUERY [--cwd DIR] [--since YYYY-MM-DD] [--roles R1,R2] [--limit N] [--json]
```

Case-insensitive substring search over user and assistant **text** blocks in
the directory's sessions. Thinking blocks, tool arguments and tool results
are not searched: they are model plumbing, not conversation.

| Flag | Default | Notes |
|------|---------|-------|
| `--cwd DIR` | current directory | The working directory whose sessions to search |
| `--since YYYY-MM-DD` | none | Only search sessions **started** on or after this local date |
| `--roles user,assistant` | both | Restrict to `user`, `assistant`, or both |
| `--limit N` | 20 | Maximum number of sessions to search (newest first) |
| `--json` | off | `[{session_id, hits: [{role, ts, excerpt}]}]` |

```
$ pisess find "subagent" --cwd ~/Documents/my-agent-skills
=== session s-gqhuy (2026-10-23 17:22, cwd /home/gentran/Documents/my-agent-skills) ===
[2026-10-23 17:22] user: Implement the `subagent resume <id> --message "..."` command ...
[2026-10-23 17:31] assistant: Done. Here's the report. ## Per-file changes ...
```

At most 5 hits per session are shown; when there are more, a line says how
many were left out. Each hit is one line: the time, the role, and ~200
characters around the match. With no match at all, the command prints
`No matches.` and exits 0.

## End-of-day review workflow

The point of this tool is to let a review agent read back a day's work
without a human re-reading transcripts.

```bash
# 1. What ran today in this workspace?
pisess list --cwd "$PWD" --since "$(date +%F)"

# 2. Read each one (short form is enough for a gist).
pisess show s-gqhuy
pisess show s-5xjug

# 3. Long session? Dump it and read it in slices.
pisess show s-5xjug --output /tmp/sess.md && wc -l /tmp/sess.md

# 4. Not sure which session covered a topic? Search.
pisess find "auth token" --cwd "$PWD" --since "$(date +%F)"

# 5. Distil: keep what is worth remembering, drop the rest.
```

Use `--json` when the review has to be written somewhere (a journal entry, a
handover block): the shapes are stable and the text is untruncated.

## Notes

- **Times are local.** Every timestamp is rendered in the machine's local
  timezone.
- **`--since` means different things per command.** On `list` and `find` it
  filters on the **session start** date; on `show` it filters the
  **messages** kept in the transcript. A session that started yesterday and
  ran into today is therefore excluded by `list --since today` but can still
  be read with `show`.
- **The message count is the active branch.** A session is a tree; `list`
  counts the messages on the branch that ends at the session's leaf, which is
  what `show` renders. Messages the user edited out of the context are
  excluded.
- **One session, one file.** The store keeps one `.jsonl` per session under
  `~/.pi/agent/sessions/--<slug-of-cwd>--/`. The slug is the working
  directory with the leading `/` removed and `/`, `\` and `:` replaced by
  `-`.
- **Unknown session id** is an error: one line on stderr, exit 1.

## Failure Modes

- **`No pi sessions for <dir>.`** — no session was ever recorded for that
  working directory. Not an error; the command exits 0.
- **`No matches.`** — the search ran and found nothing. Exits 0.
- **`No pi session '<id>' found under <root>.`** — the id is unknown in this
  store. Check the id in `pisess list` output.
- **Empty transcript** — the session exists but has no messages yet (it was
  started and abandoned).
