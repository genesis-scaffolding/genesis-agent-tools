"""Tests for my_extensions.markitdown.convert.

Pure-helper tests mirror the TypeScript ``convert.test.ts`` cases
one-for-one. Orchestrator tests inject a fake ``SubprocessRunner``
so we never shell out for real.
"""

from __future__ import annotations

import pytest

from my_extensions.markitdown.convert import (
    ConvertFail,
    ConvertOk,
    INLINE_WARN_BYTES,
    build_argv,
    cache_key,
    convert,
    is_url,
    parse_input,
    render_error,
    render_markdown,
    resolve_output_path,
)


# ---------------------------------------------------------------------------
# is_url
# ---------------------------------------------------------------------------


def test_is_url_https_is_a_url():
    assert is_url("https://example.com/paper.pdf") is True


def test_is_url_http_is_a_url():
    assert is_url("http://example.com") is True


def test_is_url_case_insensitive_scheme():
    assert is_url("HTTPS://example.com") is True
    assert is_url("Http://example.com") is True


def test_is_url_relative_path_is_not_a_url():
    assert is_url("./file.pdf") is False
    assert is_url("/tmp/file.pdf") is False
    assert is_url("file.pdf") is False


def test_is_url_protocol_lookalike_is_not_a_url():
    # No scheme separator — just letters that happen to start with "http".
    assert is_url("httpx:/foo") is False


# ---------------------------------------------------------------------------
# parse_input
# ---------------------------------------------------------------------------


def test_parse_input_absolute_file_path_keeps_path_extracts_extension():
    r = parse_input("/tmp/report.pdf", "/anywhere")
    assert r.kind == "file"
    assert r.abs_path == "/tmp/report.pdf"
    assert r.format == "pdf"


def test_parse_input_relative_file_path_resolves_against_cwd():
    r = parse_input("docs/spec.docx", "/home/me")
    assert r.kind == "file"
    assert r.abs_path == "/home/me/docs/spec.docx"
    assert r.format == "docx"


def test_parse_input_file_with_no_extension_has_empty_format():
    r = parse_input("/tmp/Makefile", "/")
    assert r.kind == "file"
    assert r.abs_path == "/tmp/Makefile"
    assert r.format == ""


def test_parse_input_dotfile_has_empty_format():
    # ".gitignore" — the dot is right after the separator; treat the whole
    # name as the "extension" so format stays empty.
    r = parse_input("/tmp/.gitignore", "/")
    assert r.kind == "file"
    assert r.format == ""


def test_parse_input_url_extracts_extension_from_path():
    r = parse_input("https://example.com/paper.pdf", "/")
    assert r.kind == "url"
    assert r.abs_path == "https://example.com/paper.pdf"
    assert r.format == "pdf"


def test_parse_input_url_with_no_path_extension_falls_back_to_url():
    r = parse_input("https://example.com", "/")
    assert r.kind == "url"
    assert r.format == "url"


def test_parse_input_empty_input_rejected():
    r = parse_input("", "/")
    assert isinstance(r, ConvertFail)
    assert r.error == "input is empty"


def test_parse_input_whitespace_only_input_rejected():
    r = parse_input("   ", "/")
    assert isinstance(r, ConvertFail)


# ---------------------------------------------------------------------------
# build_argv
# ---------------------------------------------------------------------------


def test_build_argv_minimal_call_file_only():
    argv = build_argv(None, None, "/x.pdf")
    assert argv == ["--from", "markitdown[all]", "markitdown", "/x.pdf"]


def test_build_argv_with_absolute_output_path():
    argv = build_argv(None, "/tmp/out.md", "/x.pdf")
    assert argv == [
        "--from",
        "markitdown[all]",
        "markitdown",
        "-o",
        "/tmp/out.md",
        "/x.pdf",
    ]


def test_build_argv_with_disable_extensions_comma_joined():
    argv = build_argv(["pptx", "xlsx", "docx"], None, "/x.pdf")
    assert argv == [
        "--from",
        "markitdown[all]",
        "markitdown",
        "--disable-extensions",
        "pptx,xlsx,docx",
        "/x.pdf",
    ]


def test_build_argv_empty_disable_extensions_adds_no_flag():
    argv = build_argv([], None, "/x.pdf")
    assert "--disable-extensions" not in argv


def test_build_argv_url_passes_through_unchanged():
    argv = build_argv(None, None, "https://example.com/x.pdf")
    assert argv[-1] == "https://example.com/x.pdf"


def test_build_argv_with_output_and_disable_extensions():
    argv = build_argv(["pptx"], "/out.md", "/x.pdf")
    # Disable-extensions comes before the output flag in TS; just confirm
    # both flags are present and the URL is last.
    assert "--disable-extensions" in argv
    assert "pptx" in argv
    assert "-o" in argv
    assert "/out.md" in argv
    assert argv[-1] == "/x.pdf"


