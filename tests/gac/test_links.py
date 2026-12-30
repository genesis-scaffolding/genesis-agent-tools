"""Tests for the GAC deep-link table (``my_extensions.gac.links``).

The table mirrors the GAC UI's ``st.Page(..., url_path=…)`` values and
the query parameter its pages read. Every kind is pinned here, so a UI
path change shows up as a failing test rather than a broken link in
chat.
"""

from __future__ import annotations

import pytest

from my_extensions.gac.links import LINKS, link_for, normalize_uid


#: kind → (path, query_param, uid_prefix)
EXPECTED = {
    "memory": ("/memory", "uid", "j-"),
    "handover": ("/memory", "uid", "j-"),
    "synthesis": ("/memory", "uid", "j-"),
    "persona": ("/persona", None, None),
    "protocol": ("/protocol", None, None),
    "settings": ("/settings", None, None),
}


def test_every_kind_is_pinned():
    assert set(LINKS) == set(EXPECTED)


@pytest.mark.parametrize("kind", sorted(EXPECTED))
def test_each_kind_maps_to_its_path_query_param_and_uid_prefix(kind):
    path, query_param, uid_prefix = EXPECTED[kind]
    spec = LINKS[kind]
    assert spec.path == path
    assert spec.query_param == query_param
    assert spec.uid_prefix == uid_prefix


@pytest.mark.parametrize("kind", sorted(EXPECTED))
def test_a_bare_tail_is_prefixed_in_the_query_param(kind):
    """A bare tail gets its prefix restored (the UI does an exact-uid lookup)."""
    path, query_param, _prefix = EXPECTED[kind]
    got_path, query, _note = link_for(kind, "abc")
    assert got_path == path
    if query_param is None:
        assert query == {}
    else:
        assert query == {query_param: "j-abc"}


@pytest.mark.parametrize("kind", [k for k, v in EXPECTED.items() if v[1] is not None])
def test_an_already_prefixed_id_passes_through(kind):
    _path, query_param, _prefix = EXPECTED[kind]
    got_path, query, _note = link_for(kind, "j-71ce")
    assert got_path == _path
    assert query == {query_param: "j-71ce"}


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
    path, _query_param, _uid_prefix = EXPECTED[kind]
    got_path, query, _note = link_for(kind)
    assert got_path == path
    assert query == {}


def test_an_unknown_kind_raises():
    with pytest.raises(KeyError):
        link_for("nope", "abc")


def test_the_entry_kinds_share_the_memory_page():
    """memory, synthesis and handover all live on the Memory page."""
    paths = {LINKS[k].path for k in ("memory", "handover", "synthesis")}
    assert paths == {"/memory"}


def test_the_shared_page_note_is_reported_for_handover_and_synthesis():
    for kind in ("handover", "synthesis"):
        _path, _query, note = link_for(kind, "abc")
        assert note is not None
        assert "Memory page" in note


def test_the_memory_kind_has_no_note():
    _path, _query, note = link_for("memory", "abc")
    assert note is None


def test_the_link_table_knows_nothing_about_hosts_or_ports():
    """The table owns paths only — the host comes from the config."""
    for spec in LINKS.values():
        assert spec.path.startswith("/")
        assert ":" not in spec.path
        assert "http" not in spec.path
