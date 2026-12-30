"""Per-test fixtures for the genesis CLI test suite.

The genesis CLI reads auth state from ``<cwd>/.pi/genesis-tokens.json``
— there's no implicit global fallback (multi-user workspaces need
isolated auth, and silently picking up a stale global file would
break that). Test invocations that don't seed this file would error
with "Not authenticated" before any mocked client method fires.

The autouse ``seed_tokens`` fixture writes a synthetic but valid
tokens file under a per-test tmp dir and patches the CLI's
``token_paths`` lookup to resolve there. The token file carries a
non-expired expiry and the two known test hosts so the rest of the CLI
flow (``_resolve_api_host`` → ``_resolve_client`` → ``GenesisClient``)
can proceed without prompting or hitting the network.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from my_extensions.genesis import _cli_helpers as _cli_helpers_mod
from my_extensions.genesis import auth as _auth_mod
from my_extensions.genesis.auth import StoragePaths, StoredTokens, TokenStore


#: The API host the seeded tokens were issued against.
TEST_API_HOST = "http://test-host:8765"

#: The UI host the seeded tokens point at (the GUI base).
TEST_UI_HOST = "http://test-host:3000"


@pytest.fixture(autouse=True)
def seed_tokens(tmp_path, monkeypatch):
    """Seed ``<tmp>/.pi/genesis-tokens.json`` and route ``token_paths`` there.

    The fixture is autouse so every test in this directory gets a
    working auth state without having to remember to set it up. Tests
    that need *no* auth (e.g. negative-path tests for missing tokens)
    should explicitly clear the seeded file in their own setup.
    """
    pi_dir = tmp_path / ".pi"
    pi_dir.mkdir(parents=True, exist_ok=True)
    tokens = StoredTokens(
        access_token="fake-access",
        refresh_token="fake-refresh",
        token_type="bearer",
        expires_at=time.time() + 3600,
        api_host=TEST_API_HOST,
        ui_host=TEST_UI_HOST,
    )
    store = TokenStore(pi_dir / "genesis-tokens.json")
    store.save(tokens)

    fake_paths = StoragePaths(tokens_path=pi_dir / "genesis-tokens.json")

    def fake_token_paths(cwd=None):
        # The CLI calls ``token_paths(cwd or Path.cwd())``; we ignore
        # ``cwd`` entirely and return the test-scoped path.
        return fake_paths

    # Patch where the CLI looks it up. Every token-file read goes
    # through ``_cli_helpers._token_store`` (and therefore through the
    # ``token_paths`` binding in that module), so patching the single
    # binding here covers the root commands, the command modules and
    # the profile / recurrences sub-apps alike.
    monkeypatch.setattr(_cli_helpers_mod, "token_paths", fake_token_paths)

    # ``genesis profile read`` serves from ``<cwd>/.pi/genesis-cache/``
    # and ``cwd`` defaults to ``Path.cwd()`` (the repo root under pytest).
    # Pin it to the test's tmp dir so cached documents stay per-test.
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: tmp_path))
    return store
