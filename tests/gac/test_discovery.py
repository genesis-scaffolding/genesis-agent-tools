"""Discovery contract tests for the ``gac`` subpackage.

The command tree is frozen (docs/plans/gac-cli.md). These tests pin it
so a rename or a dropped verb fails here rather than in the field.

Amendment (t-gdh75u-gui-deeplink): the frozen tree gained ``url`` and
the ``config`` group (the GUI deep-link surface and the two-host
config). The design doc was amended in the same commit.
"""

from __future__ import annotations

from typer.testing import CliRunner

from my_extensions import SUBPACKAGES, list_subpackages
from my_extensions.cli import app as umbrella_app
from my_extensions.gac import METADATA, cli_app


runner = CliRunner()


#: The frozen command tree (design doc, "Command tree").
EXPECTED_COMMANDS = {
    "auth login",
    "auth status",
    "auth logout",
    "config show",
    "config set-ui-host",
    "url",
    "persona read",
    "persona write",
    "persona edit",
    "persona history",
    "persona restore",
    "protocol read",
    "protocol write",
    "protocol edit",
    "protocol history",
    "protocol restore",
    "memory append",
    "memory read",
    "memory list",
    "memory search",
    "memory edit",
    "memory overwrite",
    "memory delete",
    "synthesis read",
    "synthesis write",
    "synthesis edit",
    "synthesis list",
    "synthesis delete",
    "handover append",
    "handover read",
    "handover list",
    "handover search",
    "handover edit",
    "handover overwrite",
    "handover delete",
}


# ---------------------------------------------------------------------------
# METADATA
# ---------------------------------------------------------------------------


def test_metadata_has_the_required_keys():
    for key in ("description", "skills", "cli_command"):
        assert key in METADATA, f"gac METADATA missing {key!r}"
    assert "name" not in METADATA
    assert METADATA["cli_command"] == "gac"
    assert METADATA["skills"] == ["gac"]
    assert "\n" not in METADATA["description"]


def test_subpackage_is_registered():
    assert "gac" in {pkg.METADATA["cli_command"] for pkg in SUBPACKAGES}


def test_cli_app_is_a_typer_instance():
    from typer import Typer

    assert isinstance(cli_app, Typer)


# ---------------------------------------------------------------------------
# Command tree
# ---------------------------------------------------------------------------


def test_command_tree_matches_the_frozen_design():
    gac = next(s for s in list_subpackages() if s["name"] == "gac")
    names = {c["name"] for c in gac["commands"]}
    # Every frozen command exists.
    assert EXPECTED_COMMANDS <= names
    # …and nothing else except the version helper.
    assert names - EXPECTED_COMMANDS == {"version"}


def test_every_command_has_a_description():
    gac = next(s for s in list_subpackages() if s["name"] == "gac")
    for command in gac["commands"]:
        assert command["description"], f"{command['name']} has no description"


# ---------------------------------------------------------------------------
# Day-group parity (memory <-> handover)
# ---------------------------------------------------------------------------


#: The seven verbs every day-anchored group must expose.
DAY_GROUP_VERBS = {
    "append",
    "read",
    "list",
    "search",
    "edit",
    "overwrite",
    "delete",
}


def _group_verbs(group: str) -> set[str]:
    """Return the verb names a group exposes (without the group prefix)."""
    gac = next(s for s in list_subpackages() if s["name"] == "gac")
    prefix = f"{group} "
    return {
        c["name"][len(prefix):]
        for c in gac["commands"]
        if c["name"].startswith(prefix)
    }


def test_day_groups_expose_an_identical_command_set():
    """The regression guard for day-group drift.

    ``memory`` and ``handover`` are the same facade over a day-anchored
    journal type. They are built by one factory, so their surfaces
    cannot drift. If a verb is added to one group and not the other,
    this fails here instead of in the field.
    """
    assert _group_verbs("memory") == _group_verbs("handover")
    assert _group_verbs("memory") == DAY_GROUP_VERBS


def test_day_groups_are_built_by_the_same_factory():
    """Parity is structural, not conventional: one shared factory."""
    from my_extensions.gac import cli

    for group in (cli.memory_app, cli.handover_app):
        assert group.registered_commands, "group exposes no commands"
        for command in group.registered_commands:
            qualname = command.callback.__qualname__
            assert qualname.startswith("_make_day_group.<locals>."), qualname


def test_command_names_use_the_space_separator():
    gac = next(s for s in list_subpackages() if s["name"] == "gac")
    for command in gac["commands"]:
        assert "." not in command["name"]


# ---------------------------------------------------------------------------
# Umbrella dispatch
# ---------------------------------------------------------------------------


def test_umbrella_dispatches_to_gac():
    result = runner.invoke(umbrella_app, ["gac", "--help"])
    assert result.exit_code == 0, result.output
    assert "persona" in result.output
    assert "synthesis" in result.output


def test_umbrella_forwards_subcommands():
    result = runner.invoke(umbrella_app, ["gac", "memory", "--help"])
    assert result.exit_code == 0, result.output
    assert "append" in result.output
