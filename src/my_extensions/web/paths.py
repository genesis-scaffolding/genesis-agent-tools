"""Path resolution for web configuration, audit logs, and screenshots."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class WebPaths:
    """Resolved filesystem locations owned by the web subpackage."""

    cwd: Path
    project_dir: Path
    project_config_path: Path
    global_config_path: Path
    audit_path: Path
    screenshot_dir: Path


def resolve_web_paths(
    cwd: str | Path,
    *,
    homedir: str | Path | None = None,
    xdg_config_home: str | Path | None = None,
) -> WebPaths:
    """Resolve project-local, XDG global, audit, and screenshot paths.

    The workspace config is always ``<cwd>/.pi/web-config.json``.  The
    global fallback is ``$XDG_CONFIG_HOME/my-extensions/web.json``; when
    XDG_CONFIG_HOME is unset, ``~/.config`` is used.
    """
    cwd_path = Path(cwd).expanduser().resolve()
    home = Path(homedir).expanduser() if homedir is not None else Path.home()
    if xdg_config_home is None:
        xdg_value = os.environ.get("XDG_CONFIG_HOME", "").strip()
        config_base = Path(xdg_value).expanduser() if xdg_value else home / ".config"
    else:
        value = str(xdg_config_home).strip()
        config_base = Path(value).expanduser() if value else home / ".config"

    project_dir = cwd_path / ".pi"
    return WebPaths(
        cwd=cwd_path,
        project_dir=project_dir,
        project_config_path=project_dir / "web-config.json",
        global_config_path=config_base / "my-extensions" / "web.json",
        audit_path=project_dir / "web.log",
        screenshot_dir=cwd_path / "web-screenshots",
    )


def ensure_web_dirs(paths: WebPaths) -> None:
    """Create all parent directories needed by web operations."""
    paths.project_dir.mkdir(parents=True, exist_ok=True)
    paths.global_config_path.parent.mkdir(parents=True, exist_ok=True)
    paths.audit_path.parent.mkdir(parents=True, exist_ok=True)
    paths.screenshot_dir.mkdir(parents=True, exist_ok=True)


class _PathOps(Protocol):
    def mkdir(self, path: str, recursive: bool) -> None: ...


def ensure_web_dirs_in_memory(paths: WebPaths, fs: _PathOps | None = None) -> None:
    """Create the same directories through the lightweight test filesystem."""
    if fs is None:
        ensure_web_dirs(paths)
        return
    _mkdir(fs, paths.project_dir)
    _mkdir(fs, paths.global_config_path.parent)
    _mkdir(fs, paths.audit_path.parent)
    _mkdir(fs, paths.screenshot_dir)


resolve_paths = resolve_web_paths

def _mkdir(fs: _PathOps, path: Path) -> None:
    try:
        fs.mkdir(str(path), recursive=True)
    except TypeError:
        fs.mkdir(str(path))


__all__ = [
    "WebPaths",
    "ensure_web_dirs",
    "ensure_web_dirs_in_memory",
    "resolve_paths",
    "resolve_web_paths",
]
