"""Tests for the ``gac synthesis ...`` CLI group.

The synthesis entry is the day-anchored upsert: writing twice for the
same day leaves ONE entry, under a fresh UID (the server deletes the
old one).
"""

from __future__ import annotations

import json

from typer.testing import CliRunner

from my_extensions.gac.cli import app


runner = CliRunner()


# ---------------------------------------------------------------------------
# write (upsert)
# ---------------------------------------------------------------------------


def test_write_creates_the_synthesis(cli_client, fake_gac):
    result = runner.invoke(
        app,
        [
            "synthesis", "write", "--date", "2026-10-22",
            "--content", "the story of the day",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Wrote synthesis 2026-10-22" in result.output
    assert len(fake_gac.entries) == 1
    entry = next(iter(fake_gac.entries.values()))
    assert entry["type"] == "memory-synthesis"
    assert entry["content"] == "the story of the day"


def test_write_twice_leaves_one_entry_with_a_new_uid(cli_client, fake_gac):
    first = runner.invoke(
        app,
        [
            "synthesis", "write", "--date", "2026-10-22",
            "--content", "first version",
        ],
    )
    assert first.exit_code == 0, first.output
    first_uid = next(iter(fake_gac.entries.values()))["uid"]

    second = runner.invoke(
        app,
        [
            "synthesis", "write", "--date", "2026-10-22",
            "--content", "second version",
        ],
    )
    assert second.exit_code == 0, second.output
    # Exactly one entry for the day…
    assert len(fake_gac.entries) == 1
    # …with a fresh UID, and the old UID mentioned in the output.
    second_uid = next(iter(fake_gac.entries.values()))["uid"]
    assert second_uid != first_uid
    assert f"[{second_uid}]" in second.output
    assert f"[{first_uid}]" in second.output
    assert "replaced" in second.output
    entry = next(iter(fake_gac.entries.values()))
    assert entry["content"] == "second version"


def test_write_accepts_a_content_file(cli_client, fake_gac, tmp_path):
    path = tmp_path / "synthesis.md"
    path.write_text("from a file")
    result = runner.invoke(
        app,
        [
            "synthesis", "write", "--date", "2026-10-22",
            "--content-file", str(path),
        ],
    )
    assert result.exit_code == 0, result.output
    entry = next(iter(fake_gac.entries.values()))
    assert entry["content"] == "from a file"


def test_write_requires_content_or_content_file(cli_client):
    result = runner.invoke(app, ["synthesis", "write", "--date", "2026-10-22"])
    assert result.exit_code == 1
    assert "Exactly one of --content or --content-file" in result.output


def test_write_json_output(cli_client, fake_gac):
    result = runner.invoke(
        app,
        [
            "synthesis", "write", "--date", "2026-10-22",
            "--content", "story", "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["type"] == "memory-synthesis"
    assert data["content"] == "story"


# ---------------------------------------------------------------------------
# read
# ---------------------------------------------------------------------------


def test_read_missing_synthesis_gives_a_recovery_hint(cli_client):
    result = runner.invoke(app, ["synthesis", "read", "--date", "2026-10-22"])
    assert result.exit_code == 1
    assert "No synthesis entry for 2026-10-22" in result.output
    assert "gac synthesis write --date 2026-10-22" in result.output


def test_read_returns_the_synthesis(cli_client, fake_gac):
    fake_gac.seed_entry("memory-synthesis", "2026-10-22", "the story")
    result = runner.invoke(app, ["synthesis", "read", "--date", "2026-10-22"])
    assert result.exit_code == 0, result.output
    assert "the story" in result.output
    # No staleness banner: the read output is the entry, plain.
    assert "Snapshot taken:" not in result.output


def test_read_does_not_return_the_raw_memory_entry(cli_client, fake_gac):
    """The synthesis reader is type-pinned: a memory entry is not it."""
    fake_gac.seed_entry("memory", "2026-10-22", "raw memory")
    result = runner.invoke(app, ["synthesis", "read", "--date", "2026-10-22"])
    assert result.exit_code == 1
    assert "No synthesis entry for 2026-10-22" in result.output


# ---------------------------------------------------------------------------
# edit
# ---------------------------------------------------------------------------


def test_edit_replaces_one_occurrence(cli_client, fake_gac):
    seeded = fake_gac.seed_entry(
        "memory-synthesis", "2026-10-22", "the old story"
    )
    result = runner.invoke(
        app,
        [
            "synthesis", "edit", "--date", "2026-10-22",
            "--old", "old", "--new", "new",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Edited synthesis 2026-10-22" in result.output
    assert fake_gac.entries[seeded["uid"]]["content"] == "the new story"


def test_edit_requires_a_unique_match(cli_client, fake_gac):
    fake_gac.seed_entry("memory-synthesis", "2026-10-22", "dup dup")
    result = runner.invoke(
        app,
        [
            "synthesis", "edit", "--date", "2026-10-22",
            "--old", "dup", "--new", "x",
        ],
    )
    assert result.exit_code == 1
    assert "appears 2 times" in result.output


def test_edit_missing_synthesis_gives_a_recovery_hint(cli_client):
    result = runner.invoke(
        app,
        [
            "synthesis", "edit", "--date", "2026-10-22",
            "--old", "a", "--new", "b",
        ],
    )
    assert result.exit_code == 1
    assert "No synthesis entry for 2026-10-22" in result.output


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------


def test_delete_removes_the_synthesis(cli_client, fake_gac):
    fake_gac.seed_entry("memory-synthesis", "2026-10-22", "story")
    result = runner.invoke(app, ["synthesis", "delete", "--date", "2026-10-22"])
    assert result.exit_code == 0, result.output
    assert "Deleted synthesis 2026-10-22" in result.output
    assert fake_gac.entries == {}


def test_delete_missing_synthesis_exits_non_zero(cli_client):
    result = runner.invoke(app, ["synthesis", "delete", "--date", "2026-10-22"])
    assert result.exit_code == 1
    assert "No synthesis entry for 2026-10-22" in result.output


def test_delete_does_not_delete_the_memory_entry(cli_client, fake_gac):
    """Type pinning: deleting the synthesis leaves the memory alone."""
    fake_gac.seed_entry("memory", "2026-10-22", "raw")
    fake_gac.seed_entry("memory-synthesis", "2026-10-22", "story")
    result = runner.invoke(app, ["synthesis", "delete", "--date", "2026-10-22"])
    assert result.exit_code == 0, result.output
    remaining = [e for e in fake_gac.entries.values() if e["type"] == "memory"]
    assert len(remaining) == 1
