"""Typer CLI for the external subpackage.

Surface (discoverable via ``external --help``):

    external install                              Install/wrap every catalog entry
    external config <name> show                   Render the per-workspace config
    external config <name> get <key>              Read one field
    external config <name> set <key> <value>      Set one field
    external config <name> unset <key>            Clear one field

The catalog path defaults to ``~/.pi/agent/external-clis.yaml`` (deployed
by ``install.sh``). ``--catalog`` overrides it for tests + out-of-tree
runs. The cwd is read at call time so the per-workspace config resolves
to ``<cwd>/.pi/<name>-config.yaml`` — the same convention genesis,
gmail, and our other subpackages use.

The ``install`` command runs every entry's install.command (idempotent;
gated by post_check), generates ``my-<name>`` wrappers for entries with
``wrap: true``, and copies the catalog to ``<deployed>``. This is what
``bash install.sh`` invokes to keep external CLIs in sync with the
source tree.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import typer

from .loader import (
    CatalogNotFound,
    CatalogSchemaError,
    ConfigError,
    ExternalEntry,
    PerWorkspaceConfig,
    UnknownCLIError,
    UnknownFieldError,
    find_entry,
    load_catalog,
    render_wrapper,
)


app = typer.Typer(
    help=(
        "External subpackage: read/write per-workspace configs for CLIs "
        "declared in external-clis.yaml."
    ),
    no_args_is_help=True,
)
config_app = typer.Typer(help="Manage one CLI's per-workspace config.", no_args_is_help=True)
app.add_typer(config_app, name="config")


# ---------------------------------------------------------------------------
# Defaults + helpers
# ---------------------------------------------------------------------------


DEFAULT_CATALOG_PATH = Path.home() / ".pi" / "agent" / "external-clis.yaml"


def _err(msg: str) -> "typer.Exit":
    typer.echo(msg, err=True)
    raise typer.Exit(code=1)


def _load_entries(catalog: Optional[Path]) -> tuple[ExternalEntry, ...]:
    try:
        return load_catalog(catalog or DEFAULT_CATALOG_PATH)
    except CatalogNotFound as e:
        _err(str(e))
    except CatalogSchemaError as e:
        _err(f"Catalog is malformed:\n  {e}")


def _resolve_entry(
    name: str, catalog: Optional[Path]
) -> ExternalEntry:
    entries = _load_entries(catalog)
    try:
        return find_entry(entries, name)
    except UnknownCLIError as e:
        _err(str(e))


def _config_for(entry: ExternalEntry, cwd: Optional[Path]) -> PerWorkspaceConfig:
    try:
        return PerWorkspaceConfig(entry, cwd=cwd or Path.cwd())
    except ConfigError as e:
        _err(str(e))


def _mask_value(value: Optional[str], secret: bool) -> str:
    if value is None:
        return "<unset>"
    if secret:
        return "<set, secret>"
    return value


# ---------------------------------------------------------------------------
# external config <name> show
# ---------------------------------------------------------------------------


@config_app.command("show")
def config_show(
    name: str = typer.Argument(..., help="Catalog entry name (e.g. ntfy)."),
    catalog: Optional[Path] = typer.Option(
        None, "--catalog",
        help="Override the catalog path (default: ~/.pi/agent/external-clis.yaml).",
    ),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Render the per-workspace config for ``<name>`` (secrets masked)."""
    entry = _resolve_entry(name, catalog)
    cfg = _config_for(entry, cwd)
    values = cfg.read()

    typer.echo(f"# {entry.name}")
    typer.echo(f"# Path: {cfg.path}")
    typer.echo(f"# Path exists: {cfg.path.is_file()}")
    typer.echo("")
    if entry.config is None:
        typer.echo("(no schema declared)")
        return
    if not entry.config.fields:
        typer.echo("(no fields declared)")
        return

    width = max(len(f.name) for f in entry.config.fields)
    for f in entry.config.fields:
        marker = " (required)" if f.required else ""
        val = _mask_value(values.get(f.name), f.secret)
        typer.echo(f"  {f.name:<{width}}  {val}{marker}")


# ---------------------------------------------------------------------------
# external config <name> get <key>
# ---------------------------------------------------------------------------


