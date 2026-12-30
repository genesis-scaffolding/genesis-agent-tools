"""Core logic for the markitdown subpackage.

Two halves:

- **Pure helpers** (``is_url``, ``parse_input``, ``build_argv``,
  ``cache_key``, ``render_markdown``, ``render_error``) — no I/O,
  fully unit-testable, ported verbatim from the TypeScript
  ``tools/convert.ts``.
- **Orchestrator** (``convert``) — runs the subprocess, handles the
  inline cache, and returns a structured result. The subprocess
  runner is injected for tests.

We invoke ``uvx --from "markitdown[all]" markitdown ...`` so the host
needs ``uv``/``uvx`` installed. First call downloads ~150 MB of optional
deps; subsequent calls hit the cache and finish in 1-3 seconds.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Protocol


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MARKITDOWN_PKG = "markitdown[all]"
UVX_BIN = "uvx"

# Generous timeout because the first call downloads packages. Once cached,
# uvx runs markitdown in 1-3 seconds. Subsequent calls exit well before this.
TIMEOUT_S = 5 * 60  # 5 minutes

# Warn (don't fail) when an inline result exceeds this many bytes. Marks a
# transition where output_path becomes a better choice.
INLINE_WARN_BYTES = 200_000

URL_RE = re.compile(r"^https?://", re.IGNORECASE)

UVX_HINT = (
    "Install uv (which provides uvx), then retry:\n"
    "    pip install uv       # most platforms\n"
    "    brew install uv      # macOS\n"
    "    cargo install uv     # via Rust toolchain\n"
    "Or see https://docs.astral.sh/uv/getting-started/installation/"
)


# ---------------------------------------------------------------------------
# Types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConvertOk:
    """Successful conversion result — rendered to markdown for the user."""

    markdown: str
    input: str
    input_kind: str  # "file" | "url"
    format: str
    bytes: int
    duration_ms: int
    cached: bool
    stderr: str
    wrote_to_file: bool
    output_path: Optional[str] = None


@dataclass(frozen=True)
class ConvertFail:
    """Failed conversion result — rendered to markdown for the user."""

    error: str
    hint: Optional[str] = None


@dataclass(frozen=True)
class ParsedInput:
    """Resolved input — either a file path or a URL string."""

    kind: str  # "file" | "url"
    abs_path: str
    format: str


@dataclass(frozen=True)
class ConvertResult:
    """Orchestrator return shape: ok flag + rendered markdown + parsed struct."""

    ok: bool
    text: str  # markdown-formatted report (success or error)
    parsed: Optional[ParsedInput] = None
    output_path: Optional[str] = None  # absolute path written, when wrote_to_file


class SubprocessRunner(Protocol):
    """Test seam for subprocess invocation.

    Real implementation shells out to ``uvx --from markitdown[all]
    markitdown ...``. Tests pass a stub that returns canned
    ``(returncode, stdout, stderr)`` tuples — no monkey-patching,
    no real network or subprocess.
    """

    def __call__(
        self,
        argv: list[str],
        *,
        timeout: float,
    ) -> tuple[int, str, str]: ...


def default_subprocess_runner(argv: list[str], *, timeout: float) -> tuple[int, str, str]:
    """Real subprocess runner using ``subprocess.run``.

    Prepends ``uvx`` to ``argv`` before invocation, so the runner is
    specific to the markitdown wrapper (the orchestrator passes only
    the args after ``uvx``). Maps uvx-missing and timeout failures to
    synthetic return codes so the orchestrator's error path picks
    them up uniformly.
    """
    try:
        proc = subprocess.run(
            [UVX_BIN, *argv],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or ""
        stderr = (exc.stderr or "") + f"\n[markitdown timed out after {timeout}s]"
        return -1, stdout, stderr
    except FileNotFoundError as exc:
        return 127, "", f"{UVX_BIN}: {exc}"


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def is_url(s: str) -> bool:
    """True if ``s`` starts with http:// or https:// (case-insensitive)."""
    return bool(URL_RE.match(s))


