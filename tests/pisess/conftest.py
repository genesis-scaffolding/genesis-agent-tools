"""Shared fixtures for the pisess tests.

Every test runs against a temporary session store (``PI_SESSIONS_ROOT``),
never against the real ``~/.pi/agent/sessions``.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from my_extensions.pisess.paths import slug_for_path

FIXTURES = Path(__file__).parent / "fixtures"

#: The working directory the fixture sessions were recorded in.
WORKSPACE = "/home/gentran/Documents/my-agent-skills"

BASIC = "2026-10-23T06-52-43-982Z_s-basic01.jsonl"
MULTI = "2026-10-24T01-00-00-000Z_s-multi01.jsonl"
EDITED = "2026-10-24T02-00-00-000Z_s-edit001.jsonl"


@pytest.fixture
def session_root(tmp_path, monkeypatch) -> Path:
    """A temporary session store, wired in through ``PI_SESSIONS_ROOT``."""
    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setenv("PI_SESSIONS_ROOT", str(root))
    return root


@pytest.fixture
def workspace_dir(session_root: Path) -> Path:
    """The session directory of :data:`WORKSPACE` inside the temp store."""
    directory = session_root / slug_for_path(WORKSPACE)
    directory.mkdir()
    return directory


@pytest.fixture
def install_fixture(workspace_dir: Path):
    """Copy a fixture session file into the temp workspace directory."""

    def _install(name: str) -> Path:
        source = FIXTURES / name
        target = workspace_dir / name
        shutil.copy2(source, target)
        return target

    return _install


@pytest.fixture
def installed(install_fixture) -> dict:
    """Install every fixture session into the temp workspace directory."""
    return {
        "basic": install_fixture(BASIC),
        "multi": install_fixture(MULTI),
        "edited": install_fixture(EDITED),
    }
