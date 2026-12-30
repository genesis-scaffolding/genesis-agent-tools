"""Typer CLI contract tests for every web command."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from typer.testing import CliRunner

from my_extensions.web import cli as web_cli
from my_extensions.web.cli import app
from my_extensions.web.config import CrawlConfig
from my_extensions.web.errors import WebError
from my_extensions.web.extract import ExtractedPage
from my_extensions.web.fetch import FetchError, FetchOk
from my_extensions.web.screenshot import Screenshot
from my_extensions.web.search import SearchPage, SearchResult

runner = CliRunner()


def test_search_cli_json(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        web_cli,
        "search_text",
        lambda *args, **kwargs: SearchPage(
            (SearchResult("Result", "https://example.com", "Body", "bing"),),
            "query",
            "auto",
            "us-en",
            1,
            10,
        ),
    )
    result = runner.invoke(app, ["search", "query", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["total"] == 1
    assert (tmp_path / ".pi" / "web.log").exists()


def test_read_cli_json_and_fallback_stderr(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    page = web_cli_page()
    monkeypatch.setattr(web_cli, "resolve_config", lambda cwd: CrawlConfig("http://crawl", "key"))
    monkeypatch.setattr(web_cli, "extract_page", lambda *args, **kwargs: page)
    result = runner.invoke(app, ["read", "https://example.com", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["extractor"] == "ddgs"
    assert "[fallback: ddgs extractor]" in result.stderr
    log_line = (tmp_path / ".pi" / "web.log").read_text().strip()
    audit_ts = json.loads(log_line)["ts"]
    # UTC audit rows stay parseable and homogeneous even though fetched_at is
    # intentionally a local display value in the user-facing render.
    parsed_audit_ts = datetime.fromisoformat(audit_ts.replace("Z", "+00:00"))
    assert parsed_audit_ts.utcoffset() == timezone.utc.utcoffset(None)


def test_read_cli_passes_spill_flags_to_extract(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    captured: dict = {}
    monkeypatch.setattr(web_cli, "resolve_config", lambda cwd: CrawlConfig("http://crawl", "key"))

    def fake_extract(*args, **kwargs):
        captured.update(kwargs)
        return web_cli_page()

    monkeypatch.setattr(web_cli, "extract_page", fake_extract)
    result = runner.invoke(app, ["read", "https://example.com", "--max-bytes", "5", "--spill-threshold", "10", "--spill-dir", str(tmp_path / "spill")])
    assert result.exit_code == 0, result.output
    assert captured["max_bytes"] == 5
    assert captured["spill_threshold"] == 10
    assert str(captured["spill_dir"]) == str(tmp_path / "spill")


def test_read_cli_spill_stderr_and_audit(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    page = ExtractedPage(
        url="https://example.com/big",
        content="[content spilled — too large to inline safely]",
        extractor="crawl4ai",
        status=200,
        bytes=58,
        truncated=False,
        fetched_at="2026-01-01T00:00:00+00:00",
        fallback=False,
        spilled=True,
        spill_path="/tmp/crawl/abc.md",
        spill_bytes=269_419,
        original_bytes=269_419,
    )
    monkeypatch.setattr(web_cli, "resolve_config", lambda cwd: CrawlConfig("http://crawl", "key"))
    monkeypatch.setattr(web_cli, "extract_page", lambda *args, **kwargs: page)
    result = runner.invoke(app, ["read", "https://example.com/big"])
    assert result.exit_code == 0, result.output
    assert "[spilled: 269419 bytes -> /tmp/crawl/abc.md (269419 bytes)]" in result.stderr
    assert "spilled:   yes" in result.stdout
    assert "spill_path: /tmp/crawl/abc.md" in result.stdout
    audit = json.loads((tmp_path / ".pi" / "web.log").read_text().strip())
    assert audit["spilled"] is True
    assert audit["spill_bytes"] == 269_419


def test_read_cli_json_includes_spill_fields(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    page = ExtractedPage(
        url="https://example.com/big",
        content="[content spilled — too large to inline safely]",
        extractor="crawl4ai",
        status=200,
        bytes=58,
        truncated=False,
        fetched_at="2026-01-01T00:00:00+00:00",
        fallback=False,
        spilled=True,
        spill_path="/tmp/crawl/abc.md",
        spill_bytes=269_419,
        original_bytes=269_419,
    )
    monkeypatch.setattr(web_cli, "resolve_config", lambda cwd: CrawlConfig("http://crawl", "key"))
    monkeypatch.setattr(web_cli, "extract_page", lambda *args, **kwargs: page)
    result = runner.invoke(app, ["read", "https://example.com/big", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["spilled"] is True
    assert payload["spill_path"] == "/tmp/crawl/abc.md"
    assert payload["spill_bytes"] == 269_419
    assert payload["original_bytes"] == 269_419


def test_fetch_cli_output_file(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    result_value = web_fetch_ok()
    monkeypatch.setattr(web_cli, "fetch_url", lambda *args, **kwargs: result_value)
    output = tmp_path / "page.html"
    result = runner.invoke(app, ["fetch", "https://example.com", "--output", str(output)])
    assert result.exit_code == 0, result.output
    assert output.read_bytes() == b"html"
    assert "fetched" in result.stdout


def test_fetch_cli_json(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(web_cli, "fetch_url", lambda *args, **kwargs: web_fetch_ok())
    result = runner.invoke(app, ["fetch", "https://example.com", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["bytes"] == 4


def test_screenshot_cli_json(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(web_cli, "resolve_config", lambda cwd: CrawlConfig("http://crawl", "key"))
    monkeypatch.setattr(web_cli, "capture_screenshot", lambda *args, **kwargs: web_screenshot())
    result = runner.invoke(app, ["screenshot", "https://example.com", "--json", "--output", str(tmp_path / "x.png")])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["artifact_id"] == "a1"


def test_version_cli() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == "0.1.0"


def test_config_show_cli(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(web_cli, "load_persisted_config", lambda cwd: None)
    monkeypatch.setattr(web_cli, "resolve_config", lambda cwd: None)
    result = runner.invoke(app, ["config", "show"])
    assert result.exit_code == 0, result.output
    assert "no crawl4ai config" in result.stdout


def test_config_set_and_clear_cli(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    set_result = runner.invoke(app, ["config", "set", "--server", "http://crawl", "--api-key", "key"])
    assert set_result.exit_code == 0, set_result.output
    config = json.loads((tmp_path / ".pi" / "web-config.json").read_text())
    assert config["server"] == "http://crawl"
    clear = runner.invoke(app, ["config", "clear"])
    assert clear.exit_code == 0
    assert not (tmp_path / ".pi" / "web-config.json").exists()


def test_fetch_no_config_error_is_clean(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        web_cli,
        "fetch_url",
        lambda *args, **kwargs: FetchError(False, "network down", "network"),
    )
    result = runner.invoke(app, ["fetch", "https://example.com"])
    assert result.exit_code == 1
    assert result.output == "network down\n"


def test_screenshot_no_config_error_is_clean(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(web_cli, "resolve_config", lambda cwd: None)
    result = runner.invoke(app, ["screenshot", "https://example.com", "--output", str(tmp_path / "x.png")])
    assert result.exit_code == 1
    assert "No crawl4ai config" in result.output


@pytest.mark.parametrize(
    ("args", "needle"),
    [
        (["search", "x", "--max-results", "0"], "Invalid value"),
        (["fetch", "x", "--max-bytes", "-1"], "Invalid value"),
        (["read", "x", "--max-bytes", "-1"], "Invalid value"),
        (["read", "x", "--spill-threshold", "-1"], "Invalid value"),
        (["screenshot", "x", "--wait", "-1"], "Invalid value"),
        (["config", "set"], "Refusing to update"),
    ],
)
def test_bad_cli_input_exits_nonzero(args, needle) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code != 0
    assert needle.lower() in (result.output + result.stderr).lower()


@pytest.mark.parametrize(
    "args",
    [
        ["--help"],
        ["search", "--help"],
        ["read", "--help"],
        ["fetch", "--help"],
        ["screenshot", "--help"],
        ["version", "--help"],
        ["config", "--help"],
        ["config", "set", "--help"],
        ["config", "clear", "--help"],
    ],
)
def test_help_for_every_cli_surface(args) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output


def web_cli_page():
    return ExtractedPage(
        url="https://example.com",
        content="safe",
        extractor="ddgs",
        status=200,
        bytes=4,
        truncated=False,
        fetched_at="2026-01-01T00:00:00+00:00",
        fallback=True,
    )


def web_fetch_ok():
    return FetchOk(
        ok=True,
        url="https://example.com",
        status=200,
        content_type="text/html",
        body=b"html",
        bytes=4,
        truncated=False,
        downgraded=False,
    )


def web_screenshot():
    return Screenshot(
        url="https://example.com",
        artifact_id="a1",
        mime="image/png",
        size=4,
        png=b"PNG",
        elapsed=1.0,
    )
