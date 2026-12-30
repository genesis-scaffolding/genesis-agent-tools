"""Model catalog: loading and 4-branch resolution.

Catalog file, two fixed locations (no directory traversal), first found wins:

    <cwd>/.pi/subagent/models.yaml        # workspace
    ~/.pi/agent/subagent/models.yaml      # global

``load_catalog(cwd)`` is the single entry point; callers decide which
cwd to pass. Spawn-time resolution passes the *process* cwd (the
dispatching context), never the spawn's ``--cwd``: the subagent never
reads the catalog, the spawn command maps the archetype name to pi
flags, so the worktree the subagent works in is irrelevant to model
resolution. The ``subagent models`` command keeps its explicit
``--cwd`` for inspecting a given workspace's catalog.

YAML shape::

    default: big-cloud
    models:
      big-cloud:
        provider: openai
        model: gpt-x-large
        thinking: low
      local-fast:
        model: archdesktop/dirk-qwen3-8-27b-ud

Resolution chain:
1. --model given, name found in catalog → resolve to --provider/--model/--thinking.
2. --model given, no catalog or name not found → pass raw string to pi --model,
   warn on stderr if catalog exists but name wasn't in it.
3. --model omitted, catalog exists with default: → use the default entry.
4. No catalog, or catalog without default: → pass nothing to pi (pi's default).

Each branch returns a ``ResolvedModel`` (possibly None values for unneeded flags).
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml

PI_BIN = "pi"


@dataclass
class ResolvedModel:
    provider: Optional[str]      # --provider flag value (None = don't pass it)
    model: Optional[str]          # --model flag value (None = don't pass it)
    thinking: Optional[str]      # --thinking flag value (None = don't pass it)
    source: str                  # human-readable: "catalog:<name>" or "catalog:default:<name>" or "pi-default"


@dataclass
class CatalogEntry:
    model: str
    provider: Optional[str] = None
    thinking: Optional[str] = None


@dataclass
class ModelCatalog:
    path: Optional[Path]         # which file was loaded (None = no catalog found)
    default: Optional[str]      # name of the default entry (None if not set)
    models: dict[str, CatalogEntry]


def load_catalog(cwd: Path) -> ModelCatalog:
    """Load the model catalog from the first found location.

    Locations tried in order:
    1. <cwd>/.pi/subagent/models.yaml
    2. ~/.pi/agent/subagent/models.yaml
    """
    locations = [
        cwd / ".pi" / "subagent" / "models.yaml",
        Path.home() / ".pi" / "agent" / "subagent" / "models.yaml",
    ]

    for path in locations:
        if path.is_file():
            return _parse_catalog(path)

    return ModelCatalog(path=None, default=None, models={})


def _parse_catalog(path: Path) -> ModelCatalog:
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    default = raw.get("default")
    raw_models: dict = raw.get("models", {})

    models: dict[str, CatalogEntry] = {}
    for name, spec in raw_models.items():
        if not isinstance(spec, dict):
            continue
        models[name] = CatalogEntry(
            model=spec.get("model", name),
            provider=spec.get("provider"),
            thinking=spec.get("thinking"),
        )

    return ModelCatalog(path=path, default=default, models=models)


def resolve_model(
    catalog: ModelCatalog,
    requested_name: Optional[str],
) -> tuple[ResolvedModel, Optional[str]]:
    """Resolve a model name against the catalog.

    Returns (ResolvedModel, warning_or_none).
    The warning is a stderr hint for branch 2 (name given, not in catalog).
    """
    # Branch 1: name given, found in catalog
    if requested_name:
        if requested_name in catalog.models:
            entry = catalog.models[requested_name]
            return (
                ResolvedModel(
                    provider=entry.provider,
                    model=entry.model,
                    thinking=entry.thinking,
                    source=f"catalog:{requested_name}",
                ),
                None,
            )
        # Branch 2: name given, catalog exists but name not found
        if catalog.path is not None:
            return (
                ResolvedModel(
                    provider=None,
                    model=requested_name,
                    thinking=None,
                    source="pi-default",
                ),
                f"[subagent] warning: model name {requested_name!r} not found "
                f"in {catalog.path}. Passing it to pi as-is; if pi rejects it, "
                f"check for a typo in your models.yaml.",
            )
        # Branch 2 variant: no catalog at all, just pass through
        return (
            ResolvedModel(
                provider=None,
                model=requested_name,
                thinking=None,
                source="pi-default",
            ),
            None,
        )

    # Branch 3: no name given, catalog has default
    if catalog.default and catalog.default in catalog.models:
        entry = catalog.models[catalog.default]
        return (
            ResolvedModel(
                provider=entry.provider,
                model=entry.model,
                thinking=entry.thinking,
                source=f"catalog:default:{catalog.default}",
            ),
            None,
        )

    # Branch 4: no catalog or no default
    return (
        ResolvedModel(
            provider=None,
            model=None,
            thinking=None,
            source="pi-default",
        ),
        None,
    )


# ---------------------------------------------------------------------------
# Pure helpers for building pi argv
# ---------------------------------------------------------------------------

def pi_which() -> Optional[str]:
    """Return the resolved path to `pi` on PATH, or None if not found."""
    path = shutil.which(PI_BIN)
    return path


def build_pi_argv(
    prompt: str,
    resolved: ResolvedModel,
    session_id: Optional[str] = None,
    pi_bin: Optional[str] = None,
    resume: bool = False,
) -> list[str]:
    """Build the argv for spawning pi.

    Always includes --mode json. Model flags are included only when non-None.
    pi_bin defaults to the global PI_BIN constant.

    ``resume`` selects how the session is addressed:

    - ``resume=False`` (default): ``--session-id <id>`` — open the exact
      project session id, **creating** it when it does not exist yet.  This
      is what a normal spawn does (the job id is the session id).
    - ``resume=True``: ``--session <id>`` — open an **existing** session by
      exact id (or path).  pi searches the current project first and offers
      to fork a cross-project match.

    The two flags are mutually exclusive in pi (``--session-id`` cannot be
    combined with ``--session``/``--continue``/``--resume``), so the argv
    never mixes them.
    """
    argv = [pi_bin or PI_BIN, "-p", prompt, "--mode", "json"]
    if resume and not session_id:
        raise ValueError("resume requires a session id")
    if session_id:
        if resume:
            argv.extend(["--session", session_id])
        else:
            argv.extend(["--session-id", session_id])
    if resolved.provider:
        argv.extend(["--provider", resolved.provider])
    if resolved.model:
        argv.extend(["--model", resolved.model])
    if resolved.thinking:
        argv.extend(["--thinking", resolved.thinking])
    return argv