# ---------------------------------------------------------------------------
# cache_key
# ---------------------------------------------------------------------------


def test_cache_key_returns_input_unchanged():
    assert cache_key("/tmp/x.pdf") == "/tmp/x.pdf"
    assert cache_key("/var/folders/abc/report.docx") == "/var/folders/abc/report.docx"


# ---------------------------------------------------------------------------
# resolve_output_path
# ---------------------------------------------------------------------------


def test_resolve_output_path_absolute_stays_absolute():
    assert resolve_output_path("/tmp/out.md", "/anywhere") == "/tmp/out.md"


def test_resolve_output_path_relative_resolved_against_cwd():
    assert resolve_output_path("out.md", "/work") == "/work/out.md"


# ---------------------------------------------------------------------------
# render_markdown
# ---------------------------------------------------------------------------


def _ok_fixture(**overrides) -> ConvertOk:
    base = dict(
        markdown="# Title\n\nBody.\n",
        input="/tmp/report.pdf",
        input_kind="file",
        format="pdf",
        bytes=20,
        duration_ms=1234,
        cached=False,
        stderr="",
        wrote_to_file=False,
    )
    base.update(overrides)
    return ConvertOk(**base)


def test_render_markdown_includes_input_kind_format_bytes_duration():
    md = render_markdown(_ok_fixture())
    assert "# markitdown conversion" in md
    assert "**Input:** `/tmp/report.pdf`" in md
    assert "**Kind:** file" in md
    assert "**Format:** pdf" in md
    assert "**Bytes:** 20" in md
    assert "**Duration:** 1.23 s" in md


def test_render_markdown_inlines_content_when_not_writing_to_file():
    md = render_markdown(_ok_fixture(markdown="## hello"))
    assert "## hello" in md
    assert "Wrote markdown to" not in md


def test_render_markdown_shows_file_path_when_wrote_to_file():
    md = render_markdown(
        _ok_fixture(wrote_to_file=True, output_path="/tmp/out.md", markdown="")
    )
    assert "Wrote markdown to: `/tmp/out.md`" in md
    assert "## hello" not in md


def test_render_markdown_shows_cache_hit_for_duration_when_cached():
    md = render_markdown(_ok_fixture(cached=True, duration_ms=0))
    assert "**Duration:** 0 ms (cache hit)" in md


def test_render_markdown_warns_above_inline_warn_bytes():
    big = "x" * (INLINE_WARN_BYTES + 1)
    md = render_markdown(_ok_fixture(markdown=big, bytes=len(big)))
    assert "Large result" in md
    assert "output_path" in md


def test_render_markdown_no_warning_below_inline_warn_bytes():
    md = render_markdown(_ok_fixture(bytes=1000))
    assert "Large result" not in md


def test_render_markdown_includes_stderr_block_when_present():
    md = render_markdown(_ok_fixture(stderr="WARNING: magika not loaded\n"))
    assert "**Stderr from markitdown:**" in md
    assert "WARNING: magika not loaded" in md


def test_render_markdown_no_stderr_block_when_empty():
    md = render_markdown(_ok_fixture(stderr=""))
    assert "**Stderr from markitdown:**" not in md


def test_render_markdown_url_kind_renders_correctly():
    md = render_markdown(
        _ok_fixture(
            input="https://example.com/x.pdf",
            input_kind="url",
            format="pdf",
        )
    )
    assert "**Kind:** url" in md
    assert "**Input:** `https://example.com/x.pdf`" in md


# ---------------------------------------------------------------------------
# render_error
# ---------------------------------------------------------------------------


def test_render_error_basic():
    md = render_error("something broke")
    assert "# markitdown conversion" in md
    assert "**Error:** something broke" in md


def test_render_error_with_hint_includes_hint():
    md = render_error("uvx missing", hint="install uv")
    assert "**Error:** uvx missing" in md
    assert "install uv" in md


# ---------------------------------------------------------------------------
# Orchestrator — injected SubprocessRunner
# ---------------------------------------------------------------------------


class FakeRunner:
    """In-test stand-in for :class:`SubprocessRunner`.

    Records the argv of every call and returns the next canned result.
    No real subprocess is started.
    """

    def __init__(self, results: list[tuple[int, str, str]]):
        self._results = list(results)
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], *, timeout: float) -> tuple[int, str, str]:
        self.calls.append(list(argv))
        if not self._results:
            raise AssertionError("FakeRunner ran out of canned results")
        return self._results.pop(0)


