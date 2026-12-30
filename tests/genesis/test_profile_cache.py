"""CLI-level tests for the ``genesis profile`` local context cache.

Mirrors ``tests/gac/test_cli_cache.py``: the cache module itself is unit
-tested in ``tests/test_context_cache.py``; what matters here is the CLI
wiring — which keys are used, that a warm read makes no client call at
all, that a failing fetch fails the command instead of serving stale
content, and that every mutating verb drops the entry it changed.

The client is a hand-rolled stub (``FakeProfileClient``) wired in place
of ``_resolve_client``, so "did this command talk to the backend?" is
answered by inspecting ``fake.calls``.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

from my_extensions.genesis import _cli_helpers as _cli_helpers_mod
from my_extensions.genesis.api.client import GenesisAPIError
from my_extensions.genesis.models import (
    ProfileContentOut,
    ProfileEditIn,
    ProfileListOut,
    ProfileRestoreIn,
    ProfileRestoreOut,
    ProfileRow,
    ProfileWriteIn,
    ProfileWriteOut,
)
from my_extensions.genesis.profile import cli as profile_mod


runner = CliRunner()

CACHE_DIR = _cli_helpers_mod.CACHE_DIR
TEST_HOST = "http://test-host:8765"


# ---------------------------------------------------------------------------
# Stub client
# ---------------------------------------------------------------------------


class FakeProfileClient:
    """Records every call so tests can assert "no network" precisely."""

    def __init__(self, documents: dict[str, str]) -> None:
        self.documents = dict(documents)
        self.calls: list[tuple[str, str]] = []
        self.read_error: GenesisAPIError | None = None

    def read_profile(self, target: str):
        self.calls.append(("read", target))
        if self.read_error is not None:
            raise self.read_error
        content = self.documents.get(target)
        if content is None:
            return None
        return ProfileContentOut(
            target=target, path=f"/srv/{target}.md", content=content
        )

    def write_profile(self, target: str, body: ProfileWriteIn):
        self.calls.append(("write", target))
        self.documents[target] = body.content
        return ProfileWriteOut(
            target=target,
            path=f"/srv/{target}.md",
            bytes_written=len(body.content),
            replacements=0,
            snapshot="2026-10-22T000000000Z.md",
        )

    def edit_profile(self, target: str, body: ProfileEditIn):
        self.calls.append(("edit", target))
        self.documents[target] = (
            self.documents[target].replace(body.old_text, body.new_text, 1)
        )
        return ProfileWriteOut(
            target=target,
            path=f"/srv/{target}.md",
            bytes_written=len(self.documents[target]),
            replacements=1,
            snapshot="2026-10-22T000000000Z.md",
        )

    def restore_profile(self, target: str, body: ProfileRestoreIn):
        self.calls.append(("restore", target))
        return ProfileRestoreOut(
            target=target,
            applied_filename=body.version,
            applied_size=1,
            pre_restore_snapshot="2026-10-21T000000000Z.md",
        )

    def list_profiles(self):
        self.calls.append(("list", ""))
        return ProfileListOut(
            rows=[
                ProfileRow(
                    target=t,
                    path=f"/srv/{t}.md",
                    exists=t in self.documents,
                    bytes=len(self.documents.get(t, "")),
                )
                for t in ("profile", "life_story")
            ],
            profile_root="/srv",
        )


@pytest.fixture
def fake(monkeypatch):
    """Stub client with both targets present, wired into the profile sub-app."""
    client = FakeProfileClient(
        {"profile": "# Profile\n\nHello.", "life_story": "# Life story\n\nOnce."}
    )
    monkeypatch.setattr(
        profile_mod, "_resolve_client", lambda cwd, host: client
    )
    return client


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def cache_file(tmp_path, key: str):
    return tmp_path / ".pi" / CACHE_DIR / f"{key}.json"


def age_cache_file(tmp_path, key: str, *, hours: int) -> None:
    """Backdate an existing cache entry so the next read sees it as expired."""
    path = cache_file(tmp_path, key)
    data = json.loads(path.read_text())
    data["fetched_at"] = (
        datetime.now(timezone.utc) - timedelta(hours=hours)
    ).isoformat()
    path.write_text(json.dumps(data))


# ---------------------------------------------------------------------------
# read
# ---------------------------------------------------------------------------


def test_first_read_fetches_and_caches(fake, tmp_path):
    result = runner.invoke(
        profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert "# Profile" in result.output
    payload = json.loads(cache_file(tmp_path, "profile").read_text())
    assert payload["host"] == TEST_HOST
    assert "# Profile" in payload["content"]


def test_warm_read_makes_no_client_call(fake, tmp_path):
    runner.invoke(profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)])
    fake.calls.clear()

    result = runner.invoke(
        profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert fake.calls == []  # zero network
    assert "# Profile" in result.output


def test_warm_read_renders_identically_to_a_cold_read(fake, tmp_path):
    cold = runner.invoke(
        profile_mod.app, ["read", "profile", "--json", "--cwd", str(tmp_path)]
    )
    warm = runner.invoke(
        profile_mod.app, ["read", "profile", "--json", "--cwd", str(tmp_path)]
    )

    assert cold.exit_code == 0 and warm.exit_code == 0
    assert cold.output == warm.output


def test_each_target_has_its_own_cache_file(fake, tmp_path):
    runner.invoke(profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)])
    runner.invoke(profile_mod.app, ["read", "life_story", "--cwd", str(tmp_path)])

    assert cache_file(tmp_path, "profile").is_file()
    assert cache_file(tmp_path, "life_story").is_file()


def test_expired_read_refetches_and_updates_the_cache(fake, tmp_path):
    runner.invoke(profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)])
    age_cache_file(tmp_path, "profile", hours=48)
    fake.documents["profile"] = "# Profile\n\nEdited elsewhere."
    fake.calls.clear()

    result = runner.invoke(
        profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert "Edited elsewhere." in result.output
    assert fake.calls == [("read", "profile")]
    assert "Edited elsewhere." in json.loads(
        cache_file(tmp_path, "profile").read_text()
    )["content"]


def test_expired_read_with_a_dead_backend_fails_instead_of_serving_stale(
    fake, tmp_path
):
    """The no-stale-fallback rule, end to end."""
    runner.invoke(profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)])
    age_cache_file(tmp_path, "profile", hours=48)
    fake.read_error = GenesisAPIError(503, {"detail": "gateway down"}, "down")

    result = runner.invoke(
        profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 1
    assert "gateway down" in result.output
    assert "Hello." not in result.output


def test_fresh_flag_bypasses_a_warm_cache(fake, tmp_path):
    runner.invoke(profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)])
    fake.documents["profile"] = "# Profile\n\nMoved on."
    fake.calls.clear()

    result = runner.invoke(
        profile_mod.app,
        ["read", "profile", "--fresh", "--cwd", str(tmp_path)],
    )

    assert result.exit_code == 0, result.output
    assert "Moved on." in result.output
    assert fake.calls == [("read", "profile")]
    assert "Moved on." in json.loads(
        cache_file(tmp_path, "profile").read_text()
    )["content"]


def test_fresh_flag_is_documented(fake, tmp_path):
    result = runner.invoke(profile_mod.app, ["read", "--help"])
    assert "--fresh" in result.output
    assert "Bypass the local context cache" in result.output


def test_a_missing_target_is_not_cached(fake, tmp_path):
    del fake.documents["life_story"]

    result = runner.invoke(
        profile_mod.app, ["read", "life_story", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 1
    assert "No life_story" in result.output
    assert not cache_file(tmp_path, "life_story").exists()


def test_an_unparseable_cache_entry_is_dropped_and_refetched(fake, tmp_path):
    """A payload left by a different CLI version must not poison every read."""
    path = cache_file(tmp_path, "profile")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "host": TEST_HOST,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "content": json.dumps({"target": "profile"}),  # no path/content fields
    }))
    fake.calls.clear()

    result = runner.invoke(
        profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert "# Profile" in result.output
    assert fake.calls == [("read", "profile")]
    assert "# Profile" in json.loads(path.read_text())["content"]


def test_a_missing_token_file_bypasses_the_cache(fake, tmp_path):
    """No token file → no way to tell whose content the cache holds."""
    runner.invoke(profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)])
    assert cache_file(tmp_path, "profile").is_file()
    (tmp_path / ".pi" / "genesis-tokens.json").unlink()
    fake.calls.clear()

    result = runner.invoke(
        profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)]
    )

    assert fake.calls == [("read", "profile")]
    assert "# Profile" in result.output


# ---------------------------------------------------------------------------
# mutations invalidate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        ["write", "--content", "brand new"],
        ["edit", "--old", "Hello.", "--new", "Goodbye."],
        ["restore", "--version", "2026-10-21T000000000Z"],
    ],
)
def test_mutations_drop_the_target_cache(fake, tmp_path, args):
    runner.invoke(profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)])
    assert cache_file(tmp_path, "profile").is_file()

    result = runner.invoke(
        profile_mod.app, [*args, "profile", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert not cache_file(tmp_path, "profile").exists()


def test_a_mutation_only_touches_its_own_target(fake, tmp_path):
    runner.invoke(profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)])
    runner.invoke(profile_mod.app, ["read", "life_story", "--cwd", str(tmp_path)])

    runner.invoke(
        profile_mod.app,
        ["write", "profile", "--content", "brand new", "--cwd", str(tmp_path)],
    )

    assert not cache_file(tmp_path, "profile").exists()
    assert cache_file(tmp_path, "life_story").is_file()


def test_the_next_read_sees_the_write(fake, tmp_path):
    """Invalidation is not just hygiene: the next read must see the change."""
    runner.invoke(profile_mod.app, ["read", "profile", "--cwd", str(tmp_path)])
    runner.invoke(
        profile_mod.app,
        ["write", "profile", "--content", "brand new", "--cwd", str(tmp_path)],
    )

    result = runner.invoke(
        profile_mod.app, ["read", "profile", "--json", "--cwd", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["content"] == "brand new"


# ---------------------------------------------------------------------------
# list is the reachability probe — never cached
# ---------------------------------------------------------------------------


def test_list_is_never_cached(fake, tmp_path):
    runner.invoke(profile_mod.app, ["list", "--json", "--cwd", str(tmp_path)])
    fake.calls.clear()

    result = runner.invoke(profile_mod.app, ["list", "--json", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert fake.calls == [("list", "")]
    assert not (tmp_path / ".pi" / CACHE_DIR).exists()