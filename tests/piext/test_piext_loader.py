"""Tests for the piext subpackage's loader.

Pure logic: YAML catalog parsing and version-pin enforcement. All file
paths are test-driven via tmp_path fixtures — no real ``~/.pi/agent/``
is touched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from my_extensions.piext.loader import (
    CatalogNotFound,
    CatalogSchemaError,
    load_catalog,
)


def write_catalog(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "pi-extensions.yaml"
    p.write_text(body, encoding="utf-8")
    return p


VALID_CATALOG = """\
version: 1
extensions:
  - name: pi-vcc
    source: npm:@sting8k/pi-vcc@0.13.1
    description: Lossless session compaction for Pi.
  - name: other
    source: git:github.com/example/pi-tools@v1.2.3
"""


def test_loads_valid_catalog(tmp_path: Path) -> None:
    entries = load_catalog(write_catalog(tmp_path, VALID_CATALOG))
    assert [e.name for e in entries] == ["pi-vcc", "other"]
    assert entries[0].source == "npm:@sting8k/pi-vcc@0.13.1"
    assert entries[0].description == "Lossless session compaction for Pi."
    # multi-line description folds to one line
    p = tmp_path / "multi.yaml"
    p.write_text(
        "version: 1\nextensions:\n  - name: a\n"
        "    source: npm:x@1.0.0\n    description: >\n"
        "      one\n      two\n",
        encoding="utf-8",
    )
    assert load_catalog(p)[0].description == "one two"


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(CatalogNotFound):
        load_catalog(tmp_path / "nope.yaml")


def test_top_level_must_be_mapping(tmp_path: Path) -> None:
    with pytest.raises(CatalogSchemaError, match="top level must be a mapping"):
        load_catalog(write_catalog(tmp_path, "- a\n- b\n"))


def test_version_must_be_1(tmp_path: Path) -> None:
    with pytest.raises(CatalogSchemaError, match="catalog version must be 1"):
        load_catalog(write_catalog(tmp_path, "version: 2\nextensions: []\n"))


def test_extensions_must_be_list(tmp_path: Path) -> None:
    with pytest.raises(CatalogSchemaError, match="'extensions' must be a list"):
        load_catalog(write_catalog(tmp_path, "version: 1\nextensions: {}\n"))


def test_invalid_name_rejected(tmp_path: Path) -> None:
    with pytest.raises(CatalogSchemaError, match="not a valid identifier"):
        load_catalog(
            write_catalog(
                tmp_path, "version: 1\nextensions:\n  - name: Bad Name\n"
                "    source: npm:x@1.0.0\n"
            )
        )


def test_duplicate_names_rejected(tmp_path: Path) -> None:
    with pytest.raises(CatalogSchemaError, match="Duplicate entry name"):
        load_catalog(
            write_catalog(
                tmp_path,
                "version: 1\nextensions:\n"
                "  - name: a\n    source: npm:x@1.0.0\n"
                "  - name: a\n    source: npm:y@1.0.0\n",
            )
        )


# ---------------------------------------------------------------------------
# Pin enforcement: the whole point of the catalog
# ---------------------------------------------------------------------------


def source_case(source: str) -> str:
    return f"version: 1\nextensions:\n  - name: a\n    source: {source}\n"


@pytest.mark.parametrize(
    "source",
    [
        "npm:@sting8k/pi-vcc",          # unpinned
        "npm:@sting8k/pi-vcc@latest",   # dist-tag
        "npm:@sting8k/pi-vcc@^0.13.0",  # caret range
        "npm:@sting8k/pi-vcc@~0.13",    # tilde range
        "npm:foo@1.x",                  # x-range
        "npm:foo@1.2",                  # missing patch
        "npm:foo",                      # no version at all
        "npm:",                         # empty spec
        "git:github.com/example/pi-tools",  # unpinned git
        "git:github.com/example/pi-tools@",  # empty ref
        "https://github.com/example/pi-tools",  # wrong scheme
        "pi-vcc",                       # no prefix
    ],
)
def test_unpinned_sources_rejected(tmp_path: Path, source: str) -> None:
    with pytest.raises(CatalogSchemaError, match="not allowed|must start|must be"):
        load_catalog(write_catalog(tmp_path, source_case(source)))


@pytest.mark.parametrize(
    "source",
    [
        "npm:@sting8k/pi-vcc@0.13.1",
        "npm:foo@1.2.3",
        "npm:foo@1.2.3-beta.1",
        "npm:foo@1.2.3+build.5",
        "git:github.com/example/pi-tools@v1.2.3",
        "git:github.com/example/pi-tools@main",
        "git:github.com/example/pi-tools@abcdef0123",
    ],
)
def test_pinned_sources_accepted(tmp_path: Path, source: str) -> None:
    entries = load_catalog(write_catalog(tmp_path, source_case(source)))
    assert entries[0].source == source


def test_empty_catalog_ok(tmp_path: Path) -> None:
    assert load_catalog(write_catalog(tmp_path, "version: 1\nextensions: []\n")) == ()
