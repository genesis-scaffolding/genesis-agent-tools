"""Tests for :mod:`my_extensions.utils.pi_paths` — the shared
walk-up + pi-home resolution behind the genesis/gac/gmail CLIs."""

from __future__ import annotations

from pathlib import Path

import pytest

from my_extensions.utils.pi_paths import (
    PI_DIR_NAME,
    PI_HOME_ENV_VAR,
    pi_cache_root,
    pi_home_dir,
    resolve_pi_dir,
)


@pytest.fixture(autouse=True)
def _no_env_override(monkeypatch):
    """Keep the real environment out of these tests."""
    monkeypatch.delenv(PI_HOME_ENV_VAR, raising=False)


def _seed(root: Path, filename: str, *parts: str) -> Path:
    """Create ``<root>/<parts>/.pi/<filename>`` and return it."""
    pi_dir = root.joinpath(*parts, PI_DIR_NAME)
    pi_dir.mkdir(parents=True, exist_ok=True)
    target = pi_dir / filename
    target.write_text("{}")
    return target


# ---------------------------------------------------------------------------
# pi_home_dir
# ---------------------------------------------------------------------------


def test_pi_home_dir_defaults_to_home_dot_pi_agent(tmp_path):
    assert pi_home_dir(home=tmp_path) == tmp_path / ".pi" / "agent"


def test_pi_home_dir_env_var_wins_over_home(tmp_path, monkeypatch):
    monkeypatch.setenv(PI_HOME_ENV_VAR, str(tmp_path / "custom-pi"))
    assert pi_home_dir(home=tmp_path / "ignored") == tmp_path / "custom-pi"


def test_pi_home_dir_empty_env_var_is_unset(tmp_path, monkeypatch):
    monkeypatch.setenv(PI_HOME_ENV_VAR, "   ")
    assert pi_home_dir(home=tmp_path) == tmp_path / ".pi" / "agent"


# ---------------------------------------------------------------------------
# resolve_pi_dir — walk-up
# ---------------------------------------------------------------------------


def test_walk_up_finds_ancestor_file(tmp_path):
    _seed(tmp_path, "genesis-tokens.json")
    nested = tmp_path / "a" / "b" / "c"
    nested.mkdir(parents=True)
    assert resolve_pi_dir(nested, "genesis-tokens.json", home=tmp_path / "home") == (
        tmp_path / PI_DIR_NAME
    )


def test_nearest_ancestor_wins(tmp_path):
    _seed(tmp_path, "gac-tokens.json")
    _seed(tmp_path, "gac-tokens.json", "inner")
    nested = tmp_path / "inner" / "deeper"
    nested.mkdir(parents=True)
    assert resolve_pi_dir(nested, "gac-tokens.json", home=tmp_path / "home") == (
        tmp_path / "inner" / PI_DIR_NAME
    )


def test_start_itself_counts(tmp_path):
    _seed(tmp_path, "gmail-tokens.json")
    assert resolve_pi_dir(tmp_path, "gmail-tokens.json", home=tmp_path / "home") == (
        tmp_path / PI_DIR_NAME
    )


def test_no_file_anywhere_falls_back_to_home(tmp_path):
    home = tmp_path / "home"
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert resolve_pi_dir(nested, "genesis-tokens.json", home=home) == (
        home / PI_DIR_NAME / "agent"
    )


def test_any_of_several_filenames_anchors(tmp_path):
    """Pair anchoring: a config-only ancestor wins for the pair."""
    _seed(tmp_path, "gmail-config.json")
    nested = tmp_path / "sub"
    nested.mkdir()
    assert resolve_pi_dir(
        nested, "gmail-config.json", "gmail-tokens.json", home=tmp_path / "home"
    ) == tmp_path / PI_DIR_NAME


def test_unrelated_file_does_not_anchor(tmp_path):
    _seed(tmp_path, "someone-elses-tokens.json")
    nested = tmp_path / "sub"
    nested.mkdir()
    home = tmp_path / "home"
    assert resolve_pi_dir(nested, "genesis-tokens.json", home=home) == (
        home / PI_DIR_NAME / "agent"
    )


def test_relative_start_is_resolved_against_process_cwd(tmp_path, monkeypatch):
    _seed(tmp_path, "genesis-tokens.json")
    monkeypatch.chdir(tmp_path)
    assert resolve_pi_dir(".", "genesis-tokens.json", home=tmp_path / "home") == (
        tmp_path / PI_DIR_NAME
    )


# ---------------------------------------------------------------------------
# pi_cache_root
# ---------------------------------------------------------------------------


def test_pi_cache_root_workspace_token(tmp_path):
    token = tmp_path / "proj" / ".pi" / "genesis-tokens.json"
    assert pi_cache_root(token) == tmp_path / "proj"


def test_pi_cache_root_pi_home_token(tmp_path):
    # The first ``.pi`` component is ``~/.pi`` — the cache root is the
    # home directory, so the cache lands at ``~/.pi/<name>/``.
    token = tmp_path / ".pi" / "agent" / "genesis-tokens.json"
    assert pi_cache_root(token) == tmp_path


def test_pi_cache_root_custom_pi_home(tmp_path):
    token = tmp_path / "custom" / "genesis-tokens.json"
    assert pi_cache_root(token) == tmp_path / "custom"