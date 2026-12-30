"""Tests for top-level my-extensions discovery: METADATA, registry, info."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from my_extensions import SUBPACKAGES, __version__, list_subpackages
from my_extensions.cli import app
from my_extensions.genesis import METADATA as GENESIS_METADATA
from my_extensions.genesis import cli_app as genesis_cli_app


# ---------------------------------------------------------------------------
# Subpackage METADATA
# ---------------------------------------------------------------------------


def test_genesis_metadata_has_required_keys():
    """METADATA must contain the keys the info command reads.

    There is intentionally NO ``name`` key — the public identifier is
    ``cli_command`` (the shell binary name). Having both was the bug
    that led to ``info`` advertising ``youtube_transcript`` while the
    umbrella only accepted ``youtube-transcript``.
    """
    for key in ("description", "skills", "cli_command"):
        assert key in GENESIS_METADATA, f"genesis METADATA missing {key!r}"
    # Belt-and-braces: the deprecated field must not exist.
    assert "name" not in GENESIS_METADATA


def test_genesis_metadata_values_are_sane():
    assert GENESIS_METADATA["cli_command"] == "genesis"
    # Skills should be a non-empty list of directory-name strings.
    assert isinstance(GENESIS_METADATA["skills"], list)
    assert all(isinstance(s, str) for s in GENESIS_METADATA["skills"])
    # Description should be one line, non-empty.
    desc = GENESIS_METADATA["description"]
    assert isinstance(desc, str) and desc and "\n" not in desc


def test_genesis_cli_app_is_a_typer_instance():
    """The introspection helper relies on registered_commands / registered_groups."""
    from typer import Typer
    assert isinstance(genesis_cli_app, Typer)


# ---------------------------------------------------------------------------
# Registry + list_subpackages
# ---------------------------------------------------------------------------


def test_subpackages_registry_includes_genesis():
    """SUBPACKAGES is an ordered list of subpackage modules; presence
    is determined by the subpackage's cli_command, not the module name."""
    cli_commands = {pkg.METADATA["cli_command"] for pkg in SUBPACKAGES}
    assert "genesis" in cli_commands


def test_subpackages_no_legacy_name_key_on_metadata():
    """Regression: a subpackage that still carries a redundant ``name``
    field is reintroducing the bug. Every subpackage's METADATA must
    identify itself solely via ``cli_command``."""
    for pkg in SUBPACKAGES:
        meta = pkg.METADATA
        assert "name" not in meta, (
            f"{pkg.__name__} METADATA still has a 'name' field; "
            "use cli_command as the public identifier"
        )
        assert "cli_command" in meta
        # cli_command must be a valid shell identifier (no spaces, hyphens allowed).
        assert " " not in meta["cli_command"]
        assert meta["cli_command"], "cli_command must not be empty"


def test_list_subpackages_returns_one_entry_for_genesis():
    subs = list_subpackages()
    assert len(subs) >= 1
    g = next(s for s in subs if s["name"] == "genesis")
    assert g["description"] == GENESIS_METADATA["description"]
    assert g["skills"] == GENESIS_METADATA["skills"]
    assert g["cli_command"] == GENESIS_METADATA["cli_command"]


def test_list_subpackages_includes_commands_with_descriptions():
    """Every command (and subcommand) should appear in the flat ``commands``
    list with a fully-qualified name and one-line description."""
    subs = list_subpackages()
    g = next(s for s in subs if s["name"] == "genesis")
    cmds = g["commands"]
    names = [c["name"] for c in cmds]
    # Top-level + nested both present, fully-qualified with SPACE
    # separator (matches what the user types at the shell, not a
    # dotted form which would be invalid syntax for typer).
    assert "overview" in names
    assert "version" in names
    assert "auth login" in names
    assert "auth status" in names
    assert "auth logout" in names
    assert "projects list" in names
    assert "tasks create" in names
    assert "journals patch" in names
    assert "time-log read" in names
    assert "recurrences list" in names
    assert "recurrences read" in names
    assert "recurrences update" in names
    assert "recurrences cancel" in names


