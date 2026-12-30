"""Tests for personalize/paths.py — pure path resolution.

All I/O-free: candidate lists, scope precedence, ``select_file``,
``resolve_location``, and ``select_active_location`` semantics.

After the genesis integration, ``paths.py`` only knows about two
local targets — ``persona`` and ``info_hierarchy``. ``profile`` and
``life_story`` moved to the genesis server. The tests reflect that
narrower scope: only the two remaining kinds are exercised here.
"""

from __future__ import annotations

import pytest

from my_extensions.personalize.paths import (
    ALL_FILE_KINDS,
    INFO_HIERARCHY_CANDIDATES,
    PERSONA_CANDIDATES,
    FileSource,
    ResolveOpts,
    ResolvedLocation,
    candidates_for,
    resolve_location,
    select_active_location,
    select_file,
    source_path,
)


CWD = "/work/project"
HOME = "/home/user"


# ---------------------------------------------------------------------------
# candidates lists
# ---------------------------------------------------------------------------


def test_persona_candidates_lowercase_first():
    assert PERSONA_CANDIDATES == ("persona.md", "PERSONA.md")


def test_info_hierarchy_candidates_lowercase_first():
    assert INFO_HIERARCHY_CANDIDATES == ("info_hierarchy.md", "INFO_HIERARCHY.md")


def test_all_file_kinds_only_local_targets():
    """``profile`` and ``life_story`` moved to genesis — must not appear."""
    assert set(ALL_FILE_KINDS) == {"persona", "info_hierarchy"}


def test_candidates_for_returns_correct_list_per_kind():
    assert candidates_for("persona") == PERSONA_CANDIDATES
    assert candidates_for("info_hierarchy") == INFO_HIERARCHY_CANDIDATES


def test_candidates_for_rejects_profile_and_life_story():
    """Retired targets must error rather than silently return candidates."""
    with pytest.raises(ValueError, match="Unknown file kind"):
        candidates_for("profile")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="Unknown file kind"):
        candidates_for("life_story")  # type: ignore[arg-type]


def test_candidates_for_rejects_unknown_kind():
    with pytest.raises(ValueError, match="Unknown file kind"):
        candidates_for("nope")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# select_file — cwd wins over project, lowercase wins over uppercase
# ---------------------------------------------------------------------------


def test_select_file_returns_none_when_no_candidate_matches():
    r = select_file(set(), set(), PERSONA_CANDIDATES)
    assert r is None


def test_select_file_picks_first_match_in_cwd():
    r = select_file({"persona.md"}, set(), PERSONA_CANDIDATES)
    assert r == FileSource(filename="persona.md", scope="cwd")


def test_select_file_picks_uppercase_only_when_lowercase_missing():
    r = select_file({"PERSONA.md"}, set(), PERSONA_CANDIDATES)
    assert r == FileSource(filename="PERSONA.md", scope="cwd")


def test_select_file_lowercase_wins_over_uppercase_in_same_scope():
    """Both present in cwd → lowercase wins (it's first in candidates)."""
    r = select_file({"persona.md", "PERSONA.md"}, set(), PERSONA_CANDIDATES)
    assert r == FileSource(filename="persona.md", scope="cwd")


def test_select_file_falls_back_to_project_when_cwd_missing():
    r = select_file(set(), {"persona.md"}, PERSONA_CANDIDATES)
    assert r == FileSource(filename="persona.md", scope="project")


def test_select_file_cwd_wins_over_project():
    """Same filename in both scopes → cwd wins."""
    r = select_file(
        {"persona.md"}, {"persona.md"}, PERSONA_CANDIDATES,
    )
    assert r == FileSource(filename="persona.md", scope="cwd")


def test_select_file_cwd_uppercase_wins_over_project_lowercase():
    """cwd has only uppercase, project has only lowercase. cwd wins
    outright because ``cwd`` is consulted first; project is never
    reached even though its lowercase form is preferred within scope.
    """
    r = select_file(
        {"PERSONA.md"}, {"persona.md"}, PERSONA_CANDIDATES,
    )
    assert r == FileSource(filename="PERSONA.md", scope="cwd")


def test_select_file_project_lowercase_only_wins_when_cwd_empty():
    """cwd is empty, project has only lowercase → project wins."""
    r = select_file(
        set(), {"persona.md"}, PERSONA_CANDIDATES,
    )
    assert r == FileSource(filename="persona.md", scope="project")


