"""Crawl4ai configuration persistence and effective-value resolution."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from my_extensions.utils.fs import read_json, write_json

from .errors import WebConfigError
from .paths import WebPaths, resolve_web_paths


@dataclass(frozen=True)
class CrawlConfig:
    """Settings needed to authenticate with a crawl4ai server."""

    server: str
    api_key: str
    auth_mode: str = "bearer"
    timeout: float = 30.0

    def __post_init__(self) -> None:
        if not isinstance(self.server, str) or not isinstance(self.api_key, str) or not isinstance(self.auth_mode, str):
            raise WebConfigError("Crawl4ai config field types do not match.")
        server = self.server.strip()
        api_key = self.api_key.strip()
        if not server:
            raise WebConfigError("Crawl4ai server URL cannot be empty.")
        if not api_key:
            raise WebConfigError("Crawl4ai API key cannot be empty.")
        if self.auth_mode not in {"bearer", "basic"}:
            raise WebConfigError("auth-mode must be 'bearer' or 'basic'.")
        if isinstance(self.timeout, bool) or not isinstance(self.timeout, (int, float)) or self.timeout <= 0:
            raise WebConfigError("timeout must be greater than zero.")
        object.__setattr__(self, "server", server)
        object.__setattr__(self, "api_key", api_key)
        object.__setattr__(self, "timeout", float(self.timeout))

    @property
    def apiKey(self) -> str:  # noqa: N802 — matches the persisted JSON field.
        return self.api_key


CONFIG_FILENAME = "web-config.json"
GLOBAL_CONFIG_FILENAME = "web.json"


def serialize_config(config: CrawlConfig) -> dict[str, object]:
    """Return the on-disk JSON representation of a config."""
    _validate(config)
    return {
        "server": config.server,
        "apiKey": config.api_key,
        "authMode": config.auth_mode,
        "timeout": config.timeout,
    }


def parse_config(raw: object) -> CrawlConfig | None:
    """Parse and validate config JSON, returning ``None`` for an empty value."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise WebConfigError("Crawl4ai config must be a JSON object.")
    server = raw.get("server")
    api_key = raw.get("apiKey")
    auth_mode = raw.get("authMode", "bearer")
    timeout = raw.get("timeout", 30)
    if not isinstance(server, str) or not isinstance(api_key, str) or not isinstance(auth_mode, str):
        raise WebConfigError("Invalid crawl4ai config: field types do not match.")
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool):
        raise WebConfigError("Invalid crawl4ai config: timeout must be numeric.")
    try:
        config = CrawlConfig(server, api_key, auth_mode, float(timeout))
    except (TypeError, ValueError, WebConfigError) as exc:
        raise WebConfigError(f"Invalid crawl4ai config: {exc}") from exc
    return config


def load_persisted_config(
    cwd: str | Path,
    *,
    homedir: str | Path | None = None,
    xdg_config_home: str | Path | None = None,
) -> tuple[CrawlConfig, Path] | None:
    """Load the highest-precedence persisted config and its source path."""
    paths = resolve_web_paths(cwd, homedir=homedir, xdg_config_home=xdg_config_home)
    if paths.project_config_path.exists():
        config = parse_config(read_json(paths.project_config_path))
        return (config, paths.project_config_path) if config is not None else None
    if paths.global_config_path.exists():
        config = parse_config(read_json(paths.global_config_path))
        return (config, paths.global_config_path) if config is not None else None
    return None


def load_config(
    cwd: str | Path,
    *,
    homedir: str | Path | None = None,
    xdg_config_home: str | Path | None = None,
) -> CrawlConfig | None:
    """Load the effective persisted config, or ``None`` when none exists."""
    loaded = load_persisted_config(cwd, homedir=homedir, xdg_config_home=xdg_config_home)
    return loaded[0] if loaded is not None else None


def save_config(
    config: CrawlConfig,
    cwd: str | Path,
    *,
    homedir: str | Path | None = None,
    xdg_config_home: str | Path | None = None,
) -> Path:
    """Persist a config in the project-local file and return its path."""
    _validate(config)
    paths = resolve_web_paths(cwd, homedir=homedir, xdg_config_home=xdg_config_home)
    write_json(paths.project_config_path, serialize_config(config))
    return paths.project_config_path


