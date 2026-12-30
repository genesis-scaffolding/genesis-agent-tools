"""Unit tests for the shared file-input helper (``utils/files.py``).

The helper is the single place that resolves "inline text flag OR a
file that holds the same text" for every CLI in the package, so its
edge cases are pinned here rather than in each subpackage's suite.
"""

from __future__ import annotations

import io

import pytest

from my_extensions.utils.errors import InputError
from my_extensions.utils.files import (
    read_file_text,
    read_flag_or_file,
    resolve_required_text_input,
    resolve_text_input,
)


FLAG = "--prompt"
FILE = "--prompt-file"


# ---------------------------------------------------------------------------
# read_flag_or_file
# ---------------------------------------------------------------------------


def test_both_none_returns_none():
    """Required-ness is the caller's job; the helper stays quiet."""
    assert read_flag_or_file(None, None, flag_name=FLAG, file_name=FILE) is None


def test_flag_only_returns_the_flag_value():
    assert (
        read_flag_or_file("hello", None, flag_name=FLAG, file_name=FILE)
        == "hello"
    )


def test_empty_string_flag_is_a_valid_value():
    """An empty string is a value, not a missing flag."""
    result = read_flag_or_file("", None, flag_name=FLAG, file_name=FILE)
    assert result == ""
    assert result is not None


def test_file_only_reads_the_file(tmp_path):
    src = tmp_path / "prompt.txt"
    src.write_text("from a file", encoding="utf-8")
    assert (
        read_flag_or_file(None, src, flag_name=FLAG, file_name=FILE)
        == "from a file"
    )


def test_file_only_accepts_a_string_path(tmp_path):
    src = tmp_path / "prompt.txt"
    src.write_text("from a file", encoding="utf-8")
    assert (
        read_flag_or_file(None, str(src), flag_name=FLAG, file_name=FILE)
        == "from a file"
    )


def test_both_set_raises_and_names_both_flags(tmp_path):
    src = tmp_path / "prompt.txt"
    src.write_text("from a file", encoding="utf-8")
    with pytest.raises(InputError) as exc:
        read_flag_or_file("inline", src, flag_name=FLAG, file_name=FILE)
    message = str(exc.value)
    assert FLAG in message
    assert FILE in message
    assert "Exactly one" in message


def test_missing_file_raises_with_the_path(tmp_path):
    missing = tmp_path / "nope.txt"
    with pytest.raises(InputError) as exc:
        read_flag_or_file(None, missing, flag_name=FLAG, file_name=FILE)
    message = str(exc.value)
    assert str(missing) in message
    assert FILE in message


def test_invalid_utf8_raises(tmp_path):
    src = tmp_path / "bad.txt"
    src.write_bytes(b"\xff\xfe\x00 not utf-8")
    with pytest.raises(InputError) as exc:
        read_flag_or_file(None, src, flag_name=FLAG, file_name=FILE)
    message = str(exc.value)
    assert str(src) in message
    assert "UTF-8" in message


def test_dash_reads_stdin(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("piped in"))
    assert (
        read_flag_or_file(None, "-", flag_name=FLAG, file_name=FILE)
        == "piped in"
    )


def test_tilde_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "prompt.txt").write_text("home file", encoding="utf-8")
    assert (
        read_flag_or_file(None, "~/prompt.txt", flag_name=FLAG, file_name=FILE)
        == "home file"
    )


# ---------------------------------------------------------------------------
# read_file_text
# ---------------------------------------------------------------------------


def test_read_file_text_reads_a_path(tmp_path):
    src = tmp_path / "body.md"
    src.write_text("body", encoding="utf-8")
    assert read_file_text(src, file_name="--body") == "body"


def test_read_file_text_reads_stdin(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("piped in"))
    assert read_file_text("-", file_name="--body") == "piped in"


def test_read_file_text_reports_a_missing_file(tmp_path):
    missing = tmp_path / "gone.md"
    with pytest.raises(InputError) as exc:
        read_file_text(missing, file_name="--body")
    assert "--body" in str(exc.value)
    assert str(missing) in str(exc.value)


