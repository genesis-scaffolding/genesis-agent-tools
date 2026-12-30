"""Tests for the external subpackage's loader.

Pure logic: YAML catalog parsing, schema validation, wrapper script
generation, per-workspace config round-trip. All file paths are
test-driven via tmp_path fixtures — no real ``~/.pi/agent/`` is
touched.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from my_extensions.external.loader import (
    CatalogNotFound,
    CatalogSchemaError,
    ConfigError,
    ConfigField,
    ConfigSpec,
    ExternalEntry,
    InstallSpec,
    PerWorkspaceConfig,
    RequiredFieldError,
    UnknownCLIError,
    UnknownFieldError,
    entry_public_name,
    list_discovery,
    load_catalog,
    render_help_banner,
    render_wrapper,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def write_catalog(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "external-clis.yaml"
    p.write_text(body, encoding="utf-8")
    return p


VALID_CATALOG = """\
version: 1
external:
  - name: ntfy
    wrap: true
    description: Cross-platform pub-sub push notification CLI.
    homepage: https://ntfy.sh
    install:
      command: |
        echo install-ntfy
      post_check: command -v ntfy
    config:
      path: .pi/ntfy-config.yaml
      format: yaml
      fields:
        default_host:
          required: true
          example: "https://ntfy.example.com"
          as_client_yml: "default-host"
        default_topic:
          required: false
          as_env: NTFY_TOPIC
        default_token:
          required: false
          secret: true
          as_client_yml: "default-token"
    commands:
      - name: publish
        description: "Publish a message (my-ntfy publish <topic> <msg>)."
      - name: subscribe
        description: "Subscribe and stream messages."
    skills: []
    usage_notes: |
      Tags are a flag, not message text. Pass a tag with --tag (or --tags
      for several, comma-separated). Never write a bracketed tag into the
      message body:
        my-ntfy publish --tag warning "Build failed"

      The topic is pre-set: default_topic is exported as NTFY_TOPIC, so the
      topic argument is optional. The topic is configurable per workspace:
        my-extensions external config ntfy set default_topic <topic>
  - name: gh
    wrap: false
    description: GitHub CLI.
    install:
      command: apt-get install -y gh
      post_check: command -v gh
    config:
      path: .pi/gh-config.yaml
      format: yaml
      fields: {}
    commands:
      - name: issue
        description: Manage issues.
      - name: pr
        description: Manage pull requests.
    skills: []
"""


@pytest.fixture
def catalog_path(tmp_path: Path) -> Path:
    return write_catalog(tmp_path, VALID_CATALOG)


@pytest.fixture
def entries(catalog_path: Path):
    return load_catalog(catalog_path)


# ---------------------------------------------------------------------------
# Catalog loading
# ---------------------------------------------------------------------------


def test_load_catalog_returns_ordered_entries(catalog_path):
    catalog = load_catalog(catalog_path)
    assert [e.name for e in catalog] == ["ntfy", "gh"]


def test_load_catalog_fails_when_missing(tmp_path):
    with pytest.raises(CatalogNotFound):
        load_catalog(tmp_path / "missing.yaml")


def test_load_catalog_rejects_wrong_version(tmp_path):
    p = write_catalog(tmp_path, "version: 2\nexternal: []\n")
    with pytest.raises(CatalogSchemaError, match="version must be 1"):
        load_catalog(p)


def test_load_catalog_rejects_invalid_field_name(tmp_path):
    body = """\
version: 1
external:
  - name: ntfy
    wrap: true
    description: x
    install:
      command: x
      post_check: x
    config:
      path: .pi/x.yaml
      format: yaml
      fields:
        "Bad-Name":
          as_env: BAD
    commands:
      - name: pub
        description: pub.
"""
    p = write_catalog(tmp_path, body)
    with pytest.raises(CatalogSchemaError, match="must be lowercase snake_case"):
        load_catalog(p)


def test_load_catalog_rejects_duplicate_names(tmp_path):
    body = """\
version: 1
external:
  - name: dup
    wrap: false
    description: first.
    install: {command: x, post_check: x}
    commands:
      - {name: a, description: a}
  - name: dup
    wrap: false
    description: second.
    install: {command: y, post_check: y}
    commands:
      - {name: b, description: b}