def clear_config(
    cwd: str | Path,
    *,
    homedir: str | Path | None = None,
    xdg_config_home: str | Path | None = None,
) -> Path | None:
    """Delete the highest-precedence persisted config and return its path."""
    paths = resolve_web_paths(cwd, homedir=homedir, xdg_config_home=xdg_config_home)
    target = paths.project_config_path
    if not target.exists() and paths.global_config_path.exists():
        target = paths.global_config_path
    if not target.exists():
        return None
    try:
        target.unlink()
    except OSError as exc:
        raise WebConfigError(f"Could not remove crawl4ai config at {target}: {exc}") from exc
    return target


def resolve_config(
    cwd: str | Path,
    *,
    cli_server: str | None = None,
    cli_api_key: str | None = None,
    env: Mapping[str, str] | None = None,
    homedir: str | Path | None = None,
    xdg_config_home: str | Path | None = None,
) -> CrawlConfig | None:
    """Resolve config as CLI flags > environment > persisted file.

    Individual environment values can override only their matching persisted
    field, which makes partially configured environments usable.
    """
    environment = os.environ if env is None else env
    persisted = load_config(cwd, homedir=homedir, xdg_config_home=xdg_config_home)
    server = _first_nonempty(
        cli_server,
        environment.get("WEB_CRAWL_SERVER", ""),
        persisted.server if persisted else "",
    )
    api_key = _first_nonempty(
        cli_api_key,
        environment.get("WEB_CRAWL_API_KEY", ""),
        persisted.api_key if persisted else "",
    )
    if not server and not api_key:
        return None
    if not server:
        raise WebConfigError(
            "No crawl4ai server configured. Set WEB_CRAWL_SERVER or run "
            "`web config set --server URL --api-key KEY`."
        )
    if not api_key:
        raise WebConfigError(
            "No crawl4ai API key configured. Set WEB_CRAWL_API_KEY or run "
            "`web config set --server URL --api-key KEY`."
        )
    auth_mode = environment.get("WEB_CRAWL_AUTH_MODE", persisted.auth_mode if persisted else "bearer")
    timeout_value = environment.get("WEB_CRAWL_TIMEOUT", str(persisted.timeout if persisted else 30))
    try:
        timeout = float(timeout_value)
    except (TypeError, ValueError) as exc:
        raise WebConfigError(f"Invalid WEB_CRAWL_TIMEOUT: {timeout_value!r}.") from exc
    return CrawlConfig(
        server=server,
        api_key=api_key,
        auth_mode=auth_mode,
        timeout=timeout,
    )


def config_path_for(
    cwd: str | Path,
    *,
    homedir: str | Path | None = None,
    xdg_config_home: str | Path | None = None,
) -> Path:
    """Return the project-local config path used for new configs."""
    return resolve_web_paths(cwd, homedir=homedir, xdg_config_home=xdg_config_home).project_config_path


def _validate(config: CrawlConfig) -> None:
    if not isinstance(config.server, str) or not config.server.strip():
        raise WebConfigError("Crawl4ai server URL cannot be empty.")
    if not isinstance(config.api_key, str) or not config.api_key.strip():
        raise WebConfigError("Crawl4ai API key cannot be empty.")
    if not isinstance(config.auth_mode, str) or config.auth_mode not in {"bearer", "basic"}:
        raise WebConfigError("auth-mode must be 'bearer' or 'basic'.")
    if isinstance(config.timeout, bool) or not isinstance(config.timeout, (int, float)) or config.timeout <= 0:
        raise WebConfigError("timeout must be greater than zero.")


def _first_nonempty(*values: object) -> str:
    for value in values:
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


__all__ = [
    "CrawlConfig",
    "clear_config",
    "config_path_for",
    "load_config",
    "load_persisted_config",
    "parse_config",
    "resolve_config",
    "save_config",
    "serialize_config",
]
