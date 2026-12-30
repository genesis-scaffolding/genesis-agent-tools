"""Tests for the ``gac memory ...`` CLI group.

Covers the append fast path (including the auto-create of a missing
day with its header template), read / list / search, the surgical
edit, overwrite, delete, and the error paths (missing day, duplicate
create, unauthenticated).
"""

from __future__ import annotations

import json

from typer.testing import CliRunner

from my_extensions.gac.cli import app
from my_extensions.gac.formatters import day_entry_template
from my_extensions.gac.dates import today_iso


runner = CliRunner()


# ---------------------------------------------------------------------------
# append
# ---------------------------------------------------------------------------


def test_append_creates_the_day_when_missing(cli_client, fake_gac):
    result = runner.invoke(app, ["memory", "append", "first observation"])
    assert result.exit_code == 0, result.output
    assert "Appended to memory" in result.output
    assert len(fake_gac.entries) == 1
    entry = next(iter(fake_gac.entries.values()))
    assert entry["type"] == "memory"
    template = day_entry_template(today_iso(), kind="memory")
    assert entry["content"] == f"{template}\n\n---\n\nfirst observation"
    assert entry["reference_date"] == entry["date"]


def test_append_auto_creates_with_a_day_header(cli_client, fake_gac):
    """The auto-created entry starts with an H1, not a dangling separator."""
    result = runner.invoke(app, ["memory", "append", "obs"])
    assert result.exit_code == 0, result.output
    entry = next(iter(fake_gac.entries.values()))
    lines = entry["content"].splitlines()
    assert lines[0].startswith("# ")
    assert lines[0].endswith(today_iso().replace("-", "/"))
    assert lines[1] == ""
    assert "Raw observations for the day." in lines[2]
    assert lines[3] == ""
    assert lines[4] == "---"
    assert lines[5] == ""
    assert lines[6] == "obs"


def test_append_accepts_a_content_file(cli_client, fake_gac, tmp_path):
    """``--content-file`` reaches the same code path as the positional text."""
    src = tmp_path / "block.md"
    src.write_text("observation from a file", encoding="utf-8")
    result = runner.invoke(app, ["memory", "append", "--content-file", str(src)])
    assert result.exit_code == 0, result.output
    entry = next(iter(fake_gac.entries.values()))
    assert entry["content"].endswith("observation from a file")


def test_append_accepts_the_legacy_text_file_alias(cli_client, fake_gac, tmp_path):
    """``--text-file`` is the pre-rename name and still works."""
    src = tmp_path / "block.md"
    src.write_text("observation from a file", encoding="utf-8")
    result = runner.invoke(app, ["memory", "append", "--text-file", str(src)])
    assert result.exit_code == 0, result.output
    entry = next(iter(fake_gac.entries.values()))
    assert entry["content"].endswith("observation from a file")


def test_append_rejects_both_content_file_flags(cli_client, tmp_path):
    src = tmp_path / "block.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        app, ["memory", "append", "--content-file", str(src), "--text-file", str(src)]
    )
    assert result.exit_code == 1
    assert "Pass either --content-file or --text-file, not both." in result.output


def test_append_help_does_not_advertise_the_legacy_alias():
    """The deprecated ``--text-file`` alias is hidden from ``--help``."""
    result = runner.invoke(app, ["memory", "append", "--help"])
    assert result.exit_code == 0, result.output
    assert "--content-file" in result.output
    assert "--text-file" not in result.output


def test_append_accepts_stdin_via_dash(cli_client, fake_gac):
    result = runner.invoke(
        app, ["memory", "append", "--content-file", "-"], input="piped block"
    )
    assert result.exit_code == 0, result.output
    entry = next(iter(fake_gac.entries.values()))
    assert entry["content"].endswith("piped block")


def test_append_rejects_both_text_sources(cli_client, tmp_path):
    src = tmp_path / "block.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        app, ["memory", "append", "inline", "--content-file", str(src)]
    )
    assert result.exit_code == 1
    assert "Exactly one of TEXT or --content-file" in result.output


def test_append_requires_a_text_source(cli_client):
    result = runner.invoke(app, ["memory", "append"])
    assert result.exit_code == 1
    assert "Exactly one of TEXT or --content-file" in result.output


def test_append_auto_creates_then_appends_to_existing(cli_client, fake_gac):
    runner.invoke(app, ["memory", "append", "one"])
    runner.invoke(app, ["memory", "append", "two"])
    assert len(fake_gac.entries) == 1
    entry = next(iter(fake_gac.entries.values()))
    template = day_entry_template(today_iso(), kind="memory")
    assert entry["content"] == f"{template}\n\n---\n\none\n\n---\n\ntwo"


def test_append_accepts_an_explicit_date(cli_client, fake_gac):
    result = runner.invoke(
        app, ["memory", "append", "dated", "--date", "2026-10-01"]
    )
    assert result.exit_code == 0, result.output
    entry = next(iter(fake_gac.entries.values()))
    assert entry["reference_date"] == "2026-10-01"
    template = day_entry_template("2026-10-01", kind="memory")
    assert entry["content"] == f"{template}\n\n---\n\ndated"


