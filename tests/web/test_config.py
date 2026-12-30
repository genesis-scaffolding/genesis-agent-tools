"""Tests for crawl4ai config persistence and resolution."""
from __future__ import annotations

import json

from my_extensions.web.config import (
    CrawlConfig,
    clear_config,
    load_config,
    resolve_config,
    save_config,
    serialize_config,
)
from my_extensions.web.errors import WebConfigError


def test_config_save_load_clear_and_mode(tmp_path) -> None:
    path = save_config(
        CrawlConfig("http://p3:11235/", "token", "bearer", 12),
        tmp_path,
    )
    assert path == tmp_path / ".pi" / "web-config.json"
    assert path.stat().st_mode & 0o777 == 0o600
    assert load_config(tmp_path) == CrawlConfig("http://p3:11235/", "token", "bearer", 12)
    assert clear_config(tmp_path) == path
    assert load_config(tmp_path) is None


def test_config_serialize_bearer_and_basic_roundtrip() -> None:
    for mode in ("bearer", "basic"):
        raw = serialize_config(CrawlConfig("https://crawl.example", "secret", mode, 7.5))
        assert raw["authMode"] == mode
        assert json.loads(json.dumps(raw)) == raw


def test_config_workspace_overrides_global(tmp_path) -> None:
    save_config(CrawlConfig("http://global:1", "global", "bearer", 1), tmp_path)
    paths = tmp_path / "global-home" / ".config"
    paths.mkdir(parents=True)
    (paths / "my-extensions" / "web.json").parent.mkdir(parents=True)
    (paths / "my-extensions" / "web.json").write_text(
        json.dumps(serialize_config(CrawlConfig("http://global:1", "global", "bearer", 1)))
    )
    save_config(CrawlConfig("http://local:2", "local", "basic", 2), tmp_path)
    resolved = load_config(tmp_path, homedir=tmp_path / "global-home")
    assert resolved == CrawlConfig("http://local:2", "local", "basic", 2)


def test_config_global_fallback_is_used(tmp_path) -> None:
    home = tmp_path / "home"
    global_path = home / ".config" / "my-extensions" / "web.json"
    global_path.parent.mkdir(parents=True)
    global_path.write_text(
        json.dumps(serialize_config(CrawlConfig("http://global:1", "global", "bearer", 9)))
    )
    assert load_config(tmp_path, homedir=home, xdg_config_home=home / ".config") == CrawlConfig("http://global:1", "global", "bearer", 9)


def test_config_environment_overrides_persisted_fields(tmp_path) -> None:
    save_config(CrawlConfig("http://old:1", "old", "bearer", 1), tmp_path)
    resolved = resolve_config(
        tmp_path,
        env={
            "WEB_CRAWL_SERVER": "http://env:2",
            "WEB_CRAWL_API_KEY": "env-key",
            "WEB_CRAWL_AUTH_MODE": "basic",
            "WEB_CRAWL_TIMEOUT": "2.5",
        },
    )
    assert resolved == CrawlConfig("http://env:2", "env-key", "basic", 2.5)


def test_config_cli_overrides_environment(tmp_path) -> None:
    resolved = resolve_config(
        tmp_path,
        cli_server="http://cli:3",
        cli_api_key="cli-key",
        env={"WEB_CRAWL_SERVER": "http://env:2", "WEB_CRAWL_API_KEY": "env"},
    )
    assert resolved == CrawlConfig("http://cli:3", "cli-key", "bearer", 30)


def test_config_refuses_empty_server() -> None:
    try:
        CrawlConfig("", "key")
    except WebConfigError as exc:
        assert "server" in str(exc).lower()
    else:
        raise AssertionError("empty server must fail")


def test_config_refuses_missing_api_key() -> None:
    try:
        CrawlConfig("http://crawl.example", "", "basic")
    except WebConfigError as exc:
        assert "api key" in str(exc).lower()
    else:
        raise AssertionError("empty API key must fail")
