"""Tests for :class:`my_extensions.gac.api.client.GacClient`.

Covers request shapes (method / path / query / body), response
parsing, the day-anchored helpers, and the ``/protocol`` →
``/profile/protocol`` fallback.
"""

from __future__ import annotations

import httpx
import pytest

from my_extensions.gac.api.client import GacAPIError, GacClient
from my_extensions.gac.models import (
    JournalEntryCreateIn,
    JournalEntryUpdateIn,
    ProfileEditIn,
    ProfileRestoreIn,
    ProfileWriteIn,
)



# ---------------------------------------------------------------------------
# Journals
# ---------------------------------------------------------------------------


def test_list_journals_sends_type_and_date_filters(client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-20", "first")
    fake_gac.seed_entry("memory", "2026-10-21", "second")
    fake_gac.seed_entry("daily-handover", "2026-10-21", "handover")

    out = client.list_journals(
        type="memory", date_start="2026-10-20", date_end="2026-10-21", limit=10
    )
    assert out.total == 2
    assert {i.content for i in out.items} == {"first", "second"}

    req = fake_gac.requests[-1]
    assert req.method == "GET"
    assert req.url.path == "/journals"
    assert req.url.params["type"] == "memory"
    assert req.url.params["date_start"] == "2026-10-20"
    assert req.url.params["date_end"] == "2026-10-21"


def test_list_journals_sends_bearer_token(client, fake_gac):
    client.list_journals(type="memory")
    assert fake_gac.requests[-1].headers["authorization"] == "Bearer fake-access-token"


def test_create_journal_body(client, fake_gac):
    entry = client.create_journal(
        JournalEntryCreateIn(
            type="memory", date="2026-10-22", content="hello"
        )
    )
    assert entry.type.value == "memory"
    assert entry.date.isoformat() == "2026-10-22"
    assert entry.reference_date.isoformat() == "2026-10-22"
    body = fake_gac.requests[-1].read().decode()
    assert '"type":"memory"' in body
    assert '"date":"2026-10-22"' in body


def test_create_duplicate_journal_raises(client, fake_gac):
    client.create_journal(
        JournalEntryCreateIn(type="memory", date="2026-10-22", content="a")
    )
    with pytest.raises(GacAPIError) as excinfo:
        client.create_journal(
            JournalEntryCreateIn(type="memory", date="2026-10-22", content="b")
        )
    assert excinfo.value.status == 400
    assert "already exists" in str(excinfo.value)


def test_update_journal_changes_content(client, fake_gac):
    entry = client.create_journal(
        JournalEntryCreateIn(type="memory", date="2026-10-22", content="a")
    )
    updated = client.update_journal(
        entry.uid, JournalEntryUpdateIn(content="b")
    )
    assert updated.content == "b"


def test_delete_journal_returns_false_when_missing(client):
    assert client.delete_journal("j-nope") is False


def test_append_journal_uses_separator(client, fake_gac):
    entry = client.create_journal(
        JournalEntryCreateIn(type="memory", date="2026-10-22", content="first")
    )
    updated = client.append_journal(entry.uid, "second")
    assert updated.content == "first\n\n---\n\nsecond"
    assert fake_gac.requests[-1].url.path == f"/journals/{entry.uid}/append"


def test_append_missing_journal_raises(client):
    with pytest.raises(GacAPIError) as excinfo:
        client.append_journal("j-nope", "text")
    assert excinfo.value.status == 404


def test_search_journals_filters_by_type(client, fake_gac):
    fake_gac.seed_entry("memory", "2026-10-20", "the vertex project")
    fake_gac.seed_entry("daily-handover", "2026-10-21", "the vertex handover")
    out = client.search_journals("vertex", type="memory")
    assert out.total == 1
    assert out.items[0].type.value == "memory"
    assert fake_gac.requests[-1].url.path == "/journals/search"
    assert fake_gac.requests[-1].url.params["q"] == "vertex"


def test_find_day_entry_returns_none_when_missing(client):
    assert client.find_day_entry("memory", "2026-10-22") is None


def test_find_day_entry_returns_the_entry(client, fake_gac):
    seeded = fake_gac.seed_entry("memory", "2026-10-22", "content")
    found = client.find_day_entry("memory", "2026-10-22")
    assert found is not None
    assert found.uid == seeded["uid"]


def test_ensure_day_entry_creates_when_missing(client, fake_gac):
    entry = client.ensure_day_entry("memory", "2026-10-22")
    assert entry.uid in fake_gac.entries
    assert entry.content == ""


def test_ensure_day_entry_reuses_existing(client, fake_gac):
    seeded = fake_gac.seed_entry("memory", "2026-10-22", "content")
    entry = client.ensure_day_entry("memory", "2026-10-22")
    assert entry.uid == seeded["uid"]


# ---------------------------------------------------------------------------
# Profile store
# ---------------------------------------------------------------------------


def test_read_target_returns_content(client):
    out = client.read_target("profile")
    assert out is not None
    assert out.target.value == "profile"
    assert "Original persona text." in out.content


def test_read_target_returns_none_when_missing(transport, fake_gac):
    fake_gac.documents["profile"]["content"] = ""
    auth_client = GacClient(
        "http://test-host:8765",
        _auth_for(transport),
        client=httpx.Client(transport=transport),
    )
    assert auth_client.read_target("profile") is None


def test_write_target_snapshots(client, fake_gac):
    out = client.write_target("profile", ProfileWriteIn(content="new persona"))
    assert out.bytes_written == len(b"new persona")
    assert out.snapshot is not None
    assert fake_gac.documents["profile"]["content"] == "new persona"


def test_edit_target_replaces_once(client):
    out = client.edit_target(
        "profile", ProfileEditIn(old_text="Original", new_text="Updated")
    )
    assert out.replacements == 1
    assert "Updated persona text." in client.read_target("profile").content


def test_edit_target_ambiguous_match_raises(client):
    client.write_target("profile", ProfileWriteIn(content="dup dup"))
    with pytest.raises(GacAPIError) as excinfo:
        client.edit_target(
            "profile", ProfileEditIn(old_text="dup", new_text="x")
        )
    assert excinfo.value.status == 400


def test_target_history_lists_snapshots(client):
    client.write_target("profile", ProfileWriteIn(content="one"))
    client.write_target("profile", ProfileWriteIn(content="two"))
    out = client.target_history("profile")
    assert out.total == 2
    assert len(out.rows) == 2


def test_target_history_respects_limit(client):
    client.write_target("profile", ProfileWriteIn(content="one"))
    client.write_target("profile", ProfileWriteIn(content="two"))
    out = client.target_history("profile", limit=1)
    assert len(out.rows) == 1
    assert out.total == 2


def test_restore_target_applies_snapshot(client):
    client.write_target("profile", ProfileWriteIn(content="version one"))
    history = client.target_history("profile")
    version = history.rows[-1].filename
    client.write_target("profile", ProfileWriteIn(content="version two"))
    out = client.restore_target("profile", ProfileRestoreIn(version=version))
    assert out.applied_filename == version
    assert "version one" in client.read_target("profile").content


def test_restore_target_unknown_version_raises(client):
    with pytest.raises(GacAPIError) as excinfo:
        client.restore_target("profile", ProfileRestoreIn(version="nope"))
    assert excinfo.value.status == 400


# ---------------------------------------------------------------------------
# Protocol surface + fallback
# ---------------------------------------------------------------------------


def test_protocol_uses_pinned_route(client, fake_gac):
    out = client.read_target("protocol")
    assert out is not None
    assert out.target.value == "protocol"
    assert fake_gac.requests[-1].url.path == "/protocol"


def test_protocol_falls_back_to_profile_route(transport, fake_gac):
    """When the pinned /protocol router isn't deployed, fall back."""
    fake_gac.protocol_routes = False
    api = GacClient(
        "http://test-host:8765",
        _auth_for(transport),
        client=httpx.Client(transport=transport),
    )
    out = api.read_target("protocol")
    assert out is not None
    paths = [r.url.path for r in fake_gac.requests]
    assert "/protocol" in paths
    assert paths[-1] == "/profile/protocol"


def test_protocol_write_falls_back_to_profile_route(transport, fake_gac):
    fake_gac.protocol_routes = False
    api = GacClient(
        "http://test-host:8765",
        _auth_for(transport),
        client=httpx.Client(transport=transport),
    )
    out = api.write_target("protocol", ProfileWriteIn(content="new protocol"))
    assert out.bytes_written == len(b"new protocol")
    assert fake_gac.documents["protocol"]["content"] == "new protocol"


# ---------------------------------------------------------------------------
# Auth failures
# ---------------------------------------------------------------------------


def test_request_without_tokens_raises_401(transport, tmp_path):
    from my_extensions.gac.auth import AuthClient, TokenStore

    store = TokenStore(tmp_path / "gac-tokens.json")
    auth = AuthClient("http://test-host:8765", store=store)
    api = GacClient("http://test-host:8765", auth, client=httpx.Client(transport=transport))
    with pytest.raises(GacAPIError) as excinfo:
        api.list_journals(type="memory")
    assert excinfo.value.status == 401


def _auth_for(transport):
    """An AuthClient wired to the seeded test tokens."""
    from my_extensions.gac import _cli_helpers as helpers
    from my_extensions.gac.auth import AuthClient, TokenStore

    return AuthClient(
        "http://test-host:8765",
        store=TokenStore(helpers.token_paths(None).tokens_path),
    )