def test_registered_groups_are_sortable_and_include_recurrences():
    """CLI group descriptors support name-ordered introspection."""
    from my_extensions.genesis import cli as genesis_cli

    names = [group.name for group in sorted(genesis_cli.app.registered_groups)]
    assert names == sorted(names)
    assert "recurrences" in names


def test_command_names_use_space_separator_not_dot():
    """Critical: a dotted form like ``journals.list`` would trick the
    agent into invoking ``genesis journals.list`` (no such command).
    The agent needs the same syntax the shell uses: ``journals list``."""
    subs = list_subpackages()
    g = next(s for s in subs if s["name"] == "genesis")
    for c in g["commands"]:
        assert "." not in c["name"], (
            f"command name {c['name']!r} uses dot separator — "
            "the agent would try `genesis {name}` and fail"
        )


def test_list_subpackages_commands_are_sorted_by_name():
    subs = list_subpackages()
    g = next(s for s in subs if s["name"] == "genesis")
    names = [c["name"] for c in g["commands"]]
    assert names == sorted(names)


def _registered_callbacks(typer_app, prefix: str = "") -> dict:
    """Map ``"group command"`` → the callback typer actually registered.

    Walks the app the same way the discovery snapshot does, so the
    description a command *shows* is compared against the docstring of
    the callback that is really wired up — not against a module
    attribute that could drift away from the registration.
    """
    out: dict = {}
    for cmd in typer_app.registered_commands:
        if not cmd.name:
            continue
        out[(prefix + cmd.name).strip()] = cmd.callback
    for group in typer_app.registered_groups:
        if group.name:
            out.update(
                _registered_callbacks(
                    group.typer_instance,
                    prefix=prefix + group.name + " ",
                )
            )
    return out


def test_command_descriptions_are_first_docstring_line():
    """The description field should mirror what typer would show in
    ``<cmd> --help`` — that's the first non-empty line of the docstring."""
    from my_extensions.genesis import cli as genesis_cli

    subs = list_subpackages()
    g = next(s for s in subs if s["name"] == "genesis")
    callbacks = _registered_callbacks(genesis_cli.app)
    # Spot-check a couple of commands against their actual docstrings.
    expected = {
        name: callbacks[name].__doc__.strip().split("\n")[0]
        for name in ("auth login", "auth status", "overview", "tasks list")
    }
    actual = {c["name"]: c["description"] for c in g["commands"]}
    for name, exp in expected.items():
        assert actual[name] == exp, f"{name}: expected {exp!r}, got {actual[name]!r}"


# ---------------------------------------------------------------------------
# Display label must match the umbrella-command name (regression)
# ---------------------------------------------------------------------------
# The umbrella command and the ``info`` display label must agree, for
# every subpackage. Earlier, ``info`` rendered the Python module name
# (``youtube_transcript``) while the umbrella only accepted the shell
# binary name (``youtube-transcript``); the agent read the snapshot,
# tried ``my-extensions youtube_transcript info``, and got
# ``No such command 'youtube_transcript'`` from typer. The umbrella
# even helpfully suggested ``Did you mean 'youtube-transcript'?``,
# which is the only reason anyone noticed.
# ---------------------------------------------------------------------------


def test_info_display_label_is_a_working_umbrella_command():
    """For every registered subpackage, the ``info``-rendered label
    must be a working ``my-extensions <label>`` command.

    Pin this end-to-end (via CliRunner, no string matching) so a
    future regression that re-introduces a name/cli_command split
    fails here instead of confusing the agent in production.
    """
    for sub in list_subpackages():
        label = sub["name"]
        result = runner.invoke(app, [label, "--help"])
        assert result.exit_code == 0, (
            f"info label {label!r} for {sub['cli_command']!r} is not a "
            f"working umbrella command — the agent would see a "
            f"'no such command' error.\n"
            f"umbrella output:\n{result.output}"
        )


