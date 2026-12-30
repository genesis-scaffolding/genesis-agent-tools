# Port TS extensions → Python subpackages

Branch: `feature/port-extensions-to-python`

## Targets

| TS extension | TS LoC | Python subpackage | CLI command |
|---|---|---|---|
| extensions/arxiv/ | 957 | src/my_extensions/arxiv/ | `arxiv` |
| extensions/gmail/ | 2846 | src/my_extensions/gmail/ | `gmail` |
| extensions/markitdown/ | 393 | src/my_extensions/markitdown/ | `markitdown` |
| extensions/memory/ | 3747 | src/my_extensions/memory/ | `memory` |
| extensions/youtube-transcript/ | 199 | src/my_extensions/youtube_transcript/ | `youtube-transcript` |

## Shared utils (`src/my_extensions/utils/`)

Internal module — no `METADATA`, not in `SUBPACKAGES`, no CLI. Re-exports helper functions used by ≥2 subpackages:

- `utils.http` — `polite_fetch(fetch_impl, url, *, headers, timeout, retry)` wrapping httpx with throttling, retries, UA
- `utils.fs` — `read_json(path)`, `write_json(path, data, *, atomic=True, mode=0o600)`, `chmod_600(path)`
- `utils.paths` — `xdg_state_home()`, `xdg_config_home()`, `app_state_dir(name)`
- `utils.render` — `print_paginated(items, *, total, limit, offset, has_more, **filters)` builds pagination footers
- `utils.errors` — `AuthRequiredError`, `ConfigMissingError` (re-used across packages)

## Subpackage template (mirrors genesis)

```
src/my_extensions/<name>/
├── __init__.py        # METADATA + cli_app export
├── cli.py             # Typer app named `<name>_app`
└── <logic>.py         # pure helpers
```

`__init__.py`:
```python
from my_extensions.<name>.cli import app as cli_app

METADATA = {
    "name": "<name>",
    "description": "...",
    "skills": [...],
    "cli_command": "<binary>",
}

__all__ = ["METADATA", "cli_app"]
```

Tests: `tests/<name>/test_<logic>.py` with pytest, using httpx `fetch_impl` injection.

## Per-subpackage scope (kept concise)

### arxiv
- 3 commands: `arxiv search`, `arxiv fetch`, `arxiv download-pdf`
- Throttle: 3s between requests (env override `ARXIV_NO_POLITE=1`)
- Atom parsing via xml.etree (stdlib)
- 957 LoC → ~600 Python LoC

### gmail
- 5 commands: `gmail auth`, `gmail list`, `gmail get`, `gmail mark-read`, `gmail config`
- OAuth2 PKCE + local loopback server (port 8765)
- Storage: `<cwd>/.pi/gmail-tokens.json` (chmod 600) + `<cwd>/.pi/gmail-config.json`
- 2846 LoC → ~1400 Python LoC (port google-api-python-client)

### markitdown
- 1 command: `markitdown convert`
- Thin wrapper around `uvx markitdown[all]`
- 393 LoC → ~150 Python LoC

### memory
- 5 commands: `memory append`, `memory read`, `memory search`, `memory location`, `memory compaction schedule`/`status`
- File storage: `<cwd>/.pi/memory/YYYY-MM-DD.md` or `~/.pi/agent/memory/`
- Date arithmetic + token-scored search
- Compaction scheduling: simple (cron-free; no auto-fire on a daemon)
- Skip: session_start hook, before_agent_start injection, TUI widget, spawned pi subprocess
- 3747 LoC → ~1100 Python LoC (most logic is testable as-is)

### youtube_transcript (underscore)
- 1 command: `youtube-transcript fetch`
- yt-dlp + youtube-transcript-api fallback
- 199 LoC → ~250 Python LoC

## Execution order

1. Build `utils/` skeleton (with `utils/__init__.py` exposing no METADATA)
2. Spawn 5 parallel subagents, each:
   - Reads its TS source + utils/ docs
   - Implements subpackage + tests
   - Reports back: file list, test pass count, any open questions
   - Does NOT touch `SUBPACKAGES`, `pyproject.toml`, `optin-catalog.json` (orchestrator owns these)
3. Orchestrator integrates:
   - Add each subpackage to `SUBPACKAGES`
   - Add `[project.scripts]` entries
   - Add `optin-catalog.json` entries
   - `uv sync` (uv adds deps automatically)
   - `uv run pytest -q`
4. Update each existing `SKILL.md` to reflect CLI form
5. Smoke-test: `uv tool install -e . --force` and run each CLI
6. Commit + push

