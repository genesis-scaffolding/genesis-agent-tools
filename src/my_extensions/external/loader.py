"""Pure logic for the external subpackage.

Loads and validates the ``external-clis.yaml`` catalog (deployed to
``~/.pi/agent/external-clis.yaml``), and provides read/write access to
the per-workspace config files declared by each entry. No typer, no
side effects beyond the file paths the caller hands in — the I/O
surface is parameterized so tests can drive it with fixture paths.

Three external artifacts this module knows about:

* ``<catalog_path>`` — the YAML catalog, deployed alongside ``optin-catalog.json``.
* ``<cwd>/<config.path>`` — the per-workspace config for a given CLI
  (e.g. ``.pi/ntfy-config.yaml``). Created lazily by ``set_config_field``
  on first write.
* ``~/.local/bin/my-<name>`` — the wrapper bash script, installed by
  ``install.sh``; this module just formats its body via
  :func:`render_wrapper`.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class CatalogError(Exception):
    """Base error for catalog + config problems."""


class CatalogNotFound(CatalogError):
    """The catalog file could not be read."""


class CatalogSchemaError(CatalogError):
    """The catalog contains an entry that doesn't match the schema."""


class UnknownCLIError(CatalogError):
    """The requested CLI is not in the catalog."""


class ConfigError(CatalogError):
    """Per-workspace config operation failed."""


class UnknownFieldError(ConfigError):
    """A ``set``/``get``/``unset`` referenced a field the schema doesn't declare."""


class RequiredFieldError(ConfigError):
    """A required field is missing from the existing config."""


# ---------------------------------------------------------------------------
# Data shapes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConfigField:
    """One declared field in an entry's config schema.

    Two runtime hooks the wrapper can wire up:

    * ``as_env: <VAR>`` — wrapper sets the named env var from this field.
      Use it for settings ntfy reads from the environment (e.g. ``NTFY_TOPIC``).
    * ``as_client_yml: <key>`` — wrapper appends ``<key>: <value>`` to a
      generated native config file, then passes ``--config <tmpfile>``
      to the binary. Use it for settings the binary only reads from a
      config file (e.g. ntfy's ``default-host``).

    At most one of the two is set per field. ``required`` fields without
    a value cause the wrapper to refuse to exec at runtime — use that
    for safety guards where the user *must* explicitly opt in.
    """

    name: str
    required: bool = False
    secret: bool = False
    example: Optional[str] = None
    as_env: Optional[str] = None
    as_client_yml: Optional[str] = None


@dataclass(frozen=True)
class InstallSpec:
    """Install command + post-check for one entry.

    ``command`` is a shell snippet; ``post_check`` is a single shell
    expression that exits 0 when the binary is on PATH.
    """

    command: str
    post_check: str


@dataclass(frozen=True)
class ConfigSpec:
    """Per-workspace config location + schema for one entry.

    ``path`` is interpreted relative to ``<cwd>`` by the wrapper at
    call time. ``fields`` is ordered to match the catalog (matters
    because the wrapper generates its case-statement in order).
    """

    path: str
    format: str
    fields: tuple[ConfigField, ...]


@dataclass(frozen=True)
class CommandSpec:
    """One subcommand declared in the catalog."""

    name: str
    description: str


@dataclass(frozen=True)
class ExternalEntry:
    """One row of the catalog, validated and type-coerced.

    ``usage_notes`` is an optional free-text block, printed by the
    generated wrapper's ``--help`` branch after the mechanical banner.
    It carries the CLI-specific usage lore the agent cannot discover
    from the upstream binary's own help (e.g. "pass the tag with
    ``--tag``, never inside the message body"). It never carries
    configured values.
    """

    name: str
    description: str
    wrap: bool
    homepage: Optional[str]
    install: InstallSpec
    config: Optional[ConfigSpec]
    commands: tuple[CommandSpec, ...]
    skills: tuple[str, ...]
    usage_notes: Optional[str] = None


# ---------------------------------------------------------------------------
# Catalog loading
# ---------------------------------------------------------------------------


_VALID_FIELD_TYPES: set[str] = {"string"}  # extensible later; v1 is string-only


