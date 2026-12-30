"""Best-effort JSONL audit logging for web operations."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class AuditEntry:
    """One web command audit record."""

    ts: str
    tool: str
    url: str
    extractor: str
    status: int
    bytes: int
    truncated: bool
    errored: bool = False
    error_type: str | None = None
    spilled: bool = False
    spill_bytes: int = 0

    @property
    def renderer(self) -> str:
        """Compatibility alias for callers that use the TS audit name."""
        return self.extractor


def format_audit_line(entry: AuditEntry) -> str:
    """Serialize an audit record as one compact, deterministic JSON line."""
    data = asdict(entry)
    # Keep exactly the camelCase errorType key in the frozen JSONL schema.
    data["errorType"] = data.pop("error_type")
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def append_audit_entry(entry: AuditEntry, path: str | Path | None = None) -> None:
    """Append one record, creating parents and forcing mode 0o600 when possible."""
    destination = Path(path) if path is not None else audit_path(Path.cwd())
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("a", encoding="utf-8") as handle:
            handle.write(format_audit_line(entry) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(destination, 0o600)
    except OSError:
        # Audit is deliberately best-effort and never changes command behavior.
        return


def audit_path(cwd: str | Path) -> Path:
    """Return the workspace-local audit path."""
    return Path(cwd) / ".pi" / "web.log"


formatAuditLine = format_audit_line
defaultAuditPath = lambda: audit_path(Path.cwd())


write_audit_entry = append_audit_entry

__all__ = [
    "AuditEntry",
    "append_audit_entry",
    "audit_path",
    "defaultAuditPath",
    "formatAuditLine",
    "format_audit_line",
    "write_audit_entry",
]
