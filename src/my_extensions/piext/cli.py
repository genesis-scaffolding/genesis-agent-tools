"""Typer CLI for the piext subpackage.

Surface (discoverable via ``piext --help``):

    piext install [--catalog PATH]   Pin-install every catalog entry
    piext list    [--catalog PATH]   Catalog entries vs what pi has installed

``install`` runs ``pi install <source>`` for each catalog entry, on a
best-effort basis: one failing entry is reported and the rest continue,
then a summary lists any failures. Sources are enforced to be pinned by
the loader, so a re-run is idempotent (pi treats an exact npm version or
git ref as an immutable spec and does not check for updates).

The catalog path defaults to ``~/.pi/agent/pi-extensions.yaml`` (the
deployed copy). ``--catalog`` overrides it for tests and out-of-tree
runs (e.g. running against the repo's own file).
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Optional

import typer

from .loader import CatalogNotFound, CatalogSchemaError, load_catalog


app = typer.Typer(
    help=(
        "piext subpackage: pin-install pi extensions declared in "
        "pi-extensions.yaml."
    ),
    no_args_is_help=True,
)


DEFAULT_CATALOG_PATH = Path.home() / ".pi" / "agent" / "pi-extensions.yaml"


def _err(msg: str) -> "typer.Exit":
    typer.echo(msg, err=True)
    raise typer.Exit(code=1)


def _load_entries(catalog: Optional[Path]) -> tuple:
    try:
        return load_catalog(catalog or DEFAULT_CATALOG_PATH)
    except CatalogNotFound as e:
        _err(str(e))
    except CatalogSchemaError as e:
        _err(f"Catalog is malformed:\n  {e}")


def _installed_packages() -> list[str]:
    """Return the package specs pi currently has, from ``pi list``.

    ``pi list`` prints section headers ("User packages:" / "Project
    packages:"), then each package as a 2-space-indented spec line
    followed by a 4-space-indented path line, or "No packages
    installed." at zero indent.
    """
    pi = shutil.which("pi")
    if not pi:
        return []
    try:
        out = subprocess.run(
            [pi, "list"], check=False, capture_output=True, text=True
        )
    except OSError:
        return []
    if out.returncode != 0:
        return []

    specs: list[str] = []
    for line in out.stdout.splitlines():
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        # A 2-space-indented non-empty line under a section header is a
        # package spec; 4+ spaces is its install path; 0-space lines are
        # headers or the "No packages installed." message.
        if indent == 2 and stripped:
            specs.append(stripped)
    return specs


@app.command("install")
def install(
    catalog: Optional[Path] = typer.Option(
        None, "--catalog",
        help=(
            "Catalog source to install from. Default: "
            "~/.pi/agent/pi-extensions.yaml (the deployed copy)."
        ),
    ),
) -> None:
    """Install every catalog entry with ``pi install`` (best effort).

    Steps per entry:

      1. Run ``pi install <source>``. Pinned npm specs and git refs are
         idempotent: pi reconciles in place and does not move a pinned
         ref.
      2. On failure, record it and continue with the next entry.

    A non-zero exit code is returned when any entry failed, so
    install.sh can log the issue without aborting the rest of its work.
    """
    entries = _load_entries(catalog)
    if not entries:
        typer.echo("pi-extensions: catalog is empty; nothing to install.")
        return

    if not shutil.which("pi"):
        typer.echo(
            "piext: 'pi' not on PATH. Install pi "
            "(npm install -g @earendil-works/pi-coding-agent) and re-run."
        )
        raise typer.Exit(code=1)

    # Deploy the catalog so runtime reads (piext list, my-extensions info)
    # see the same entries the install just ran. Same convention as
    # `external install` copying external-clis.yaml.
    if catalog is not None and catalog != DEFAULT_CATALOG_PATH:
        DEFAULT_CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(catalog, DEFAULT_CATALOG_PATH)
        typer.echo(f"Deployed catalog to {DEFAULT_CATALOG_PATH}")

    failures: list[str] = []
    for entry in entries:
        typer.echo(f"pi-extension: {entry.name} ({entry.source})")
        proc = subprocess.run(
            ["pi", "install", entry.source], check=False, text=True
        )
        if proc.returncode != 0:
            stderr = (proc.stderr or proc.stdout or "").strip()
            tail = f" — {stderr.splitlines()[-1]}" if stderr else ""
            failures.append(f"{entry.name}: pi install exited {proc.returncode}{tail}")
            typer.echo(f"  ERROR: pi install failed (exit {proc.returncode}){tail}")
        else:
            typer.echo("  installed (or already up to date)")

    if failures:
        typer.echo("")
        typer.echo(f"WARN: {len(failures)} pi extension(s) had issues:")
        for f in failures:
            typer.echo(f"  - {f}")
        raise typer.Exit(code=1)


@app.command("list")
def list_(
    catalog: Optional[Path] = typer.Option(
        None, "--catalog",
        help=(
            "Catalog to list. Default: "
            "~/.pi/agent/pi-extensions.yaml (the deployed copy)."
        ),
    ),
) -> None:
    """Show catalog entries and whether each is installed in pi."""
    entries = _load_entries(catalog)
    installed = set(_installed_packages())

    if not entries:
        typer.echo("(catalog is empty)")
        return

    for entry in entries:
        state = "installed" if entry.source in installed else "NOT INSTALLED"
        typer.echo(f"  {entry.name:<20} {entry.source:<40} {state}")

    # Report pi packages that are not in the catalog (informational:
    # they were installed by hand or from a different catalog).
    catalog_sources = {e.source for e in entries}
    for spec in sorted(installed - catalog_sources):
        typer.echo(f"  {'(not in catalog)':<20} {spec}")


def main() -> None:
    app()


if __name__ == "__main__":
    app()
