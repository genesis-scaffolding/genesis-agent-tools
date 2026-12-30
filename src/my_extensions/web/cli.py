"""Typer CLI for the web subpackage."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import NoReturn

import typer

from .audit import AuditEntry, append_audit_entry, audit_path
from .config import CrawlConfig, clear_config, load_persisted_config, resolve_config, save_config
from .errors import WebError, WebValidationError
from .extract import extract_page, make_crawl_client
from .fetch import FetchError, fetch_url

from .render import (
    render_fetch_json,
    render_fetch_result,
    render_fetch_suggestion,
    render_read_json,
    render_read_text,
    render_screenshot_json,
    render_screenshot_text,
    render_search_json,
    render_search_text,
)
from .screenshot import capture_screenshot, default_screenshot_path
from .search import search_text
from .url import validate_url

_VERSION = "0.1.0"


class SafeSearch(str, Enum):
    on = "on"
    moderate = "moderate"
    off = "off"


app = typer.Typer(
    help=(
        "Search, read, fetch, and capture public web content. Search snippets "
        "and extracted page text are sanitized and returned as data."
    ),
    no_args_is_help=True,
)
config_app = typer.Typer(
    help="Show, set, or clear crawl4ai server configuration.",
    no_args_is_help=False,
)
app.add_typer(config_app, name="config")


def _err(message: str) -> NoReturn:
    typer.echo(message, err=True)
    raise typer.Exit(code=1)



def _error_entry(
    tool: str,
    url: str,
    error: WebError,
) -> AuditEntry:
    return AuditEntry(
        ts=datetime.now(timezone.utc).isoformat(),
        tool=tool,
        url=url,
        extractor=type(error).__name__,
        status=0,
        bytes=0,
        truncated=False,
        errored=True,
        error_type=type(error).__name__,
    )


@app.command("version")
def version_cmd() -> None:
    """Print the web subpackage version and exit."""
    typer.echo(_VERSION)


@app.command("search")
def search_cmd(
    query: str = typer.Argument(..., help="Text to search for on the public web."),
    region: str = typer.Option("us-en", "--region", help="ddgs search region (default us-en)."),
    safesearch: SafeSearch = typer.Option(
        SafeSearch.moderate,
        "--safesearch",
        help="Search filtering: on, moderate, or off.",
    ),
    timelimit: str | None = typer.Option(
        None,
        "--timelimit",
        help="Limit results to d (day), w (week), m (month), or y (year).",
    ),
    max_results: int = typer.Option(10, "--max-results", min=1, max=100, help="Maximum results (default 10)."),
    page: int = typer.Option(1, "--page", min=1, help="Result page (default 1)."),
    backend: str = typer.Option("auto", "--backend", help="ddgs backend selection (default auto)."),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Search the public web through ddgs text metasearch."""
    workspace = Path.cwd()
    # `web search` has no target URL — leave audit url empty so log readers
    # can tell search rows from URL rows by the `tool` field alone.
    url = ""
    log_path = audit_path(workspace)
    try:
        result = search_text(
            query,
            region=region,
            safesearch=safesearch.value,
            timelimit=timelimit,
            max_results=max_results,
            page=page,
            backend=backend,
        )
    except WebError as exc:
        append_audit_entry(_error_entry("web search", url, exc), log_path)
        _err(str(exc))
    append_audit_entry(
        AuditEntry(
            ts=datetime.now(timezone.utc).isoformat(),
            tool="web search",
            url=url,
            extractor="ddgs",
            status=200,
            bytes=len(render_search_text(result).encode("utf-8")),
            truncated=False,
        ),
        log_path,
    )
    typer.echo(render_search_json(result) if as_json else render_search_text(result))


