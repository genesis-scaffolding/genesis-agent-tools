"""CLI-level tests for the ``gac`` local context cache.

The cache itself is unit-tested in ``tests/test_context_cache.py``. What
these tests pin down is the *CLI wiring*: which commands read through the
cache, which keys they use, that a warm read makes no HTTP request at all,
that a failing fetch fails the command instead of serving yesterday's
persona, and that every mutating verb drops the entry it invalidated.

The client is stubbed by the ``cli_client`` fixture (a real
:class:`GacClient` on an ``httpx.MockTransport``), so ``fake_gac.requests``
is the record of "did this command touch the network".
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

from my_extensions.gac import _cli_helpers as _cli_helpers_mod
from my_extensions.gac.api.client import GacAPIError
from my_extensions.gac.cli import app


runner = CliRunner()

CACHE_DIR = _cli_helpers_mod.CACHE_DIR
TEST_HOST = "http://test-host:8765"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def cache_file(tmp_path, key: str):
    return tmp_path / ".pi" / CACHE_DIR / f"{key}.json"


def cached_content(tmp_path, key: str) -> str:
    return json.loads(cache_file(tmp_path, key).read_text())["content"]


def age_cache_file(tmp_path, key: str, *, hours: int) -> None:
    """Backdate an existing cache entry so the next read sees it as expired."""
    path = cache_file(tmp_path, key)
    data = json.loads(path.read_text())
    when = datetime.now(timezone.utc) - timedelta(hours=hours)
    data["fetched_at"] = when.isoformat()
    path.write_text(json.dumps(data))


def requests_since(fake_gac, mark: int) -> list:
    return fake_gac.requests[mark:]


@pytest.fixture
def break_reads(monkeypatch):
    """Return a callable that makes every document read fail like a dead backend."""

    def _break():
        def _boom(self, target):
            raise GacAPIError(503, {"detail": "service unavailable"}, "down")

        monkeypatch.setattr(
            "my_extensions.gac.api.client.GacClient.read_target", _boom
        )

    return _break


# ---------------------------------------------------------------------------
# persona / protocol
# ---------------------------------------------------------------------------


def test_persona_read_fetches_on_the_first_call_and_caches_it(
    cli_client, fake_gac, tmp_path
):
    result = runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert "Original persona text." in result.output
    payload = json.loads(cache_file(tmp_path, "persona").read_text())
    assert payload["host"] == TEST_HOST
    assert "Original persona text." in payload["content"]


def test_warm_persona_read_makes_no_request(cli_client, fake_gac, tmp_path):
    runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])
    mark = len(fake_gac.requests)

    result = runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert requests_since(fake_gac, mark) == []  # zero network
    assert "Original persona text." in result.output


def test_warm_read_renders_identically_to_a_cold_read(
    cli_client, fake_gac, tmp_path
):
    cold = runner.invoke(app, ["persona", "read", "--json", "--cwd", str(tmp_path)])
    warm = runner.invoke(app, ["persona", "read", "--json", "--cwd", str(tmp_path)])

    assert cold.exit_code == 0 and warm.exit_code == 0
    assert cold.output == warm.output


def test_protocol_uses_its_own_cache_key(cli_client, fake_gac, tmp_path):
    runner.invoke(app, ["protocol", "read", "--cwd", str(tmp_path)])

    assert cache_file(tmp_path, "protocol").is_file()
    assert not cache_file(tmp_path, "persona").exists()


def test_expired_read_refetches_and_updates_the_cache(
    cli_client, fake_gac, tmp_path
):
    runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])
    age_cache_file(tmp_path, "persona", hours=48)
    fake_gac.documents["profile"]["content"] = "# Persona\n\nEdited elsewhere.\n"
    mark = len(fake_gac.requests)

    result = runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert "Edited elsewhere." in result.output
    assert len(requests_since(fake_gac, mark)) == 1
    assert "Edited elsewhere." in cached_content(tmp_path, "persona")


def test_expired_read_with_a_dead_backend_fails_instead_of_serving_stale_content(
    cli_client, fake_gac, tmp_path, break_reads
):
    """The no-stale-fallback rule, end to end.

    The backend being down is the signal the caller needs. Serving
    yesterday's persona would hide it behind a healthy-looking prompt and
    silently invalidate the prefix cache on the next real outage.
    """
    runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])
    age_cache_file(tmp_path, "persona", hours=48)
    break_reads()

    result = runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])

    assert result.exit_code == 1
    assert "service unavailable" in result.output
    assert "Original persona text." not in result.output


def test_fresh_flag_bypasses_a_warm_cache(cli_client, fake_gac, tmp_path):
    runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])
    fake_gac.documents["profile"]["content"] = "# Persona\n\nMoved on.\n"
    mark = len(fake_gac.requests)

    result = runner.invoke(
        app, ["persona", "read", "--fresh", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert "Moved on." in result.output
    assert len(requests_since(fake_gac, mark)) == 1
    # ... and the fresh answer is what the cache holds now.
    assert "Moved on." in cached_content(tmp_path, "persona")


def test_fresh_flag_is_documented(cli_client, tmp_path):
    result = runner.invoke(app, ["persona", "read", "--help"])
    assert "--fresh" in result.output
    assert "Bypass the local context cache" in result.output


def test_a_missing_document_is_not_cached(cli_client, fake_gac, tmp_path):
    fake_gac.documents["profile"]["content"] = ""

    result = runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])

    assert result.exit_code == 1
    assert not cache_file(tmp_path, "persona").exists()


def test_an_unparseable_cache_entry_is_dropped_and_refetched(
    cli_client, fake_gac, tmp_path
):
    """A payload left by a different CLI version must not poison every read.

    Without the recovery path this raises on every read, forever, with no
    way out but deleting the file by hand.
    """
    path = cache_file(tmp_path, "persona")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "host": TEST_HOST,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "content": json.dumps({"target": "profile"}),  # no path/content fields
    }))
    mark = len(fake_gac.requests)

    result = runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert "Original persona text." in result.output
    assert len(requests_since(fake_gac, mark)) == 1
    assert "Original persona text." in json.loads(path.read_text())["content"]


# ---------------------------------------------------------------------------
# persona / protocol mutations invalidate
# ---------------------------------------------------------------------------


def test_persona_write_drops_the_cached_document(cli_client, fake_gac, tmp_path):
    runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])
    assert cache_file(tmp_path, "persona").is_file()

    result = runner.invoke(
        app, ["persona", "write", "--content", "brand new", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert not cache_file(tmp_path, "persona").exists()


def test_persona_edit_drops_the_cached_document(cli_client, fake_gac, tmp_path):
    runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])

    result = runner.invoke(
        app,
        ["persona", "edit", "--old", "Original", "--new", "Updated",
         "--cwd", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    assert not cache_file(tmp_path, "persona").exists()


def test_persona_restore_drops_the_cached_document(cli_client, fake_gac, tmp_path):
    runner.invoke(
        app, ["persona", "write", "--content", "version one", "--cwd", str(tmp_path)]
    )
    history = runner.invoke(app, ["persona", "history", "--json", "--cwd", str(tmp_path)])
    version = json.loads(history.output)["rows"][-1]["filename"]
    runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])
    assert cache_file(tmp_path, "persona").is_file()

    result = runner.invoke(
        app, ["persona", "restore", "--version", version, "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert not cache_file(tmp_path, "persona").exists()


def test_a_failed_write_leaves_the_cache_alone(cli_client, fake_gac, tmp_path):
    """A mutation that didn't happen must not invalidate anything."""
    runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])

    result = runner.invoke(
        app,
        ["persona", "edit", "--old", "not there", "--new", "x",
         "--cwd", str(tmp_path)],
    )

    assert result.exit_code == 1
    assert cache_file(tmp_path, "persona").is_file()