def _parse_field(name: str, raw: Any) -> ConfigField:
    """Validate + coerce one ``<name>: {...}`` sub-mapping of ``config.fields``."""
    if not isinstance(raw, dict):
        raise CatalogSchemaError(
            f"Field {name!r}: expected a mapping (type, required, secret, as_env), "
            f"got {type(raw).__name__}"
        )

    if not re.fullmatch(r"[a-z_][a-z0-9_]*", name):
        raise CatalogSchemaError(
            f"Field name {name!r}: must be lowercase snake_case identifier"
        )

    required = bool(raw.get("required", False))
    secret = bool(raw.get("secret", False))
    example = raw.get("example")
    as_env = raw.get("as_env")
    as_client_yml = raw.get("as_client_yml")

    if example is not None and not isinstance(example, str):
        raise CatalogSchemaError(
            f"Field {name!r}: 'example' must be a string, got {type(example).__name__}"
        )
    if as_env is not None and not isinstance(as_env, str):
        raise CatalogSchemaError(
            f"Field {name!r}: 'as_env' must be a string, got {type(as_env).__name__}"
        )
    if as_env is not None and not re.fullmatch(r"[A-Z_][A-Z0-9_]*", as_env):
        raise CatalogSchemaError(
            f"Field {name!r}: 'as_env' value {as_env!r} is not a valid env var name"
        )
    if as_client_yml is not None:
        if not isinstance(as_client_yml, str):
            raise CatalogSchemaError(
                f"Field {name!r}: 'as_client_yml' must be a string, got "
                f"{type(as_client_yml).__name__}"
            )
        # kebab-case (lowercase with hyphens). Accept alphanumerics + dash
        # + underscore (ntfy uses these in client.yml fields).
        if not re.fullmatch(r"[a-z][a-z0-9_-]*", as_client_yml):
            raise CatalogSchemaError(
                f"Field {name!r}: 'as_client_yml' value {as_client_yml!r} is not "
                f"a valid config-file key (expected lowercase kebab-case)"
            )
    if as_env is not None and as_client_yml is not None:
        raise CatalogSchemaError(
            f"Field {name!r}: 'as_env' and 'as_client_yml' are mutually exclusive; "
            f"each field maps to exactly one mechanism"
        )

    return ConfigField(
        name=name,
        required=required,
        secret=secret,
        example=example,
        as_env=as_env,
        as_client_yml=as_client_yml,
    )


def _parse_install(raw: Any) -> InstallSpec:
    if not isinstance(raw, dict):
        raise CatalogSchemaError(
            f"install: must be a mapping with 'command' and 'post_check'"
        )
    command = raw.get("command")
    post_check = raw.get("post_check")
    if not isinstance(command, str) or not command.strip():
        raise CatalogSchemaError("install.command: must be a non-empty string")
    if not isinstance(post_check, str) or not post_check.strip():
        raise CatalogSchemaError("install.post_check: must be a non-empty string")
    return InstallSpec(command=command, post_check=post_check)


def _parse_config(raw: Any) -> Optional[ConfigSpec]:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise CatalogSchemaError(
            f"config: must be a mapping or null, got {type(raw).__name__}"
        )
    path = raw.get("path")
    format_ = raw.get("format", "yaml")
    fields_raw = raw.get("fields")

    if not isinstance(path, str) or not path.strip():
        raise CatalogSchemaError("config.path: must be a non-empty string")
    if format_ not in {"yaml", "json"}:
        raise CatalogSchemaError(f"config.format: {format_!r} is not supported (yaml|json)")
    if not isinstance(fields_raw, dict):
        raise CatalogSchemaError(
            f"config.fields: must be a mapping, got {type(fields_raw).__name__}"
        )

    fields: list[ConfigField] = []
    for name, value in fields_raw.items():
        fields.append(_parse_field(name, value))
    return ConfigSpec(path=path, format=format_, fields=tuple(fields))


