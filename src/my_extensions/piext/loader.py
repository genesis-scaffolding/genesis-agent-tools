"""pi-extensions.yaml catalog loading and validation.

The catalog declares the pi packages (npm or git) that a machine should
run, each with a hard version pin. ``install.sh`` installs them on a
best-effort basis via the ``piext`` CLI.

Pinning is enforced here, at load time, so an unpinned entry can never
reach ``pi install``:

* npm sources must be ``npm:<pkg>@<exact-version>`` where the version is
  a literal ``X.Y.Z`` (optional prerelease / build suffix). ``latest``,
  ``^``, ``~``, ``*`` and any range are rejected.
* git sources must end with ``@<ref>`` (tag, branch, or commit).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import yaml


class CatalogNotFound(Exception):
    """The catalog file does not exist."""


class CatalogSchemaError(Exception):
    """The catalog file is malformed or declares an unpinned source."""


@dataclass(frozen=True)
class PiExtensionEntry:
    """One row of the catalog, validated and type-coerced."""

    name: str
    source: str
    description: Optional[str] = None


# npm package name: optional scope, URL-safe lowercase chars. npm names
# are lowercase by definition.
_NPM_NAME = r"(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*"
# Exact semver with optional prerelease and build metadata. No comparators,
# no ranges, no wildcards: ``^1.2.3``, ``1.x``, ``latest`` do not match.
_EXACT_VERSION = r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"


def _parse_source(name: str, raw: Any) -> str:
    """Validate one ``source`` value; return it unchanged when pinned."""
    if not isinstance(raw, str) or not raw.strip():
        raise CatalogSchemaError(
            f"source for {name!r}: must be a non-empty string"
        )
    src = raw.strip()

    if src.startswith("npm:"):
        spec = src[4:]
        if not re.fullmatch(rf"({_NPM_NAME})@({_EXACT_VERSION})", spec):
            raise CatalogSchemaError(
                f"source for {name!r}: npm sources must be "
                f"'npm:<pkg>@<exact-version>' (e.g. 'npm:@sting8k/pi-vcc@0.13.1'). "
                f"'latest', 'master', semver ranges (^, ~) and unpinned specs "
                f"are not allowed (got {spec!r})"
            )
        return src

    if src.startswith("git:"):
        spec = src[4:]
        repo, sep, ref = spec.rpartition("@")
        if not sep or not repo.strip() or not ref.strip():
            raise CatalogSchemaError(
                f"source for {name!r}: git sources must end with '@<ref>' "
                f"(tag, branch, or commit); unpinned git sources are not "
                f"allowed (got {spec!r})"
            )
        return src

    raise CatalogSchemaError(
        f"source for {name!r}: must start with 'npm:' or 'git:' (got {src!r})"
    )


def _parse_entry(raw: Any) -> PiExtensionEntry:
    if not isinstance(raw, dict):
        raise CatalogSchemaError(
            f"Entry: must be a mapping, got {type(raw).__name__}"
        )
    name = raw.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
        raise CatalogSchemaError(
            f"name: {name!r} is not a valid identifier (lowercase, starting "
            f"with a letter)"
        )
    source = _parse_source(name, raw.get("source"))

    description = raw.get("description")
    if description is not None:
        if not isinstance(description, str) or not description.strip():
            raise CatalogSchemaError(
                f"description for {name!r}: must be a non-empty string or null"
            )
        description = " ".join(description.split())

    return PiExtensionEntry(name=name, source=source, description=description)


def load_catalog(path: str | Path) -> tuple[PiExtensionEntry, ...]:
    """Load and validate the catalog at ``path``.

    Returns a tuple (order preserved) of fully coerced entries. Raises
    :class:`CatalogNotFound` if the file is missing, or
    :class:`CatalogSchemaError` if any entry is malformed or unpinned.
    """
    p = Path(path)
    if not p.is_file():
        raise CatalogNotFound(f"Catalog file not found: {p}")

    with p.open("r", encoding="utf-8") as f:
        try:
            data = yaml.safe_load(f)
        except yaml.YAMLError as e:
            raise CatalogSchemaError(f"YAML parse error in {p}: {e}") from e

    if not isinstance(data, dict):
        raise CatalogSchemaError(
            f"{p}: top level must be a mapping (keys: version, extensions)"
        )
    version = data.get("version")
    if version != 1:
        raise CatalogSchemaError(
            f"{p}: catalog version must be 1 (got {version!r})"
        )

    extensions = data.get("extensions")
    if not isinstance(extensions, list):
        raise CatalogSchemaError(f"{p}: 'extensions' must be a list")

    entries = [_parse_entry(raw) for raw in extensions]

    seen: set[str] = set()
    for e in entries:
        if e.name in seen:
            raise CatalogSchemaError(f"Duplicate entry name: {e.name!r}")
        seen.add(e.name)

    return tuple(entries)