"""
    p = write_catalog(tmp_path, body)
    with pytest.raises(CatalogSchemaError, match="Duplicate entry name"):
        load_catalog(p)


def test_load_catalog_rejects_invalid_env_var_name(tmp_path):
    body = """\
version: 1
external:
  - name: x
    wrap: true
    description: d
    install: {command: e, post_check: e}
    config:
      path: .pi/x.yaml
      format: yaml
      fields:
        server_url:
          as_env: "lowercase-bad"
    commands:
      - {name: a, description: a}
"""
    p = write_catalog(tmp_path, body)
    with pytest.raises(CatalogSchemaError, match="valid env var name"):
        load_catalog(p)


def test_load_catalog_rejects_duplicate_as_env_across_fields(tmp_path):
    body = """\
version: 1
external:
  - name: x
    wrap: true
    description: d
    install: {command: e, post_check: e}
    config:
      path: .pi/x.yaml
      format: yaml
      fields:
        a:
          as_env: SAME
        b:
          as_env: SAME
    commands:
      - {name: a, description: a}
"""
    p = write_catalog(tmp_path, body)
    with pytest.raises(CatalogSchemaError, match="Duplicate as_env"):
        load_catalog(p)


# ---------------------------------------------------------------------------
# Public name + discovery
# ---------------------------------------------------------------------------


def test_entry_public_name_wrapped_prefixes_my(entries):
    assert entry_public_name(entries[0]) == "my-ntfy"


def test_entry_public_name_unwrapped_is_bare(entries):
    assert entry_public_name(entries[1]) == "gh"


def test_list_discovery_unwrapped_uses_bare_names(entries):
    disc = list_discovery(entries)
    gh = next(d for d in disc if d["cli_command"] == "gh")
    assert gh["name"] == "gh"
    assert all(c["name"] in ("issue", "pr") for c in gh["commands"])


def test_list_discovery_wrapped_uses_my_prefix(entries):
    disc = list_discovery(entries)
    ntfy = next(d for d in disc if d["cli_command"] == "my-ntfy")
    assert ntfy["name"] == "my-ntfy"
    cmd_names = [c["name"] for c in ntfy["commands"]]
    assert cmd_names == ["my-ntfy publish", "my-ntfy subscribe"]
    # Each command retains its declared description.
    assert "Publish a message" in ntfy["commands"][0]["description"]


def test_list_discovery_shape_matches_python_subpackages(entries):
    """Discovery output must be drop-in compatible with ``list_subpackages``.

    The umbrella's ``info`` command concatenates the two list sources
    and renders them with the same loop — so the keys + types must
    agree exactly.
    """
    disc = list_discovery(entries)
    keys = set(disc[0].keys())
    assert keys == {"name", "description", "skills", "cli_command", "commands"}
    for d in disc:
        assert isinstance(d["commands"], list)
        for c in d["commands"]:
            assert set(c.keys()) == {"name", "description"}


# ---------------------------------------------------------------------------
# Wrapper rendering
# ---------------------------------------------------------------------------


def test_render_wrapper_rejects_unwrapped_entry(entries):
    gh = entries[1]
    assert not gh.wrap
    with pytest.raises(ValueError, match="non-wrapped entry"):
        render_wrapper(gh, real_binary_path="/usr/bin/gh", config_path_template=".pi/gh-config.yaml")


def test_render_wrapper_embeds_real_binary_path(entries):
    ntfy = entries[0]
    body = render_wrapper(
        ntfy,
        real_binary_path="/home/foo/.local/bin/ntfy",
        config_path_template=".pi/ntfy-config.yaml",
    )
    assert 'REAL_BIN="/home/foo/.local/bin/ntfy"' in body
    assert "$(pwd)/.pi/ntfy-config.yaml" in body
    # The wrapper drives ntfy via a temp client.yml + the NTFY_CONFIG
    # env var (ntfy uses per-subcommand ``--config`` flags, which can't
    # be wired in ahead of the user's subcommand). The wrapper sets
    # the env var and exec's the binary with the user's argv verbatim.
    assert 'export NTFY_CONFIG="$TMP_CONFIG"' in body
    assert 'exec "$REAL_BIN" "$@"' in body
    assert "trap 'rm -f \"$TMP_CONFIG\"' EXIT" in body


def test_render_wrapper_emits_cases_for_env_and_client_yml_fields(entries):
    ntfy = entries[0]
    body = render_wrapper(
        ntfy,
        real_binary_path="/abs/ntfy",
        config_path_template=".pi/ntfy-config.yaml",
    )
    # ``default_host`` and ``default_token`` go into the temp client.yml.
    assert "default_host)" in body and "default-host:" in body
    assert "default_token)" in body and "default-token:" in body
    # ``default_topic`` is env-var only.
    assert "default_topic)" in body and "NTFY_TOPIC" in body


def test_render_wrapper_omits_guard_when_no_required_field(entries):
    """Catalog entries with no required fields must not emit the
    safety-guard block — the wrapper should always exec."""
    gh = ExternalEntry(
        name="gh",
        description="gh CLI.",
        wrap=True,
        homepage=None,
        install=entries[1].install,
        config=ConfigSpec(
            path=".pi/gh-config.yaml",
            format="yaml",
            fields=(),
        ),
        commands=(),
        skills=(),
    )
    body = render_wrapper(
        gh,
        real_binary_path="/usr/bin/gh",
        config_path_template=".pi/gh-config.yaml",
    )
    assert "REQUIRED_SET" not in body
    assert "refusing to exec" not in body


def test_render_wrapper_required_field_adds_guard():
    """A required field must produce the runtime guard + sentinel logic."""
    entry = ExternalEntry(
        name="ntfy",
        description="ntfy CLI.",
        wrap=True,
        homepage=None,
        install=InstallSpec(command="true", post_check="command -v ntfy"),
        config=ConfigSpec(
            path=".pi/ntfy-config.yaml",
            format="yaml",
            fields=(
                ConfigField(
                    name="default_host",
                    required=True,
                    as_client_yml="default-host",
                ),
                ConfigField(
                    name="default_topic",
                    as_env="NTFY_TOPIC",
                ),
            ),
        ),
        commands=(),
        skills=(),
    )
    body = render_wrapper(
        entry,
        real_binary_path="/abs/ntfy",
        config_path_template=".pi/ntfy-config.yaml",
    )
    assert "REQUIRED_SET" in body
    # Required field's case arm writes to the temp client.yml AND
    # marks itself seen in REQUIRED_SET (either as a `;`-separated
    # statement or a separate statement after the echo).
    assert "default_host)" in body
    assert "default-host: $val" in body
    assert '"$TMP_CONFIG"' in body
    assert "REQUIRED_SET[default_host]=1" in body
    # The non-required env-var field does NOT mark itself seen.
    assert "REQUIRED_SET[default_topic]" not in body
    assert "refusing to exec" in body
    assert "exit 2" in body


# ---------------------------------------------------------------------------
# usage_notes parsing
# ---------------------------------------------------------------------------


def test_load_catalog_accepts_usage_notes(entries):
    ntfy = entries[0]
    assert ntfy.usage_notes is not None
    assert "--tag" in ntfy.usage_notes
    assert "NTFY_TOPIC" in ntfy.usage_notes


def test_load_catalog_usage_notes_is_none_when_absent(entries):
    assert entries[1].usage_notes is None


def test_load_catalog_rejects_non_string_usage_notes(tmp_path):
    body = """\