def parse_input(raw: str, cwd: str | os.PathLike[str]) -> ParsedInput | ConvertFail:
    """Detect input kind, resolve to absolute path for files, extract format.

    Returns ``ConvertFail`` only when the input is empty/whitespace. A
    malformed URL is left for markitdown to surface — we don't reject it
    here because the user's downstream error will be more specific.
    """
    if not raw or not raw.strip():
        return ConvertFail(error="input is empty")
    if is_url(raw):
        # Use the URL path's extension as a format hint; markitdown will
        # figure out the actual format from Content-Type / body.
        format_ = "url"
        try:
            from urllib.parse import urlparse

            parsed = urlparse(raw)
            dot = parsed.path.rfind(".")
            slash = max(parsed.path.rfind("/"), parsed.path.rfind("\\"))
            if dot > slash:
                format_ = parsed.path[dot + 1:].lower()
        except Exception:
            format_ = "url"
        return ParsedInput(kind="url", abs_path=raw, format=format_)

    abs_path = os.path.abspath(os.path.join(os.fspath(cwd), raw))
    dot = abs_path.rfind(".")
    slash = max(abs_path.rfind("/"), abs_path.rfind("\\"))
    # A dot right after a path separator is a hidden file (".gitignore"),
    # not an extension. Otherwise the dot indicates an extension
    # ("report.pdf", "archive.tar.gz").
    format_ = abs_path[dot + 1:].lower() if dot > slash and dot != slash + 1 else ""
    return ParsedInput(kind="file", abs_path=abs_path, format=format_)


def build_argv(
    disable_extensions: list[str] | None,
    output_path: str | None,
    parsed_abs_path: str,
) -> list[str]:
    """Build the argv for ``uvx --from "markitdown[all]" markitdown ...``.

    Mirrors the TS version exactly: short ``-o`` for output, long
    ``--disable-extensions`` for clarity in ``ps`` output. Disable
    extensions are comma-joined per markitdown's CLI contract.
    """
    argv = ["--from", MARKITDOWN_PKG, "markitdown"]
    if output_path:
        argv.extend(["-o", output_path])
    if disable_extensions:
        argv.extend(["--disable-extensions", ",".join(disable_extensions)])
    argv.append(parsed_abs_path)
    return argv


def cache_key(abs_path: str) -> str:
    """Stable cache key for a file path.

    Currently the absolute path itself. Kept as a separate function so
    callers don't hardcode the key format (and tests can pin it).
    """
    return abs_path


def resolve_output_path(raw: str, cwd: str | os.PathLike[str]) -> str:
    """Resolve ``raw`` to an absolute path against ``cwd`` if relative."""
    return raw if os.path.isabs(raw) else os.path.abspath(os.path.join(os.fspath(cwd), raw))


def render_markdown(r: ConvertOk) -> str:
    """Format a ``ConvertOk`` result as a markdown report for the user.

    Header always shows input/kind/format/bytes/duration. The body is
    either the converted content (inline mode) or a pointer to the
    written file (file mode). Stderr is appended as a fenced block
    when present. Inline mode warns when the result is large.
    """
    lines: list[str] = []
    lines.append("# markitdown conversion")
    lines.append("")
    lines.append(f"**Input:** `{r.input}`")
    lines.append(f"**Kind:** {r.input_kind}")
    lines.append(f"**Format:** {r.format or '(unknown)'}")
    lines.append(f"**Bytes:** {r.bytes:,}")
    if r.cached:
        lines.append("**Duration:** 0 ms (cache hit)")
    else:
        lines.append(f"**Duration:** {r.duration_ms / 1000:.2f} s")
    lines.append("")

    if r.wrote_to_file:
        lines.append(f"Wrote markdown to: `{r.output_path}`")
        lines.append("")
        lines.append("Read it with the standard `read` tool, in chunks if it's large.")
    else:
        if r.bytes > INLINE_WARN_BYTES:
            lines.append(
                f"> **Large result** ({r.bytes:,} bytes). "
                "Consider passing `output_path` next time so the markdown "
                "goes to a file instead of burning this many tokens in "
                "your context."
            )
            lines.append("")
        lines.append("---")
        lines.append("")
        lines.append(r.markdown)

    if r.stderr.strip():
        lines.append("")
        lines.append("---")
        lines.append("")
        lines.append("**Stderr from markitdown:**")
        lines.append("")
        lines.append("```")
        lines.append(r.stderr.strip())
        lines.append("```")

    return "\n".join(lines)


