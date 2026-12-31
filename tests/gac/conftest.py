"""Per-test fixtures for the ``gac`` CLI test suite.

The gac CLI reads auth state from ``<cwd>/.pi/gac-tokens.json`` —
there's no implicit global fallback. The autouse ``seed_tokens``
fixture writes a synthetic but valid tokens file under a per-test tmp
dir and patches the CLI's ``token_paths`` lookup to resolve there.

The HTTP layer is an in-memory :class:`FakeGac` server (see
``fake_backend.py``) behind an ``httpx.MockTransport``. That keeps the
tests offline while still exercising the real request shapes and the
real create / append / upsert semantics.
"""

from __future__ import annotations

import time
from pathlib import Path

import httpx
import pytest

from my_extensions.gac import _cli_helpers as _cli_helpers_mod
from my_extensions.gac import auth as _auth_mod
from my_extensions.gac import cli as _cli_mod
from my_extensions.gac.api.client import GacClient
from my_extensions.gac.auth import AuthClient, StoragePaths, StoredTokens, TokenStore

from .fake_backend import ACCESS_TOKEN, FakeGac, REFRESH_TOKEN


#: The API host the seeded tokens were issued against.
TEST_API_HOST = "http://test-host:8765"

#: The UI host the seeded tokens point at (the GUI base).
TEST_UI_HOST = "http://test-host:3000"


@pytest.fixture(autouse=True)
def seed_tokens(tmp_path, monkeypatch):
    """Seed ``<tmp>/.pi/gac-tokens.json`` and route ``token_paths`` there."""
    pi_dir = tmp_path / ".pi"
    pi_dir.mkdir(parents=True, exist_ok=True)
    tokens = StoredTokens(
        access_token=ACCESS_TOKEN,
        refresh_token=REFRESH_TOKEN,
        token_type="bearer",
        expires_at=time.time() + 3600,
        api_host=TEST_API_HOST,
        ui_host=TEST_UI_HOST,
    )
    store = TokenStore(pi_dir / "gac-tokens.json")
    store.save(tokens)

    fake_paths = StoragePaths(tokens_path=pi_dir / "gac-tokens.json")

    def fake_token_paths(cwd=None):
        # The CLI calls ``token_paths(cwd or Path.cwd())``; we ignore
        # ``cwd`` entirely and return the test-scoped path.
        return fake_paths

    # Every token-file read goes through ``_cli_helpers._token_store``
    # (and therefore through the ``token_paths`` binding in that module),
    # so patching that single binding covers the whole CLI.
    monkeypatch.setattr(_cli_helpers_mod, "token_paths", fake_token_paths)
    monkeypatch.setattr(_auth_mod, "token_paths", fake_token_paths)

    # The local context cache lives at ``<cwd>/.pi/gac-cache/`` and ``cwd``
    # defaults to ``Path.cwd()`` — the repo root when pytest runs from
    # there. Pin the working directory to the same tmp dir so cache
    # entries are per-test and never leak across tests (or onto disk).
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: tmp_path))
    return store


@pytest.fixture
def fake_gac() -> FakeGac:
    """The in-memory backend."""
    return FakeGac()


@pytest.fixture
def transport(fake_gac: FakeGac) -> httpx.MockTransport:
    """Mock transport wired to the fake backend."""
    return httpx.MockTransport(fake_gac.handle)


@pytest.fixture
def client(transport: httpx.MockTransport) -> GacClient:
    """A real :class:`GacClient` wired to the mock transport."""
    shared = httpx.Client(transport=transport, timeout=30.0)
    auth = AuthClient(
        TEST_API_HOST,
        store=TokenStore(_cli_helpers_mod.token_paths(None).tokens_path),
    )
    api = GacClient(TEST_API_HOST, auth, client=shared)
    yield api
    shared.close()


@pytest.fixture
def cli_client(monkeypatch, client: GacClient) -> GacClient:
    """Point the CLI's client factory at the mock-transport client."""
    monkeypatch.setattr(
        _cli_mod, "_resolve_client", lambda cwd=None, host=None: client
    )
    return client