@app.command("read")
def read_cmd(
    url: str = typer.Argument(..., help="Absolute HTTP(S) URL to extract."),
    fmt: str = typer.Option(
        "fit",
        "--format",
        help="Extraction filter: fit, raw, bm25, or llm (default fit).",
    ),
    cache: bool = typer.Option(False, "--cache/--no-cache", help="Request a crawl4ai cache revision."),
    max_bytes: int = typer.Option(
        10_000_000,
        "--max-bytes",
        min=0,
        help=(
            "Hard cap on extracted markdown bytes. The full sanitized content "
            "is written to the spill file (see --spill-threshold) before this "
            "cap is applied, so the cap only fires when spillover is disabled "
            "(0 disables; default 10000000)."
        ),
    ),
    spill_threshold: int = typer.Option(
        300_000,
        "--spill-threshold",
        min=0,
        help=(
            "When sanitized markdown exceeds this many bytes, write the full "
            "content to <spill-dir>/<url-hash>.md and replace the inlined "
            "content with a short notice pointing at the file. Default 300000; "
            "0 disables spillover (the cap then applies to the inline content)."
        ),
    ),
    spill_dir: Path = typer.Option(
        Path("/tmp/crawl"),
        "--spill-dir",
        help=(
            "Directory used for spilled content (created if missing; mode 0700). "
            "Default /tmp/crawl."
        ),
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Extract a webpage as sanitized markdown (spills to /tmp/crawl when over 300 KB)."""
    workspace = Path.cwd()
    log_path = audit_path(workspace)
    checked = validate_url(url)
    if not checked.ok:
        exc = WebValidationError(checked.error)
        append_audit_entry(_error_entry("web read", url, exc), log_path)
        _err(f"Invalid URL: {url!r}. {checked.error}")
    try:
        config = resolve_config(workspace)
        page = extract_page(
            checked.url,
            fmt=fmt,
            max_bytes=max_bytes,
            spill_threshold=spill_threshold,
            spill_dir=spill_dir,
            cache=cache,
            config=config,
        )
    except WebError as exc:
        append_audit_entry(_error_entry("web read", checked.url, exc), log_path)
        _err(str(exc))
    if page.fallback:
        typer.echo("[fallback: ddgs extractor]", err=True)
    if page.spilled:
        typer.echo(
            f"[spilled: {page.original_bytes} bytes -> {page.spill_path} "
            f"({page.spill_bytes} bytes)]",
            err=True,
        )
    append_audit_entry(
        AuditEntry(
            ts=datetime.now(timezone.utc).isoformat(),
            tool="web read",
            url=page.url,
            extractor=page.extractor,
            status=page.status,
            bytes=page.bytes,
            truncated=page.truncated,
            spilled=page.spilled,
            spill_bytes=page.spill_bytes,
        ),
        log_path,
    )
    typer.echo(render_read_json(page) if as_json else render_read_text(page))


@app.command("fetch")
def fetch_cmd(
    url: str = typer.Argument(..., help="Absolute HTTP(S) URL to fetch."),
    output: Path | None = typer.Option(None, "--output", help="Write raw bytes to this file instead of stdout."),
    max_bytes: int = typer.Option(5 * 1024 * 1024, "--max-bytes", min=0, help="Maximum response bytes (default 5242880; 0 disables)."),
    timeout: float = typer.Option(30.0, "--timeout", min=0.1, help="Timeout in seconds (default 30)."),
    as_json: bool = typer.Option(False, "--json", help="Emit metadata JSON; binary is base64."),
) -> None:
    """Fetch bounded raw bytes and refuse non-HTML content types."""
    workspace = Path.cwd()
    log_path = audit_path(workspace)
    checked = validate_url(url)
    if not checked.ok:
        exc = WebValidationError(checked.error)
        append_audit_entry(_error_entry("web fetch", url, exc), log_path)
        _err(f"Invalid URL: {url!r}. {checked.error}")
    result = fetch_url(checked.url, max_bytes=max_bytes, timeout=timeout)
    if not result.ok:
        error = FetchError(
            ok=False,
            error=result.error,
            error_type=result.error_type,
            status=result.status,
            content_type=result.content_type,
        )
        append_audit_entry(
            AuditEntry(
                ts=datetime.now(timezone.utc).isoformat(),
                tool="web fetch",
                url=checked.url,
                extractor="fetch",
                status=result.status,
                bytes=0,
                truncated=False,
                errored=True,
                error_type=result.error_type,
            ),
            log_path,
        )
        if error.error_type == "invalid_content_type":
            typer.echo(render_fetch_suggestion(error), err=True)
        _err(result.error)
    output_path: Path | None = None
    if output is not None:
        output_path = output.expanduser()
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(result.body)
    elif not as_json:
        sys.stdout.buffer.write(result.body)
    status_line = render_fetch_result(result, output=output_path)
    if as_json:
        typer.echo(render_fetch_json(result))
    else:
        typer.echo(status_line)
        if output is not None:
            sys.stdout.buffer.write(result.body)
    append_audit_entry(
        AuditEntry(
            ts=datetime.now(timezone.utc).isoformat(),
            tool="web fetch",
            url=result.url,
            extractor="fetch",
            status=result.status,
            bytes=result.bytes,
            truncated=result.truncated,
        ),
        log_path,
    )


@app.command("screenshot")
def screenshot_cmd(
    url: str = typer.Argument(..., help="Absolute HTTP(S) URL to capture."),
    wait: float = typer.Option(2.0, "--wait", min=0, help="Seconds to wait before capture (default 2)."),
    wait_for_images: bool = typer.Option(False, "--wait-for-images/--no-wait-for-images", help="Wait for images to load."),
    output: Path | None = typer.Option(None, "--output", help="PNG destination (default: workspace web-screenshots path)."),
    as_json: bool = typer.Option(False, "--json", help="Emit metadata JSON with base64 PNG."),
) -> None:
    """Capture a 1080x600 PNG through crawl4ai (no ddgs fallback)."""
    workspace = Path.cwd()
    log_path = audit_path(workspace)
    checked = validate_url(url)
    if not checked.ok:
        exc = WebValidationError(checked.error)
        append_audit_entry(_error_entry("web screenshot", url, exc), log_path)
        _err(f"Invalid URL: {url!r}. {checked.error}")
    try:
        config = resolve_config(workspace)
        screenshot = capture_screenshot(checked.url, wait=wait, wait_for_images=wait_for_images, config=config)
    except WebError as exc:
        append_audit_entry(_error_entry("web screenshot", checked.url, exc), log_path)
        _err(str(exc))
    output_path = output.expanduser() if output is not None else default_screenshot_path(checked.url, cwd=workspace)
    if output is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(screenshot.png)
    append_audit_entry(
        AuditEntry(
            ts=datetime.now(timezone.utc).isoformat(),
            tool="web screenshot",
            url=screenshot.url,
            extractor="crawl4ai",
            status=200,
            bytes=screenshot.size,
            truncated=False,
        ),
        log_path,
    )
    if as_json:
        typer.echo(render_screenshot_json(screenshot))
    else:
        typer.echo(render_screenshot_text(screenshot, output=output_path))


@config_app.callback(invoke_without_command=True)
def config_root(ctx: typer.Context) -> None:
    """Show the current effective crawl4ai configuration."""
    if ctx.invoked_subcommand is None:
        config_show()


@config_app.command("show")
def config_show() -> None:
    """Show current effective crawl4ai configuration and health."""
    workspace = Path.cwd()
    try:
        persisted = load_persisted_config(workspace)
        config = resolve_config(workspace)
    except WebError as exc:
        _err(str(exc))
    if config is None:
        typer.echo(
            "(no crawl4ai config — `web read` will use the ddgs built-in extractor)"
        )
        return
    source = "environment"
    if persisted is not None:
        source = str(persisted[1])
    typer.echo(f"server:     {config.server}")
    typer.echo(f"api-key:    {config.api_key}")
    typer.echo(f"auth-mode:  {config.auth_mode}")
    typer.echo(f"timeout:    {config.timeout:g}s")
    typer.echo(f"source:     {source}")
    _, health = make_crawl_client(config)
    if health():
        typer.echo("server reachable")
    else:
        typer.echo("warning: server unreachable", err=True)


@config_app.command("set")
def config_set(
    server: str | None = typer.Option(None, "--server", help="crawl4ai server base URL."),
    api_key: str | None = typer.Option(None, "--api-key", help="Bearer token or basic credential."),
    auth_mode: str | None = typer.Option(
        None,
        "--auth-mode",
        help="Authentication mode: bearer or basic (default from existing config or bearer).",
    ),
    timeout: float | None = typer.Option(
        None,
        "--timeout",
        min=0.1,
        help="Request timeout in seconds (default from existing config or 30).",
    ),
) -> None:
    """Create or update project-local crawl4ai configuration."""
    workspace = Path.cwd()
    try:
        persisted = load_persisted_config(workspace)
    except WebError as exc:
        _err(str(exc))
    if server is None and api_key is None:
        _err("Refusing to update crawl4ai config without a server or API-key change.")
    current = persisted[0] if persisted is not None else None
    effective_server = server if server is not None else (current.server if current is not None else "")
    effective_key = api_key if api_key is not None else (current.api_key if current is not None else "")
    if not effective_server:
        _err("Refusing to set crawl4ai config without a server URL.")
    if not effective_key:
        _err("Refusing to set crawl4ai config without an API key.")
    effective_auth = auth_mode or (current.auth_mode if current is not None else "bearer")
    effective_timeout = timeout if timeout is not None else (current.timeout if current is not None else 30.0)
    if effective_auth not in {"bearer", "basic"}:
        _err("auth-mode must be 'bearer' or 'basic'.")
    if effective_timeout <= 0:
        _err("timeout must be greater than zero.")
    config = CrawlConfig(effective_server, effective_key, effective_auth, effective_timeout)
    path = save_config(config, workspace)
    typer.echo(f"crawl4ai config saved to {path}")


@config_app.command("clear")
def config_clear() -> None:
    """Delete the active persisted crawl4ai configuration."""
    workspace = Path.cwd()
    try:
        removed = clear_config(workspace)
    except WebError as exc:
        _err(str(exc))
    if removed is None:
        typer.echo("No crawl4ai config to clear.")
    else:
        typer.echo(f"Removed crawl4ai config: {removed}")



def main() -> None:
    """Console-script entrypoint."""
    app()


if __name__ == "__main__":
    main()


__all__ = ["app", "config_app", "main"]