def test_info_human_output_does_not_show_underscored_python_module_name():
    """Regression: ``info`` must not display the Python module name
    (``youtube_transcript``); only ``cli_command`` (``youtube-transcript``).
    A snake-case label that is NOT in the umbrella dispatch is the exact
    bug we're guarding against."""
    result = runner.invoke(app, ["info"])
    assert result.exit_code == 0
    assert "youtube_transcript" not in result.output, (
        "info output shows 'youtube_transcript' (Python module name); "
        "should show 'youtube-transcript' (the cli_command) so the "
        "agent knows the right command to type."
    )


def test_subpackages_registry_order_preserved():
    """``list_subpackages`` should preserve the order the registry was built in,
    so the most-used subpackage can stay on top."""
    subs = list_subpackages()
    names = [s["name"] for s in subs]
    expected = [pkg.METADATA["cli_command"] for pkg in SUBPACKAGES]
    assert names == expected


def test_recurrence_commands_appear_in_discovery():
    """The recurrence-series surface must be visible to agents that only
    read the umbrella discovery snapshot."""
    subs = list_subpackages()
    g = next(s for s in subs if s["name"] == "genesis")
    cmds = {c["name"]: c["description"] for c in g["commands"]}
    for name in (
        "recurrences list",
        "recurrences read",
        "recurrences update",
        "recurrences cancel",
    ):
        assert name in cmds, f"{name} is not discoverable"
        assert cmds[name], f"{name} has no description"


def test_tasks_complete_appears_in_discovery():
    """``tasks complete`` is a shortcut for ``tasks update --status completed``.
    The discovery snapshot must include it so the agent knows it exists
    without having to spawn ``genesis tasks --help`` first."""
    subs = list_subpackages()
    g = next(s for s in subs if s["name"] == "genesis")
    cmds = {c["name"]: c["description"] for c in g["commands"]}
    assert "tasks complete" in cmds
    assert "completed" in cmds["tasks complete"].lower()


def test_the_deep_link_surface_is_discoverable():
    """``url`` and the ``config`` group must show up in the snapshot.

    An agent that cannot see them in ``my-extensions info`` will never
    hand the user a GUI link, and will never learn that the workspace
    needs a ``ui_host``.
    """
    subs = {s["name"]: s for s in list_subpackages()}
    for name in ("genesis", "gac"):
        cmds = {c["name"]: c["description"] for c in subs[name]["commands"]}
        for command in ("url", "config show", "config set-ui-host"):
            assert command in cmds, f"{name}: {command} is not discoverable"
            assert cmds[command], f"{name} {command} has no description"


# ---------------------------------------------------------------------------
# CLI `info` command
# ---------------------------------------------------------------------------


runner = CliRunner()


