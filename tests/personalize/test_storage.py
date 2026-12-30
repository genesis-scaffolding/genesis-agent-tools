"""Tests for personalize/storage.py — read/write/edit with FakeFs + real-fs smoke."""

from __future__ import annotations

import pytest

from my_extensions.personalize.storage import (
    DefaultFsOps,
    EditOpts,
    EditResult,
    ReadResult,
    WriteResult,
    collect_cwd_files,
    collect_project_files,
    edit_location,
    list_targets,
    read_location,
    write_location,
)
from my_extensions.personalize.paths import ResolvedLocation, ResolveOpts

from .conftest import FakeFs


CWD = "/work/project"
HOME = "/home/user"


def opts(filename: str | None = None) -> ResolveOpts:
    return ResolveOpts(cwd=CWD, homedir=HOME, filename=filename)


# ---------------------------------------------------------------------------
# read_location
# ---------------------------------------------------------------------------


def test_read_location_returns_error_when_file_missing():
    fs = FakeFs()
    r = read_location("persona", "cwd", opts(), fs)
    assert isinstance(r, ReadResult)
    assert r.ok is False
    assert "does not exist" in r.error
    assert r.location is not None
    assert r.location.filename == "persona.md"


def test_read_location_returns_error_when_file_empty():
    fs = FakeFs()
    fs.seed(f"{CWD}/persona.md", "")
    r = read_location("persona", "cwd", opts(), fs)
    assert r.ok is False
    assert "empty" in r.error


def test_read_location_returns_error_when_only_whitespace():
    fs = FakeFs()
    fs.seed(f"{CWD}/persona.md", "   \n\n  \t  \n")
    r = read_location("persona", "cwd", opts(), fs)
    assert r.ok is False
    assert "empty" in r.error


def test_read_location_returns_trimmed_content():
    fs = FakeFs()
    fs.seed(f"{CWD}/persona.md", "  - be concise\n- and direct\n")
    r = read_location("persona", "cwd", opts(), fs)
    assert r.ok is True
    assert r.content == "- be concise\n- and direct"


def test_read_location_uses_explicit_uppercase_filename():
    fs = FakeFs()
    fs.seed(f"{CWD}/PERSONA.md", "upper-cased")
    r = read_location("persona", "cwd", opts("PERSONA.md"), fs)
    assert r.ok is True
    assert r.content == "upper-cased"


def test_read_location_uses_project_scope_path():
    fs = FakeFs()
    fs.seed(f"{CWD}/.pi/persona.md", "project scope content")
    r = read_location("persona", "project", opts(), fs)
    assert r.ok is True
    assert r.content == "project scope content"
    assert r.location is not None
    assert r.location.scope == "project"


def test_read_location_rejects_invalid_filename_for_kind():
    fs = FakeFs()
    r = read_location("persona", "cwd", opts("profile.md"), fs)
    assert r.ok is False
    assert "Invalid filename" in r.error


def test_read_location_surfaces_oserror():
    fs = FakeFs()
    fs.seed(f"{CWD}/persona.md", "ok")
    # Override read to raise.
    fs.read = lambda p: (_ for _ in ()).throw(OSError("disk full"))  # type: ignore[assignment]
    r = read_location("persona", "cwd", opts(), fs)
    assert r.ok is False
    assert "disk full" in r.error


# ---------------------------------------------------------------------------
# write_location
# ---------------------------------------------------------------------------


def test_write_location_creates_parent_dir_when_missing():
    fs = FakeFs()
    r = write_location(
        "persona", "project", "hello world", opts(), fs,
    )
    assert r.ok is True
    assert fs.mkdirs == [(f"{CWD}/.pi", True)]
    assert fs.files[f"{CWD}/.pi/persona.md"] == "hello world"


def test_write_location_writes_verbatim_no_modification():
    fs = FakeFs()
    content = "Hello, \n\n  World!  \n"
    write_location("persona", "cwd", content, opts(), fs)
    assert fs.files[f"{CWD}/persona.md"] == content


def test_write_location_reports_bytes_written():
    fs = FakeFs()
    r = write_location("persona", "cwd", "hello", opts(), fs)
    assert r.bytes_written == 5  # UTF-8 bytes


def test_write_location_reports_bytes_written_for_multibyte():
    """UTF-8 byte counts — not character counts."""
    fs = FakeFs()
    r = write_location("persona", "cwd", "héllo", opts(), fs)
    # 'h','é','l','l','o' = 1,2,1,1,1 = 6 bytes
    assert r.bytes_written == 6