def test_append_json_output(cli_client, fake_gac):
    result = runner.invoke(
        app, ["memory", "append", "json please", "--json"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["type"] == "memory"
    template = day_entry_template(today_iso(), kind="memory")
    assert data["content"] == f"{template}\n\n---\n\njson please"


def test_append_rejects_an_invalid_date(cli_client):
    result = runner.invoke(
        app, ["memory", "append", "x", "--date", "not-a-date"]
    )
    assert result.exit_code == 1
    assert "Invalid date" in result.output


def test_append_duplicate_create_is_recovered(cli_client, fake_gac, monkeypatch):
    """A 409/400 duplicate on create adopts the existing entry."""
    from my_extensions.gac.api import client as client_mod

    original = client_mod.GacClient.ensure_day_entry

    def _boom(self, type, date, **kwargs):  # noqa: A002 - mirrors the API
        existing = self.find_day_entry(type, date)
        if existing is not None:
            raise client_mod.GacAPIError(
                409,
                {"detail": f"A {type} entry for {date} already exists"},
                "duplicate",
            )
        return original(self, type, date, **kwargs)

    monkeypatch.setattr(client_mod.GacClient, "ensure_day_entry", _boom)
    fake_gac.seed_entry("memory", "2026-10-22", "already here")

    result = runner.invoke(
        app, ["memory", "append", "more", "--date", "2026-10-22"]
    )
    assert result.exit_code == 0, result.output
    assert "Appended to memory 2026-10-22" in result.output
    entry = next(iter(fake_gac.entries.values()))
    assert entry["content"] == "already here\n\n---\n\nmore"


def test_append_duplicate_create_without_entry_exits_non_zero(
    cli_client, fake_gac, monkeypatch
):
    from my_extensions.gac.api import client as client_mod

    def _boom(self, type, date, **kwargs):  # noqa: A002 - mirrors the API
        raise client_mod.GacAPIError(
            409,
            {"detail": f"A {type} entry for {date} already exists"},
            "duplicate",
        )

    monkeypatch.setattr(client_mod.GacClient, "ensure_day_entry", _boom)
    result = runner.invoke(
        app, ["memory", "append", "more", "--date", "2026-10-22"]
    )
    assert result.exit_code == 1
    assert "already exists" in result.output
    assert "gac memory list" in result.output


# ---------------------------------------------------------------------------
# read
# ---------------------------------------------------------------------------


def test_read_missing_day_gives_a_recovery_hint(cli_client):
    result = runner.invoke(app, ["memory", "read", "--date", "2026-10-22"])
    assert result.exit_code == 1
    assert "No memory entry for 2026-10-22" in result.output
    assert "gac memory append --date 2026-10-22" in result.output


def test_read_returns_the_content_without_a_staleness_header(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-22", "remember this")
    result = runner.invoke(app, ["memory", "read", "--date", "2026-10-22"])
    assert result.exit_code == 0, result.output
    assert "remember this" in result.output
    # The staleness banner is gone from the CLI's output.
    assert "Snapshot taken:" not in result.output


def test_read_json_output_has_no_headers(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-22", "remember this")
    result = runner.invoke(
        app, ["memory", "read", "--date", "2026-10-22", "--json"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["content"] == "remember this"
    assert "Snapshot taken" not in result.output


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


def test_list_shows_a_preview_and_a_pagination_footer(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-20", "first day\nmore text")
    fake_gac.seed_entry("memory", "2026-10-21", "second day")
    result = runner.invoke(app, ["memory", "list"])
    assert result.exit_code == 0, result.output
    assert "[Memory ID: j-" in result.output
    assert "first day" in result.output
    assert "_Showing 2 of 2 total (limit=30, offset=0, has more=no, type=memory)._" in result.output


def test_list_empty_result_still_renders_the_footer(cli_client):
    result = runner.invoke(app, ["memory", "list"])
    assert result.exit_code == 0, result.output
    assert "No memory entries found." in result.output
    assert "_Showing 0 of 0 total (limit=30, offset=0, has more=no, type=memory)._" in result.output


def test_list_pagination_footer_reports_more_pages(cli_client, fake_gac):
    for day in ("2026-10-20", "2026-10-21", "2026-10-22"):
        fake_gac.seed_entry("memory", day, f"entry {day}")
    result = runner.invoke(app, ["memory", "list", "--limit", "2"])
    assert result.exit_code == 0, result.output
    assert "_Showing 2 of 3 total (limit=2, offset=0, has more=yes, type=memory)._" in result.output


def test_list_filters_by_date_range(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-20", "old")
    fake_gac.seed_entry("memory", "2026-10-22", "new")
    result = runner.invoke(
        app,
        [
            "memory", "list",
            "--date-start", "2026-10-21",
            "--date-end", "2026-10-22",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "new" in result.output
    assert "old" not in result.output


def test_list_json_output(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-22", "content")
    result = runner.invoke(app, ["memory", "list", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["total"] == 1
    assert data["items"][0]["content"] == "content"
    assert "limit" in data and "offset" in data


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


def test_search_finds_entries(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-22", "the vertex project shipped")
    fake_gac.seed_entry("memory", "2026-10-21", "unrelated")
    result = runner.invoke(app, ["memory", "search", "vertex"])
    assert result.exit_code == 0, result.output
    assert "vertex" in result.output
    assert "score=" in result.output


def test_search_with_no_hits(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-22", "nothing to see")
    result = runner.invoke(app, ["memory", "search", "zzz"])
    assert result.exit_code == 0, result.output
    assert "No memory entries match" in result.output


def test_search_json_output(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-22", "the vertex project shipped")
    result = runner.invoke(app, ["memory", "search", "vertex", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["total"] == 1
    assert data["items"][0]["score"] >= 1


# ---------------------------------------------------------------------------
# edit
# ---------------------------------------------------------------------------


def test_edit_replaces_one_occurrence(cli_client, fake_gac):
    seeded = fake_gac.seed_entry("memory", "2026-10-22", "keep the old text")
    result = runner.invoke(
        app,
        [
            "memory", "edit", "--date", "2026-10-22",
            "--old", "old", "--new", "new",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Edited memory 2026-10-22" in result.output
    assert fake_gac.entries[seeded["uid"]]["content"] == "keep the new text"


def test_edit_accepts_old_and_new_files(cli_client, fake_gac, tmp_path):
    """The file counterparts resolve exactly like the inline flags."""
    seeded = fake_gac.seed_entry("memory", "2026-10-22", "keep the old text")
    old = tmp_path / "old.txt"
    old.write_text("old", encoding="utf-8")
    new = tmp_path / "new.txt"
    new.write_text("new", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "memory", "edit", "--date", "2026-10-22",
            "--old-file", str(old), "--new-file", str(new),
        ],
    )
    assert result.exit_code == 0, result.output
    assert fake_gac.entries[seeded["uid"]]["content"] == "keep the new text"


def test_edit_requires_exactly_one_match(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-22", "dup dup")
    result = runner.invoke(
        app,
        [
            "memory", "edit", "--date", "2026-10-22",
            "--old", "dup", "--new", "x",
        ],
    )
    assert result.exit_code == 1
    assert "appears 2 times" in result.output
    assert "overwrite" in result.output


def test_edit_with_no_match_exits_non_zero(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-22", "content")
    result = runner.invoke(
        app,
        [
            "memory", "edit", "--date", "2026-10-22",
            "--old", "absent", "--new", "x",
        ],
    )
    assert result.exit_code == 1
    assert "--old not found" in result.output


def test_edit_missing_day_gives_a_recovery_hint(cli_client):
    result = runner.invoke(
        app,
        [
            "memory", "edit", "--date", "2026-10-22",
            "--old", "a", "--new", "b",
        ],
    )
    assert result.exit_code == 1
    assert "No memory entry for 2026-10-22" in result.output


# ---------------------------------------------------------------------------
# overwrite
# ---------------------------------------------------------------------------


def test_overwrite_replaces_the_content(cli_client, fake_gac):
    seeded = fake_gac.seed_entry("memory", "2026-10-22", "old content")
    result = runner.invoke(
        app,
        [
            "memory", "overwrite", "--date", "2026-10-22",
            "--content", "new content",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Overwrote memory 2026-10-22" in result.output
    assert fake_gac.entries[seeded["uid"]]["content"] == "new content"


def test_overwrite_requires_content_or_content_file(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-22", "content")
    result = runner.invoke(
        app, ["memory", "overwrite", "--date", "2026-10-22"]
    )
    assert result.exit_code == 1
    assert "Exactly one of --content or --content-file" in result.output


def test_overwrite_reads_a_content_file(cli_client, fake_gac, tmp_path):
    seeded = fake_gac.seed_entry("memory", "2026-10-22", "old")
    path = tmp_path / "body.md"
    path.write_text("from a file")
    result = runner.invoke(
        app,
        [
            "memory", "overwrite", "--date", "2026-10-22",
            "--content-file", str(path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert fake_gac.entries[seeded["uid"]]["content"] == "from a file"


def test_overwrite_missing_day_gives_a_recovery_hint(cli_client):
    result = runner.invoke(
        app,
        ["memory", "overwrite", "--date", "2026-10-22", "--content", "x"],
    )
    assert result.exit_code == 1
    assert "No memory entry for 2026-10-22" in result.output


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------


def test_delete_removes_the_day(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-22", "content")
    result = runner.invoke(app, ["memory", "delete", "--date", "2026-10-22"])
    assert result.exit_code == 0, result.output
    assert "Deleted memory 2026-10-22" in result.output
    assert fake_gac.entries == {}


def test_delete_missing_day_exits_non_zero(cli_client):
    result = runner.invoke(app, ["memory", "delete", "--date", "2026-10-22"])
    assert result.exit_code == 1
    assert "No memory entry for 2026-10-22" in result.output


def test_edit_with_empty_old_exits_non_zero(cli_client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-22", "content")
    result = runner.invoke(
        app,
        ["memory", "edit", "--date", "2026-10-22", "--old", "", "--new", "x"],
    )
    assert result.exit_code == 1
    assert "--old is empty" in result.output