def render_error(error: str, hint: Optional[str] = None) -> str:
    """Format a ``ConvertFail`` (or any error string) as a markdown report."""
    lines: list[str] = []
    lines.append("# markitdown conversion")
    lines.append("")
    lines.append(f"**Error:** {error}")
    if hint:
        lines.append("")
        lines.append(hint)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


def check_uvx(uvx_bin: str = UVX_BIN) -> ConvertFail | None:
    """Return ``ConvertFail`` when ``uvx`` is missing on PATH, else None.

    We don't try to install uvx ourselves — that's a host-level decision
    the user should make. The error message points at Astral's install
    page and lists three common install paths.
    """
    if shutil.which(uvx_bin) is None:
        return ConvertFail(
            error=f"`{uvx_bin}` not found on PATH. markitdown requires uvx to run.",
            hint=UVX_HINT,
        )
    return None


def convert(
    *,
    input: str,
    output_path: Optional[str] = None,
    disable_extensions: Optional[list[str]] = None,
    cwd: Optional[str | os.PathLike[str]] = None,
    runner: Optional[SubprocessRunner] = None,
    timeout: float = TIMEOUT_S,
) -> ConvertResult:
    """Convert ``input`` (file path or URL) to markdown.

    Steps (each short-circuits with a structured error):

    1. uvx on PATH? (else ``ConvertFail`` with install hint)
    2. parse input → file or url + absolute path + format hint
    3. build argv for ``uvx --from markitdown[all] markitdown ...``
    4. run subprocess (or injected ``runner``)
    5. if ``output_path``: render a "wrote to file" report; else
       render the inline content + duration + (optional) warning
       + (optional) stderr

    ``runner`` defaults to :func:`default_subprocess_runner`. Tests
    inject a fake that returns canned ``(returncode, stdout, stderr)``
    — no monkey-patching, no real subprocess.
    """
    effective_cwd = os.fspath(cwd) if cwd is not None else os.getcwd()
    runner = runner or default_subprocess_runner

    # 1. uvx availability check.
    uvx_fail = check_uvx()
    if uvx_fail is not None:
        return ConvertResult(ok=False, text=render_error(uvx_fail.error, uvx_fail.hint))

    # 2. Parse input.
    parsed = parse_input(input, effective_cwd)
    if isinstance(parsed, ConvertFail):
        return ConvertResult(ok=False, text=render_error(parsed.error))

    # 3. Resolve output_path if set.
    final_output: Optional[str] = None
    if output_path:
        final_output = resolve_output_path(output_path, effective_cwd)

    # 4. Spawn markitdown.
    argv = build_argv(disable_extensions or [], final_output, parsed.abs_path)
    import time as _time

    t0 = _time.monotonic()
    code, stdout, stderr = runner(argv, timeout=timeout)
    duration_ms = int((_time.monotonic() - t0) * 1000)

    if code != 0:
        hint = stderr.strip() if stderr.strip() else None
        return ConvertResult(
            ok=False,
            text=render_error(f"markitdown exited with code {code}", hint),
        )

    # 5. Handle output.
    if final_output:
        result = ConvertOk(
            markdown="",
            input=parsed.abs_path,
            input_kind=parsed.kind,
            format=parsed.format,
            bytes=len(stdout),
            duration_ms=duration_ms,
            cached=False,
            stderr=stderr,
            wrote_to_file=True,
            output_path=final_output,
        )
        return ConvertResult(
            ok=True,
            text=render_markdown(result),
            parsed=parsed,
            output_path=final_output,
        )

    # Inline mode.
    result = ConvertOk(
        markdown=stdout,
        input=parsed.abs_path,
        input_kind=parsed.kind,
        format=parsed.format,
        bytes=len(stdout),
        duration_ms=duration_ms,
        cached=False,
        stderr=stderr,
        wrote_to_file=False,
    )
    return ConvertResult(ok=True, text=render_markdown(result), parsed=parsed)


__all__ = [
    "ConvertOk",
    "ConvertFail",
    "ConvertResult",
    "ParsedInput",
    "SubprocessRunner",
    "TIMEOUT_S",
    "INLINE_WARN_BYTES",
    "MARKITDOWN_PKG",
    "UVX_BIN",
    "default_subprocess_runner",
    "is_url",
    "parse_input",
    "build_argv",
    "cache_key",
    "resolve_output_path",
    "render_markdown",
    "render_error",
    "check_uvx",
    "convert",
]