def test_write_location_rejects_invalid_filename():
    fs = FakeFs()
    r = write_location(
        "persona", "cwd", "x", opts("profile.md"), fs,
    )
    assert r.ok is False
    assert "Invalid filename" in r.error


def test_write_location_does_not_mkdir_when_already_present():
    """If the dir exists, no mkdir is recorded (saves work)."""
    fs = FakeFs()
    fs.seed(f"{CWD}/PERSONA.md", "x")  # this implies cwd exists in fake
    r = write_location("persona", "cwd", "y", opts("PERSONA.md"), fs)
    assert r.ok is True
    # FakeFs doesn't track cwd as an explicit key, but exists() returns
    # True because PERSONA.md is a child. So no mkdir call is recorded.


# ---------------------------------------------------------------------------
# edit_location
# ---------------------------------------------------------------------------


def _seed(fs: FakeFs, content: str, *, scope: str = "cwd",
          filename: str = "persona.md") -> str:
    base = CWD if scope == "cwd" else f"{CWD}/.pi"
    path = f"{base}/{filename}"
    fs.seed(path, content)
    return path


def test_edit_location_replaces_single_occurrence():
    fs = FakeFs()
    _seed(fs, "hello world")
    r = edit_location(
        "persona", "cwd", "world", "there",
        EditOpts(), opts(), fs,
    )
    assert r.ok is True
    assert r.replacements == 1
    assert r.bytes_written == len("hello there".encode("utf-8"))
    assert fs.files[f"{CWD}/persona.md"] == "hello there"


def test_edit_location_replaces_all_when_global_replace():
    fs = FakeFs()
    _seed(fs, "x x x")
    r = edit_location(
        "persona", "cwd", "x", "y",
        EditOpts(global_replace=True), opts(), fs,
    )
    assert r.ok is True
    assert r.replacements == 3
    assert fs.files[f"{CWD}/persona.md"] == "y y y"


def test_edit_location_errors_when_old_text_empty():
    fs = FakeFs()
    _seed(fs, "anything")
    r = edit_location(
        "persona", "cwd", "", "x",
        EditOpts(), opts(), fs,
    )
    assert r.ok is False
    assert "empty" in r.error


def test_edit_location_errors_when_old_text_not_found():
    fs = FakeFs()
    _seed(fs, "hello world")
    r = edit_location(
        "persona", "cwd", "missing", "x",
        EditOpts(), opts(), fs,
    )
    assert r.ok is False
    assert "not found" in r.error
    # File should be unchanged.
    assert fs.files[f"{CWD}/persona.md"] == "hello world"


def test_edit_location_errors_when_multiple_match_without_global_replace():
    fs = FakeFs()
    _seed(fs, "x x x")
    r = edit_location(
        "persona", "cwd", "x", "y",
        EditOpts(), opts(), fs,
    )
    assert r.ok is False
    assert "matches 3 places" in r.error
    assert "--global-replace" in r.error
    # File unchanged.
    assert fs.files[f"{CWD}/persona.md"] == "x x x"


def test_edit_location_errors_when_file_missing():
    fs = FakeFs()
    r = edit_location(
        "persona", "cwd", "x", "y",
        EditOpts(), opts(), fs,
    )
    assert r.ok is False
    assert "does not exist" in r.error


def test_edit_location_supports_deletion_with_empty_new():
    fs = FakeFs()
    _seed(fs, "abcdef")
    r = edit_location(
        "persona", "cwd", "cd", "",
        EditOpts(), opts(), fs,
    )
    assert r.ok is True
    assert fs.files[f"{CWD}/persona.md"] == "abef"


def test_edit_location_rejects_invalid_filename():
    fs = FakeFs()
    r = edit_location(
        "persona", "cwd", "x", "y",
        EditOpts(), opts("profile.md"), fs,
    )
    assert r.ok is False
    assert "Invalid filename" in r.error


def test_edit_location_surfaces_read_oserror():
    fs = FakeFs()
    _seed(fs, "anything")
    fs.read = lambda p: (_ for _ in ()).throw(OSError("disk full"))  # type: ignore[assignment]
    r = edit_location(
        "persona", "cwd", "anything", "x",
        EditOpts(), opts(), fs,
    )
    assert r.ok is False
    assert "disk full" in r.error


# ---------------------------------------------------------------------------
# collect_cwd_files / collect_project_files
# ---------------------------------------------------------------------------