def test_convert_inline_returns_rendered_markdown():
    runner = FakeRunner([(0, "# Title\n\nBody.\n", "")])
    r = convert(input="/tmp/report.pdf", runner=runner)
    assert r.ok is True
    assert "# markitdown conversion" in r.text
    assert "**Input:** `/tmp/report.pdf`" in r.text
    assert "**Kind:** file" in r.text
    assert "**Format:** pdf" in r.text
    assert "# Title" in r.text
    assert r.parsed is not None
    assert r.parsed.kind == "file"
    assert r.parsed.abs_path == "/tmp/report.pdf"


def test_convert_inline_argv_built_correctly():
    runner = FakeRunner([(0, "body", "")])
    convert(input="/tmp/report.pdf", runner=runner)
    assert runner.calls == [
        ["--from", "markitdown[all]", "markitdown", "/tmp/report.pdf"]
    ]


def test_convert_passes_output_path_argv():
    runner = FakeRunner([(0, "", "")])
    convert(input="/tmp/report.pdf", output_path="/tmp/out.md", runner=runner)
    argv = runner.calls[0]
    assert "-o" in argv
    assert "/tmp/out.md" in argv


def test_convert_passes_disable_extensions_argv():
    runner = FakeRunner([(0, "", "")])
    convert(
        input="/tmp/report.pdf",
        disable_extensions=["pptx", "xlsx"],
        runner=runner,
    )
    argv = runner.calls[0]
    assert "--disable-extensions" in argv
    assert "pptx,xlsx" in argv


def test_convert_relative_output_path_resolves_against_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    runner = FakeRunner([(0, "", "")])
    r = convert(
        input="/tmp/report.pdf",
        output_path="out.md",
        runner=runner,
    )
    assert r.ok is True
    assert r.output_path == str(tmp_path / "out.md")
    assert str(tmp_path / "out.md") in r.text


def test_convert_wrote_to_file_report_omits_markdown_body():
    runner = FakeRunner([(0, "", "")])
    r = convert(
        input="/tmp/report.pdf",
        output_path="/tmp/out.md",
        runner=runner,
    )
    assert r.ok is True
    assert "Wrote markdown to: `/tmp/out.md`" in r.text
    # No --- separator before body when wrote_to_file.
    assert "## " not in r.text


def test_convert_nonzero_exit_returns_error_result():
    runner = FakeRunner([(1, "", "ERROR: bad input\n")])
    r = convert(input="/tmp/report.pdf", runner=runner)
    assert r.ok is False
    assert "**Error:** markitdown exited with code 1" in r.text
    assert "ERROR: bad input" in r.text


def test_convert_nonzero_exit_with_empty_stderr_omits_hint():
    runner = FakeRunner([(2, "", "")])
    r = convert(input="/tmp/report.pdf", runner=runner)
    assert r.ok is False
    assert "**Error:** markitdown exited with code 2" in r.text


def test_convert_url_passes_through_to_argv():
    runner = FakeRunner([(0, "<html>...</html>", "")])
    r = convert(input="https://example.com/page.html", runner=runner)
    assert r.ok is True
    assert runner.calls[0][-1] == "https://example.com/page.html"
    assert "**Kind:** url" in r.text
    assert "**Format:** html" in r.text


def test_convert_empty_input_returns_error_result():
    runner = FakeRunner([])  # should never be called
    r = convert(input="", runner=runner)
    assert r.ok is False
    assert "input is empty" in r.text
    assert runner.calls == []


def test_convert_whitespace_input_returns_error_result():
    runner = FakeRunner([])
    r = convert(input="   ", runner=runner)
    assert r.ok is False
    assert runner.calls == []


def test_convert_missing_uvx_returns_error_without_running_runner(monkeypatch):
    """When uvx is missing, the orchestrator short-circuits before any
    subprocess is started — the runner is never invoked.
    """
    monkeypatch.setattr(
        "my_extensions.markitdown.convert.shutil.which",
        lambda _: None,
    )
    runner = FakeRunner([])
    r = convert(input="/tmp/report.pdf", runner=runner)
    assert r.ok is False
    assert "`uvx` not found on PATH" in r.text
    assert "https://docs.astral.sh/uv/" in r.text
    assert runner.calls == []


def test_convert_check_uvx_returns_none_when_present(monkeypatch):
    monkeypatch.setattr(
        "my_extensions.markitdown.convert.shutil.which",
        lambda _: "/usr/bin/uvx",
    )
    from my_extensions.markitdown.convert import check_uvx

    assert check_uvx() is None


def test_convert_check_uvx_returns_fail_when_missing(monkeypatch):
    monkeypatch.setattr(
        "my_extensions.markitdown.convert.shutil.which",
        lambda _: None,
    )
    from my_extensions.markitdown.convert import check_uvx

    fail = check_uvx()
    assert isinstance(fail, ConvertFail)
    assert "uvx" in fail.error.lower()
    assert fail.hint is not None
    assert "https://docs.astral.sh/uv/" in fail.hint