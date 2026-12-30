"""Tests for best-effort JSONL web audit logging."""
from __future__ import annotations

import json
import stat

from my_extensions.web.audit import AuditEntry, append_audit_entry, format_audit_line


def _entry() -> AuditEntry:
    return AuditEntry(
        ts="2026-01-02T03:04:05Z",
        tool="web read",
        url="https://example.com",
        extractor="crawl4ai",
        status=200,
        bytes=18,
        truncated=False,
        errored=False,
        error_type=None,
        spilled=False,
        spill_bytes=0,
    )


def test_audit_appends_jsonl_and_sets_mode_600(tmp_path) -> None:
    path = tmp_path / ".pi" / "web.log"
    append_audit_entry(_entry(), path)
    append_audit_entry(_entry(), path)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["tool"] == "web read"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_audit_write_failure_is_swallowed(tmp_path) -> None:
    occupied = tmp_path / "occupied"
    occupied.write_text("not a directory", encoding="utf-8")
    append_audit_entry(_entry(), occupied / "web.log")


def test_audit_format_is_single_line_json() -> None:
    line = format_audit_line(_entry())
    assert "\n" not in line
    parsed = json.loads(line)
    assert parsed["errored"] is False
    assert parsed["errorType"] is None
    assert parsed["spilled"] is False
    assert parsed["spill_bytes"] == 0


def test_audit_serializes_spilled_fields() -> None:
    entry = AuditEntry(
        ts="2026-01-02T03:04:05Z",
        tool="web read",
        url="https://example.com/big",
        extractor="crawl4ai",
        status=200,
        bytes=58,
        truncated=False,
        spilled=True,
        spill_bytes=269_419,
    )
    parsed = json.loads(format_audit_line(entry))
    assert parsed["spilled"] is True
    assert parsed["spill_bytes"] == 269_419
