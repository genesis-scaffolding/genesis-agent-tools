"""Tests for the ``gac persona ...`` and ``gac protocol ...`` CLI groups.

Both groups are the same profile-store facade with a pinned target.
The protocol group also exercises the ``/protocol`` → ``/profile/protocol``
fallback for servers that don't run the pinned router.
"""

from __future__ import annotations

import json

from typer.testing import CliRunner

from my_extensions.gac.cli import app


runner = CliRunner()


# ---------------------------------------------------------------------------
# persona
# ---------------------------------------------------------------------------


def test_persona_read(cli_client, fake_gac):
    result = runner.invoke(app, ["persona", "read"])
    assert result.exit_code == 0, result.output
    assert "Original persona text." in result.output
    assert fake_gac.requests[-1].url.path == "/profile/profile"


def test_persona_read_json(cli_client, fake_gac):
    result = runner.invoke(app, ["persona", "read", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["target"] == "profile"
    assert "Original persona text." in data["content"]


def test_persona_read_missing_gives_a_recovery_hint(cli_client, fake_gac):
    fake_gac.documents["profile"]["content"] = ""
    result = runner.invoke(app, ["persona", "read"])
    assert result.exit_code == 1
    assert "No persona on the server yet" in result.output
    assert "gac persona write" in result.output


def test_persona_write(cli_client, fake_gac):
    result = runner.invoke(
        app, ["persona", "write", "--content", "new persona text"]
    )
    assert result.exit_code == 0, result.output
    assert "Wrote 16 bytes to profile" in result.output
    assert fake_gac.documents["profile"]["content"] == "new persona text"


def test_persona_write_requires_exactly_one_source(cli_client):
    result = runner.invoke(app, ["persona", "write"])
    assert result.exit_code == 1
    assert "Exactly one of --content or --content-file" in result.output


def test_persona_write_accepts_a_content_file(cli_client, fake_gac, tmp_path):
    """``--content-file`` reaches the same code path as ``--content``."""
    src = tmp_path / "persona.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        app, ["persona", "write", "--content-file", str(src)]
    )
    assert result.exit_code == 0, result.output
    assert fake_gac.documents["profile"]["content"] == "from a file"


def test_persona_write_rejects_both_content_sources(cli_client, tmp_path):
    src = tmp_path / "persona.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        app,
        ["persona", "write", "--content", "inline", "--content-file", str(src)],
    )
    assert result.exit_code == 1
    assert "Exactly one of --content or --content-file" in result.output


def test_persona_write_reports_an_unreadable_content_file(cli_client, tmp_path):
    result = runner.invoke(
        app, ["persona", "write", "--content-file", str(tmp_path / "nope.md")]
    )
    assert result.exit_code == 1
    assert "--content-file" in result.output


