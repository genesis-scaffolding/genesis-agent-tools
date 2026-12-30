"""Tests for the genesis deep-link table (``my_extensions.genesis.links``).

The table mirrors the SPA's route table
(``genesis-productivity/webui/src/router.tsx``): the four entity kinds
carry the id as a **path segment**, the eight page kinds do not. Every
kind is pinned here, so a UI path change shows up as a failing test
rather than a broken link in chat.
"""

from __future__ import annotations

import pytest

from my_extensions.genesis.links import LINKS, link_for, normalize_uid


#: kind → (path, id_in_path, uid_prefix)
EXPECTED = {
    "journal": ("/journal", True, "j-"),
    "task": ("/tasks", True, "t-"),
    "project": ("/projects", True, "p-"),
    "contact": ("/contacts", True, "c-"),
    "profile": ("/profile", False, None),
    "life_story": ("/life-story", False, None),
    "character": ("/character", False, None),
    "dashboard": ("/", False, None),
    "focus": ("/focus", False, None),
    "calendar": ("/calendar", False, None),
    "statistics": ("/statistics", False, None),
    "settings": ("/settings", False, None),
}

#: The kinds whose id is a path segment.
ENTITY_KINDS = [k for k, v in EXPECTED.items() if v[1]]


def test_every_kind_is_pinned():
    assert set(LINKS) == set(EXPECTED)


@pytest.mark.parametrize("kind", sorted(EXPECTED))
def test_each_kind_maps_to_its_path_id_in_path_and_uid_prefix(kind):
    path, id_in_path, uid_prefix = EXPECTED[kind]
    spec = LINKS[kind]
    assert spec.path == path
    assert spec.id_in_path is id_in_path
    assert spec.uid_prefix == uid_prefix


@pytest.mark.parametrize("kind", ENTITY_KINDS)
def test_a_bare_tail_is_prefixed_in_the_path(kind):
    """A bare tail gets its prefix restored (the UI does an exact-uid lookup)."""
    path, _id_in_path, prefix = EXPECTED[kind]
    got_path, _note = link_for(kind, "abc")
    assert got_path == f"{path}/{prefix}abc"


@pytest.mark.parametrize("kind", ENTITY_KINDS)
def test_an_already_prefixed_id_passes_through(kind):
    path, _id_in_path, prefix = EXPECTED[kind]
    got_path, _note = link_for(kind, prefix + "71ce")
    assert got_path == f"{path}/{prefix}71ce"


@pytest.mark.parametrize(
    "kind,uid,expected",
    [
        ("journal", "j-4b7g9g", "/journal/j-4b7g9g"),
        ("task", "t-7js6hw", "/tasks/t-7js6hw"),
        ("project", "p-9ab1", "/projects/p-9ab1"),
        ("contact", "c-31kd", "/contacts/c-31kd"),
    ],
)
def test_each_entity_kind_carries_the_id_in_the_path(kind, uid, expected):
    """The SPA's convention: the id is a path segment, not a query param."""
    got_path, _note = link_for(kind, uid)
    assert got_path == expected


@pytest.mark.parametrize(
    "kind,expected",
    [
        ("journal", "/journal/j-71ce"),
        ("task", "/tasks/t-71ce"),
        ("project", "/projects/p-71ce"),
        ("contact", "/contacts/c-71ce"),
    ],
)
def test_a_bare_tail_is_prefixed_for_every_entity_kind(kind, expected):
    got_path, _note = link_for(kind, "71ce")
    assert got_path == expected


def test_normalize_uid_prefixes_a_bare_tail():
    assert normalize_uid("71ce", "j-") == "j-71ce"


def test_normalize_uid_passes_a_prefixed_id_through():
    assert normalize_uid("j-71ce", "j-") == "j-71ce"


def test_normalize_uid_without_a_prefix_is_verbatim():
    assert normalize_uid("abc", None) == "abc"


def test_normalize_uid_none_is_none():
    assert normalize_uid(None, "j-") is None


@pytest.mark.parametrize("kind", sorted(EXPECTED))
def test_without_an_id_the_link_is_the_page(kind):
    path, _id_in_path, _uid_prefix = EXPECTED[kind]
    got_path, _note = link_for(kind)
    assert got_path == path


def test_an_unknown_kind_raises():
    with pytest.raises(KeyError):
        link_for("nope", "abc")


def test_the_task_id_is_carried_in_the_path():
    """The Tasks page addresses one task by path (``/tasks/t-…``)."""
    path, _note = link_for("task", "t-7js6hw")
    assert path == "/tasks/t-7js6hw"


def test_the_task_bare_tail_is_prefixed():
    path, _note = link_for("task", "7js6hw")
    assert path == "/tasks/t-7js6hw"


def test_the_dashboard_is_the_index_route():
    path, _note = link_for("dashboard")
    assert path == "/"


@pytest.mark.parametrize(
    "kind", [k for k, v in EXPECTED.items() if not v[1]]
)
def test_an_id_for_a_page_kind_is_dropped_and_noted(kind):
    """A page that cannot address an entity drops the id — and says so."""
    path, note = link_for(kind, "abc")
    assert path == EXPECTED[kind][0]
    assert note is not None
    assert "dropped" in note


def test_the_link_table_knows_nothing_about_hosts_or_ports():
    """The table owns paths only — the host comes from the config."""
    for spec in LINKS.values():
        assert spec.path.startswith("/")
        assert ":" not in spec.path
        assert "http" not in spec.path