def _parse_command(raw: Any) -> CommandSpec:
    if not isinstance(raw, dict):
        raise CatalogSchemaError(
            f"commands[]: must be a mapping with 'name' and 'description'"
        )
    name = raw.get("name")
    desc = raw.get("description")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", name):
        raise CatalogSchemaError(
            f"commands[].name: {name!r} is not a valid command name"
        )
    if not isinstance(desc, str) or not desc.strip():
        raise CatalogSchemaError(
            f"commands[].description: must be a non-empty string"
        )
    return CommandSpec(name=name, description=desc)


def _parse_entry(raw: Any) -> ExternalEntry:
    if not isinstance(raw, dict):
        raise CatalogSchemaError(
            f"Entry: must be a mapping, got {type(raw).__name__}"
        )
    name = raw.get("name")
    description = raw.get("description")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_-]*", name):
        raise CatalogSchemaError(f"name: {name!r} is not a valid identifier")
    if not isinstance(description, str) or not description.strip():
        raise CatalogSchemaError(f"description for {name!r}: must be a non-empty string")
    if "\n" in description:
        raise CatalogSchemaError(
            f"description for {name!r}: must be a single line"
        )

    wrap = bool(raw.get("wrap", False))
    homepage = raw.get("homepage")
    if homepage is not None and not isinstance(homepage, str):
        raise CatalogSchemaError(f"homepage: must be a string or null")

    install = _parse_install(raw.get("install"))
    config = _parse_config(raw.get("config"))

    commands_raw = raw.get("commands", [])
    if not isinstance(commands_raw, list):
        raise CatalogSchemaError(f"commands: must be a list, got {type(commands_raw).__name__}")
    commands = tuple(_parse_command(c) for c in commands_raw)

    skills_raw = raw.get("skills", [])
    if not isinstance(skills_raw, list) or not all(isinstance(s, str) for s in skills_raw):
        raise CatalogSchemaError(f"skills: must be a list of strings")

    # Optional free-text usage block. Printed by the wrapper's --help
    # branch, after the mechanical banner. Internal line breaks are
    # preserved; only outer whitespace is stripped.
    usage_notes = raw.get("usage_notes")
    if usage_notes is not None:
        if not isinstance(usage_notes, str):
            raise CatalogSchemaError(
                f"usage_notes for {name!r}: must be a string or null, "
                f"got {type(usage_notes).__name__}"
            )
        if not usage_notes.strip():
            raise CatalogSchemaError(
                f"usage_notes for {name!r}: must not be empty or whitespace-only"
            )
        usage_notes = usage_notes.strip()

    # Cross-validation: each field's mapping target (env-var name or
    # client.yml key) must be unique across the entry's fields.
    if config is not None:
        seen_env: set[str] = set()
        seen_yml: set[str] = set()
        for f in config.fields:
            if f.as_env is not None:
                if f.as_env in seen_env:
                    raise CatalogSchemaError(
                        f"Duplicate as_env {f.as_env!r} across fields of {name!r}"
                    )
                seen_env.add(f.as_env)
            if f.as_client_yml is not None:
                if f.as_client_yml in seen_yml:
                    raise CatalogSchemaError(
                        f"Duplicate as_client_yml {f.as_client_yml!r} "
                        f"across fields of {name!r}"
                    )
                seen_yml.add(f.as_client_yml)

    return ExternalEntry(
        name=name,
        description=description,
        wrap=wrap,
        homepage=homepage,
        install=install,
        config=config,
        commands=commands,
        skills=tuple(skills_raw),
        usage_notes=usage_notes,
    )