version: 1
external:
  - name: x
    wrap: true
    description: d
    install: {command: e, post_check: e}
    usage_notes: 42
    commands:
      - {name: a, description: a}
"""
    p = write_catalog(tmp_path, body)
    with pytest.raises(CatalogSchemaError, match="usage_notes"):
        load_catalog(p)


def test_load_catalog_rejects_whitespace_only_usage_notes(tmp_path):
    body = """\
version: 1
external:
  - name: x
    wrap: true
    description: d
    install: {command: e, post_check: e}
    usage_notes: "   \\n  "
    commands:
      - {name: a, description: a}
"""
    p = write_catalog(tmp_path, body)
    with pytest.raises(CatalogSchemaError, match="usage_notes"):
        load_catalog(p)


def test_load_catalog_strips_outer_whitespace_of_usage_notes(tmp_path):
    body = """\
version: 1
external:
  - name: x
    wrap: true
    description: d
    install: {command: e, post_check: e}
    usage_notes: |
      line one
      line two
    commands:
      - {name: a, description: a}
"""
    p = write_catalog(tmp_path, body)
    entry = load_catalog(p)[0]
    assert entry.usage_notes == "line one\nline two"


# ---------------------------------------------------------------------------
# Help banner rendering
# ---------------------------------------------------------------------------


def test_render_help_banner_rejects_unwrapped_entry(entries):
    gh = entries[1]
    assert not gh.wrap
    with pytest.raises(ValueError, match="non-wrapped entry"):
        render_help_banner(
            gh,
            real_binary_path="/usr/bin/gh",
            config_path_template=".pi/gh-config.yaml",
        )


def test_render_help_banner_states_wrapper_identity(entries):
    banner = render_help_banner(
        entries[0],
        real_binary_path="/abs/path/ntfy",
        config_path_template=".pi/ntfy-config.yaml",
    )
    # The agent must be able to tell the wrapper from the real CLI.
    assert "=== my-ntfy wrapper ===" in banner
    assert "my-ntfy is a GENERATED WRAPPER around the real ntfy binary" in banner
    assert "It is not ntfy itself." in banner
    assert "Wrapped binary: /abs/path/ntfy" in banner
    assert "Per-workspace config: <cwd>/.pi/ntfy-config.yaml" in banner


def test_render_help_banner_lists_field_mechanisms_and_markers(entries):
    banner = render_help_banner(
        entries[0],
        real_binary_path="/abs/ntfy",
        config_path_template=".pi/ntfy-config.yaml",
    )
    # One line per configured field: name + mapping mechanism + markers.
    assert (
        '- default_host: written to the generated client.yml as "default-host" '
        "(required)" in banner
    )
    assert "- default_topic: exported as the environment variable NTFY_TOPIC" in banner
    assert (
        '- default_token: written to the generated client.yml as "default-token" '
        "(secret; its value is not printed)" in banner
    )
    # The safety guard + its remediation command.
    assert "Safety guard:" in banner
    assert "default_host" in banner
    assert "my-extensions external config ntfy set <field> <value>" in banner


def test_render_help_banner_includes_usage_notes_and_delimiter(entries):
    banner = render_help_banner(
        entries[0],
        real_binary_path="/abs/ntfy",
        config_path_template=".pi/ntfy-config.yaml",
    )
    # The hand-authored usage notes teach the correct invocation shape.
    assert "--tag" in banner
    assert "my-ntfy publish --tag warning" in banner
    # The upstream's own help follows the banner.
    assert banner.rstrip().endswith("=== ntfy help follows ===")


def test_render_help_banner_never_contains_configured_values(tmp_path, entries):
    """The banner is static metadata — a configured host, topic or token
    must never leak into the help output."""
    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    cfg = PerWorkspaceConfig(ntfy, cwd=cwd)
    cfg.set("default_host", "https://ntfy.example.com")
    cfg.set("default_topic", "personal-alerts")
    cfg.set("default_token", "tk_supersecret")

    banner = render_help_banner(
        ntfy,
        real_binary_path="/abs/ntfy",
        config_path_template=".pi/ntfy-config.yaml",
    )
    assert "tk_supersecret" not in banner
    assert "personal-alerts" not in banner
    assert "https://ntfy.example.com" not in banner
    # The field NAMES are present (that is the point of the banner).
    assert "default_token" in banner


def test_render_help_banner_without_required_fields(entries):
    """A synthetic entry with no required fields gets generic wording."""
    entry = ExternalEntry(
        name="gh",
        description="gh CLI.",
        wrap=True,
        homepage=None,
        install=entries[1].install,
        config=ConfigSpec(path=".pi/gh-config.yaml", format="yaml", fields=()),
        commands=(),
        skills=(),
    )
    banner = render_help_banner(
        entry,
        real_binary_path="/usr/bin/gh",
        config_path_template=".pi/gh-config.yaml",
    )
    assert "=== my-gh wrapper ===" in banner
    assert "Pre-filled settings: none" in banner
    assert "Safety guard: none" in banner


def test_render_help_banner_quotes_shell_metacharacters(entries):
    """Free-text usage notes must not be able to break out of the
    generated bash (they are embedded via shlex.quote)."""
    entry = ExternalEntry(
        name="ntfy",
        description="ntfy CLI.",
        wrap=True,
        homepage=None,
        install=entries[0].install,
        config=entries[0].config,
        commands=(),
        skills=(),
        usage_notes="Evil $(touch /tmp/pwned) `id` \"quoted\" 'single'",
    )
    banner = render_help_banner(
        entry,
        real_binary_path="/abs/ntfy",
        config_path_template=".pi/ntfy-config.yaml",
    )
    assert "Evil $(touch /tmp/pwned) `id`" in banner
    body = render_wrapper(
        entry,
        real_binary_path="/abs/ntfy",
        config_path_template=".pi/ntfy-config.yaml",
    )
    # The notes are carried inside the quoted HELP_BANNER assignment,
    # not as bare shell code.
    assert "HELP_BANNER=" in body
    assert body.count("$(touch /tmp/pwned)") == 1


# ---------------------------------------------------------------------------
# Wrapper runtime: --help branch
# ---------------------------------------------------------------------------


HELP_STUB = (
    "#!/usr/bin/env bash\n"
    "echo \"stub: upstream-help\"\n"
    "echo \"stub: argv=$*\"\n"
    "echo \"stub: NTFY_CONFIG=${NTFY_CONFIG:-<unset>}\"\n"
    "echo \"stub: NTFY_TOPIC=${NTFY_TOPIC:-<unset>}\"\n"
)


def _write_help_stub(tmp_path: Path) -> Path:
    stub_bin = tmp_path / "bin" / "ntfy"
    stub_bin.parent.mkdir(parents=True, exist_ok=True)
    stub_bin.write_text(HELP_STUB)
    stub_bin.chmod(0o755)
    return stub_bin


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_wrapper_help_prints_banner_then_upstream_help(tmp_path, entries, flag):
    """``--help`` / ``-h`` prints the wrapper banner and then the real
    binary's help. It must work with NO workspace config at all (the
    required-field guard must not block help)."""
    import subprocess

    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    stub_bin = _write_help_stub(tmp_path)

    # Pre-condition: no per-workspace config on disk.
    assert not PerWorkspaceConfig(ntfy, cwd=cwd).path.exists()

    wrapper_path = tmp_path / "my-ntfy"
    wrapper_path.write_text(
        render_wrapper(
            ntfy,
            real_binary_path=str(stub_bin),
            config_path_template=".pi/ntfy-config.yaml",
        )
    )
    wrapper_path.chmod(0o755)

    result = subprocess.run(
        [str(wrapper_path), flag],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    out = result.stdout
    # The banner comes first, the upstream's help second.
    assert "=== my-ntfy wrapper ===" in out
    assert "stub: upstream-help" in out
    assert out.index("=== my-ntfy wrapper ===") < out.index("stub: upstream-help")
    # The upstream binary received the original argv, unchanged.
    assert f"stub: argv={flag}" in out
    # No config work happened: no temp client.yml was built, no env var
    # was exported, nothing was published.
    assert "stub: NTFY_CONFIG=<unset>" in out
    assert "stub: NTFY_TOPIC=<unset>" in out


def test_wrapper_help_forwards_subcommand_help_unchanged(tmp_path, entries):
    """``my-ntfy publish --help`` also hits the banner branch, and the
    upstream still receives the full argv."""
    import subprocess

    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    stub_bin = _write_help_stub(tmp_path)

    wrapper_path = tmp_path / "my-ntfy"
    wrapper_path.write_text(
        render_wrapper(
            ntfy,
            real_binary_path=str(stub_bin),
            config_path_template=".pi/ntfy-config.yaml",
        )
    )
    wrapper_path.chmod(0o755)

    result = subprocess.run(
        [str(wrapper_path), "publish", "--help"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "=== my-ntfy wrapper ===" in result.stdout
    assert "stub: argv=publish --help" in result.stdout


def test_wrapper_help_after_terminator_is_not_help(tmp_path, entries):
    """A ``--help`` *after* a ``--`` option terminator is an argument,
    not a help request: the banner must NOT be printed."""
    import subprocess

    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    stub_bin = _write_help_stub(tmp_path)

    # Configure the required field so the call actually reaches the
    # binary (the guard would otherwise exit 2 before the exec).
    PerWorkspaceConfig(ntfy, cwd=cwd).set("default_host", "https://ntfy.example.com")

    wrapper_path = tmp_path / "my-ntfy"
    wrapper_path.write_text(
        render_wrapper(
            ntfy,
            real_binary_path=str(stub_bin),
            config_path_template=".pi/ntfy-config.yaml",
        )
    )
    wrapper_path.chmod(0o755)

    result = subprocess.run(
        [str(wrapper_path), "publish", "--", "--help"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )
    assert "=== my-ntfy wrapper ===" not in result.stdout
    assert "stub: argv=publish -- --help" in result.stdout


def test_wrapper_help_does_not_print_configured_values(tmp_path, entries):
    """Even with a fully configured workspace, the banner stays metadata
    only: no host, topic or token value is echoed."""
    import subprocess

    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    stub_bin = _write_help_stub(tmp_path)

    cfg = PerWorkspaceConfig(ntfy, cwd=cwd)
    cfg.set("default_host", "https://ntfy.example.com")
    cfg.set("default_topic", "personal-alerts")
    cfg.set("default_token", "tk_supersecret")

    wrapper_path = tmp_path / "my-ntfy"
    wrapper_path.write_text(
        render_wrapper(
            ntfy,
            real_binary_path=str(stub_bin),
            config_path_template=".pi/ntfy-config.yaml",
        )
    )
    wrapper_path.chmod(0o755)

    result = subprocess.run(
        [str(wrapper_path), "--help"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "tk_supersecret" not in result.stdout
    assert "personal-alerts" not in result.stdout
    assert "https://ntfy.example.com" not in result.stdout
    # The field names still show up, so the agent knows what is set up.
    assert "default_token" in result.stdout
    assert "default_topic" in result.stdout


# ---------------------------------------------------------------------------
# Schema validation: as_client_yml + as_env mutual exclusion
# ---------------------------------------------------------------------------


def test_load_catalog_rejects_both_as_env_and_as_client_yml(tmp_path):
    body = """\
