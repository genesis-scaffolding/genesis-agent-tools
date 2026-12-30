"""Regression tests for the ``--batch`` error paths.

Two defects are covered here:

- **F1.1** — ``--batch`` used to crash with a Python traceback when the
  file was missing or the JSON was malformed. It must produce the CLI's
  one-line error on stderr and exit 1, like every other user-input
  problem.
- **F1.2** — ``tasks update --batch`` used to crash with a traceback when
  a spec carried an invalid field (a bad ``status``, an unparseable
  date). The create path already reported it per item; the update path
  now does the same.

The batch item numbering is intentionally **not** asserted here: it is
inconsistent across commands (0-based for create, by uid for update)
and unifying it is a separate change.
"""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from my_extensions.genesis.cli import app


runner = CliRunner()


def _write_batch(tmp_path, name: str, payload) -> str:
    path = tmp_path / name
    path.write_text(
        payload if isinstance(payload, str) else json.dumps(payload),
        encoding="utf-8",
    )
    return str(path)


# ---------------------------------------------------------------------------
# F1.1 — a missing or malformed --batch file
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        ["tasks", "create"],
        # ``tasks update`` / ``tasks delete`` take the UID as an optional
        # positional: exactly one of (uid) and --batch is allowed.
        ["tasks", "update"],
        ["tasks", "delete"],
        # ``tasks complete`` takes the uid OR --batch, never both.
        ["tasks", "complete"],
        ["journals", "create"],
    ],
)
def test_batch_with_a_missing_file_fails_cleanly(tmp_path, command):
    """A missing --batch file is a one-line error, not a traceback."""
    missing = str(tmp_path / "does-not-exist.json")
    result = runner.invoke(app, [*command, "--batch", missing])
    assert result.exit_code == 1, result.output
    assert "Cannot read --batch file" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    "command",
    [
        ["tasks", "create"],
        # ``tasks update`` / ``tasks delete`` take the UID as an optional
        # positional: exactly one of (uid) and --batch is allowed.
        ["tasks", "update"],
        ["tasks", "delete"],
        # ``tasks complete`` takes the uid OR --batch, never both.
        ["tasks", "complete"],
        ["journals", "create"],
    ],
)
def test_batch_with_malformed_json_fails_cleanly(tmp_path, command):
    """A malformed --batch payload is a one-line error, not a traceback."""
    path = _write_batch(tmp_path, "bad.json", "{not json")
    result = runner.invoke(app, [*command, "--batch", path])
    assert result.exit_code == 1, result.output
    assert "Invalid JSON in --batch input" in result.output
    assert "Traceback" not in result.output


def test_batch_with_a_non_array_payload_fails_cleanly(tmp_path):
    """A --batch payload that is not an array is rejected by name."""
    path = _write_batch(tmp_path, "object.json", {"title": "x"})
    result = runner.invoke(app, ["tasks", "create", "--batch", path])
    assert result.exit_code == 1, result.output
    assert "--batch expects a JSON array" in result.output
    assert "Traceback" not in result.output


# ---------------------------------------------------------------------------
# F1.2 — a bad field in a batch spec
# ---------------------------------------------------------------------------


def test_tasks_update_batch_with_an_invalid_status_fails_cleanly(tmp_path):
    """An invalid status in an update spec is reported per item."""
    path = _write_batch(
        tmp_path, "specs.json", [{"uid": "t-abc", "status": "bogus-status"}]
    )
    result = runner.invoke(app, ["tasks", "update", "--batch", path])
    assert result.exit_code == 1, result.output
    assert "Failed at item t-abc" in result.output
    assert "Traceback" not in result.output


def test_tasks_create_batch_with_an_invalid_status_fails_cleanly(tmp_path):
    """The create path reports the same class of error the same way."""
    path = _write_batch(
        tmp_path, "specs.json", [{"title": "x", "status": "bogus-status"}]
    )
    result = runner.invoke(app, ["tasks", "create", "--batch", path])
    assert result.exit_code == 1, result.output
    assert "Failed at item 0" in result.output
    assert "Traceback" not in result.output
