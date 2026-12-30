"""Tests for the ``my-extensions external install`` typer command.

Drives the command via ``CliRunner`` against a fixture catalog and a
fake ``PATH`` directory containing stub binaries. Verifies:

* Idempotency (skip when post_check passes).
* Wrapper generation for ``wrap: true`` entries.
* Drift reporting when post_check still fails after install.
* Dry-run never executes install commands or writes files.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from my_extensions.external.cli import app as external_app


# ---------------------------------------------------------------------------
# Fixture catalog + a fake PATH so the ``which`` call finds our stub.
# ---------------------------------------------------------------------------


SIMPLE_CATALOG = """\
version: 1
external:
  - name: ntfy
    wrap: true
    description: ntfy CLI.
    homepage: https://ntfy.sh
    install:
      command: 'true'
      post_check: command -v ntfy
    config:
      path: .pi/ntfy-config.yaml
      format: yaml
      fields:
        server_url:
          required: true
          as_env: NTFY_BASE_URL
    commands:
      - name: publish
        description: pub.
    usage_notes: |
      Pass a tag with --tag, never inside the message body:
        my-ntfy publish --tag warning "Build failed"
  - name: gh
    wrap: false
    description: gh CLI.
    install:
      command: 'true'
      post_check: command -v gh
    config:
      path: .pi/gh-config.yaml
      format: yaml
      fields: {}
    commands:
      - name: issue
        description: iss.
"""


@pytest.fixture
def fixture_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Stage a fake PATH with stub binaries + a deployed catalog.

    We replace PATH with a minimal one (system + our fakebin) so the
    drift-detection test can deliberately remove a stub binary and
    observe a post-check failure — without the host's ~/.local/bin
    leaking a real ``ntfy`` (or any other CLI) into the search.
    """
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()

    # Create stub binaries that the post_checks will discover.
    (fake_bin / "ntfy").write_text("#!/usr/bin/env bash\necho stub-ntfy\n")
    (fake_bin / "ntfy").chmod(0o755)
    # NOTE: 'gh' is intentionally NOT pre-staged here \u2014 the test for gh
    # exercises the \"post_check fails -> install command runs\" path.

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # Keep the system's /usr/bin and /bin on PATH so ``bash -c`` can
    # resolve coreutils, but exclude the host's ~/.local/bin so our
    # own previously-installed ``ntfy`` cannot satisfy the post_check.
    monkeypatch.setenv("PATH", f"{fake_bin}:/usr/bin:/bin")

    catalog_file = tmp_path / "external-clis.yaml"
    catalog_file.write_text(SIMPLE_CATALOG, encoding="utf-8")
    deployed = home / ".pi" / "agent" / "external-clis.yaml"
    return fake_bin, catalog_file, deployed, home


runner = CliRunner()


# ---------------------------------------------------------------------------
# Happy path: stub binary already on PATH
# ---------------------------------------------------------------------------


def test_install_skips_when_post_check_passes(fixture_setup, monkeypatch):
    fake_bin, catalog, deployed, _home = fixture_setup

    result = runner.invoke(
        external_app,
        ["install", "--catalog", str(catalog), "--deployed", str(deployed)],
    )
    assert result.exit_code == 0, result.output
    assert "already installed" in result.output
    # Catalog was deployed.
    assert deployed.is_file()
    # Wrapper was generated for ntfy.
    wrapper = fake_bin.parent / "wrapper-bin" / "my-ntfy"
    # The wrapper is actually placed in ~/.local/bin (via default), not fake_bin.
    # We tolerate that the test stage has HOME elsewhere; just check that *some*
    # wrapper file was generated with the expected contents.
    home_wrapper = _home / ".local" / "bin" / "my-ntfy"
    assert home_wrapper.is_file()
    body = home_wrapper.read_text()
    assert "REAL_BIN=" in body
    assert "/ntfy\"" in body
    assert "server_url) export NTFY_BASE_URL" in body


def test_install_generates_wrapper_with_help_banner(fixture_setup, monkeypatch):
    """The installed wrapper carries the agent-facing banner: the
    wrapper identity, the config location, the field mappings and the
    catalog's usage notes — all of it generated from the catalog."""
    _fake_bin, catalog, deployed, _home = fixture_setup

    result = runner.invoke(
        external_app,
        ["install", "--catalog", str(catalog), "--deployed", str(deployed)],
    )
    assert result.exit_code == 0, result.output

    body = (_home / ".local" / "bin" / "my-ntfy").read_text()
    # The banner is embedded in the wrapper.
    assert "HELP_BANNER=" in body
    assert "=== my-ntfy wrapper ===" in body
    assert "my-ntfy is a GENERATED WRAPPER around the real ntfy binary" in body
    assert "Per-workspace config: <cwd>/.pi/ntfy-config.yaml" in body
    # Field name + mechanism + markers.
    assert "server_url: exported as the environment variable NTFY_BASE_URL" in body
    assert "(required)" in body
    # The catalog's usage notes travel into the wrapper.
    assert "my-ntfy publish --tag warning" in body
    # The help branch is present and runs before the guard.
    assert "HELP_REQUESTED=0" in body
    assert 'exec "$REAL_BIN" "$@"' in body
    help_pos = body.index("HELP_REQUESTED=0")
    guard_pos = body.index("refusing to exec")
    assert help_pos < guard_pos


# ---------------------------------------------------------------------------
# DRIFT detection when post_check fails after install attempt
# ---------------------------------------------------------------------------


def test_install_reports_drift_when_post_check_fails(
    fixture_setup, monkeypatch
):
    fake_bin, catalog, deployed, _home = fixture_setup
    # Remove the ntfy stub so post_check fails for ntfy.
    (fake_bin / "ntfy").unlink()

    # Make the install command itself also fail (the echo writes to
    # tmp_file but tmp_file isn't set, so the bash -c will just succeed
    # without effect; post_check still fails because ntfy isn't on PATH).
    result = runner.invoke(
        external_app,
        ["install", "--catalog", str(catalog), "--deployed", str(deployed)],
    )
    assert result.exit_code == 0, result.output
    # Drift warning surfaced.
    assert "ERROR" in result.output or "WARN" in result.output
    assert "post_check" in result.output or "not on PATH" in result.output


# ---------------------------------------------------------------------------
# Dry-run path
# ---------------------------------------------------------------------------


def test_install_dry_run_writes_nothing(fixture_setup, monkeypatch):
    fake_bin, catalog, deployed, _home = fixture_setup

    result = runner.invoke(
        external_app,
        [
            "install",
            "--catalog",
            str(catalog),
            "--deployed",
            str(deployed),
            "--dry-run",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "(dry-run)" in result.output
    # Deployed catalog was NOT written.
    assert not deployed.exists()
    # Wrapper was NOT generated.
    wrapper = _home / ".local" / "bin" / "my-ntfy"
    assert not wrapper.exists()


# ---------------------------------------------------------------------------
# Catalog loading
# ---------------------------------------------------------------------------


def test_install_fails_when_catalog_missing(fixture_setup):
    _, _catalog, _deployed, _home = fixture_setup
    missing = "/nonexistent/external-clis.yaml"
    result = runner.invoke(
        external_app,
        ["install", "--catalog", missing],
    )
    assert result.exit_code != 0
    assert "Catalog not found" in result.output or "not found" in result.output.lower()