version: 1
external:
  - name: x
    wrap: true
    description: d
    install: {command: e, post_check: e}
    config:
      path: .pi/x.yaml
      format: yaml
      fields:
        conflicting:
          as_env: FOO
          as_client_yml: foo
    commands:
      - {name: a, description: a}
"""
    p = write_catalog(tmp_path, body)
    with pytest.raises(CatalogSchemaError, match="mutually exclusive"):
        load_catalog(p)


def test_load_catalog_rejects_invalid_as_client_yml_key(tmp_path):
    body = """\
version: 1
external:
  - name: x
    wrap: true
    description: d
    install: {command: e, post_check: e}
    config:
      path: .pi/x.yaml
      format: yaml
      fields:
        bad:
          as_client_yml: "Bad Case"
    commands:
      - {name: a, description: a}
"""
    p = write_catalog(tmp_path, body)
    with pytest.raises(CatalogSchemaError, match="kebab-case"):
        load_catalog(p)


def test_load_catalog_rejects_duplicate_as_client_yml_across_fields(tmp_path):
    body = """\
version: 1
external:
  - name: x
    wrap: true
    description: d
    install: {command: e, post_check: e}
    config:
      path: .pi/x.yaml
      format: yaml
      fields:
        a:
          as_client_yml: dup-key
        b:
          as_client_yml: dup-key
    commands:
      - {name: a, description: a}