def test_persona_write_json(cli_client, fake_gac):
    result = runner.invoke(
        app, ["persona", "write", "--content", "text", "--json"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["target"] == "profile"
    assert data["bytes_written"] == 4


def test_persona_edit(cli_client, fake_gac):
    result = runner.invoke(
        app, ["persona", "edit", "--old", "Original", "--new", "Updated"]
    )
    assert result.exit_code == 0, result.output
    assert "replaced 1 occurrence" in result.output
    assert "Updated persona text." in fake_gac.documents["profile"]["content"]


def test_persona_edit_not_found_exits_non_zero(cli_client):
    result = runner.invoke(
        app, ["persona", "edit", "--old", "absent", "--new", "x"]
    )
    assert result.exit_code == 1
    assert "oldText not found" in result.output


def test_persona_edit_empty_old_exits_non_zero(cli_client):
    result = runner.invoke(app, ["persona", "edit", "--old", "", "--new", "x"])
    assert result.exit_code == 1
    assert "--old is empty" in result.output


def test_persona_edit_accepts_old_and_new_files(cli_client, fake_gac, tmp_path):
    """The file counterparts resolve exactly like the inline flags."""
    old = tmp_path / "old.txt"
    old.write_text("Original", encoding="utf-8")
    new = tmp_path / "new.txt"
    new.write_text("Updated", encoding="utf-8")
    result = runner.invoke(
        app,
        ["persona", "edit", "--old-file", str(old), "--new-file", str(new)],
    )
    assert result.exit_code == 0, result.output
    assert "Updated persona text." in fake_gac.documents["profile"]["content"]
    assert "Original persona text." not in fake_gac.documents["profile"]["content"]


def test_persona_edit_rejects_both_old_sources(cli_client, tmp_path):
    src = tmp_path / "old.txt"
    src.write_text("Original", encoding="utf-8")
    result = runner.invoke(
        app,
        ["persona", "edit", "--old", "Original", "--old-file", str(src),
         "--new", "x"],
    )
    assert result.exit_code == 1
    assert "Exactly one of --old or --old-file" in result.output


def test_persona_history(cli_client, fake_gac):
    runner.invoke(app, ["persona", "write", "--content", "one"])
    runner.invoke(app, ["persona", "write", "--content", "two"])
    result = runner.invoke(app, ["persona", "history"])
    assert result.exit_code == 0, result.output
    assert "Versions of persona (newest first):" in result.output
    assert "_Showing 2 of 2 total (limit=2, offset=0, has more=no)._" in result.output


def test_persona_history_json(cli_client, fake_gac):
    runner.invoke(app, ["persona", "write", "--content", "one"])
    result = runner.invoke(app, ["persona", "history", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["total"] == 1
    assert data["rows"][0]["target" if False else "ts"]


def test_persona_restore(cli_client, fake_gac):
    runner.invoke(app, ["persona", "write", "--content", "version one"])
    result = runner.invoke(app, ["persona", "history", "--json"])
    version = json.loads(result.output)["rows"][-1]["filename"]
    runner.invoke(app, ["persona", "write", "--content", "version two"])
    restored = runner.invoke(app, ["persona", "restore", "--version", version])
    assert restored.exit_code == 0, restored.output
    assert "Restored profile from snapshot" in restored.output
    assert fake_gac.documents["profile"]["content"] == "version one"


def test_persona_restore_unknown_version_exits_non_zero(cli_client):
    result = runner.invoke(app, ["persona", "restore", "--version", "nope"])
    assert result.exit_code == 1
    assert "unknown snapshot" in result.output


# ---------------------------------------------------------------------------
# protocol
# ---------------------------------------------------------------------------


def test_protocol_read_uses_the_pinned_route(cli_client, fake_gac):
    result = runner.invoke(app, ["protocol", "read"])
    assert result.exit_code == 0, result.output
    assert "Original protocol text." in result.output
    assert fake_gac.requests[-1].url.path == "/protocol"


def test_protocol_write(cli_client, fake_gac):
    result = runner.invoke(
        app, ["protocol", "write", "--content", "new protocol"]
    )
    assert result.exit_code == 0, result.output
    assert fake_gac.documents["protocol"]["content"] == "new protocol"


def test_protocol_edit(cli_client, fake_gac):
    result = runner.invoke(
        app, ["protocol", "edit", "--old", "Original", "--new", "Updated"]
    )
    assert result.exit_code == 0, result.output
    assert "Updated protocol text." in fake_gac.documents["protocol"]["content"]


def test_protocol_history(cli_client, fake_gac):
    runner.invoke(app, ["protocol", "write", "--content", "one"])
    result = runner.invoke(app, ["protocol", "history"])
    assert result.exit_code == 0, result.output
    assert "Versions of protocol (newest first):" in result.output


def test_protocol_restore(cli_client, fake_gac):
    runner.invoke(app, ["protocol", "write", "--content", "version one"])
    history = runner.invoke(app, ["protocol", "history", "--json"])
    version = json.loads(history.output)["rows"][-1]["filename"]
    runner.invoke(app, ["protocol", "write", "--content", "version two"])
    result = runner.invoke(app, ["protocol", "restore", "--version", version])
    assert result.exit_code == 0, result.output
    assert fake_gac.documents["protocol"]["content"] == "version one"


def test_protocol_falls_back_when_the_pinned_route_is_absent(
    cli_client, fake_gac
):
    """A server without the /protocol router still serves the document."""
    fake_gac.protocol_routes = False
    result = runner.invoke(app, ["protocol", "read"])
    assert result.exit_code == 0, result.output
    assert "Original protocol text." in result.output
    paths = [r.url.path for r in fake_gac.requests]
    assert "/protocol" in paths
    assert paths[-1] == "/profile/protocol"


def test_protocol_write_falls_back_when_the_pinned_route_is_absent(
    cli_client, fake_gac
):
    fake_gac.protocol_routes = False
    result = runner.invoke(
        app, ["protocol", "write", "--content", "new protocol"]
    )
    assert result.exit_code == 0, result.output
    assert fake_gac.documents["protocol"]["content"] == "new protocol"


# ---------------------------------------------------------------------------
# file-backed --note (persona + protocol)
# ---------------------------------------------------------------------------


def test_persona_write_accepts_a_note_file(cli_client, fake_gac, tmp_path):
    """``--note-file`` reaches the same code path as ``--note``."""
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    result = runner.invoke(
        app, ["persona", "write", "--content", "text", "--note-file", str(src)]
    )
    assert result.exit_code == 0, result.output
    versions = fake_gac.documents["profile"]["versions"]
    assert versions[-1]["note"] == "audit note from a file"


def test_persona_write_rejects_both_note_sources(cli_client, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "persona", "write", "--content", "text",
            "--note", "inline", "--note-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --note or --note-file" in result.output


def test_persona_write_reports_an_unreadable_note_file(cli_client, tmp_path):
    result = runner.invoke(
        app,
        [
            "persona", "write", "--content", "text",
            "--note-file", str(tmp_path / "nope.md"),
        ],
    )
    assert result.exit_code == 1
    assert "--note-file" in result.output


def test_persona_edit_accepts_a_note_file(cli_client, fake_gac, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "persona", "edit", "--old", "Original", "--new", "Updated",
            "--note-file", str(src),
        ],
    )
    assert result.exit_code == 0, result.output
    versions = fake_gac.documents["profile"]["versions"]
    assert versions[-1]["note"] == "audit note from a file"


def test_persona_edit_rejects_both_note_sources(cli_client, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "persona", "edit", "--old", "Original", "--new", "Updated",
            "--note", "inline", "--note-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --note or --note-file" in result.output


def test_persona_restore_accepts_a_note_file(cli_client, fake_gac, tmp_path):
    runner.invoke(app, ["persona", "write", "--content", "version one"])
    history = runner.invoke(app, ["persona", "history", "--json"])
    version = json.loads(history.output)["rows"][-1]["filename"]
    runner.invoke(app, ["persona", "write", "--content", "version two"])
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    result = runner.invoke(
        app,
        ["persona", "restore", "--version", version, "--note-file", str(src)],
    )
    assert result.exit_code == 0, result.output
    assert "Restored profile from snapshot" in result.output


def test_persona_restore_rejects_both_note_sources(cli_client, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "persona", "restore", "--version", "2026-01-01T000000000Z",
            "--note", "inline", "--note-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --note or --note-file" in result.output


def test_protocol_write_accepts_a_note_file(cli_client, fake_gac, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    result = runner.invoke(
        app, ["protocol", "write", "--content", "text", "--note-file", str(src)]
    )
    assert result.exit_code == 0, result.output
    versions = fake_gac.documents["protocol"]["versions"]
    assert versions[-1]["note"] == "audit note from a file"


def test_protocol_write_rejects_both_note_sources(cli_client, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "protocol", "write", "--content", "text",
            "--note", "inline", "--note-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --note or --note-file" in result.output


def test_protocol_edit_accepts_a_note_file(cli_client, fake_gac, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "protocol", "edit", "--old", "Original", "--new", "Updated",
            "--note-file", str(src),
        ],
    )
    assert result.exit_code == 0, result.output
    versions = fake_gac.documents["protocol"]["versions"]
    assert versions[-1]["note"] == "audit note from a file"


def test_protocol_edit_rejects_both_note_sources(cli_client, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "protocol", "edit", "--old", "Original", "--new", "Updated",
            "--note", "inline", "--note-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --note or --note-file" in result.output


def test_protocol_restore_accepts_a_note_file(cli_client, fake_gac, tmp_path):
    runner.invoke(app, ["protocol", "write", "--content", "version one"])
    history = runner.invoke(app, ["protocol", "history", "--json"])
    version = json.loads(history.output)["rows"][-1]["filename"]
    runner.invoke(app, ["protocol", "write", "--content", "version two"])
    src = tmp_path / "note.md"
    src.write_text("audit note from a file", encoding="utf-8")
    result = runner.invoke(
        app,
        ["protocol", "restore", "--version", version, "--note-file", str(src)],
    )
    assert result.exit_code == 0, result.output
    assert "Restored protocol from snapshot" in result.output


def test_protocol_restore_rejects_both_note_sources(cli_client, tmp_path):
    src = tmp_path / "note.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        app,
        [
            "protocol", "restore", "--version", "2026-01-01T000000000Z",
            "--note", "inline", "--note-file", str(src),
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --note or --note-file" in result.output
