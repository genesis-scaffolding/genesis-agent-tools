"""Tests for the ``gac handover ...`` CLI group."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from my_extensions.gac.cli import app
from my_extensions.gac.dates import today_iso
from my_extensions.gac.formatters import day_entry_template


runner = CliRunner()


# ---------------------------------------------------------------------------
# append
# ---------------------------------------------------------------------------


def test_append_creates_the_day_when_missing(cli_client, fake_gac):
    result = runner.invoke(app, ["handover", "append", "09:00 inbox triaged"])
    assert result.exit_code == 0, result.output
    assert "Appended to handover" in result.output
    entry = next(iter(fake_gac.entries.values()))
    assert entry["type"] == "daily-handover"
    assert "09:00 inbox triaged" in entry["content"]


def test_append_auto_creates_with_a_day_header(cli_client, fake_gac):
    """The auto-created entry starts with an H1, not a dangling separator."""
    result = runner.invoke(app, ["handover", "append", "09:00 inbox triaged"])
    assert result.exit_code == 0, result.output
    entry = next(iter(fake_gac.entries.values()))
    template = day_entry_template(today_iso(), kind="handover")
    assert entry["content"] == (
        f"{template}\n\n---\n\n09:00 inbox triaged"
    )
    lines = entry["content"].splitlines()
    assert lines[0].startswith("# ")
    assert lines[0].endswith(today_iso().replace("-", "/"))
    assert "Log of agent passes and inbound items for the day." in lines[2]
    assert lines[4] == "---"


def test_append_accumulates_blocks(cli_client, fake_gac):
    runner.invoke(app, ["handover", "append", "first pass"])
    runner.invoke(app, ["handover", "append", "second pass"])
    assert len(fake_gac.entries) == 1
    entry = next(iter(fake_gac.entries.values()))
    assert "first pass" in entry["content"]
    assert "second pass" in entry["content"]


def test_append_accepts_a_content_file(cli_client, fake_gac, tmp_path):
    """``--content-file`` reaches the same code path as the positional text."""
    src = tmp_path / "block.md"
    src.write_text("handover block from a file", encoding="utf-8")
    result = runner.invoke(app, ["handover", "append", "--content-file", str(src)])
    assert result.exit_code == 0, result.output
    entry = next(iter(fake_gac.entries.values()))
    assert entry["content"].endswith("handover block from a file")


def test_append_accepts_stdin_via_dash(cli_client, fake_gac):
    result = runner.invoke(
        app, ["handover", "append", "--content-file", "-"], input="piped handover"
    )
    assert result.exit_code == 0, result.output
    entry = next(iter(fake_gac.entries.values()))
    assert entry["content"].endswith("piped handover")


def test_append_rejects_both_text_sources(cli_client, tmp_path):
    src = tmp_path / "block.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        app, ["handover", "append", "inline", "--content-file", str(src)]
    )
    assert result.exit_code == 1
    assert "Exactly one of TEXT or --content-file" in result.output


def test_append_requires_a_text_source(cli_client):
    result = runner.invoke(app, ["handover", "append"])
    assert result.exit_code == 1
    assert "Exactly one of TEXT or --content-file" in result.output


def test_append_accepts_an_explicit_date(cli_client, fake_gac):
    result = runner.invoke(
        app, ["handover", "append", "late note", "--date", "2026-10-01"]
    )
    assert result.exit_code == 0, result.output
    entry = next(iter(fake_gac.entries.values()))
    assert entry["reference_date"] == "2026-10-01"
    template = day_entry_template("2026-10-01", kind="handover")
    assert entry["content"] == f"{template}\n\n---\n\nlate note"


def test_append_json_output(cli_client, fake_gac):
    result = runner.invoke(app, ["handover", "append", "block", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["type"] == "daily-handover"
    template = day_entry_template(today_iso(), kind="handover")
    assert data["content"] == f"{template}\n\n---\n\nblock"


# ---------------------------------------------------------------------------
# read
# ---------------------------------------------------------------------------


def test_read_missing_day_gives_a_recovery_hint(cli_client):
    result = runner.invoke(app, ["handover", "read", "--date", "2026-10-22"])
    assert result.exit_code == 1
    assert "No handover entry for 2026-10-22" in result.output
    assert "gac handover append --date 2026-10-22" in result.output


def test_read_returns_the_content(cli_client, fake_gac):
    fake_gac.seed_entry("daily-handover", "2026-10-22", "handover body")
    result = runner.invoke(app, ["handover", "read", "--date", "2026-10-22"])
    assert result.exit_code == 0, result.output
    assert "handover body" in result.output
    # No staleness banner: the read output is the entry, plain.
    assert "Snapshot taken:" not in result.output


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


def test_list_shows_a_preview_and_footer(cli_client, fake_gac):
    fake_gac.seed_entry("daily-handover", "2026-10-20", "day one")
    fake_gac.seed_entry("daily-handover", "2026-10-21", "day two")
    result = runner.invoke(app, ["handover", "list"])
    assert result.exit_code == 0, result.output
    assert "day one" in result.output
    assert (
        "_Showing 2 of 2 total (limit=30, offset=0, has more=no, "
        "type=daily-handover)._" in result.output
    )


def test_list_excludes_other_types(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-20", "memory day")
    fake_gac.seed_entry("daily-handover", "2026-10-21", "handover day")
    result = runner.invoke(app, ["handover", "list"])
    assert result.exit_code == 0, result.output
    assert "handover day" in result.output
    assert "memory day" not in result.output


def test_list_json_output(cli_client, fake_gac):
    fake_gac.seed_entry("daily-handover", "2026-10-22", "block")
    result = runner.invoke(app, ["handover", "list", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["total"] == 1
    assert data["items"][0]["type"] == "daily-handover"


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------


def test_delete_removes_the_day(cli_client, fake_gac):
    fake_gac.seed_entry("daily-handover", "2026-10-22", "block")
    result = runner.invoke(app, ["handover", "delete", "--date", "2026-10-22"])
    assert result.exit_code == 0, result.output
    assert "Deleted handover 2026-10-22" in result.output
    assert fake_gac.entries == {}


def test_delete_missing_day_exits_non_zero(cli_client):
    result = runner.invoke(app, ["handover", "delete", "--date", "2026-10-22"])
    assert result.exit_code == 1
    assert "No handover entry for 2026-10-22" in result.output


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


def test_search_finds_entries(cli_client, fake_gac):
    fake_gac.seed_entry("daily-handover", "2026-10-22", "the vertex project shipped")
    fake_gac.seed_entry("daily-handover", "2026-10-21", "unrelated")
    result = runner.invoke(app, ["handover", "search", "vertex"])
    assert result.exit_code == 0, result.output
    assert "vertex" in result.output
    assert "score=" in result.output


def test_search_with_no_hits(cli_client, fake_gac):
    fake_gac.seed_entry("daily-handover", "2026-10-22", "nothing to see")
    result = runner.invoke(app, ["handover", "search", "zzz"])
    assert result.exit_code == 0, result.output
    assert "No handover entries match" in result.output


def test_search_json_output(cli_client, fake_gac):
    fake_gac.seed_entry("daily-handover", "2026-10-22", "the vertex project shipped")
    result = runner.invoke(app, ["handover", "search", "vertex", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["total"] == 1
    assert data["items"][0]["score"] >= 1


# ---------------------------------------------------------------------------
# edit
# ---------------------------------------------------------------------------


def test_edit_replaces_one_occurrence(cli_client, fake_gac):
    seeded = fake_gac.seed_entry("daily-handover", "2026-10-22", "keep the old text")
    result = runner.invoke(
        app,
        [
            "handover", "edit", "--date", "2026-10-22",
            "--old", "old", "--new", "new",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Edited handover 2026-10-22" in result.output
    assert fake_gac.entries[seeded["uid"]]["content"] == "keep the new text"


def test_edit_requires_exactly_one_match(cli_client, fake_gac):
    fake_gac.seed_entry("daily-handover", "2026-10-22", "dup dup")
    result = runner.invoke(
        app,
        [
            "handover", "edit", "--date", "2026-10-22",
            "--old", "dup", "--new", "x",
        ],
    )
    assert result.exit_code == 1
    assert "appears 2 times" in result.output
    assert "overwrite" in result.output


def test_edit_missing_day_gives_a_recovery_hint(cli_client):
    result = runner.invoke(
        app,
        [
            "handover", "edit", "--date", "2026-10-22",
            "--old", "a", "--new", "b",
        ],
    )
    assert result.exit_code == 1
    assert "No handover entry for 2026-10-22" in result.output


# ---------------------------------------------------------------------------
# overwrite
# ---------------------------------------------------------------------------


def test_overwrite_replaces_the_content(cli_client, fake_gac):
    seeded = fake_gac.seed_entry("daily-handover", "2026-10-22", "old content")
    result = runner.invoke(
        app,
        [
            "handover", "overwrite", "--date", "2026-10-22",
            "--content", "new content",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Overwrote handover 2026-10-22" in result.output
    assert fake_gac.entries[seeded["uid"]]["content"] == "new content"


def test_overwrite_requires_content_or_content_file(cli_client, fake_gac):
    fake_gac.seed_entry("daily-handover", "2026-10-22", "content")
    result = runner.invoke(app, ["handover", "overwrite", "--date", "2026-10-22"])
    assert result.exit_code == 1
    assert "Exactly one of --content or --content-file" in result.output


def test_overwrite_missing_day_gives_a_recovery_hint(cli_client):
    result = runner.invoke(
        app, ["handover", "overwrite", "--date", "2026-10-22", "--content", "x"],
    )
    assert result.exit_code == 1
    assert "No handover entry for 2026-10-22" in result.output