def test_info_human_output_includes_version_and_subpackages():
    result = runner.invoke(app, ["info"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert f"my-extensions {__version__}" in out
    assert "genesis" in out
    assert "Productivity system" in out
    # Pair-with-skill hint.
    assert "Pair with skill(s): genesis-productivity, productivity-routines" in out
    # Discover footer.
    assert "Top-level commands:" in out
    assert "info --full" in out


def test_info_human_output_omits_per_subcommand_detail():
    """Default (summary) mode lists top-level groups only, no per-subcommand
    descriptions — that detail moved behind ``--full``."""
    result = runner.invoke(app, ["info"])
    assert result.exit_code == 0, result.output
    out = result.output
    # Top-level group hint is present.
    assert "auth, config, contacts, journals" in out
    # Per-subcommand descriptions are NOT rendered in summary mode.
    assert "Log in via OAuth2" not in out
    assert "List journal entries" not in out
    assert "Composite day/week/month/year" not in out
    # Nested fully-qualified command names don't appear either.
    assert "tasks create" not in out


def test_info_full_flag_lists_commands_with_descriptions():
    """``--full`` restores the old verbose listing: every subcommand
    with its description."""
    result = runner.invoke(app, ["info", "--full"])
    assert result.exit_code == 0, result.output
    out = result.output
    # Spot-check nested subcommand groups (space-separated form).
    assert "auth login" in out
    assert "projects list" in out
    assert "tasks create" in out
    assert "journals patch" in out
    assert "time-log read" in out
    # And that descriptions render too.
    assert "Log in via OAuth2" in out
    assert "List journal entries" in out
    assert "Composite day/week/month/year" in out
    # Summary-only hint lines are absent in full mode.
    assert "Top-level commands:" not in out


def test_info_json_output_is_valid_json_with_expected_shape():
    result = runner.invoke(app, ["info", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["version"] == __version__
    assert isinstance(data["subpackages"], list)
    assert any(s["name"] == "genesis" for s in data["subpackages"])
    g = next(s for s in data["subpackages"] if s["name"] == "genesis")
    assert g["cli_command"] == "genesis"
    # Flat ``commands`` list, not a nested tree.
    assert isinstance(g["commands"], list)
    assert any(c["name"] == "auth login" for c in g["commands"])
    assert any(c["name"] == "overview" for c in g["commands"])
    # Every entry has both a name and a description field.
    for c in g["commands"]:
        assert "name" in c and "description" in c


def test_info_merges_external_clis_with_my_prefix(tmp_path, monkeypatch):
    """External CLIs from the YAML catalog are merged into Subpackages:
    with ``my-`` prefixed names so the agent types the wrapper form."""
    from my_extensions import cli as my_extensions_cli

    # Drop a fixture catalog in HOME so the umbrella picks it up.
    catalog = tmp_path / "external-clis.yaml"
    catalog.write_text(
        """\
version: 1
external:
  - name: ntfy
    wrap: true
    description: Cross-platform pub-sub push notification CLI.
    install:
      command: 'true'
      post_check: 'command -v ntfy'
    config:
      path: .pi/ntfy-config.yaml
      format: yaml
      fields:
        server_url:
          required: true
          as_env: NTFY_BASE_URL
    commands:
      - name: publish
        description: "Publish to a topic."
      - name: subscribe
        description: "Subscribe and stream messages."
""",
        encoding="utf-8",
    )

    # Replace the deployed catalog location for this test.
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    deploy = fake_home / ".pi" / "agent" / "external-clis.yaml"
    deploy.parent.mkdir(parents=True, exist_ok=True)
    import shutil
    shutil.copy2(catalog, deploy)

    result = runner.invoke(app, ["info"])
    assert result.exit_code == 0, result.output
    out = result.output

    # ntfy appears with the ``my-`` prefix.
    assert "my-ntfy" in out
    # Summary mode lists top-level commands (no descriptions).
    assert "publish, subscribe" in out
    # ntfy's description is visible.
    assert "Cross-platform" in out

    # The entry sits in the same Subpackages: section as genesis.
    subpackages_idx = out.index("Subpackages:")
    cross_idx = out.index("Cross-platform")
    genesis_idx = out.index("Productivity")
    assert subpackages_idx < cross_idx < subpackages_idx + len(out.split("Discover")[0])


def test_info_handles_empty_registry():
    """When both SUBPACKAGES and the external-catalog are empty, the info
    command should still render a helpful message (not crash, not silently
    emit nothing)."""
    from my_extensions import cli as my_extensions_cli

    python_subs_backup = my_extensions_cli.list_subpackages
    load_catalog_backup = my_extensions_cli.load_external_catalog

    my_extensions_cli.list_subpackages = lambda: []
    # Force the external-catalog loader to return [] as well, regardless
    # of whether ``external-clis.yaml`` exists on disk.
    my_extensions_cli.load_external_catalog = lambda _path: ()

    try:
        result = runner.invoke(app, ["info"])
        assert result.exit_code == 0, result.output
        assert "No subpackages registered" in result.output
    finally:
        my_extensions_cli.list_subpackages = python_subs_backup
        my_extensions_cli.load_external_catalog = load_catalog_backup


def test_info_subprocess_runs():
    """The deployed ``my-extensions`` CLI on PATH actually works end-to-end."""
    result = subprocess.run(
        ["my-extensions", "info"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert f"my-extensions {__version__}" in result.stdout
    assert "genesis" in result.stdout


# ---------------------------------------------------------------------------
# Umbrella dispatch: ``my-extensions <sub> ...`` forwards to the subpackage
# ---------------------------------------------------------------------------


def test_umbrella_dispatches_to_every_registered_subpackage():
    """Every subpackage registered in SUBPACKAGES must be reachable via the
    umbrella form ``my-extensions <cli_command> ...``.

    The bootstrap framing in CLAUDE.md and the system-prompt block tells
    the agent to use the umbrella form when it wants my-extensions to
    own the namespace. If a subpackage is registered but not dispatched
    through the umbrella, the agent gets ``No such command '<sub>'``
    and falls back to the direct binary (which works, but breaks the
    documented contract).
    """
    subs = list_subpackages()
    for sub in subs:
        cli_cmd = sub["cli_command"]
        # Skip cli_commands that shadow umbrella built-ins (info, version).
        # Those have a documented special case in cli.py and are tested
        # above as the umbrella's own commands.
        if cli_cmd in {"info", "version"}:
            continue
        result = runner.invoke(app, [cli_cmd, "--help"])
        assert result.exit_code == 0, (
            f"my-extensions {cli_cmd} --help failed: {result.output}"
        )


def test_umbrella_forwards_subcommands():
    """``my-extensions <sub> <subcmd>`` must reach the subcommand.

    We pick a stable command that exists in every subpackage (its
    ``--help`` is the safe probe) — ``<sub> --help`` as a positional
    would be rejected, so we use ``<sub> <subcmd> --help`` where the
    subcmd is one we know exists (top-level commands like ``fetch``,
    ``list``, ``search``). Concrete assertion per subpackage, since
    command names differ.
    """
    expected_subcmds = {
        "arxiv": "search",
        "gmail": "list",
        "markitdown": "convert",
        "gac": "memory",
        "youtube-transcript": "fetch",
        "genesis": "tasks",
    }
    for sub in list_subpackages():
        cli_cmd = sub["cli_command"]
        if cli_cmd not in expected_subcmds:
            continue
        subcmd = expected_subcmds[cli_cmd]
        result = runner.invoke(app, [cli_cmd, subcmd, "--help"])
        assert result.exit_code == 0, (
            f"my-extensions {cli_cmd} {subcmd} --help failed: {result.output}"
        )
        # The forwarded --help should mention the subcommand. This
        # catches "the umbrella didn't actually forward" regressions
        # — if the umbrella rejected ``<sub> <subcmd>`` we'd get
        # ``No such command`` instead of the subcommand's help.
        assert subcmd in result.output


def test_umbrella_uses_my_extensions_program_name_in_subprocess():
    """CliRunner substitutes ``root`` for the program name, so the
    ``my-extensions``-in-help-output assertion only works against the
    real binary. This guards against the same regression from the
    process side: invoke via subprocess and confirm the umbrella's
    program name appears in the forwarded help."""
    result = subprocess.run(
        ["my-extensions", "gac", "memory", "--help"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "my-extensions gac memory" in result.stdout


def test_direct_form_still_works_independently():
    """Umbrella dispatch must not break the direct form. Both invocation
    paths are documented and used in the bootstrap framing."""
    result = subprocess.run(
        ["gac", "memory", "--help"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "memory" in result.stdout
