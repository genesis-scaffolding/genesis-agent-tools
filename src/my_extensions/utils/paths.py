"""Path resolution helpers shared between subpackages.

XDG-aware directories with sensible fallbacks. Most subpackages want
either:

- A per-app state directory (tokens, cached responses) — XDG_STATE_HOME
- A per-app config directory (preferences, credentials) — XDG_CONFIG_HOME
- A workspace-local file (project overrides)

Resolution follows XDG Base Directory Specification:

    $XDG_STATE_HOME       (default: ~/.local/state)
    $XDG_CONFIG_HOME      (default: ~/.config)

The genesis extension already settled on ``~/.local/share/my-extensions``
instead of ``~/.local/state`` — we keep that for backward compatibility
with existing token stores. New subpackages should use the XDG default.
"""
from __future__ import annotations

import os
from pathlib import Path


def xdg_state_home() -> Path:
    """``$XDG_STATE_HOME`` or ``~/.local/state``.

    Used for per-application state like cached responses, transient
    data, and lock files.
    """
    return Path(os.environ.get("XDG_STATE_HOME", "~/.local/state")).expanduser()


def xdg_config_home() -> Path:
    """``$XDG_CONFIG_HOME`` or ``~/.config``.

    Used for per-application config like preferences, OAuth client IDs,
    and credentials.
    """
    return Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser()


def app_state_dir(app: str) -> Path:
    """Return ``$XDG_STATE_HOME/<app>`` (creating it if missing)."""
    base = xdg_state_home() / app
    base.mkdir(parents=True, exist_ok=True)
    return base


def app_config_dir(app: str) -> Path:
    """Return ``$XDG_CONFIG_HOME/<app>`` (creating it if missing)."""
    base = xdg_config_home() / app
    base.mkdir(parents=True, exist_ok=True)
    return base


def legacy_app_dir(app: str) -> Path:
    """Legacy state location: ``~/.local/share/<app>``.

    genesis predates the XDG habit, so existing token stores live under
    ``~/.local/share/my-extensions/genesis/``. New code uses
    ``app_state_dir``; this helper lets us read the legacy path for
    backward-compatible migration.
    """
    base = Path("~/.local/share").expanduser() / app
    return base
