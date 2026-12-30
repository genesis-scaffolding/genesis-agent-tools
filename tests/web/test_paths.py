"""Tests for web path resolution."""
from __future__ import annotations

import os

from my_extensions.web.paths import ensure_web_dirs_in_memory, resolve_web_paths

from .conftest import FakeFs


def test_paths_resolve_xdg_global_config() -> None:
    paths = resolve_web_paths(
        "/workspace",
        homedir="/home/tester",
        xdg_config_home="/xdg/custom",
    )
    assert paths.global_config_path.as_posix() == "/xdg/custom/my-extensions/web.json"
    assert paths.project_config_path.as_posix() == "/workspace/.pi/web-config.json"


def test_paths_workspace_config_is_always_local() -> None:
    paths = resolve_web_paths("/workspace", homedir="/home/tester")
    assert paths.project_config_path.as_posix() == "/workspace/.pi/web-config.json"
    assert paths.audit_path.as_posix() == "/workspace/.pi/web.log"
    assert paths.screenshot_dir.as_posix() == "/workspace/web-screenshots"


def test_paths_ensure_real_directories(tmp_path) -> None:
    paths = resolve_web_paths(tmp_path, homedir=tmp_path / "home")
    ensure_web_dirs_in_memory(paths)
    assert paths.project_dir.is_dir()
    assert paths.global_config_path.parent.is_dir()
    assert paths.audit_path.parent.is_dir()
    assert paths.screenshot_dir.is_dir()


def test_paths_xdg_falls_back_to_home_config(monkeypatch) -> None:
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    paths = resolve_web_paths(".", homedir="/home/tester")
    assert paths.global_config_path.as_posix() == "/home/tester/.config/my-extensions/web.json"


def test_paths_recording_fs_records_all_mkdirs() -> None:
    paths = resolve_web_paths("/workspace", homedir="/home/tester", xdg_config_home="/xdg")
    fs = FakeFs()
    ensure_web_dirs_in_memory(paths, fs)
    assert fs.mkdirs == [
        "/workspace/.pi",
        "/xdg/my-extensions",
        "/workspace/.pi",
        "/workspace/web-screenshots",
    ]
