"""Pin the public CLI surface of the ``genesis`` command tree.

The genesis CLI used to live in a single 3500-line module
(``my_extensions/genesis/cli.py``). It is now split into one module per
command group under ``my_extensions/genesis/commands/``, assembled by
``genesis/cli.py``. A refactor like that can silently change the
*surface* — a renamed flag, a flipped default, a reordered group, a
reworded docstring — while every behavioural test still passes.

This module is the machine check that the surface did not move. It
builds the click tree from the app (so it is independent of *where* a
callback is defined) and compares it against a checked-in golden file.

Regenerating the golden file is a deliberate, reviewed act::

    uv run python -m tests.genesis.test_cli_surface

Do that only when a surface change is intended — and say so in the
commit message. An accidental surface change must fail this test.
"""

from __future__ import annotations

import json
from pathlib import Path

import typer.main

from my_extensions.genesis.cli import app


#: The checked-in golden: the CLI surface as of this commit.
GOLDEN_PATH = Path(__file__).parent / "data" / "cli_surface.json"


def _doc_first_line(cmd) -> str:
    """The command's first docstring line — what typer shows as help.

    Computed the same way as
    :func:`my_extensions._commands_with_descriptions` so the golden and
    the ``my-extensions info`` snapshot agree by construction.
    """
    callback = getattr(cmd, "callback", None)
    if callback is None:
        return ""
    doc = (getattr(callback, "__doc__", "") or "").strip()
    return doc.split("\n")[0].strip() if doc else ""


def _params(cmd) -> list[dict]:
    """Normalise a command's parameters.

    ``opts`` is the exact set of option strings the shell accepts
    (``--json``, ``--host``, …); ``required`` is click's own
    required-ness (an argument without a default); ``default`` is the
    value used when the flag is absent; ``is_flag`` marks a boolean
    switch; ``type`` is the click param type name.
    """
    out: list[dict] = []
    for param in cmd.params:
        out.append(
            {
                "name": param.name,
                "opts": list(param.opts),
                "secondary_opts": list(param.secondary_opts),
                "required": bool(param.required),
                "is_flag": bool(getattr(param, "is_flag", False)),
                "multiple": bool(getattr(param, "multiple", False)),
                "default": param.default,
                "type": param.type.name,
            }
        )
    return out


def _is_group(cmd) -> bool:
    """True when ``cmd`` holds sub-commands.

    Typer vendors its own click fork, so ``isinstance(cmd, click.Group)``
    is not a reliable check — the presence of a ``commands`` mapping is.
    """
    return hasattr(cmd, "commands")


def _walk(cmd, path: str, out: list[dict]) -> None:
    """Append one normalised record for ``cmd``, then recurse."""
    is_group = _is_group(cmd)
    out.append(
        {
            "path": path,
            "kind": "group" if is_group else "command",
            "help": cmd.help or "" if is_group else "",
            "no_args_is_help": (
                bool(getattr(cmd, "no_args_is_help", False)) if is_group else None
            ),
            "description": _doc_first_line(cmd),
            "params": _params(cmd),
            "subcommands": (
                [child.name for child in cmd.commands.values()] if is_group else []
            ),
        }
    )
    if is_group:
        for child in cmd.commands.values():
            _walk(child, f"{path} {child.name}", out)


def build_surface() -> list[dict]:
    """Build the normalised surface of the whole ``genesis`` app."""
    root = typer.main.get_command(app)
    out: list[dict] = []
    _walk(root, root.name or "genesis", out)
    return out


def test_cli_surface_matches_golden():
    """The CLI surface must match the checked-in golden file."""
    expected = json.loads(GOLDEN_PATH.read_text())
    actual = build_surface()
    assert actual == expected, (
        "The genesis CLI surface changed. If that is intended, regenerate "
        "the golden with `uv run python -m tests.genesis.test_cli_surface` "
        "and explain the change in the commit message."
    )


if __name__ == "__main__":  # pragma: no cover — golden regeneration path
    GOLDEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    records = [
        json.dumps(record, sort_keys=True, ensure_ascii=False)
        for record in build_surface()
    ]
    GOLDEN_PATH.write_text(
        "[\n" + ",\n".join("  " + record for record in records) + "\n]\n"
    )
    print(f"wrote {GOLDEN_PATH}")
