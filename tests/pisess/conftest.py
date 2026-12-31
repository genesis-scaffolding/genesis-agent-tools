"""Shared fixtures for the pisess tests.

Every test runs against a temporary session store (``PI_SESSIONS_ROOT``),
never against the real ``~/.pi/agent/sessions``, and against a real
temporary working directory (``workspace``), never a hardcoded path.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from my_extensions.pisess.paths import slug_for_path

FIXTURES = Path(__file__).parent / "fixtures"

BASIC = "2026-10-23T06-52-43-982Z_s-basic01.jsonl"
MULTI = "2026-10-24T01-00-00-000Z_s-multi01.jsonl"
EDITED = "2026-10-24T02-00-00-000Z_s-edit001.jsonl"

#: Matches the ``"cwd": "..."`` entry of a session header line.
_CWD_ENTRY = re.compile(r'"cwd"\s*:\s*"[^"]*"')


@pytest.fixture
def session_root(tmp_path, monkeypatch) -> Path:
    """A temporary session store, wired in through ``PI_SESSIONS_ROOT``."""
    root = tmp_path / "sessions"
    root.mkdir()
    monkeypatch.setenv("PI_SESSIONS_ROOT", str(root))
    return root


@pytest.fixture
def workspace(tmp_path) -> Path:
    """A real, empty working directory the fixture sessions belong to."""
    directory = tmp_path / "workspace"
    directory.mkdir()
    return directory


@pytest.fixture
def workspace_dir(session_root: Path, workspace: Path) -> Path:
    """The session directory of ``workspace`` inside the temp store."""
    directory = session_root / slug_for_path(workspace)
    directory.mkdir()
    return directory


@pytest.fixture
def install_fixture(workspace_dir: Path, workspace: Path):
    """Copy a fixture session file into the temp workspace directory.

    The fixture's session header names the directory the session was
    recorded in; rewrite its ``cwd`` to the real ``workspace`` so the
    installed file matches where the test chdirs. Everything else —
    the rest of the header line and every following line — is kept
    byte-identical.
    """

    def _install(name: str) -> Path:
        source = FIXTURES / name
        target = workspace_dir / name
        first, sep, rest = source.read_bytes().partition(b"\n")
        header = _CWD_ENTRY.sub(
            f'"cwd": {json.dumps(str(workspace))}', first.decode("utf-8"), count=1
        )
        target.write_bytes(header.encode("utf-8") + sep + rest)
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