"""
    p = write_catalog(tmp_path, body)
    with pytest.raises(CatalogSchemaError, match="Duplicate as_client_yml"):
        load_catalog(p)


# ---------------------------------------------------------------------------
# Per-workspace config
# ---------------------------------------------------------------------------


def test_perworkspace_roundtrip(tmp_path, entries):
    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    cfg = PerWorkspaceConfig(ntfy, cwd=cwd)

    cfg.set("default_host", "https://ntfy.example.com")
    cfg.set("default_topic", "personal-alerts")
    cfg.set("default_token", "tk_secret")

    assert cfg.path.is_file()
    raw = cfg.path.read_text()
    assert "default_host: https://ntfy.example.com" in raw
    assert "default_topic: personal-alerts" in raw
    assert "default_token: tk_secret" in raw

    values = cfg.read()
    assert values["default_host"] == "https://ntfy.example.com"
    assert values["default_topic"] == "personal-alerts"
    assert values["default_token"] == "tk_secret"


def test_perworkspace_unset_marks_field_blank(tmp_path, entries):
    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    cfg = PerWorkspaceConfig(ntfy, cwd=cwd)
    cfg.set("default_host", "https://ntfy.example.com")
    cfg.set("default_topic", "alerts")
    cfg.unset("default_topic")

    raw = cfg.path.read_text()
    assert "default_topic:" in raw  # line present (with empty value)
    # read() must report None
    assert cfg.read()["default_topic"] is None


def test_perworkspace_read_returns_unset_for_missing_fields(tmp_path, entries):
    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    cfg = PerWorkspaceConfig(ntfy, cwd=cwd)
    # No file yet, no writes
    assert cfg.path.is_file() is False
    values = cfg.read()
    assert values == {
        "default_host": None,
        "default_topic": None,
        "default_token": None,
    }


def test_perworkspace_set_rejects_unknown_field(tmp_path, entries):
    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    cfg = PerWorkspaceConfig(ntfy, cwd=cwd)
    with pytest.raises(UnknownFieldError, match="not declared"):
        cfg.set("nonsense", "value")


def test_perworkspace_set_quotes_special_chars(tmp_path, entries):
    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    cfg = PerWorkspaceConfig(ntfy, cwd=cwd)
    cfg.set("default_host", "https://ntfy.example.com:8443?x=#y")
    raw = cfg.path.read_text()
    # Plain-style YAML parses ``?`` and ``#`` (without preceding
    # whitespace) as ordinary characters; the heuristic should not
    # over-quote. The round-trip is the contract.
    # Acceptance: either the value is bare (no quotes) or it is quoted;
    # both forms must round-trip.
    written = (
        "https://ntfy.example.com:8443?x=#y"
        if f"default_host: https://ntfy.example.com:8443?x=#y" in raw
        else '"https://ntfy.example.com:8443?x=#y"'
    )
    assert written in raw
    assert cfg.read()["default_host"] == "https://ntfy.example.com:8443?x=#y"


def test_perworkspace_set_does_not_quote_simple_url(tmp_path, entries):
    """Plain URL with no ': ' sequence is safe in YAML plain style."""
    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    cfg = PerWorkspaceConfig(ntfy, cwd=cwd)
    cfg.set("default_host", "https://ntfy.example.com")
    raw = cfg.path.read_text()
    # Heuristic should NOT quote a bare URL.
    assert 'default_host: https://ntfy.example.com' in raw
    assert cfg.read()["default_host"] == "https://ntfy.example.com"


def test_perworkspace_rejects_entry_with_no_config(tmp_path, entries):
    # Build an entry by hand with config=None.
    entry = ExternalEntry(
        name="x",
        description="x",
        wrap=False,
        homepage=None,
        install=entries[0].install,
        config=None,
        commands=(),
        skills=(),
    )
    cwd = tmp_path / "ws"
    cwd.mkdir()
    with pytest.raises(ConfigError, match="does not declare"):
        PerWorkspaceConfig(entry, cwd=cwd)


def test_required_field_validation(tmp_path, entries):
    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()
    cfg = PerWorkspaceConfig(ntfy, cwd=cwd)
    # default_host is required. Reading back without setting it raises.
    with pytest.raises(RequiredFieldError):
        cfg._check_required(cfg.read())


# ---------------------------------------------------------------------------
# Smoke: emulate what the bash wrapper does at runtime
# ---------------------------------------------------------------------------


def test_wrapper_runtime_shape(tmp_path, entries):
    """Bake a wrapper script from the loader, exec it under bash, and
    verify it writes a temp client.yml, exports NTFY_TOPIC, and exec's
    the real (stub) binary with --config.

    This exercises the integration the way ``my-ntfy <args>`` will at
    runtime: the wrapper reads the per-workspace config, builds a
    native client.yml from as_client_yml fields, exports env vars
    for as_env fields, and exec's the real binary.
    """
    import subprocess

    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()

    # Stub the real ntfy binary. It prints the args it received, the
    # NTFY_CONFIG env var (so we can introspect the temp client.yml),
    # and the NTFY_TOPIC env var.
    stub_bin = tmp_path / "bin" / "ntfy"
    stub_bin.parent.mkdir(parents=True)
    stub_bin.write_text(
        "#!/usr/bin/env bash\n"
        "echo \"stub: argv=$*\"\n"
        "for ((i=0; i<$#; i++)); do\n"
        "  a=\"${!i}\"\n"
        "  echo \"stub: arg[$i]=$a\"\n"
        "done\n"
        "echo \"stub: NTFY_CONFIG=$NTFY_CONFIG\"\n"
        "echo \"stub: NTFY_TOPIC=$NTFY_TOPIC\"\n"
    )
    stub_bin.chmod(0o755)

    # Drop the per-workspace config.
    cfg = PerWorkspaceConfig(ntfy, cwd=cwd)
    cfg.set("default_host", "https://ntfy.example.com")
    cfg.set("default_topic", "personal-alerts")
    cfg.set("default_token", "tk_xx")

    # Render the wrapper pointing at the stub binary. The wrapper
    # expects a RELATIVE config-path template (it prepends $(pwd));
    # using an absolute path would double-prepend and point at a
    # nonexistent file.
    wrapper_body = render_wrapper(
        ntfy,
        real_binary_path=str(stub_bin),
        config_path_template=".pi/ntfy-config.yaml",
    )
    wrapper_path = tmp_path / "my-ntfy"
    wrapper_path.write_text(wrapper_body)
    wrapper_path.chmod(0o755)

    # Invoke as the wrapper from the workspace cwd so $(pwd) inside the
    # wrapper resolves to the directory holding the per-workspace config.
    result = subprocess.run(
        [str(wrapper_path), "publish", "topic-x", "hello"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    out = result.stdout

    # arg forwarding: the wrapper exports ``NTFY_CONFIG`` pointing at
    # the temp client.yml and exec's the binary with the user's argv
    # verbatim. Verify both the user's args and the env var made it
    # through.
    assert "publish topic-x hello" in out
    assert "NTFY_CONFIG=" in out
    # env injection from config (NTFY_TOPIC only; auth is via client.yml)
    assert "NTFY_TOPIC=personal-alerts" in out

    # Pull NTFY_CONFIG out of the stub output and verify the temp
    # client.yml actually contains our values.
    cfg_line = next(l for l in out.splitlines() if l.startswith("stub: NTFY_CONFIG="))
    cfg_path = cfg_line.split("=", 1)[1]
    yml = Path(cfg_path).read_text()
    assert "default-host: https://ntfy.example.com" in yml
    assert "default-token: tk_xx" in yml


def test_wrapper_refuses_when_required_field_missing(tmp_path, entries):
    """Safety guard: with ``default_host`` unset, the wrapper must exit
    with code 2 and print a clear remediation message — no upstream
    binary invocation, no silent ntfy.sh leak.
    """
    import subprocess

    ntfy = entries[0]
    cwd = tmp_path / "ws"
    cwd.mkdir()

    # Stub binary that would leak to public ntfy if invoked.
    stub_bin = tmp_path / "bin" / "ntfy"
    stub_bin.parent.mkdir(parents=True)
    stub_bin.write_text(
        "#!/usr/bin/env bash\n"
        "echo \"stub: should NOT have been called\"\n"
        "exit 99\n"
    )
    stub_bin.chmod(0o755)

    # Pre-condition: no per-workspace config on disk → required field absent.
    cfg = PerWorkspaceConfig(ntfy, cwd=cwd)
    assert not cfg.path.exists()

    wrapper_body = render_wrapper(
        ntfy,
        real_binary_path=str(stub_bin),
        config_path_template=".pi/ntfy-config.yaml",
    )
    wrapper_path = tmp_path / "my-ntfy"
    wrapper_path.write_text(wrapper_body)
    wrapper_path.chmod(0o755)

    result = subprocess.run(
        [str(wrapper_path), "publish", "anything"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2, (
        f"wrapper must exit 2 when required field is missing; got {result.returncode}\n"
        f"stdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )
    assert "refusing to exec" in result.stderr
    assert "default_host" in result.stderr
    # Critical assertion: the stub must NOT have been invoked.
    assert "stub: should NOT have been called" not in result.stdout
