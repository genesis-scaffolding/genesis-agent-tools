"""Tests for the ``piext install`` / ``piext list`` typer commands.

Drives the commands via ``CliRunner`` against a fixture catalog and a
stub ``pi`` binary on PATH. Verifies:

* install runs ``pi install <source>`` per catalog entry,
* best-effort behaviour (one failure does not stop the rest; non-zero
  exit with a summary),
* ``piext list`` parses ``pi list`` output and flags catalog-absent
  packages,
* missing catalog / missing pi are clean errors.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from my_extensions.piext.cli import app as piext_app


CATALOG = """\
version: 1
extensions:
  - name: pi-vcc
    source: npm:@sting8k/pi-vcc@0.13.1
    description: compaction.
  - name: pi-other
    source: git:github.com/example/pi-tools@v1.0.0
"""

# Stub pi: records `install` calls in $PI_STUB_LOG; `list` prints a
# fixed package table with one catalog-absent package.
STUB_PI = """\
#!/usr/bin/env bash
if [[ "${1:-}" == "install" ]]; then
  echo "$2" >> "${PI_STUB_LOG:?}"
  if [[ "$2" == *bad* ]]; then
    echo "npm error: notarget" >&2
    exit 1
  fi
  echo "Installed $2"
  exit 0
fi
if [[ "${1:-}" == "list" ]]; then
  cat <<'EOF'
User packages:
  npm:@sting8k/pi-vcc@0.13.1
    /home/fake/agent/npm/node_modules/@sting8k/pi-vcc
  git:github.com/example/pi-tools@v1.0.0
    /home/fake/agent/npm/pi-tools
  npm:@stray/pkg@2.0.0
    /home/fake/pkg
EOF
  exit 0
fi
exit 1
"""


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "pi"
    stub.write_text(STUB_PI, encoding="utf-8")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PI_STUB_LOG", str(tmp_path / "pi.log"))
    catalog = tmp_path / "pi-extensions.yaml"
    catalog.write_text(CATALOG, encoding="utf-8")
    return tmp_path, catalog


def test_install_runs_pi_install_per_entry(env) -> None:
    tmp_path, catalog = env
    runner = CliRunner()
    r = runner.invoke(piext_app, ["install", "--catalog", str(catalog)])
    assert r.exit_code == 0, r.output
    log = (tmp_path / "pi.log").read_text().splitlines()
    assert log == [
        "npm:@sting8k/pi-vcc@0.13.1",
        "git:github.com/example/pi-tools@v1.0.0",
    ]
    assert "pi-extension: pi-vcc" in r.output
    assert "pi-extension: pi-other" in r.output


def test_install_is_best_effort(env) -> None:
    tmp_path, catalog = env
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "version: 1\nextensions:\n"
        "  - name: ok\n    source: npm:ok@1.0.0\n"
        "  - name: bad\n    source: npm:bad@1.0.0\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    r = runner.invoke(piext_app, ["install", "--catalog", str(bad)])
    assert r.exit_code == 1
    assert "had issues" in r.output
    assert "pi-bad" not in r.output  # entry name is 'bad', not 'pi-bad'
    # the good entry still ran, in order
    log = (tmp_path / "pi.log").read_text().splitlines()
    assert log == ["npm:ok@1.0.0", "npm:bad@1.0.0"]


def test_install_missing_catalog_fails_cleanly(env) -> None:
    runner = CliRunner()
    r = runner.invoke(piext_app, ["install", "--catalog", str(env[0] / "nope.yaml")])
    assert r.exit_code == 1
    assert "not found" in r.output


def test_install_malformed_catalog_fails_fast(env) -> None:
    tmp_path, _ = env
    bad = tmp_path / "unpinned.yaml"
    bad.write_text(
        "version: 1\nextensions:\n  - name: a\n    source: npm:x@latest\n",
        encoding="utf-8",
    )
    runner = CliRunner()
    r = runner.invoke(piext_app, ["install", "--catalog", str(bad)])
    assert r.exit_code == 1
    assert "malformed" in r.output
    # nothing was installed
    assert not (tmp_path / "pi.log").exists()


def test_list_marks_installed_and_absent(env) -> None:
    _, catalog = env
    runner = CliRunner()
    r = runner.invoke(piext_app, ["list", "--catalog", str(catalog)])
    assert r.exit_code == 0, r.output
    assert "pi-vcc" in r.output
    assert "installed" in r.output
    assert "(not in catalog)" in r.output
    assert "npm:@stray/pkg@2.0.0" in r.output


def test_list_without_pi_on_path(env, monkeypatch: pytest.MonkeyPatch) -> None:
    _, catalog = env
    monkeypatch.setenv("PATH", str(env[0] / "empty"))
    runner = CliRunner()
    r = runner.invoke(piext_app, ["list", "--catalog", str(catalog)])
    assert r.exit_code == 0, r.output
    assert "NOT INSTALLED" in r.output
