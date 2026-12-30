"""Top-level ``my-extensions`` CLI.

Provides discovery and cross-cutting commands, and dispatches to
every registered subpackage. Two equivalent invocation forms work:

    my-extensions <sub> <cmd> ...      (umbrella form)
    <sub> <cmd> ...                     (direct form, after uv tool install)

Both go through the same subpackage typer app — the umbrella form
simply forwards the trailing argv to the matching subpackage. The
``<sub>`` name matches the key in :data:`SUBPACKAGES`.

Adding a new subpackage requires zero changes here: the dispatch
loop reads SUBPACKAGES at import time and wires every entry as a
typer sub-app. The single most important command is ``info``: it
reads every registered subpackage's METADATA + introspects its typer
subcommand tree, then merges in any external-CLI entries from the
``external-clis.yaml`` catalog, and prints a snapshot intended to
be embedded verbatim in the agent's system prompt by the bootstrap
TS extension.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import typer

from . import SUBPACKAGES, __version__, list_subpackages
from .external.loader import load_catalog as load_external_catalog, list_discovery as list_external_discovery


app = typer.Typer(help="my-extensions: Python CLI and library for agent utilities.")


# Register every registered subpackage's typer app as a sub-command.
#
# Why a loop instead of one ``app.add_typer(...)`` per subpackage:
#
# - Adding a subpackage means appending it to SUBPACKAGES in
#   ``src/my_extensions/__init__.py``. Nothing in cli.py has to
#   change for the umbrella form to start working.
#
# - The exposed name is the subpackage's METADATA ``cli_command``
#   (the binary name on PATH) rather than its Python module name.
#   That keeps the umbrella form aligned with what the user types
#   at the shell — for example, ``youtube_transcript`` (module) is
#   exposed as ``youtube-transcript`` (binary). The display label
#   in ``info`` output uses the same key, so the snapshot the
#   agent reads matches the form it can actually invoke.
#
# - Names that already collide with built-in commands (``info``,
#   ``version``) are skipped to avoid shadowing the umbrella's own
#   commands. Subpackages shouldn't pick those names; if one does,
#   the conflict surfaces here as a clear log message.
for _pkg in SUBPACKAGES:
    _cli_command = _pkg.METADATA["cli_command"]
    if _cli_command in {"info", "version"}:
        # Don't shadow the umbrella's own commands.
        typer.echo(
            f"warning: subpackage {_pkg.__name__!r} uses cli_command "
            f"{_cli_command!r} which collides with a built-in "
            "my-extensions command; skipping umbrella registration.",
            err=True,
        )
        continue
    app.add_typer(_pkg.cli_app, name=_cli_command)


def _top_level_groups(sub: dict) -> list[str]:
    """Derive the sorted top-level group names for a subpackage entry.

    The ``commands`` list holds fully-qualified, space-separated names
    (``"auth login"``). The first token of each is the top-level
    command or group. For external CLIs the command names carry the
    binary prefix (``"my-ntfy publish"``), so the prefix is stripped
    before taking the first token. Returns sorted unique names, which
    serve as a compact one-line hint of the subpackage's shape.
    """
    prefix = sub.get("cli_command", "")
    groups = set()
    for c in sub.get("commands", []):
        name = c["name"]
        if not name:
            continue
        if prefix and name.startswith(prefix + " "):
            name = name[len(prefix) + 1:]
        first = name.split()[0]
        groups.add(first)
    return sorted(groups)


def _render_summary(sub: dict) -> list[str]:
    """Render one subpackage's summary lines (default, token-lean mode).

    Shows the name, description, paired-skill hint, and a compact
    one-line list of top-level group names. No per-subcommand detail.
    """
    lines: list[str] = []
    lines.append(f"  {sub['name']:<{NAME_COL}}  {sub['description']}")
    if sub["skills"]:
        skill_list = ", ".join(sub["skills"])
        lines.append(f"  {'':<{NAME_COL}}  Pair with skill(s): {skill_list}")
    groups = _top_level_groups(sub)
    if groups:
        lines.append(
            f"  {'':<{NAME_COL}}  Top-level commands: {', '.join(groups)}"
        )
    return lines


def _render_full(sub: dict) -> list[str]:
    """Render one subpackage with every subcommand and its description.

    Used by ``info --full``. The token-heavy form that was previously
    the default; kept behind the flag for human discovery.
    """
    lines: list[str] = []
    lines.append(f"  {sub['name']:<{NAME_COL}}  {sub['description']}")
    if sub["skills"]:
        skill_list = ", ".join(sub["skills"])
        lines.append(f"  {'':<{NAME_COL}}  Pair with skill(s): {skill_list}")
    cmds = sub["commands"]
    if cmds:
        # Pad command names so descriptions line up.
        cmd_name_col = max(len(c["name"]) for c in cmds)
        lines.append(f"  {'':<{NAME_COL}}  Commands:")
        for c in cmds:
            lines.append(
                f"  {'':<{NAME_COL}}    {c['name']:<{cmd_name_col}}  {c['description']}"
            )
    return lines


NAME_COL = 14


@app.command("info")
def info(
    as_json: bool = typer.Option(
        False, "--json",
        help="Machine-readable JSON output (no formatting).",
    ),
    full: bool = typer.Option(
        False, "--full",
        help="Show every subcommand with descriptions (token-heavy).",
    ),
    catalog: Optional[Path] = typer.Option(
        None, "--catalog",
        help="Override the external-clis.yaml catalog path. "
             "Default: ~/.pi/agent/external-clis.yaml.",
    ),
) -> None:
    """Print discovery info: version + every registered subpackage.

    Default output is token-lean: name, description, paired-skill hint,
    and a one-line list of top-level group names per subpackage. The
    agent discovers subcommands via paired skills and ``<sub> --help``.
    Use ``--full`` for the complete per-subcommand listing (human
    discovery). Use ``--json`` for machine-readable output with the
    full command tree intact.

    External CLIs declared in ``external-clis.yaml`` are merged
    into the same section as Python subpackages — the agent sees
    one flat list of capabilities, with ``my-<name>`` prefixes on
    wrapped entries (so the typed invocation goes through the
    wrapper that applies per-workspace config).
    """
    subs = list_subpackages()
    # Merge external-CLI entries from the YAML catalog. Failure to
    # load the catalog (missing file, malformed YAML, schema error)
    # is non-fatal: a fresh install before ``bash install.sh`` has
    # run won't have the catalog on disk yet, but the agent still
    # needs to see Python-subpackage commands.
    catalog_path = catalog
    if catalog_path is None:
        catalog_path = Path.home() / ".pi" / "agent" / "external-clis.yaml"
    try:
        external_entries = load_external_catalog(catalog_path)
    except Exception:  # noqa: BLE001 — intentionally broad: catalog is best-effort
        external_entries = []
    subs = subs + list_external_discovery(external_entries)

    if as_json:
        typer.echo(json.dumps(
            {"version": __version__, "subpackages": subs},
            indent=2,
        ))
        return

    lines: list[str] = [f"my-extensions {__version__}", ""]
    if not subs:
        lines.append("No subpackages registered.")
        lines.append("")
        lines.append(
            "Add one by creating ``my_extensions/<name>/__init__.py`` "
            "with a METADATA dict and a typer ``cli_app``, then "
            "registering it in ``my_extensions/__init__.py``.",
        )
        typer.echo("\n".join(lines))
        return

    lines.append("Subpackages:")
    renderer = _render_full if full else _render_summary
    for sub in subs:
        lines.append("")
        lines.extend(renderer(sub))
    lines.append("")
    if full:
        lines.append("Use `my-extensions <sub> <cmd> --help` for flags and options.")
    else:
        lines.append(
            "Subcommand detail: `my-extensions info --full`, or "
            "`<subpackage> <cmd> --help`."
        )
    typer.echo("\n".join(lines))


@app.command("version")
def version() -> None:
    """Print the my-extensions version."""
    typer.echo(f"my-extensions {__version__}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()