"""my-extensions: Python CLI and library for agent utilities.

Subpackages each expose a domain (genesis productivity, etc.) as both an
importable library and a CLI command. The top-level `my-extensions` CLI
provides discovery and cross-cutting commands.

Adding a new subpackage:

    1. Create ``my_extensions/<name>/__init__.py`` exposing a ``METADATA``
       dict (``description``, ``skills``, ``cli_command``) and a
       ``cli_app`` typer object (see ``genesis/__init__.py``).
    2. Append the subpackage module to ``SUBPACKAGES`` below.

No CLI or extension changes needed — ``my-extensions info`` will pick
up the new entry automatically.

The public identifier of a subpackage is its ``cli_command`` — the
binary name on PATH (e.g. ``youtube-transcript``, not the Python
module name ``youtube_transcript``). The umbrella dispatch and the
``info`` output both use that key. The earlier ``METADATA['name']``
field was redundant with ``cli_command`` and could disagree from it
when the Python module name uses underscores while the CLI name uses
hyphens; that disagreement led to ``info`` advertising command names
the umbrella couldn't actually invoke. Eliminating the field removes
the footgun.
"""

from __future__ import annotations

from . import arxiv
from . import external
from . import gac
from . import genesis
from . import gmail
from . import markitdown
from . import personalize
from . import piext
from . import pisess
from . import subagent
from . import web
from . import youtube_transcript

__version__ = "0.1.0"


# Subpackage registry. An ordered list (not a dict keyed on the module
# name) preserves insertion order naturally and avoids forcing the key
# to be either a valid Python identifier or the binary name — the
# registry is internal and never used for lookup. Order is preserved in
# ``my-extensions info`` output so the most-used subpackage can stay on
# top.
SUBPACKAGES: list = [
    genesis,
    gac,
    arxiv,
    gmail,
    markitdown,
    personalize,
    pisess,
    subagent,
    youtube_transcript,
    web,
    external,
    piext,
]


def _commands_with_descriptions(
    typer_app,
    prefix: str = "",
) -> list[dict]:
    """Recursively flatten a typer app into a list of ``{name, description}``.

    The description for each command is the first non-empty line of the
    command function's docstring — typer stores it on
    ``CommandInfo.callback.__doc__``. This is the same text typer
    uses for ``<sub> --help``, so what the agent sees in the discovery
    snapshot matches what it would see if it spawned ``--help`` itself.
    No empty placeholder is emitted for commands that lack a docstring;
    the field is just empty.

    ``name`` uses **spaces** as the group separator (e.g. ``"auth login"``,
    ``"journals patch"``, ``"overview"``) — same syntax the user types
    at the shell to invoke the command. A dotted form (``"auth.login"``)
    would look tidier but is a trap: the agent would try
    ``genesis auth.login`` and get a "no such command" error from typer.
    """
    out: list[dict] = []
    for cmd in typer_app.registered_commands:
        if not cmd.name:
            continue
        doc = (cmd.callback.__doc__ or "").strip()
        first_line = doc.split("\n")[0].strip() if doc else ""
        full_name = (prefix + cmd.name).strip()
        out.append({
            "name": full_name,
            "description": first_line,
        })
    for group in typer_app.registered_groups:
        if group.name:
            out.extend(
                _commands_with_descriptions(
                    group.typer_instance,
                    prefix=prefix + group.name + " ",
                )
            )
    out.sort(key=lambda c: c["name"])
    return out


def list_subpackages() -> list[dict]:
    """Return structured discovery info for every registered subpackage.

    Each entry contains the keys from ``METADATA`` plus a ``commands``
    key holding a flat list of ``{name, description}`` for every
    command (and subcommand) the subpackage exposes.

    The output's top-level ``name`` field is the **cli_command** (the
    binary name on PATH) — the public identifier the agent actually
    uses to invoke the subpackage. We mirror it as ``name`` for callers
    that expect a single, well-known key in the output dict; the
    source-of-truth field for the value is ``cli_command``.
    Order matches :data:`SUBPACKAGES` insertion order; commands are
    sorted by name.
    """
    out: list[dict] = []
    for pkg in SUBPACKAGES:
        meta = pkg.METADATA
        cli_command = meta["cli_command"]
        out.append({
            "name": cli_command,
            "description": meta["description"],
            "skills": list(meta.get("skills", [])),
            "cli_command": cli_command,
            "commands": _commands_with_descriptions(pkg.cli_app),
        })
    return out


__all__ = ["__version__", "SUBPACKAGES", "list_subpackages", "_commands_with_descriptions"]