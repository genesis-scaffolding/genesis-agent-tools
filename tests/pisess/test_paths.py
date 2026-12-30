"""Tests for the session-store path helpers."""

from __future__ import annotations

from pathlib import Path

from my_extensions.pisess.paths import (
    absolute_path,
    default_session_root,
    session_dir,
    session_id_from_filename,
    session_files,
    slug_for_path,
)


def test_slug_matches_the_real_pi_layout():
    assert (
        slug_for_path("/home/gentran/Documents/my-agent-skills")
        == "--home-gentran-Documents-my-agent-skills--"
    )
    assert slug_for_path("/home/gentran/.pi/agent") == "--home-gentran-.pi-agent--"
    assert slug_for_path("/tmp/test-export-agcrb9") == "--tmp-test-export-agcrb9--"


def test_slug_keeps_dots_and_strips_the_root_slash():
    assert slug_for_path("/tmp") == "--tmp--"
    assert slug_for_path("/home/gentran/Documents/.pi-memory") == (
        "--home-gentran-Documents-.pi-memory--"
    )
    assert slug_for_path("/") == "----"


def test_slug_of_a_relative_path_is_absolute():
    slug = slug_for_path(".")
    assert slug.startswith("--")
    assert slug.endswith("--")
    assert slug == slug_for_path(Path.cwd())


def test_absolute_path_does_not_resolve_symlinks(tmp_path):
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "target")
    assert str(absolute_path(link)) == str(link)


def test_session_dir_joins_root_and_slug(tmp_path):
    directory = session_dir(tmp_path, "/home/gentran/Documents/my-agent-skills")
    assert directory == tmp_path / "--home-gentran-Documents-my-agent-skills--"


def test_session_id_from_filename():
    name = "2026-10-23T06-52-43-982Z_s-gqhuy.jsonl"
    assert session_id_from_filename(Path(name)) == "s-gqhuy"


def test_session_files_are_newest_first(tmp_path):
    for name in (
        "2026-10-23T06-52-43-982Z_s-a.jsonl",
        "2026-10-24T06-52-43-982Z_s-b.jsonl",
        "2026-10-22T06-52-43-982Z_s-c.jsonl",
    ):
        (tmp_path / name).write_text("{}\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignore me", encoding="utf-8")

    files = session_files(tmp_path)
    assert [f.name for f in files] == [
        "2026-10-24T06-52-43-982Z_s-b.jsonl",
        "2026-10-23T06-52-43-982Z_s-a.jsonl",
        "2026-10-22T06-52-43-982Z_s-c.jsonl",
    ]


def test_session_files_of_a_missing_directory_is_empty(tmp_path):
    assert session_files(tmp_path / "nope") == []


def test_default_session_root_honours_the_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("PI_SESSIONS_ROOT", str(tmp_path))
    assert default_session_root() == tmp_path


def test_default_session_root_falls_back_to_the_home_store(monkeypatch):
    monkeypatch.delenv("PI_SESSIONS_ROOT", raising=False)
    assert default_session_root() == Path("~/.pi/agent/sessions").expanduser()
