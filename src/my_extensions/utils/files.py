"""File-backed input helpers shared between subpackages.

Long text values (prompts, document bodies, edit strings) are painful
to pass as shell arguments: quoting and escaping eat the caller's
context window and break on newlines. The convention across the CLIs
is therefore a paired flag for every text flag::

    --prompt TEXT | --prompt-file PATH
    --old   TEXT | --old-file   PATH

``--*-file`` accepts ``-`` for stdin, so a pipe works too.

This module owns the resolution rules so every CLI behaves the same:
exactly one of the pair, the file read as UTF-8, and failures raised
as :class:`my_extensions.utils.errors.InputError` for the caller to
render as a one-line CLI error.

The CLI-facing entry points are :func:`resolve_text_input` (optional)
and :func:`resolve_required_text_input` (one of the pair required).
They take the CLI's error handler as a callback, so the resolution
logic lives here once and every CLI keeps its own error format.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, NoReturn, Optional, Union

from .errors import InputError


def read_file_text(file_value: Union[str, Path], *, file_name: str) -> str:
    """Read a UTF-8 text file, or stdin when ``file_value`` is ``-``.

    Args:
        file_value: path to the file, or ``"-"`` for stdin.
        file_name: the flag name to quote in error messages (e.g.
            ``"--prompt-file"``).

    Raises:
        InputError: the path is unreadable or is not valid UTF-8 text.
    """
    path_str = str(file_value)
    if path_str == "-":
        return sys.stdin.read()
    path = Path(path_str).expanduser()
    try:
        return path.read_text(encoding="utf-8")
    except OSError as e:
        raise InputError(f"Failed to read {file_name} {path}: {e}") from e
    except UnicodeDecodeError as e:
        raise InputError(
            f"Failed to read {file_name} {path}: not valid UTF-8 text."
        ) from e


def read_flag_or_file(
    flag_value: Optional[str],
    file_value: Optional[Union[str, Path]],
    *,
    flag_name: str,
    file_name: str,
) -> Optional[str]:
    """Resolve a text flag against its file counterpart.

    Args:
        flag_value: the inline text, or ``None`` when not given. An
            empty string is a valid value, distinct from ``None``.
        file_value: path to a file holding the text, or ``None`` when
            not given. ``"-"`` reads stdin.
        flag_name: the inline flag's name, for error messages (e.g.
            ``"--prompt"``).
        file_name: the file flag's name, for error messages (e.g.
            ``"--prompt-file"``).

    Returns:
        The resolved text, or ``None`` when neither side was given
        (required-ness is the caller's job).

    Raises:
        InputError: both sides were given, or the file couldn't be
            read.
    """
    if flag_value is not None and file_value is not None:
        raise InputError(
            f"Exactly one of {flag_name} or {file_name} is required."
        )
    if file_value is not None:
        return read_file_text(file_value, file_name=file_name)
    return flag_value


def resolve_text_input(
    flag_value: Optional[str],
    file_value: Optional[Union[str, Path]],
    *,
    flag_name: str,
    file_name: str,
    on_error: Callable[[str], NoReturn],
) -> Optional[str]:
    """Resolve a text flag against its file counterpart; report via on_error.

    The framework-free half of the pair contract: it never raises, it
    hands the failure to the caller's own error handler, so every CLI
    keeps its own error format (one line on stderr, exit 1) and this
    module stays free of typer.

    Args:
        flag_value: the inline text, or ``None`` when not given.
        file_value: path to a file holding the text, or ``None`` when
            not given. ``"-"`` reads stdin.
        flag_name: the inline flag's name, for error messages.
        file_name: the file flag's name, for error messages.
        on_error: called with the one-line error message when the
            pair is invalid or the file cannot be read.

    Returns:
        The resolved text, or ``None`` when neither side was given.
    """
    try:
        return read_flag_or_file(
            flag_value, file_value, flag_name=flag_name, file_name=file_name
        )
    except InputError as e:
        on_error(str(e))


def resolve_required_text_input(
    flag_value: Optional[str],
    file_value: Optional[Union[str, Path]],
    *,
    flag_name: str,
    file_name: str,
    on_error: Callable[[str], NoReturn],
) -> str:
    """Resolve a text flag against its file counterpart; one is required.

    Args and returns as :func:`resolve_text_input`, except that
    ``None`` (neither side given) is an error too.
    """
    body = resolve_text_input(
        flag_value, file_value,
        flag_name=flag_name, file_name=file_name,
        on_error=on_error,
    )
    if body is None:
        on_error(f"Exactly one of {flag_name} or {file_name} is required.")
    return body