@config_app.command("get")
def config_get(
    name: str = typer.Argument(..., help="Catalog entry name."),
    key: str = typer.Argument(..., help="Field name declared in the catalog."),
    catalog: Optional[Path] = typer.Option(None, "--catalog"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Print one field's value (secrets masked unless --reveal-secret)."""
    entry = _resolve_entry(name, catalog)
    cfg = _config_for(entry, cwd)
    try:
        field_spec = next(f for f in (entry.config.fields if entry.config else []) if f.name == key)
    except StopIteration:
        _err(
            f"Field {key!r} is not declared for {name!r}. "
            f"Declared: "
            + (", ".join(f.name for f in (entry.config.fields if entry.config else [])) or "(none)")
            + "."
        )

    values = cfg.read()
    if key not in values:
        typer.echo("<unset>")
        return

    typer.echo(_mask_value(values[key], field_spec.secret))


# ---------------------------------------------------------------------------
# external config <name> set <key> <value>
# ---------------------------------------------------------------------------


@config_app.command("set")
def config_set(
    name: str = typer.Argument(..., help="Catalog entry name."),
    key: str = typer.Argument(..., help="Field name declared in the catalog."),
    value: str = typer.Argument(..., help="Value to write."),
    catalog: Optional[Path] = typer.Option(None, "--catalog"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Set one field. Creates the per-workspace config file if absent."""
    entry = _resolve_entry(name, catalog)
    cfg = _config_for(entry, cwd)
    try:
        cfg.set(key, value)
    except UnknownFieldError as e:
        _err(str(e))
    typer.echo(f"Set {key} = {_mask_value(value, False if key != 'auth_token' else True)} in {cfg.path}")


# ---------------------------------------------------------------------------
# external config <name> unset <key>
# ---------------------------------------------------------------------------


@config_app.command("unset")
def config_unset(
    name: str = typer.Argument(..., help="Catalog entry name."),
    key: str = typer.Argument(..., help="Field name declared in the catalog."),
    catalog: Optional[Path] = typer.Option(None, "--catalog"),
    cwd: Optional[Path] = typer.Option(None, "--cwd"),
) -> None:
    """Clear one field (writes ``key:`` with empty value)."""
    entry = _resolve_entry(name, catalog)
    cfg = _config_for(entry, cwd)
    try:
        cfg.unset(key)
    except UnknownFieldError as e:
        _err(str(e))
    typer.echo(f"Cleared {key} in {cfg.path}")


# ---------------------------------------------------------------------------
# external install
# ---------------------------------------------------------------------------


DEFAULT_DEPLOYED_PATH = Path.home() / ".pi" / "agent" / "external-clis.yaml"


@app.command("install")
def install_all(
    catalog: Optional[Path] = typer.Option(
        None, "--catalog",
        help="Catalog source to install from. "
             "Default: ~/.pi/agent/external-clis.yaml (the deployed copy).",
    ),
    deployed_path: Optional[Path] = typer.Option(
        None, "--deployed",
        help="Where to copy the catalog for runtime reads. "
             "Default: ~/.pi/agent/external-clis.yaml.",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run",
        help="Print actions without executing install commands or writing files.",
    ),
) -> None:
    """Install every catalog entry and generate wrappers.

    Steps per entry:

      1. If ``install.post_check`` fails, run ``install.command`` via ``bash -c``
         (idempotent; safe to re-run).
      2. If ``wrap: true``, resolve the upstream binary on PATH and write
         ``~/.local/bin/my-<name>`` from the wrapper template.
      3. Report drift: warn if the post_check still fails after install.

    The catalog is copied to ``<deployed>`` so runtime reads (the agent's
    snapshot, the per-CLI config commands) find a current copy. Use
    ``--catalog`` to install from an out-of-tree source path; the deployed
    copy is always updated to match.
    """
    source = catalog or DEFAULT_DEPLOYED_PATH
    target = deployed_path or DEFAULT_DEPLOYED_PATH

    if not source.is_file():
        _err(f"Catalog not found at {source}.")

    # Copy the catalog to its deployed location first so subsequent
    # ``my-extensions info`` reads see the freshly-staged version.
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)

    entries = _load_entries(source)
    if not entries:
        typer.echo("external-clis: catalog is empty; nothing to install.")
        return

    bin_dir = Path.home() / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)

    failures: list[str] = []

    for entry in entries:
        typer.echo(f"external-cli: {entry.name} (wrap={entry.wrap})")

        # Step 1: post_check gates the install command.
        post_check = entry.install.post_check
        rc = _run_check(post_check, dry_run=dry_run)
        if rc == 0:
            typer.echo(f"  already installed ({post_check})")
        else:
            typer.echo(f"  installing via catalog install.command...")
            if dry_run:
                typer.echo(f"  (dry-run) would run: {entry.install.command!r}")
            else:
                rc = subprocess.run(
                    ["bash", "-c", entry.install.command],
                    check=False,
                ).returncode
                if rc != 0:
                    failures.append(f"{entry.name}: install command exited {rc}")
                    typer.echo(f"  ERROR: install command exited {rc}")
                    continue
            # Re-check
            if not dry_run and _run_check(post_check) != 0:
                failures.append(f"{entry.name}: post_check failed after install")
                typer.echo(f"  ERROR: post_check still failing: {post_check}")
                continue

        # Step 2: wrapper generation for wrap=true entries.
        if entry.wrap:
            real_bin = shutil.which(entry.name) if not dry_run else None
            if not dry_run and real_bin is None:
                failures.append(f"{entry.name}: not on PATH after install; cannot wrap")
                typer.echo(f"  ERROR: not on PATH after install; cannot wrap")
                continue

            config_path = (
                entry.config.path if entry.config is not None else f".pi/{entry.name}-config.yaml"
            )
            wrapper_path = bin_dir / f"my-{entry.name}"
            if dry_run:
                typer.echo(
                    f"  (dry-run) would write {wrapper_path} "
                    f"wrapping {entry.name} "
                    f"(real path resolved at install time)"
                )
            else:
                body = render_wrapper(
                    entry,
                    real_binary_path=real_bin,  # type: ignore[arg-type]
                    config_path_template=config_path,
                )
                wrapper_path.write_text(body, encoding="utf-8")
                wrapper_path.chmod(0o755)
                typer.echo(f"  wrapper: {wrapper_path}")

    if failures:
        typer.echo("")
        typer.echo(f"WARN: {len(failures)} external CLI(s) had issues:")
        for f in failures:
            typer.echo(f"  - {f}")


def _run_check(check: str, *, dry_run: bool = False) -> int:
    """Run a single shell expression, return exit code. Dry-run = 1 (force install)."""
    if dry_run:
        return 1
    return subprocess.run(["bash", "-c", check], check=False).returncode


def main() -> None:
    app()


if __name__ == "__main__":
    app()
