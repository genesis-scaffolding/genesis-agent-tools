# Subpackage spec — what each porting subagent must produce

This document is the contract every porting subagent reads before
implementing its subpackage. Following it precisely is what lets the
five subagents land independently without colliding with each other
or with the rest of the repo.

---

## Inputs

You will be told:

1. The **TS source path** (e.g. `extensions/arxiv/`).
2. Your **target subpackage directory** (e.g.
   `src/my_extensions/arxiv/`).
3. The **CLI binary name** (e.g. `arxiv`).
4. The **skill name(s)** that pair with this subpackage, if any.

You will not be told — read the code:

- Which commands the user actually needs (see "Scope discipline"
  below).
- Which test patterns the original TS extension used.

## Required outputs (in this order)

For each file you create, keep it focused and small. If a single file
grows past ~400 lines, that is a signal to split it.

### 1. `src/my_extensions/<name>/__init__.py`

```python
"""<subpackage human description>.

One-line module docstring. Keep it short — the SKILL.md is for prose.
"""
from my_extensions.<name>.cli import app as cli_app

METADATA = {
    "description": "<one-line description, from package.json>",
    "skills": [<list of skill names that trigger this subpackage>],
    "cli_command": "<binary name on PATH, e.g. 'arxiv', or 'youtube-transcript'>",
}

__all__ = ["METADATA", "cli_app"]
```

**METADATA keys:**
- `description` — one-line plain-text summary.
- `skills` — list of skill directory names under `~/.agents/skills/` that pair with this subpackage (the `info` output renders these as a "pair with skill(s)" hint).
- `cli_command` — the public identifier of this subpackage. The umbrella dispatch (`my-extensions <cli_command> ...`), the `info` display label, and the on-PATH binary all use this value. **Do not add a `name` field** — having both `name` and `cli_command` historically diverged (the `youtube_transcript` module vs the `youtube-transcript` binary) and produced an `info` snapshot the agent couldn't actually invoke. The Python module name is an internal detail; `cli_command` is the public one.

### 2. `src/my_extensions/<name>/cli.py`

Typer application named `<name>_app`. Commands are Typer commands
attached to the app.

Conventions:

- Each command has a one-line docstring (Typer pulls the first line as
  `help=`).
- Use `typer.Option(...)` for flags with `help=` text.
- For commands with subcommands (like `genesis tasks list`), prefer a
  **single Typer command with multiple positional args** over nested
  Typer apps — it keeps the command names flat (`tasks complete`, not
  `tasks-complete`) which matches the discovery snapshot.
- Pure logic lives in **separate modules**, NOT in `cli.py`. The CLI
  is a thin wrapper: parse args → call logic → render output.
- Errors: print `typer.echo(err, err=True); raise typer.Exit(1)` for
  user-facing errors. Don't `print(traceback)` for *expected* errors
  (auth missing, validation); reserve traceback for genuine bugs.

### 3. `src/my_extensions/<name>/<logic>.py` modules

- One file per concern (e.g. `arxiv/atom.py`, `gmail/oauth.py`,
  `memory/storage.py`).
- Every I/O surface accepts an injected parameter for tests:

  ```python
  def fetch(url, *, fetch_impl: Optional[Callable] = None) -> ...:
      impl = fetch_impl or httpx.get
      ...
  ```

  Tests pass a stub `fetch_impl` that returns canned responses.
  **No** monkey-patching of global `requests.get` or `httpx.get`.

- Pure functions (date arithmetic, XML parsing, token scoring) take
  primitive args and return primitives — no I/O at all.

### 4. `tests/<name>/test_<logic>.py`

- pytest, `from node:test` style — use `def test_<name>():` functions,
  `assert` statements, no class wrappers.
- Cover all pure logic with explicit cases (not "this should work").
- For logic that takes `fetch_impl`, build a tiny in-test stub:

  ```python
  def fake_fetch(url, **kw):
      request = httpx.Request("GET", url)
      return httpx.Response(200, json={"ok": True}, request=request)
  ```

- **Skip** tests that would need network/filesystem fixtures you can't
  reasonably mock. Better to have 8 clean tests than 12 with 4 that
  flake.

### 5. **Do NOT touch** the orchestrator-owned files:

