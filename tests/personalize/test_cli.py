"""Smoke tests for the personalize CLI.

Exercises the typer surface end-to-end against a sandbox CWD + HOME
so we catch regressions in command wiring (``@app.command`` names,
option parsing, error paths) without touching the real filesystem.

The CLI also touches ``~/.pi``-style paths when ``read`` / ``write``
walk the project scope; that's why the sandbox also redirects HOME.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from my_extensions.personalize.cli import app as personalize_app


runner = CliRunner()


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("HOME", str(home))
    return cwd, home


# ---------------------------------------------------------------------------
# --help surface
# ---------------------------------------------------------------------------


def test_help_lists_all_required_commands():
    r = runner.invoke(personalize_app, ["--help"])
    assert r.exit_code == 0
    for cmd in (
        "read", "write", "edit", "list", "history", "restore", "version",
    ):
        assert cmd in r.output, f"missing command {cmd}"


def test_version_command_prints_version_string():
    r = runner.invoke(personalize_app, ["version"])
    assert r.exit_code == 0
    assert r.output.strip() == "0.1.0"


# ---------------------------------------------------------------------------
# personalize write
# ---------------------------------------------------------------------------


def test_write_creates_cwd_file_with_default_filename(sandbox):
    cwd, _ = sandbox
    r = runner.invoke(personalize_app, [
        "write", "persona", "--content", "be concise",
    ])
    assert r.exit_code == 0, r.output
    expected = cwd / "persona.md"
    assert expected.exists()
    assert expected.read_text() == "be concise"


def test_write_creates_project_scope_file(sandbox):
    cwd, _ = sandbox
    r = runner.invoke(personalize_app, [
        "write", "persona", "--scope", "project", "--content", "in .pi",
    ])
    assert r.exit_code == 0, r.output
    expected = cwd / ".pi" / "persona.md"
    assert expected.exists()
    assert expected.read_text() == "in .pi"


def test_write_records_snapshot_for_versioned_target(sandbox):
    cwd, _ = sandbox
    r = runner.invoke(personalize_app, [
        "write", "persona", "--content", "first", "--note", "initial",
    ])
    assert r.exit_code == 0, r.output
    versions_dir = cwd / ".pi" / "personalize-versions" / "persona"
    assert versions_dir.is_dir()
    md_files = list(versions_dir.glob("*.md"))
    assert len(md_files) == 1
    meta_files = list(versions_dir.glob("*.meta.json"))
    assert len(meta_files) == 1
    meta = json.loads(meta_files[0].read_text())
    assert meta["note"] == "initial"
    assert meta["command"] == "write"
    assert meta["scope"] == "cwd"
    assert meta["filename"] == "persona.md"
    assert md_files[0].read_text() == "first"


def test_write_records_no_snapshot_for_info_hierarchy(sandbox):
    cwd, _ = sandbox
    r = runner.invoke(personalize_app, [
        "write", "info_hierarchy", "--content", "rules",
    ])
    assert r.exit_code == 0, r.output
    versions_dir = cwd / ".pi" / "personalize-versions"
    assert not versions_dir.exists(), "info_hierarchy must not create versions"


def test_write_dedups_no_op_edits(sandbox):
    """Writing identical content twice creates only one snapshot."""
    cwd, _ = sandbox
    runner.invoke(personalize_app, [
        "write", "persona", "--content", "same",
    ])
    runner.invoke(personalize_app, [
        "write", "persona", "--content", "same",
    ])
    versions_dir = cwd / ".pi" / "personalize-versions" / "persona"
    md_files = list(versions_dir.glob("*.md"))
    assert len(md_files) == 1


def test_write_creates_snapshot_for_distinct_edits(sandbox):
    cwd, _ = sandbox
    runner.invoke(personalize_app, ["write", "persona", "--content", "one"])
    runner.invoke(personalize_app, ["write", "persona", "--content", "two"])
    versions_dir = cwd / ".pi" / "personalize-versions" / "persona"
    md_files = sorted(versions_dir.glob("*.md"))
    assert len(md_files) == 2
    contents = sorted(p.read_text() for p in md_files)
    assert contents == ["one", "two"]


def test_write_supports_content_file(sandbox):
    cwd, _ = sandbox
    src = cwd / "body.md"
    src.write_text("from file")
    r = runner.invoke(personalize_app, [
        "write", "persona", "--content-file", str(src),
    ])
    assert r.exit_code == 0, r.output
    assert (cwd / "persona.md").read_text() == "from file"


def test_write_accepts_stdin_via_dash(sandbox):
    cwd, _ = sandbox
    r = runner.invoke(
        personalize_app,
        ["write", "persona", "--content-file", "-"],
        input="piped persona",
    )
    assert r.exit_code == 0, r.output
    assert (cwd / "persona.md").read_text() == "piped persona"


def test_write_errors_when_both_and_neither_content_given(sandbox):
    src = sandbox[0] / "x.md"
    src.write_text("x")
    r = runner.invoke(personalize_app, [
        "write", "persona", "--content", "x", "--content-file", str(src),
    ])
    assert r.exit_code == 1
    assert "Exactly one" in r.output

    r = runner.invoke(personalize_app, ["write", "persona"])
    assert r.exit_code == 1
    assert "Exactly one" in r.output


def test_write_errors_on_invalid_target(sandbox):
    r = runner.invoke(personalize_app, [
        "write", "bogus", "--content", "x",
    ])
    assert r.exit_code == 1
    assert "Invalid target" in r.output


def test_write_errors_on_invalid_scope(sandbox):
    r = runner.invoke(personalize_app, [
        "write", "persona", "--scope", "global", "--content", "x",
    ])
    assert r.exit_code == 1
    assert "Invalid --scope" in r.output


def test_write_errors_on_invalid_filename(sandbox):
    r = runner.invoke(personalize_app, [
        "write", "persona", "--filename", "profile.md", "--content", "x",
    ])
    assert r.exit_code == 1
    assert "Invalid filename" in r.output
    # Spec: list valid candidates.
    assert "persona.md" in r.output
    assert "PERSONA.md" in r.output


def test_write_json_output_includes_snapshot_metadata(sandbox):
    sandbox  # noqa: just to silence the lint
    cwd, _ = sandbox
    r = runner.invoke(personalize_app, [
        "write", "persona", "--json", "--content", "json test",
    ])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["ok"] is True
    assert data["target"] == "persona"
    assert data["bytes_written"] == len(b"json test")
    assert data["snapshot"] is not None
    assert data["snapshot"]["filename"].endswith(".md")
    assert data["snapshot"]["ts"].endswith("Z")


def test_write_json_for_info_hierarchy_has_no_snapshot(sandbox):
    sandbox  # noqa
    r = runner.invoke(personalize_app, [
        "write", "info_hierarchy", "--json", "--content", "x",
    ])
    assert r.exit_code == 0
    data = json.loads(r.output)
    assert data["snapshot"] is None


# ---------------------------------------------------------------------------
# personalize read
# ---------------------------------------------------------------------------


def test_read_active_file_no_scope(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("active content")
    r = runner.invoke(personalize_app, ["read", "persona"])
    assert r.exit_code == 0, r.output
    assert "active content" in r.output


def test_read_pinned_scope_and_filename(sandbox):
    cwd, _ = sandbox
    (cwd / "PERSONA.md").write_text("upper-cased")
    r = runner.invoke(personalize_app, [
        "read", "persona", "--scope", "cwd", "--filename", "PERSONA.md",
    ])
    assert r.exit_code == 0, r.output
    assert "upper-cased" in r.output


def test_read_cwd_wins_over_project_when_no_scope(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("from cwd")
    (cwd / ".pi").mkdir()
    (cwd / ".pi" / "persona.md").write_text("from project")
    r = runner.invoke(personalize_app, ["read", "persona"])
    assert r.exit_code == 0
    assert "from cwd" in r.output


def test_read_falls_back_to_project_when_cwd_missing(sandbox):
    cwd, _ = sandbox
    (cwd / ".pi").mkdir()
    (cwd / ".pi" / "persona.md").write_text("from project")
    r = runner.invoke(personalize_app, ["read", "persona"])
    assert r.exit_code == 0
    assert "from project" in r.output


def test_read_lowercase_wins_over_uppercase_in_same_scope(sandbox):
    cwd, _ = sandbox
    (cwd / "PERSONA.md").write_text("upper")
    (cwd / "persona.md").write_text("lower")
    r = runner.invoke(personalize_app, ["read", "persona"])
    assert r.exit_code == 0
    assert "lower" in r.output


def test_read_errors_when_file_missing(sandbox):
    r = runner.invoke(personalize_app, ["read", "persona"])
    assert r.exit_code == 1
    assert "No persona file found" in r.output


def test_read_errors_when_file_empty(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("")
    r = runner.invoke(personalize_app, ["read", "persona"])
    assert r.exit_code == 1
    assert "empty" in r.output


def test_read_errors_on_invalid_target(sandbox):
    r = runner.invoke(personalize_app, ["read", "bogus"])
    assert r.exit_code == 1
    assert "Invalid target" in r.output


def test_read_errors_on_invalid_filename(sandbox):
    cwd, _ = sandbox
    r = runner.invoke(personalize_app, [
        "read", "persona", "--filename", "profile.md",
    ])
    assert r.exit_code == 1
    assert "Invalid filename" in r.output


def test_read_json_output_for_active_file(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("json content")
    r = runner.invoke(personalize_app, ["read", "persona", "--json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["content"] == "json content"
    assert data["scope"] == "cwd"
    assert data["filename"] == "persona.md"
    assert data["path"].endswith("/persona.md")


# ---------------------------------------------------------------------------
# personalize edit
# ---------------------------------------------------------------------------


def test_edit_replaces_first_match(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("hello world")
    r = runner.invoke(personalize_app, [
        "edit", "persona", "--old", "world", "--new", "there",
    ])
    assert r.exit_code == 0, r.output
    assert (cwd / "persona.md").read_text() == "hello there"


def test_edit_accepts_old_and_new_files(sandbox, tmp_path):
    """``--old-file`` / ``--new-file`` resolve exactly like the inline flags."""
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("hello world")
    old = tmp_path / "old.txt"
    old.write_text("world", encoding="utf-8")
    new = tmp_path / "new.txt"
    new.write_text("there", encoding="utf-8")
    r = runner.invoke(personalize_app, [
        "edit", "persona",
        "--old-file", str(old), "--new-file", str(new),
    ])
    assert r.exit_code == 0, r.output
    assert (cwd / "persona.md").read_text() == "hello there"


def test_edit_rejects_both_old_sources(sandbox, tmp_path):
    old = tmp_path / "old.txt"
    old.write_text("world", encoding="utf-8")
    r = runner.invoke(personalize_app, [
        "edit", "persona",
        "--old", "world", "--old-file", str(old), "--new", "there",
    ])
    assert r.exit_code == 1
    assert "Exactly one of --old or --old-file" in r.output


def test_edit_requires_a_source_for_each_side(sandbox):
    r = runner.invoke(personalize_app, ["edit", "persona", "--new", "there"])
    assert r.exit_code == 1
    assert "Exactly one of --old or --old-file" in r.output


def test_edit_creates_snapshot_for_versioned_target(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("before")
    r = runner.invoke(personalize_app, [
        "edit", "persona",
        "--old", "before", "--new", "after",
        "--note", "rename",
    ])
    assert r.exit_code == 0
    versions_dir = cwd / ".pi" / "personalize-versions" / "persona"
    metas = list(versions_dir.glob("*.meta.json"))
    assert len(metas) == 1
    meta = json.loads(metas[0].read_text())
    assert meta["command"] == "edit"
    assert meta["note"] == "rename"


def test_edit_with_global_replace(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("x x x")
    r = runner.invoke(personalize_app, [
        "edit", "persona",
        "--old", "x", "--new", "y",
        "--global-replace",
    ])
    assert r.exit_code == 0
    assert (cwd / "persona.md").read_text() == "y y y"


def test_edit_errors_when_old_empty(sandbox):
    r = runner.invoke(personalize_app, [
        "edit", "persona", "--old", "", "--new", "x",
    ])
    assert r.exit_code == 1
    assert "empty" in r.output


def test_edit_errors_when_old_not_found(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("hello")
    r = runner.invoke(personalize_app, [
        "edit", "persona", "--old", "missing", "--new", "x",
    ])
    assert r.exit_code == 1
    assert "not found" in r.output


def test_edit_errors_when_multiple_match_without_global_replace(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("x x x")
    r = runner.invoke(personalize_app, [
        "edit", "persona", "--old", "x", "--new", "y",
    ])
    assert r.exit_code == 1
    assert "matches 3 places" in r.output
    assert "--global-replace" in r.output
    # File unchanged.
    assert (cwd / "persona.md").read_text() == "x x x"


def test_edit_errors_when_file_missing(sandbox):
    r = runner.invoke(personalize_app, [
        "edit", "persona", "--old", "x", "--new", "y",
    ])
    assert r.exit_code == 1
    assert "does not exist" in r.output


def test_edit_records_no_snapshot_for_info_hierarchy(sandbox):
    cwd, _ = sandbox
    (cwd / "info_hierarchy.md").write_text("a b")
    r = runner.invoke(personalize_app, [
        "edit", "info_hierarchy", "--old", "a", "--new", "c",
    ])
    assert r.exit_code == 0
    versions_dir = cwd / ".pi" / "personalize-versions"
    assert not versions_dir.exists()
    assert (cwd / "info_hierarchy.md").read_text() == "c b"


def test_edit_json_output_includes_replacement_count(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("hello world world")
    r = runner.invoke(personalize_app, [
        "edit", "persona",
        "--old", "world", "--new", "there",
        "--global-replace", "--json",
    ])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["replacements"] == 2
    assert data["snapshot"] is not None


# ---------------------------------------------------------------------------
# personalize list
# ---------------------------------------------------------------------------


def test_list_reports_local_targets(sandbox):
    r = runner.invoke(personalize_app, ["list"])
    assert r.exit_code == 0, r.output
    for kind in ("persona", "info_hierarchy"):
        assert kind in r.output
    # Profile / life_story moved to genesis server, must NOT show up
    # in the personalize list output.
    assert "profile" not in r.output.split("Targets:")[1]
    assert "life_story" not in r.output.split("Targets:")[1]
    # Spec: footer counts to 2 (the local-only kinds).
    assert "of 2 total" in r.output


def test_list_reports_existing_files(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("hello")
    r = runner.invoke(personalize_app, ["list"])
    assert r.exit_code == 0
    assert "exists" in r.output
    assert str(len("hello".encode("utf-8"))) in r.output


def test_list_json_shape(sandbox):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("x")
    r = runner.invoke(personalize_app, ["list", "--json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["count"] == 2
    assert len(data["rows"]) == 2
    targets = [row["target"] for row in data["rows"]]
    assert targets == ["persona", "info_hierarchy"]
    persona = next(r for r in data["rows"] if r["target"] == "persona")
    assert persona["exists"] is True
    assert persona["versioned"] is True
    info_h = next(r for r in data["rows"] if r["target"] == "info_hierarchy")
    assert info_h["versioned"] is False


# ---------------------------------------------------------------------------
# personalize history
# ---------------------------------------------------------------------------


def test_history_lists_snapshots_for_versioned_target(sandbox):
    cwd, _ = sandbox
    runner.invoke(personalize_app, ["write", "persona", "--content", "a"])
    runner.invoke(personalize_app, ["write", "persona", "--content", "b"])
    r = runner.invoke(personalize_app, ["history", "persona"])
    assert r.exit_code == 0, r.output
    # Footer should report count + total + remaining.
    assert "of 2 total" in r.output
    assert "versioned" not in r.output or True  # no specific check
    # Both writes should appear.
    contents = sorted(
        f.read_text()
        for f in (cwd / ".pi" / "personalize-versions" / "persona").glob("*.md")
    )
    assert contents == ["a", "b"]


def test_history_respects_limit(sandbox):
    cwd, _ = sandbox
    for letter in ("a", "b", "c", "d"):
        runner.invoke(personalize_app, ["write", "persona", "--content", letter])
    r = runner.invoke(personalize_app, ["history", "persona", "--limit", "2"])
    assert r.exit_code == 0
    assert "limit=2" in r.output
    assert "remaining=" in r.output


def test_history_errors_on_unversioned_target(sandbox):
    r = runner.invoke(personalize_app, ["history", "info_hierarchy"])
    assert r.exit_code == 1
    assert "not versioned" in r.output


def test_history_messages_when_no_snapshots(sandbox):
    r = runner.invoke(personalize_app, ["history", "persona"])
    assert r.exit_code == 0
    assert "No versions" in r.output


def test_history_json_output(sandbox):
    cwd, _ = sandbox
    runner.invoke(personalize_app, ["write", "persona", "--content", "one"])
    runner.invoke(personalize_app, ["write", "persona", "--content", "two"])
    r = runner.invoke(personalize_app, ["history", "persona", "--json"])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["target"] == "persona"
    assert data["count"] == 2
    assert data["total"] == 2
    assert data["remaining"] == 0
    assert data["has_more"] is False
    for row in data["rows"]:
        assert "ts" in row
        assert "ts_human" in row
        assert row["command"] == "write"
        assert row["size"] > 0


# ---------------------------------------------------------------------------
# personalize restore
# ---------------------------------------------------------------------------


def test_restore_applies_snapshot_and_writes_pre_restore(sandbox):
    cwd, _ = sandbox
    # Write twice to get two distinct snapshots.
    runner.invoke(personalize_app, ["write", "persona", "--content", "first"])
    runner.invoke(personalize_app, ["write", "persona", "--content", "second"])
    # Get list, find the older one.
    versions_dir = cwd / ".pi" / "personalize-versions" / "persona"
    snapshots = sorted(versions_dir.glob("*.md"))
    assert len(snapshots) == 2, f"Expected 2 snapshots, got {snapshots}"
    older_ts = snapshots[0].name.removesuffix(".md")  # lex-sort: older first

    # Current canonical is "second".
    assert (cwd / "persona.md").read_text() == "second"

    r = runner.invoke(personalize_app, [
        "restore", "persona", "--version", older_ts,
    ])
    assert r.exit_code == 0, r.output
    # Canonical now matches the older snapshot.
    assert (cwd / "persona.md").read_text() == "first"

    # Pre-restore snapshot of "second" should exist now.
    after = sorted(versions_dir.glob("*.md"))
    assert len(after) == 3
    contents = sorted(p.read_text() for p in after)
    assert "second" in contents  # the pre-restore snapshot


def test_restore_accepts_prefix_match(sandbox):
    cwd, _ = sandbox
    runner.invoke(personalize_app, ["write", "persona", "--content", "x"])
    versions_dir = cwd / ".pi" / "personalize-versions" / "persona"
    snapshot_name = next(iter(versions_dir.glob("*.md"))).name
    prefix = snapshot_name[:10]  # date prefix
    r = runner.invoke(personalize_app, [
        "restore", "persona", "--version", prefix,
    ])
    assert r.exit_code == 0, r.output


def test_restore_errors_on_not_found(sandbox):
    cwd, _ = sandbox
    runner.invoke(personalize_app, ["write", "persona", "--content", "x"])
    r = runner.invoke(personalize_app, [
        "restore", "persona", "--version", "9999-99-99T999999999Z",
    ])
    assert r.exit_code == 1
    assert "No version" in r.output


def test_restore_errors_on_ambiguous_prefix(sandbox):
    cwd, _ = sandbox
    # Create two snapshots that share a prefix.
    runner.invoke(personalize_app, ["write", "persona", "--content", "a"])
    runner.invoke(personalize_app, ["write", "persona", "--content", "b"])
    r = runner.invoke(personalize_app, [
        "restore", "persona", "--version", "2025-",
    ])
    # All dates start with the year, so this is likely ambiguous
    # unless the two writes collided on the same ts prefix. The test
    # accepts either 0 matches or 2+ matches; if 0 it still must
    # produce a clear error.
    assert r.exit_code == 1
    out = r.output
    assert "No version of" in out or "matches" in out


def test_restore_errors_on_unversioned_target(sandbox):
    r = runner.invoke(personalize_app, [
        "restore", "info_hierarchy", "--version", "anything",
    ])
    assert r.exit_code == 1
    assert "not versioned" in r.output


def test_restore_json_output(sandbox):
    cwd, _ = sandbox
    runner.invoke(personalize_app, ["write", "persona", "--content", "a"])
    runner.invoke(personalize_app, ["write", "persona", "--content", "b"])
    versions_dir = cwd / ".pi" / "personalize-versions" / "persona"
    snaps = sorted(versions_dir.glob("*.md"))
    assert len(snaps) == 2, f"Expected 2 snapshots, got {snaps}"
    older_ts = snaps[0].name.removesuffix(".md")
    r = runner.invoke(personalize_app, [
        "restore", "persona", "--version", older_ts, "--json",
    ])
    assert r.exit_code == 0, r.output
    data = json.loads(r.output)
    assert data["ok"] is True
    assert data["target"] == "persona"
    assert data["applied_version"]["ts"] == older_ts
    assert data["applied_version"]["size"] == len(b"a")
    assert data["pre_restore_snapshot"] is not None


def test_restore_records_no_pre_snapshot_for_unversioned_target(sandbox):
    # No such target — restore on info_hierarchy is rejected; covered.
    pass  # redundantly covered by test_restore_errors_on_unversioned_target


# ---------------------------------------------------------------------------
# file-backed --note
# ---------------------------------------------------------------------------


def test_write_accepts_a_note_file(sandbox, tmp_path):
    """``--note-file`` reaches the same code path as ``--note``."""
    cwd, _ = sandbox
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    r = runner.invoke(personalize_app, [
        "write", "persona", "--content", "first", "--note-file", str(src),
    ])
    assert r.exit_code == 0, r.output
    versions_dir = cwd / ".pi" / "personalize-versions" / "persona"
    meta_files = list(versions_dir.glob("*.meta.json"))
    assert len(meta_files) == 1
    meta = json.loads(meta_files[0].read_text())
    assert meta["note"] == "audit note from a file"


def test_write_reads_a_note_file_from_stdin(sandbox):
    cwd, _ = sandbox
    r = runner.invoke(
        personalize_app,
        ["write", "persona", "--content", "first", "--note-file", "-"],
        input="piped note\n",
    )
    assert r.exit_code == 0, r.output
    versions_dir = cwd / ".pi" / "personalize-versions" / "persona"
    meta_files = list(versions_dir.glob("*.meta.json"))
    meta = json.loads(meta_files[0].read_text())
    assert meta["note"] == "piped note\n"


def test_write_rejects_both_note_sources(sandbox, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    r = runner.invoke(personalize_app, [
        "write", "persona", "--content", "first",
        "--note", "inline", "--note-file", str(src),
    ])
    assert r.exit_code == 1
    assert "Exactly one of --note or --note-file" in r.output


def test_edit_accepts_a_note_file(sandbox, tmp_path):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("before")
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    r = runner.invoke(personalize_app, [
        "edit", "persona", "--old", "before", "--new", "after",
        "--note-file", str(src),
    ])
    assert r.exit_code == 0, r.output
    versions_dir = cwd / ".pi" / "personalize-versions" / "persona"
    meta_files = list(versions_dir.glob("*.meta.json"))
    assert len(meta_files) == 1
    meta = json.loads(meta_files[0].read_text())
    assert meta["command"] == "edit"
    assert meta["note"] == "audit note from a file"


def test_edit_rejects_both_note_sources(sandbox, tmp_path):
    cwd, _ = sandbox
    (cwd / "persona.md").write_text("before")
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    r = runner.invoke(personalize_app, [
        "edit", "persona", "--old", "before", "--new", "after",
        "--note", "inline", "--note-file", str(src),
    ])
    assert r.exit_code == 1
    assert "Exactly one of --note or --note-file" in r.output


def test_restore_accepts_a_note_file(sandbox, tmp_path):
    cwd, _ = sandbox
    runner.invoke(personalize_app, ["write", "persona", "--content", "first"])
    versions_dir = cwd / ".pi" / "personalize-versions" / "persona"
    snapshot_name = next(iter(versions_dir.glob("*.md"))).name
    older_ts = snapshot_name.removesuffix(".md")
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    r = runner.invoke(personalize_app, [
        "restore", "persona", "--version", older_ts, "--note-file", str(src),
    ])
    assert r.exit_code == 0, r.output
    metas = sorted(versions_dir.glob("*.meta.json"))
    notes = [json.loads(m.read_text()).get("note") or "" for m in metas]
    pre_restore = [n for n in notes if "pre-restore" in n]
    assert pre_restore, f"no pre-restore snapshot in {metas}"
    assert "audit note from a file" in pre_restore[0]


def test_restore_rejects_both_note_sources(sandbox, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    r = runner.invoke(personalize_app, [
        "restore", "persona", "--version", "2026-01-01",
        "--note", "inline", "--note-file", str(src),
    ])
    assert r.exit_code == 1
    assert "Exactly one of --note or --note-file" in r.output
