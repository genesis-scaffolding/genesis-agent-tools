# ADR-001: File-backed text input across the CLI surface

- **Status:** Accepted
- **Date:** 2026-10-30
- **Scope:** the `my-extensions` Python package (`src/my_extensions/**`)

## Context

A `genesis journals patch --old-str "..."` payload contained literal
backticks around a command name in the text. Bash treated them as
command substitution, executed `gmail auth`, and the run hung on the
OAuth callback until the user killed it.

The class of bug is not "backticks". It is "any free-form text that
reaches a CLI through a shell token". `$VAR`, `$(...)`, `!`, globs,
embedded quotes and embedded newlines all break the same way, and they
break silently: the shell expands the payload before the CLI ever sees
it, so the wrong text is stored.

The fix is to stop sending long prose through the shell at all. The
mechanism already exists (`src/my_extensions/utils/files.py`): every
long-text flag has a `--<flag>-file` counterpart that reads UTF-8 text
from a path, accepts `-` for stdin, and conflicts with the inline flag.
It landed for the journal, profile, persona, protocol, memory, handover
and synthesis commands.

What was missing was a rule for which flags get the treatment, and a
single shared implementation so every CLI behaves identically.

## Decision

### 1. The pair contract

For every covered flag `--x`:

- `--x TEXT` and `--x-file PATH` are mutually exclusive. Giving both
  is an error.
- `--x-file -` reads stdin, so a pipe works.
- The file is read verbatim as UTF-8. No stripping, no trimming. A
  trailing newline in the file is part of the value.
- A missing file, an unreadable file, or a file that is not valid UTF-8
  is an error with the path and the flag name in the message. Never an
  empty string.
- Exactly one of the pair is required where the inline flag was
  required; neither is required where the inline flag was optional.
- Where a command also has a batch mode (`--batch`), the text flags
  and `--batch` are mutually exclusive. A batch mode that silently
  ignored a prose flag would reintroduce the failure this ADR
  removes: a value the caller believes was stored, and was not.

### 2. One implementation, many adapters

The resolution logic lives in `my_extensions.utils.files` and nowhere
else. Each CLI keeps a thin wrapper that passes its own error handler
in, so the CLI's error convention (one line on stderr, exit 1) and any
prefix it adds stay local to that CLI. The shared module stays free of
typer so it can be reused by a non-typer caller.

### 3. Inclusion rule

A flag gets a `-file` counterpart when its value is **free-form prose
the agent composes**: a description, a note, a reason, a document
body, an old/new replacement string.

The rule is about the *kind* of value, not its expected length. A
30-character reason still gets a file variant, because the cost of the
file form is one redirect and the cost of a broken shell expansion is a
silent wrong write.

### 4. Exclusion rule

A flag does not get a `-file` counterpart when its value is:

- a **label or proper noun** (`--title`, `--name`, `--label`, job
  titles, nicknames, organisations). These are short and
  single-line. A file variant invites a temp file per task, which is
  slower than quoting.
- an **enum, identifier or date** (`--status`, `--stat-id`, `--project-id`,
  `--version`, `--kind`, `--category`, and every date/time flag). Closed
  value sets, or values the server generates.
- a **path** (`--output`, `--cwd`, `--catalog`, `--spill-dir`). A path
  is already a filesystem token.
- a **credential** (`gmail auth --client-secret`, `--api-key`,
  `--password`). Credentials have their own stores; a file variant
  would mean creating a plaintext file the agent then has to clean up.
- a **repeatable token list** (`--email`, `--phone`, `--url`, `--ids`).
  A file variant would need a file format decision that is not part of
  this problem.
- a **search query** (`--search-query`, `gac memory search QUERY`,
  `web search QUERY`, `arxiv search QUERY`, `pisess find QUERY`). A
  query is an expression, not prose to be passed through, and the
  repo's existing search commands already take one bare.
- a **URL** (`web read`, `web fetch`, `web screenshot`,
  `youtube-transcript fetch`). An identifier. Quote it once.

`--batch` and `--prompts` are already file inputs (JSON from a path or
stdin) and are unchanged.

### 5. Skills are part of the contract

A flag that exists but is not in the skill does not get used. Every
skill that documents a covered command shows the file form, and the
skills that generate text for those commands use the file form in their
own examples. The skills are the only place the agent learns the
convention, so they are deliverables, not follow-ups.

## Consequences

- The agent can pass any long text to any CLI without the shell
  touching it.
- The failure mode changes from "silently wrong content stored" to
  "loud, one-line error naming the flag and the path".
- The rule for what gets a file variant is written down, so the next
  flag added to a CLI has an obvious answer and does not need a fresh
  judgement call.
- Short labels keep going through the shell. That is a deliberate
  trade: the incident class is about long prose, and a file variant for
  a task title would slow down the common case to defend the rare one.
- A skill that teaches a shell-unsafe pattern (for example a task title
  template containing `$(`) is a bug in the same class, and gets fixed
  when it is found.

## Alternatives considered

- **Strip or normalise file content.** Rejected. `gac memory overwrite
  --content-file` must write the file byte-for-byte; a stripped
  trailing newline would corrupt the day's entry.
- **A single `--text-file` flag carrying a JSON object of all fields.**
  Rejected. It breaks the one-flag-one-meaning shape, makes partial
  updates awkward, and gives the agent no way to override a single
  field.
- **Require the file form and drop the inline flags.** Rejected. The
  inline form is right for short text and for interactive use; the file
  form is the escape hatch, not the only door.