- `src/my_extensions/__init__.py` (SUBPACKAGES registry) — handled
  after you finish.
- `pyproject.toml` — handled after you finish.
- `optin-catalog.json` — handled after you finish.

If you need something added to those files, **report it in your final
summary** and the orchestrator will merge.

## Scope discipline — what to port, what to skip

### Always port

- The core data flow: input → fetch → parse → render.
- Any user-facing CLI commands that exercise the core flow.
- Storage / persistence (so users can re-run without re-auth).
- Auth flows (login, refresh, status, logout) — even if Pi won't use
  the auth hook, the Python CLI does.

### Skip

- **Pi-specific hooks**: `pi.on("session_start", ...)`, `pi.on(
  "before_agent_start", ...)`, `pi.ui.setWidget(...)`. These are how
  the TS extension wired itself into Pi's lifecycle; the Python
  subpackages have no lifecycle hook equivalent — they're standalone
  CLIs.
- **Auto-compaction / cron-like background work** (memory's
  scheduled compaction). Port the schedule/status **commands** so the
  user can manually inspect state, but don't try to spawn a daemon.
- **TUI widgets** (memory's editor widget, markitdown progress bar).
- **JSON Schema parameter definitions** — Typer types serve the same
  role, just less formally.

### Translation decisions

- TypeBox `Type.Object({...})` → Typer command parameters.
- `Type.Optional(Type.String())` → `param: Optional[str] = typer.Option(None, "--name", help="...")`.
- Boolean flags: `Type.Boolean()` → `flag: bool = typer.Option(False, "--name/--no-name", help="...")`.
- Arrays: `Type.Array(Type.String())` → `items: List[str] = typer.Option(None, "--item", help="...")`.
  (Note: Typer `Option` with lists uses multiple invocations or
  comma-separated values; pick whichever matches the original's
  ergonomics.)

## Versioning writes (optional feature)

Some subpackages want a version snapshot of the canonical file
created after every successful write/edit (so users can roll back
later). This is opt-in per subpackage.

When a subpackage opts into versioning:

- Specify **which targets get versioned** in the prompt (e.g. only
  persona/profile/life_story, not info_hierarchy).
- Store snapshots at
  `<scope-dir>/.pi/<subpackage>-versions/<target>/<UTC-ISO>.md`
  with a sibling `<UTC-ISO>.meta.json`.
- Filename format: ISO 8601 with milliseconds, explicit `Z` suffix
  (UTC). This is the stable storage/restore representation; human-facing
  history and restore messages must convert the instant to local time before
  rendering. If two writes collide on the same millisecond, append a
  `-N` counter (1, 2, ...).
- **Skip the snapshot** when:
  - the underlying write failed, OR
  - the new content is byte-identical to the most recent snapshot
    (sha256 dedup — prevents spam from no-op edits in agent loops).
- **Snapshot before `restore`** as well, so restore itself is
  reversible.
- Provide a `history <target>` command to list snapshots and a
  `restore <target> --version <ts>` command to apply one. Both
  read-only vs destructive.
- Meta.json schema:
  ```json
  {
    "ts": "2025-01-15T14:30:22.123Z",
    "command": "write" | "edit" | "restore",
    "scope": "cwd" | "project",
    "filename": "persona.md",
    "canonical_path": "/abs/path",
    "prev_sha": "<sha256 or null>",
    "this_sha": "<sha256>",
    "note": "<optional user-supplied note>"
  }
  ```
- **No auto-prune, no cap.** Append-only; if it grows too large,
  add a `prune --older-than <days>` command later.
- Commands accepting versioning should expose `--note <text>` for
  user-supplied audit info.

## Quality bar

Run before reporting done:

```bash
cd /home/gentran/Documents/my-agent-skills
uv run pytest tests/<name>/ -v
```

All tests must pass. The orchestrator will run the full suite
afterwards and fix integration issues.

## Final summary (required output)

Reply with:

1. List of files you created (with line counts).
2. The exact command names you registered (e.g. `arxiv search`,
   `arxiv fetch`, `arxiv download-pdf`).
3. The skills your METADATA references.
4. Test pass count.
5. Anything you noticed that the orchestrator should know about
   (shared helpers you needed, integration concerns, etc.).

Do **not** commit, push, or merge. The orchestrator owns git.