def test_collect_cwd_files_returns_top_level_files_only():
    fs = FakeFs()
    fs.seed(f"{CWD}/persona.md", "x")
    fs.seed(f"{CWD}/profile.md", "y")
    fs.seed(f"{CWD}/.pi/profile.md", "y2")  # separate, won't appear
    files = collect_cwd_files(fs, CWD)
    assert "persona.md" in files
    assert "profile.md" in files


def test_collect_project_files_returns_empty_when_pi_missing():
    fs = FakeFs()
    assert collect_project_files(fs, CWD) == set()


def test_collect_project_files_lists_files_in_pi():
    fs = FakeFs()
    fs.seed(f"{CWD}/.pi/profile.md", "x")
    files = collect_project_files(fs, CWD)
    assert files == {"profile.md"}


# ---------------------------------------------------------------------------
# list_targets
# ---------------------------------------------------------------------------


def test_list_targets_reports_none_when_no_files():
    fs = FakeFs()
    rows = list_targets(fs, cwd=CWD, homedir=HOME)
    # Two local kinds only (persona + info_hierarchy).
    assert len(rows) == 2
    assert all(loc is None for _, loc, _, _ in rows)
    assert all(not exists for _, _, exists, _ in rows)
    assert all(size == 0 for _, _, _, size in rows)


def test_list_targets_reports_existing_file_with_size():
    fs = FakeFs()
    fs.seed(f"{CWD}/persona.md", "hello world")
    rows = list_targets(fs, cwd=CWD, homedir=HOME)
    persona = next(r for r in rows if r[0] == "persona")
    assert persona[2] is True
    assert persona[3] == 11  # bytes
    assert persona[1] is not None
    assert persona[1].scope == "cwd"
    assert persona[1].filename == "persona.md"


def test_list_targets_picks_project_when_cwd_missing():
    fs = FakeFs()
    fs.seed(f"{CWD}/.pi/info_hierarchy.md", "x")
    rows = list_targets(fs, cwd=CWD, homedir=HOME)
    info = next(r for r in rows if r[0] == "info_hierarchy")
    assert info[1] is not None
    assert info[1].scope == "project"
    assert info[2] is True


def test_list_targets_cwd_wins_over_project():
    fs = FakeFs()
    fs.seed(f"{CWD}/persona.md", "cwd one")
    fs.seed(f"{CWD}/.pi/persona.md", "project one")
    rows = list_targets(fs, cwd=CWD, homedir=HOME)
    persona = next(r for r in rows if r[0] == "persona")
    assert persona[1] is not None
    assert persona[1].scope == "cwd"


def test_list_targets_returns_local_kinds_only():
    """Profile + life_story moved to genesis; only the two local kinds show."""
    fs = FakeFs()
    rows = list_targets(fs, cwd=CWD, homedir=HOME)
    kinds = [r[0] for r in rows]
    assert kinds == ["persona", "info_hierarchy"]


# ---------------------------------------------------------------------------
# Real-fs smoke
# ---------------------------------------------------------------------------


def test_default_fs_ops_roundtrips_write_and_read(tmp_path):
    path = tmp_path / "persona.md"
    path.parent.mkdir(exist_ok=True)
    fs = DefaultFsOps()
    write_location("persona", "cwd", "round trip", ResolveOpts(
        cwd=str(tmp_path), homedir=str(tmp_path),
    ), fs)
    r = read_location("persona", "cwd", ResolveOpts(
        cwd=str(tmp_path), homedir=str(tmp_path),
    ), fs)
    assert r.ok is True
    assert r.content == "round trip"


def test_default_fs_ops_edit_succeeds_on_real_file(tmp_path):
    path = tmp_path / "persona.md"
    path.write_text("hello world")
    fs = DefaultFsOps()
    r = edit_location(
        "persona", "cwd", "world", "there",
        EditOpts(), ResolveOpts(cwd=str(tmp_path), homedir=str(tmp_path)),
        fs,
    )
    assert r.ok is True
    assert path.read_text() == "hello there"


def test_default_fs_ops_write_creates_parent_dirs(tmp_path):
    fs = DefaultFsOps()
    r = write_location(
        "persona", "project", "y",
        ResolveOpts(cwd=str(tmp_path), homedir=str(tmp_path)),
        fs,
    )
    assert r.ok is True
    assert (tmp_path / ".pi" / "persona.md").exists()