# ---------------------------------------------------------------------------
# resolve_text_input / resolve_required_text_input
# ---------------------------------------------------------------------------


class _Boom(Exception):
    """Stand-in for a CLI's error handler (it prints and exits)."""


def _fail(msg: str):
    """Error handler that records the message and aborts, like a CLI."""
    raise _Boom(msg)


def test_resolve_text_input_returns_the_inline_value():
    assert (
        resolve_text_input(
            "hello", None, flag_name=FLAG, file_name=FILE, on_error=_fail
        )
        == "hello"
    )


def test_resolve_text_input_returns_the_file_contents(tmp_path):
    src = tmp_path / "prompt.txt"
    src.write_text("from a file", encoding="utf-8")
    assert (
        resolve_text_input(
            None, src, flag_name=FLAG, file_name=FILE, on_error=_fail
        )
        == "from a file"
    )


def test_resolve_text_input_returns_none_when_neither_given():
    """Optional text: neither side given is not an error."""
    assert (
        resolve_text_input(
            None, None, flag_name=FLAG, file_name=FILE, on_error=_fail
        )
        is None
    )


def test_resolve_text_input_reports_both_given(tmp_path):
    src = tmp_path / "prompt.txt"
    src.write_text("from a file", encoding="utf-8")
    with pytest.raises(_Boom) as exc:
        resolve_text_input(
            "inline", src, flag_name=FLAG, file_name=FILE, on_error=_fail
        )
    assert str(exc.value) == f"Exactly one of {FLAG} or {FILE} is required."


def test_resolve_text_input_reports_a_missing_file(tmp_path):
    missing = tmp_path / "nope.txt"
    with pytest.raises(_Boom) as exc:
        resolve_text_input(
            None, missing, flag_name=FLAG, file_name=FILE, on_error=_fail
        )
    assert FILE in str(exc.value)
    assert str(missing) in str(exc.value)


def test_resolve_text_input_reports_a_non_utf8_file(tmp_path):
    src = tmp_path / "bad.txt"
    src.write_bytes(b"\xff\xfe\x00 not utf-8")
    with pytest.raises(_Boom) as exc:
        resolve_text_input(
            None, src, flag_name=FLAG, file_name=FILE, on_error=_fail
        )
    assert FILE in str(exc.value)
    assert "UTF-8" in str(exc.value)


def test_resolve_text_input_reads_stdin_for_the_dash(monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("piped in"))
    assert (
        resolve_text_input(
            None, "-", flag_name=FLAG, file_name=FILE, on_error=_fail
        )
        == "piped in"
    )


def test_resolve_required_text_input_returns_the_file_contents(tmp_path):
    src = tmp_path / "prompt.txt"
    src.write_text("from a file", encoding="utf-8")
    assert (
        resolve_required_text_input(
            None, src, flag_name=FLAG, file_name=FILE, on_error=_fail
        )
        == "from a file"
    )


def test_resolve_required_text_input_reports_neither_given():
    with pytest.raises(_Boom) as exc:
        resolve_required_text_input(
            None, None, flag_name=FLAG, file_name=FILE, on_error=_fail
        )
    assert str(exc.value) == f"Exactly one of {FLAG} or {FILE} is required."


def test_resolve_required_text_input_reports_both_given(tmp_path):
    src = tmp_path / "prompt.txt"
    src.write_text("from a file", encoding="utf-8")
    with pytest.raises(_Boom) as exc:
        resolve_required_text_input(
            "inline", src, flag_name=FLAG, file_name=FILE, on_error=_fail
        )
    assert str(exc.value) == f"Exactly one of {FLAG} or {FILE} is required."


def test_resolve_required_text_input_reports_a_missing_file(tmp_path):
    missing = tmp_path / "nope.txt"
    with pytest.raises(_Boom) as exc:
        resolve_required_text_input(
            None, missing, flag_name=FLAG, file_name=FILE, on_error=_fail
        )
    assert FILE in str(exc.value)
    assert str(missing) in str(exc.value)