def load_catalog(path: str | os.PathLike[str]) -> tuple[ExternalEntry, ...]:
    """Load and validate the catalog at ``path``.

    Returns a tuple (order preserved) of fully coerced entries. Raises
    :class:`CatalogNotFound` if the file is missing, or
    :class:`CatalogSchemaError` if any entry is malformed.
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
            f"{p}: top level must be a mapping (keys: version, external)"
        )
    version = data.get("version")
    if version != 1:
        raise CatalogSchemaError(
            f"{p}: catalog version must be 1 (got {version!r})"
        )

    external = data.get("external")
    if not isinstance(external, list):
        raise CatalogSchemaError(f"{p}: 'external' must be a list")

    entries = [_parse_entry(raw) for raw in external]

    # No duplicate names
    seen: set[str] = set()
    for e in entries:
        if e.name in seen:
            raise CatalogSchemaError(f"Duplicate entry name: {e.name!r}")
        seen.add(e.name)

    return tuple(entries)


def find_entry(
    entries: Iterable[ExternalEntry], name: str
) -> ExternalEntry:
    """Look up an entry by ``name``. Raises :class:`UnknownCLIError`."""
    for e in entries:
        if e.name == name:
            return e
    raise UnknownCLIError(f"No such external CLI: {name!r}")


# ---------------------------------------------------------------------------
# Discovery shape (consumed by my-extensions info)
# ---------------------------------------------------------------------------


def entry_public_name(entry: ExternalEntry) -> str:
    """The name shown in the agent's snapshot.

    ``wrap=true`` entries render with ``my-`` prefix so the agent
    types the wrapper (which preserves env-var setup) rather than
    the underlying upstream binary. Unwrapped entries render as the
    raw name.
    """
    if entry.wrap:
        return f"my-{entry.name}"
    return entry.name


def list_discovery(entries: Iterable[ExternalEntry]) -> list[dict[str, Any]]:
    """Return the same shape ``list_subpackages`` returns for one entry.

    ``{name, description, skills, cli_command, commands: [{name, description}]}``
    with the umbrella's ``name`` field set to :func:`entry_public_name`.
    Commands are also prefixed (``my-ntfy publish``, etc.) when the
    entry is wrapped, so copy-pasting from the snapshot Just Works.
    """
    out: list[dict[str, Any]] = []
    for e in entries:
        if e.wrap:
            public = f"my-{e.name}"
            cmd_prefix = f"my-{e.name} "
        else:
            public = e.name
            cmd_prefix = ""
        out.append(
            {
                "name": public,
                "description": e.description,
                "skills": list(e.skills),
                "cli_command": public,  # same as name; the agent's copy target
                "commands": [
                    {
                        "name": f"{cmd_prefix}{c.name}",
                        "description": c.description,
                    }
                    for c in e.commands
                ],
            }
        )
    return out


# ---------------------------------------------------------------------------
# Per-workspace config (read/write)
# ---------------------------------------------------------------------------


class PerWorkspaceConfig:
    """Editor for one CLI's per-workspace config file.

    File format: flat ``key: value`` YAML (no nesting) plus ``#`` comments.
    Strictly restricted to the fields declared in the entry's catalog
    schema — :meth:`set` and :meth:`unset` reject any key not present.
    """

    def __init__(
        self,
        entry: ExternalEntry,
        *,
        cwd: str | os.PathLike[str],
        homedir: Optional[str | os.PathLike[str]] = None,
    ) -> None:
        self.entry = entry
        self.cwd = Path(cwd)
        if self.entry.config is None:
            raise ConfigError(
                f"Entry {entry.name!r} does not declare a per-workspace config"
            )

    @property
    def path(self) -> Path:
        assert self.entry.config is not None
        return self.cwd / self.entry.config.path

    def _declared_fields(self) -> dict[str, ConfigField]:
        assert self.entry.config is not None
        return {f.name: f for f in self.entry.config.fields}

    def _validate_field_key(self, key: str) -> ConfigField:
        fields = self._declared_fields()
        if key not in fields:
            raise UnknownFieldError(
                f"Field {key!r} is not declared for {self.entry.name!r}. "
                f"Declared: {sorted(fields) or '(none)'}."
            )
        return fields[key]

    def read(self) -> dict[str, Optional[str]]:
        """Read all declared fields. Returns ``{name: value-or-None}``."""
        declared = self._declared_fields()
        out: dict[str, Optional[str]] = {n: None for n in declared}
        if not self.path.is_file():
            return out

        with self.path.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if data is None:
            return out
        if not isinstance(data, dict):
            raise ConfigError(f"{self.path}: not a YAML mapping")

        for k, v in data.items():
            if k not in declared:
                # Unknown keys are tolerated (we don't own this file's schema).
                continue
            if v is None:
                out[k] = None
            elif isinstance(v, (str, int, float, bool)):
                out[k] = str(v)
            else:
                raise ConfigError(
                    f"{self.path}: field {k!r} has non-scalar value {v!r}"
                )
        return out

    def _check_required(self, values: dict[str, Optional[str]]) -> None:
        for f in self._declared_fields().values():
            if f.required and not values.get(f.name):
                raise RequiredFieldError(
                    f"Field {f.name!r} is required for {self.entry.name!r} "
                    f"but is unset"
                )

    def set(self, key: str, value: str) -> None:
        self._validate_field_key(key)
        existing = self.read()
        existing[key] = value
        self._write(existing)

    def unset(self, key: str) -> None:
        self._validate_field_key(key)
        existing = self.read()
        existing[key] = None
        self._write(existing)

    def _write(self, values: dict[str, Optional[str]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            f"# Per-workspace config for {self.entry.name}",
            f"# Path: <cwd>/{self.entry.config.path}",  # type: ignore[union-attr]
            "# Edit via `my-extensions external config <name> set <key> <value>`,",
            "# or by hand. Comments and blank lines are preserved by tools that",
            "# respect this format.",
            "",
        ]
        for f in self._declared_fields().values():
            v = values.get(f.name)
            if v is None:
                lines.append(f"# {f.name}: ")
            else:
                # Quote only when plain-style YAML would mis-parse the value:
                #   - empty string (we already excluded None above)
                #   - leading/trailing whitespace (would be stripped by parser)
                #   - contains ': ' (would terminate the scalar mid-value)
                #   - contains ' #' (would start a YAML comment to EOL)
                # Bare URLs like ``https://ntfy.sh`` parse fine in plain style
                # because YAML is permissive about URIs.
                needs_quote = (
                    v == ""
                    or v != v.strip()
                    or ": " in v
                    or " #" in v
                )
                if needs_quote:
                    if '"' not in v:
                        v_out = f'"{v}"'
                    elif "'" not in v:
                        v_out = f"'{v}'"
                    else:
                        # Both quote chars present; escape double quotes.
                        escaped = v.replace('"', '\\"')
                        v_out = f'"{escaped}"'
                else:
                    v_out = v
                lines.append(f"{f.name}: {v_out}")
        self.path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            self.path.chmod(0o600)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Wrapper script generation
# ---------------------------------------------------------------------------


def render_help_banner(
    entry: ExternalEntry,
    *,
    real_binary_path: str,
    config_path_template: str,
) -> str:
    """Render the agent-facing banner the wrapper prints for ``--help``.

    The banner has two layers:

    * a **mechanical** layer, generated from the catalog entry itself
      (wrapper name, wrapped binary + path, per-workspace config
      location, one line per configured field with its mapping
      mechanism, the required-field safety guard);
    * a **hand-authored** layer, the entry's ``usage_notes`` free-text
      block, carrying the CLI-specific usage lore the upstream's own
      help cannot state (e.g. "pass the tag with ``--tag``, never
      inside the message body").

    The banner carries field NAMES, mapping MECHANISMS and
    required/secret MARKERS only. It never reads, resolves or prints a
    configured value — the host URL, the token and the topic stay in
    the per-workspace config file and are never echoed into the help
    output.
    """
    if not entry.wrap:
        raise ValueError(
            f"render_help_banner called for non-wrapped entry {entry.name!r}"
        )
    public = entry_public_name(entry)
    fields = tuple(entry.config.fields) if entry.config is not None else ()
    required_names = [f.name for f in fields if f.required]

    lines: list[str] = []
    lines.append(f"=== {public} wrapper ===")
    lines.append(
        f"{public} is a GENERATED WRAPPER around the real {entry.name} binary. "
        f"It is not {entry.name} itself."
    )
    lines.append(
        f"Always call {public} (not {entry.name}): the wrapper applies the "
        f"per-workspace settings below before running {entry.name}."
    )
    lines.append(f"Wrapped binary: {real_binary_path}")
    lines.append(f"Per-workspace config: <cwd>/{config_path_template}")
    lines.append("")

    if fields:
        lines.append(
            "Pre-filled settings (read from the per-workspace config above when "
            "present; the configured values themselves are never printed here):"
        )
        for f in fields:
            if f.as_env is not None:
                mechanism = f"exported as the environment variable {f.as_env}"
            elif f.as_client_yml is not None:
                mechanism = (
                    f'written to the generated client.yml as "{f.as_client_yml}"'
                )
            else:
                mechanism = "declared, but not mapped to a runtime mechanism"
            markers: list[str] = []
            if f.required:
                markers.append("required")
            if f.secret:
                markers.append("secret; its value is not printed")
            suffix = f" ({'; '.join(markers)})" if markers else ""
            lines.append(f"- {f.name}: {mechanism}{suffix}")
    else:
        lines.append(
            "Pre-filled settings: none (this entry declares no config fields)."
        )

    lines.append("")
    if required_names:
        lines.append(
            "Safety guard: the wrapper refuses to run until these required fields "
            "are set: " + ", ".join(required_names) + "."
        )
        lines.append(
            f"Set a field with: my-extensions external config {entry.name} "
            f"set <field> <value>"
        )
    else:
        lines.append(
            "Safety guard: none (this wrapper has no required fields, so it "
            "always runs the wrapped binary)."
        )

    if entry.usage_notes:
        lines.append("")
        lines.append(entry.usage_notes.rstrip())

    lines.append("")
    lines.append(f"=== {entry.name} help follows ===")
    return "\n".join(lines)


def render_wrapper(
    entry: ExternalEntry,
    *,
    real_binary_path: str,
    config_path_template: str,
) -> str:
    """Render the bash body of ``my-<name>`` for a wrapped entry.

    ``real_binary_path`` is the absolute path to the upstream binary,
    baked into the script at install time. ``config_path_template``
    is the relative config path declared by the entry (no ``<cwd>``
    interpolation here — the script substitutes ``$(pwd)`` itself).

    The wrapper handles two field mappings (each field has at most one):

    * ``as_env: <VAR>`` — exported as an env var before exec.
    * ``as_client_yml: <key>`` — written into a generated native
      config file; the wrapper exports ``NTFY_CONFIG`` (or sets the
      binary's equivalent flag) so the binary reads that file. Use
      this for settings the binary only reads from a config file
      (e.g. ntfy's ``default-host``).

    If any field is ``required: true``, the wrapper refuses to exec
    until that field is populated. This is the safety guard against
    silent fallback to upstream defaults (e.g. ntfy's public server).

    ``--help`` / ``-h`` is intercepted *before* the config is read and
    before the safety guard: the wrapper prints its own banner (what
    it wraps, what it pre-fills, how to set the fields) and then
    exec's the real binary with the argv unchanged, so the upstream's
    own help still follows. Help therefore always works — even before
    the required fields are configured — and never publishes.
    """
    if not entry.wrap:
        raise ValueError(f"render_wrapper called for non-wrapped entry {entry.name!r}")

    # Collect mappings; build the case-statement lines.
    client_yml_mappings: list[tuple[str, str]] = []
    env_mappings: list[tuple[str, str]] = []
    required_field_names: list[str] = []
    if entry.config is not None:
        for f in entry.config.fields:
            if f.required:
                required_field_names.append(f.name)
            if f.as_client_yml is not None:
                client_yml_mappings.append((f.name, f.as_client_yml))
            elif f.as_env is not None:
                env_mappings.append((f.name, f.as_env))

    # Track required fields so we know which case arms must set the
    # REQUIRED_SET sentinel. Each field's case arm gets a uniform
    # pattern: do its work (write client.yml or export env var), then
    # mark REQUIRED_SET if this field is required.
    required_set: set[str] = set(required_field_names)

    def _case_yml(fname: str, yname: str) -> str:
        sentinel = f"; REQUIRED_SET[{fname}]=1" if fname in required_set else ""
        return f"            {fname}) echo \"{yname}: $val\" >> \"$TMP_CONFIG\"{sentinel} ;;"

    def _case_env(fname: str, ename: str) -> str:
        sentinel = f"; REQUIRED_SET[{fname}]=1" if fname in required_set else ""
        return f"            {fname}) export {ename}=\"$val\"{sentinel} ;;"

    yml_lines = [_case_yml(f, y) for f, y in client_yml_mappings]
    env_lines = [_case_env(f, e) for f, e in env_mappings]
    case_lines = "\n".join(yml_lines + env_lines) if (yml_lines or env_lines) else "            *) : ;;"
    case_lines = case_lines.rstrip("\n")

    # Wrap the safety-guard logic in a runtime check when the entry
    # has any required fields.
    guard_setup = ""
    guard_assert = ""
    if required_set:
        guard_setup = "declare -A REQUIRED_SET=()"
        required_set_names = " ".join(f'"{n}"' for n in required_set)
        guard_assert = f"""
# Safety guard: every required field must be present.
missing=()
for r in {required_set_names}; do
    [[ -n "${{REQUIRED_SET[$r]+x}}" ]] || missing+=("$r")
done
if (( ${{#missing[@]}} > 0 )); then
    echo "my-{entry.name}: refusing to exec — required field(s) unset in $(pwd)/{config_path_template}:" >&2
    for m in "${{missing[@]}}"; do
        echo "  - $m" >&2
    done
    echo "  Set with: external config {entry.name} set <field> <value>" >&2
    exit 2
fi
"""

    # NOTE on escaping: f-string backslashes that need to reach the
    # bash output are doubled so Python doesn't consume them. The
    # bash itself uses POSIX parameter expansions + `[[ ]]`.

    # The agent-facing help banner. Rendered from catalog metadata
    # only (field names + mechanisms + markers) — never a configured
    # value. shlex.quote keeps free-text usage notes inert in bash.
    help_banner = render_help_banner(
        entry,
        real_binary_path=real_binary_path,
        config_path_template=config_path_template,
    )

    return f"""#!/usr/bin/env bash
# Auto-generated by install.sh from external-clis.yaml (name={entry.name}).
# Wraps the real {entry.name} binary. Reads <pwd>/{config_path_template} if
# present, applies declared mappings (client.yml + env vars), then exec's
# {entry.name}. Required fields with no value cause an immediate exit.
# ``--help`` / ``-h`` prints the wrapper banner, then the real binary's help.
set -e

REAL_BIN="{real_binary_path}"
HELP_BANNER={shlex.quote(help_banner)}

# Help branch: intercepted before the config is read and before the
# safety guard, so --help works even when nothing is configured yet
# and never publishes anything.
HELP_REQUESTED=0
for arg in "$@"; do
    if [[ "$arg" == "--" ]]; then
        break
    fi
    if [[ "$arg" == "--help" || "$arg" == "-h" ]]; then
        HELP_REQUESTED=1
        break
    fi
done
if (( HELP_REQUESTED )); then
    printf '%s\\n' "$HELP_BANNER"
    exec "$REAL_BIN" "$@"
fi

CONFIG="$(pwd)/{config_path_template}"
TMP_CONFIG="$(mktemp -t my-{entry.name}-XXXXXX.yml)"
trap 'rm -f "$TMP_CONFIG"' EXIT

{{
    echo "# Auto-generated by my-{entry.name} wrapper"
    echo "# Source: $(pwd)/{config_path_template}"
}} > "$TMP_CONFIG"
{guard_setup}

if [[ -f "$CONFIG" ]]; then
    while IFS= read -r line; do
        [[ -z "$line" || "$line" == \\#* ]] && continue
        key="${{line%%:*}}"
        val="${{line#*: }}"
        # Strip a single layer of surrounding single or double quotes
        # (the YAML format we write defaults to bare strings; quotes
        # only appear if the value contains YAML-special characters).
        if [[ "$val" == \\"*\\" ]]; then
            val="${{val:1:-1}}"
        elif [[ "$val" == \\'*\\' ]]; then
            val="${{val:1:-1}}"
        fi
        case "$key" in
{case_lines}
        esac
    done < "$CONFIG"
fi
{guard_assert}

# Point the wrapped binary at our generated client.yml via NTFY_CONFIG.
# We deliberately use the env var rather than a ``--config`` flag because
# many CLIs (notably ntfy) declare ``--config`` as a per-subcommand flag
# rather than a global one — wiring it ahead of the subcommand yields
# "flag provided but not defined". NTFY_CONFIG works regardless of where
# the subcommand is in the argv.
export NTFY_CONFIG="$TMP_CONFIG"

exec "$REAL_BIN" "$@"
"""