# ---------------------------------------------------------------------------
# resolve_location — explicit filename, scope-based dir, parent path
# ---------------------------------------------------------------------------


def test_resolve_location_cwd_scope_uses_cwd_directly():
    r = resolve_location(
        "persona", "cwd",
        ResolveOpts(cwd=CWD, homedir=HOME),
    )
    assert r == ResolvedLocation(
        path=f"{CWD}/persona.md",
        dir=CWD,
        filename="persona.md",
        scope="cwd",
    )


def test_resolve_location_project_scope_uses_pi_subdir():
    r = resolve_location(
        "persona", "project",
        ResolveOpts(cwd=CWD, homedir=HOME),
    )
    assert r == ResolvedLocation(
        path=f"{CWD}/.pi/persona.md",
        dir=f"{CWD}/.pi",
        filename="persona.md",
        scope="project",
    )


def test_resolve_location_default_filename_is_first_candidate():
    """No filename given → defaults to the first (lowercase) candidate."""
    r = resolve_location(
        "info_hierarchy", "cwd",
        ResolveOpts(cwd=CWD, homedir=HOME),
    )
    assert r.filename == "info_hierarchy.md"
    assert r.path == f"{CWD}/info_hierarchy.md"


def test_resolve_location_explicit_uppercase_filename_resolves():
    r = resolve_location(
        "persona", "cwd",
        ResolveOpts(cwd=CWD, homedir=HOME, filename="PERSONA.md"),
    )
    assert r.filename == "PERSONA.md"
    assert r.path == f"{CWD}/PERSONA.md"


def test_resolve_location_cross_kind_filename_raises():
    """Passing a profile candidate to a persona target must raise."""
    with pytest.raises(ValueError, match="Invalid filename"):
        resolve_location(
            "persona", "cwd",
            ResolveOpts(cwd=CWD, homedir=HOME, filename="profile.md"),
        )


def test_resolve_location_cwd_with_trailing_slash_still_works():
    r = resolve_location(
        "persona", "cwd",
        ResolveOpts(cwd=f"{CWD}/", homedir=HOME),
    )
    assert r.path == f"{CWD}/persona.md"


def test_resolve_location_project_with_trailing_slash_still_works():
    r = resolve_location(
        "persona", "project",
        ResolveOpts(cwd=f"{CWD}/", homedir=HOME),
    )
    assert r.path == f"{CWD}/.pi/persona.md"


# ---------------------------------------------------------------------------
# source_path — used by some callers outside resolve_location
# ---------------------------------------------------------------------------


def test_source_path_cwd():
    assert source_path(CWD, FileSource("persona.md", "cwd")) == f"{CWD}/persona.md"


def test_source_path_project():
    assert source_path(CWD, FileSource("info_hierarchy.md", "project")) == f"{CWD}/.pi/info_hierarchy.md"


# ---------------------------------------------------------------------------
# select_active_location — convenient wrapper for the auto-resolve case
# ---------------------------------------------------------------------------


def test_select_active_location_returns_none_when_no_files():
    r = select_active_location("persona", set(), set(), cwd=CWD, homedir=HOME)
    assert r is None


def test_select_active_location_picks_cwd_when_present():
    r = select_active_location(
        "persona", {"persona.md"}, set(), cwd=CWD, homedir=HOME,
    )
    assert r == ResolvedLocation(
        path=f"{CWD}/persona.md",
        dir=CWD,
        filename="persona.md",
        scope="cwd",
    )


def test_select_active_location_falls_back_to_project():
    r = select_active_location(
        "info_hierarchy", set(), {"info_hierarchy.md"}, cwd=CWD, homedir=HOME,
    )
    assert r == ResolvedLocation(
        path=f"{CWD}/.pi/info_hierarchy.md",
        dir=f"{CWD}/.pi",
        filename="info_hierarchy.md",
        scope="project",
    )


def test_select_active_location_picks_lowercase_over_uppercase_within_scope():
    r = select_active_location(
        "persona", {"PERSONA.md", "persona.md"}, set(),
        cwd=CWD, homedir=HOME,
    )
    assert r is not None
    assert r.filename == "persona.md"
    assert r.scope == "cwd"