def test_protocol_write_leaves_the_persona_cache_alone(
    cli_client, fake_gac, tmp_path
):
    runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])

    runner.invoke(
        app, ["protocol", "write", "--content", "new", "--cwd", str(tmp_path)]
    )

    assert cache_file(tmp_path, "persona").is_file()
    assert not cache_file(tmp_path, "protocol").exists()


# ---------------------------------------------------------------------------
# memory (cached) / handover (not cached)
# ---------------------------------------------------------------------------


def test_memory_read_caches_per_day(cli_client, fake_gac, tmp_path):
    fake_gac.seed_entry("memory", "2026-10-21", "what happened")
    fake_gac.seed_entry("memory", "2026-10-22", "today so far")

    runner.invoke(app, ["memory", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)])

    assert cache_file(tmp_path, "memory-2026-10-21").is_file()
    assert not cache_file(tmp_path, "memory-2026-10-22").exists()


def test_warm_memory_read_makes_no_request(cli_client, fake_gac, tmp_path):
    fake_gac.seed_entry("memory", "2026-10-21", "what happened")
    runner.invoke(app, ["memory", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)])
    mark = len(fake_gac.requests)

    result = runner.invoke(
        app, ["memory", "read", "--date", "2026-10-21", "--json", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert requests_since(fake_gac, mark) == []
    assert json.loads(result.output)["content"] == "what happened"


def test_handover_read_is_not_cached(cli_client, fake_gac, tmp_path):
    fake_gac.seed_entry("daily-handover", "2026-10-21", "did stuff")

    result = runner.invoke(
        app, ["handover", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert list((tmp_path / ".pi" / CACHE_DIR).glob("handover*")) == []


def test_handover_mutations_do_not_create_cache_entries(
    cli_client, fake_gac, tmp_path
):
    result = runner.invoke(
        app, ["handover", "append", "a note", "--date", "2026-10-21",
              "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert not (tmp_path / ".pi" / CACHE_DIR).exists()


@pytest.mark.parametrize(
    "args",
    [
        ["memory", "append", "note"],
        ["memory", "edit", "--old", "a", "--new", "b"],
        ["memory", "overwrite", "--content", "x"],
        ["memory", "delete"],
    ],
)
def test_memory_mutations_drop_the_day_cache(
    cli_client, fake_gac, tmp_path, args
):
    fake_gac.seed_entry("memory", "2026-10-21", "a line")
    runner.invoke(app, ["memory", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)])
    assert cache_file(tmp_path, "memory-2026-10-21").is_file()

    result = runner.invoke(
        app, [*args, "--date", "2026-10-21", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert not cache_file(tmp_path, "memory-2026-10-21").exists()


def test_memory_mutation_only_touches_its_own_day(cli_client, fake_gac, tmp_path):
    fake_gac.seed_entry("memory", "2026-10-21", "yesterday")
    fake_gac.seed_entry("memory", "2026-10-22", "today")
    runner.invoke(app, ["memory", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)])
    runner.invoke(app, ["memory", "read", "--date", "2026-10-22", "--cwd", str(tmp_path)])

    runner.invoke(
        app, ["memory", "append", "more", "--date", "2026-10-21",
              "--cwd", str(tmp_path)]
    )

    assert not cache_file(tmp_path, "memory-2026-10-21").exists()
    assert cache_file(tmp_path, "memory-2026-10-22").is_file()


def test_memory_append_is_reflected_by_the_next_read(
    cli_client, fake_gac, tmp_path
):
    """Invalidation is not just hygiene: the next read must see the append."""
    fake_gac.seed_entry("memory", "2026-10-21", "first")
    runner.invoke(app, ["memory", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)])
    runner.invoke(
        app, ["memory", "append", "second", "--date", "2026-10-21",
              "--cwd", str(tmp_path)]
    )

    result = runner.invoke(
        app, ["memory", "read", "--date", "2026-10-21", "--json", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert "second" in json.loads(result.output)["content"]


# ---------------------------------------------------------------------------
# synthesis
# ---------------------------------------------------------------------------


def test_synthesis_read_caches_under_its_own_prefix(cli_client, fake_gac, tmp_path):
    fake_gac.seed_entry("memory-synthesis", "2026-10-21", "the story")

    runner.invoke(
        app, ["synthesis", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)]
    )

    assert cache_file(tmp_path, "synthesis-2026-10-21").is_file()


def test_warm_synthesis_read_makes_no_request(cli_client, fake_gac, tmp_path):
    fake_gac.seed_entry("memory-synthesis", "2026-10-21", "the story")
    runner.invoke(
        app, ["synthesis", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)]
    )
    mark = len(fake_gac.requests)

    result = runner.invoke(
        app, ["synthesis", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert requests_since(fake_gac, mark) == []
    assert "the story" in result.output


def test_synthesis_fresh_bypasses_the_cache(cli_client, fake_gac, tmp_path):
    fake_gac.seed_entry("memory-synthesis", "2026-10-21", "the story")
    runner.invoke(
        app, ["synthesis", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)]
    )
    mark = len(fake_gac.requests)

    result = runner.invoke(
        app,
        ["synthesis", "read", "--date", "2026-10-21", "--fresh",
         "--cwd", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    assert len(requests_since(fake_gac, mark)) == 1


def test_synthesis_write_drops_the_day_cache(cli_client, fake_gac, tmp_path):
    fake_gac.seed_entry("memory-synthesis", "2026-10-21", "the story")
    runner.invoke(
        app, ["synthesis", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)]
    )
    assert cache_file(tmp_path, "synthesis-2026-10-21").is_file()

    result = runner.invoke(
        app,
        ["synthesis", "write", "--date", "2026-10-21", "--content", "new story",
         "--cwd", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    assert not cache_file(tmp_path, "synthesis-2026-10-21").exists()


def test_synthesis_delete_drops_the_day_cache(cli_client, fake_gac, tmp_path):
    fake_gac.seed_entry("memory-synthesis", "2026-10-21", "the story")
    runner.invoke(
        app, ["synthesis", "read", "--date", "2026-10-21", "--cwd", str(tmp_path)]
    )

    result = runner.invoke(
        app, ["synthesis", "delete", "--date", "2026-10-21", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert not cache_file(tmp_path, "synthesis-2026-10-21").exists()


# ---------------------------------------------------------------------------
# Reachability probes stay uncached
# ---------------------------------------------------------------------------


def test_memory_list_is_never_cached(cli_client, fake_gac, tmp_path):
    """``memory list`` is the extension's reachability probe.

    A cached answer would report "up" on a dead backend, so it stays a
    real network call like the document reads' cold path.
    """
    runner.invoke(app, ["memory", "list", "--cwd", str(tmp_path)])
    mark = len(fake_gac.requests)

    result = runner.invoke(app, ["memory", "list", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert len(requests_since(fake_gac, mark)) == 1
    assert not (tmp_path / ".pi" / CACHE_DIR).exists() or not list(
        (tmp_path / ".pi" / CACHE_DIR).glob("*list*")
    )


# ---------------------------------------------------------------------------
# Host binding
# ---------------------------------------------------------------------------


def test_a_missing_token_file_bypasses_the_cache(cli_client, fake_gac, tmp_path):
    """No token file → no way to tell whose content the cache holds."""
    runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])
    assert cache_file(tmp_path, "persona").is_file()
    (tmp_path / ".pi" / "gac-tokens.json").unlink()

    result = runner.invoke(app, ["persona", "read", "--cwd", str(tmp_path)])

    # The entry exists but cannot be bound to a host, so it is bypassed and
    # the read goes to the backend — which now rejects the call rather
    # than the CLI quietly serving the cached persona.
    assert result.exit_code == 1
    assert "Not authenticated" in result.output
    assert "Original persona text." not in result.output