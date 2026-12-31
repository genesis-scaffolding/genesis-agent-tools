"""Per-test fixtures for the gmail test suite.

The implicit (no ``--cwd``) storage resolution walks up from the
process cwd and falls back to the pi home. Without isolation, a
developer machine with a real ``~/.pi/agent/gmail-tokens.json`` would
leak into tests that expect "not configured" — the feature working
as designed, but the test's premise broken. Point
``PI_CODING_AGENT_DIR`` at a fresh per-test directory so the pi home
is empty unless a test seeds it.
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolated_pi_home(tmp_path, monkeypatch):
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi-home"))