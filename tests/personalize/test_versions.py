"""Tests for personalize/versions.py — snapshot lifecycle.

Coverage:

- ``is_versioned`` partitions targets correctly (info_hierarchy NOT versioned)
- ``create_snapshot`` writes .md + .meta.json, dedups against previous
  content and most-recent snapshot, increments on millisecond collision
- ``list_snapshots`` returns newest-first and tolerates missing meta sidecars
- ``load_snapshot_content`` accepts full ts, prefix, or .md filename;
  raises on ambiguous / not-found
- ``sha256`` is a stable hex digest
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from my_extensions.personalize.versions import (
    VERSIONED_TARGETS,
    SnapshotMeta,
    SnapshotResult,
    VERSIONS_DIR_NAME,
    VersionsFs,
    create_snapshot,
    is_versioned,
    list_snapshots,
    load_snapshot_content,
    sha256,
    versions_dir,
)

from .conftest import FakeFs


CWD = "/work/project"


def vdir(target: str) -> str:
    return versions_dir(CWD, target)


# ---------------------------------------------------------------------------
# is_versioned / VERSIONED_TARGETS
# ---------------------------------------------------------------------------


def test_versioned_targets_excludes_info_hierarchy():
    assert "info_hierarchy" not in VERSIONED_TARGETS


def test_versioned_targets_is_persona_only():
    """Only ``persona`` is versioned locally — the other formerly-versioned
    targets moved to genesis, where the server takes its own snapshots."""
    assert "persona" in VERSIONED_TARGETS
    assert "profile" not in VERSIONED_TARGETS
    assert "life_story" not in VERSIONED_TARGETS
    assert "info_hierarchy" not in VERSIONED_TARGETS


def test_is_versioned_partition():
    assert is_versioned("persona") is True
    assert is_versioned("profile") is False
    assert is_versioned("life_story") is False
    assert is_versioned("info_hierarchy") is False


# ---------------------------------------------------------------------------
# versions_dir
# ---------------------------------------------------------------------------


def test_versions_dir_uses_pi_personalize_versions_subdir():
    assert vdir("persona") == f"{CWD}/{VERSIONS_DIR_NAME}/persona"


# ---------------------------------------------------------------------------
# sha256
# ---------------------------------------------------------------------------


def test_sha256_deterministic():
    assert sha256("hello") == sha256("hello")


def test_sha256_distinguishes_different_content():
    assert sha256("hello") != sha256("world")


def test_sha256_hex_format():
    assert len(sha256("x")) == 64
    assert all(c in "0123456789abcdef" for c in sha256("x"))


# ---------------------------------------------------------------------------
# create_snapshot — versioning, dedup, filename allocation
# ---------------------------------------------------------------------------


_FIXED_NOW = datetime(2025, 1, 15, 14, 30, 22, 123_000, tzinfo=timezone.utc)


def _make_snapshot(
    fs: FakeFs,
    *,
    target: str = "persona",
    scope: str = "cwd",
    filename: str = "persona.md",
    canonical_path: str = f"{CWD}/persona.md",
    new_content: str = "hello world",
    prev_content: str | None = None,
    command: str = "write",
    note: str | None = None,
    now: datetime | None = None,
) -> SnapshotResult:
    return create_snapshot(
        target,
        scope,  # type: ignore[arg-type]
        filename=filename,
        canonical_path=canonical_path,
        new_content=new_content,
        prev_content=prev_content,
        command=command,
        note=note,
        cwd=CWD,
        fs=fs,
        now=now or _FIXED_NOW,
    )


def test_create_snapshot_writes_md_and_meta():
    fs = FakeFs()
    r = _make_snapshot(fs, new_content="hello world")
    assert r.ok is True
    assert r.ts == "2025-01-15T143022123Z"
    assert r.filename == "2025-01-15T143022123Z.md"
    target_dir = vdir("persona")
    assert fs.files[f"{target_dir}/{r.filename}"] == "hello world"
    assert r.meta_path in fs.files
    # Meta sidecar contains the JSON envelope.
    body = fs.files[r.meta_path]
    assert body.startswith("{")
    assert "hello world" not in body  # meta does not embed content
    assert '"ts":' in body  # sorted keys ensure alphabetical order


def test_create_snapshot_meta_has_required_fields():
    fs = FakeFs()
    r = _make_snapshot(fs, new_content="hello", note="first cut")
    meta = SnapshotMeta.from_json(fs.files[r.meta_path])
    assert meta.ts == "2025-01-15T143022123Z"
    assert meta.command == "write"
    assert meta.scope == "cwd"
    assert meta.filename == "persona.md"
    assert meta.canonical_path == f"{CWD}/persona.md"
    assert meta.prev_sha is None
    assert meta.this_sha == sha256("hello")
    assert meta.note == "first cut"


def test_create_snapshot_meta_serializes_with_null_prev_when_no_prior_file():
    fs = FakeFs()
    r = _make_snapshot(fs, prev_content=None)
    meta = SnapshotMeta.from_json(fs.files[r.meta_path])
    assert meta.prev_sha is None


def test_create_snapshot_meta_includes_prev_sha_when_prior_content_supplied():
    fs = FakeFs()
    r = _make_snapshot(fs, new_content="new", prev_content="old")
    meta = SnapshotMeta.from_json(fs.files[r.meta_path])
    assert meta.prev_sha == sha256("old")
    assert meta.this_sha == sha256("new")


def test_create_snapshot_skips_when_new_matches_prev():
    """Dedup: new content byte-identical to prev → no snapshot."""
    fs = FakeFs()
    r = _make_snapshot(fs, new_content="same", prev_content="same")
    assert r.ok is False
    assert r.skipped_reason == "dedup-previous"
    # No files written.
    assert not any("/personalize-versions/" in k for k in fs.files)


def test_create_snapshot_skips_when_new_matches_last_snapshot():
    """Dedup: new content matches most-recent snapshot content → no snapshot."""
    fs = FakeFs()
    # First snapshot: "hello"
    fs.seed(f"{vdir('persona')}/2025-01-15T120000000Z.md", "hello")
    # Attempt second with same content.
    r = _make_snapshot(
        fs,
        new_content="hello",
        prev_content="different prior",
    )
    assert r.ok is False
    assert r.skipped_reason == "dedup-last-snapshot"


def test_create_snapshot_creates_snapshot_when_new_different_from_both():
    fs = FakeFs()
    fs.seed(f"{vdir('persona')}/2025-01-15T120000000Z.md", "previous snapshot content")
    r = _make_snapshot(
        fs,
        new_content="new content",
        prev_content="different prior",
    )
    assert r.ok is True
    assert fs.files[f"{vdir('persona')}/{r.filename}"] == "new content"


def test_create_snapshot_records_edit_command():
    fs = FakeFs()
    r = _make_snapshot(fs, command="edit", new_content="x", prev_content="y")
    meta = SnapshotMeta.from_json(fs.files[r.meta_path])
    assert meta.command == "edit"


def test_create_snapshot_records_project_scope():
    fs = FakeFs()
    r = _make_snapshot(fs, scope="project", canonical_path=f"{CWD}/.pi/persona.md")
    meta = SnapshotMeta.from_json(fs.files[r.meta_path])
    assert meta.scope == "project"


def test_create_snapshot_appends_counter_on_millisecond_collision():
    fs = FakeFs()
    # Pre-seed the natural first-slot filename.
    fs.seed(f"{vdir('persona')}/{_FIXED_NOW.strftime('%Y-%m-%dT%H%M%S')}"
            f"{_FIXED_NOW.microsecond // 1000:03d}Z.md", "first content")
    r = _make_snapshot(fs, new_content="second", prev_content=None)
    assert r.ok is True
    assert r.filename == "2025-01-15T143022123Z-1.md"
    assert r.meta_path.endswith("-1.meta.json")


def test_create_snapshot_counter_increments_through_multiple_collisions():
    fs = FakeFs()
    target_dir = vdir("persona")
    fs.seed(f"{target_dir}/2025-01-15T143022123Z.md", "x")
    fs.seed(f"{target_dir}/2025-01-15T143022123Z-1.md", "x")
    fs.seed(f"{target_dir}/2025-01-15T143022123Z-2.md", "x")
    r = _make_snapshot(fs, new_content="new", prev_content="old")
    assert r.ok is True
    assert r.filename == "2025-01-15T143022123Z-3.md"


def test_create_snapshot_skips_for_unversioned_target():
    fs = FakeFs()
    r = create_snapshot(
        "info_hierarchy", "cwd",
        filename="info_hierarchy.md",
        canonical_path=f"{CWD}/info_hierarchy.md",
        new_content="x",
        prev_content=None,
        command="write",
        note=None,
        cwd=CWD,
        fs=fs,
    )
    assert r.ok is False
    assert r.skipped_reason == "not-versioned"
    assert not fs.exists(vdir("info_hierarchy"))


def test_create_snapshot_creates_versions_dir_recursively():
    fs = FakeFs()
    r = _make_snapshot(fs, target="persona")
    assert r.ok is True
    assert (vdir("persona"), True) in fs.mkdirs


# ---------------------------------------------------------------------------
# list_snapshots
# ---------------------------------------------------------------------------


def test_list_snapshots_returns_empty_when_no_dir():
    fs = FakeFs()
    assert list_snapshots("persona", CWD, fs) == []


def test_list_snapshots_returns_newest_first():
    fs = FakeFs()
    target_dir = vdir("persona")
    fs.seed(f"{target_dir}/2025-01-15T120000000Z.md", "a")
    fs.seed(f"{target_dir}/2025-01-15T130000000Z.md", "b")
    fs.seed(f"{target_dir}/2025-01-15T140000000Z.md", "c")
    entries = list_snapshots("persona", CWD, fs)
    assert [e.ts for e in entries] == [
        "2025-01-15T140000000Z",
        "2025-01-15T130000000Z",
        "2025-01-15T120000000Z",
    ]


def test_list_snapshots_includes_size():
    fs = FakeFs()
    fs.seed(f"{vdir('persona')}/2025-01-15T120000000Z.md", "hello")
    entries = list_snapshots("persona", CWD, fs)
    assert entries[0].size == 5


def test_list_snapshots_decodes_meta_when_present():
    fs = FakeFs()
    fs.seed(f"{vdir('persona')}/2025-01-15T120000000Z.md", "x")
    fs.seed(
        f"{vdir('persona')}/2025-01-15T120000000Z.meta.json",
        SnapshotMeta(
            ts="2025-01-15T120000000Z",
            command="write",
            scope="cwd",
            filename="persona.md",
            canonical_path=f"{CWD}/persona.md",
            prev_sha=None,
            this_sha=sha256("x"),
            note="first",
        ).to_json(),
    )
    entries = list_snapshots("persona", CWD, fs)
    assert entries[0].meta is not None
    assert entries[0].meta.note == "first"


def test_list_snapshots_returns_meta_none_when_missing_or_corrupt():
    fs = FakeFs()
    fs.seed(f"{vdir('persona')}/2025-01-15T120000000Z.md", "x")
    # No meta sidecar.
    entries = list_snapshots("persona", CWD, fs)
    assert entries[0].meta is None

    # Corrupt meta.
    fs.seed(f"{vdir('persona')}/2025-01-15T130000000Z.md", "y")
    fs.seed(f"{vdir('persona')}/2025-01-15T130000000Z.meta.json", "{not json")
    entries = list_snapshots("persona", CWD, fs)
    # Newest first, so order is 13..., 12...
    assert entries[0].meta is None  # corrupt
    assert entries[1].meta is None  # missing


def test_list_snapshots_respects_limit():
    fs = FakeFs()
    target_dir = vdir("persona")
    for i in range(5):
        ts = f"2025-01-15T12000000{i}Z"
        fs.seed(f"{target_dir}/{ts}.md", f"content-{i}")
    entries = list_snapshots("persona", CWD, fs, limit=3)
    assert len(entries) == 3


def test_list_snapshots_limit_zero_returns_empty():
    fs = FakeFs()
    fs.seed(f"{vdir('persona')}/2025-01-15T120000000Z.md", "x")
    assert list_snapshots("persona", CWD, fs, limit=0) == []


def test_list_snapshots_ignores_meta_json_filenames():
    """No double-counting when a meta.json file is in the directory."""
    fs = FakeFs()
    fs.seed(f"{vdir('persona')}/2025-01-15T120000000Z.md", "x")
    fs.seed(f"{vdir('persona')}/2025-01-15T120000000Z.meta.json", "{}")
    entries = list_snapshots("persona", CWD, fs)
    assert len(entries) == 1


# ---------------------------------------------------------------------------
# load_snapshot_content
# ---------------------------------------------------------------------------


def _seed_two_snapshots(fs: FakeFs) -> None:
    fs.seed(f"{vdir('persona')}/2025-01-15T120000000Z.md", "first")
    fs.seed(f"{vdir('persona')}/2025-01-15T120000000Z.meta.json",
            SnapshotMeta(
                ts="2025-01-15T120000000Z",
                command="write", scope="cwd", filename="persona.md",
                canonical_path=f"{CWD}/persona.md",
                prev_sha=None, this_sha=sha256("first"),
            ).to_json())
    fs.seed(f"{vdir('persona')}/2025-01-15T130000000Z.md", "second")
    fs.seed(f"{vdir('persona')}/2025-01-15T130000000Z.meta.json",
            SnapshotMeta(
                ts="2025-01-15T130000000Z",
                command="edit", scope="cwd", filename="persona.md",
                canonical_path=f"{CWD}/persona.md",
                prev_sha=sha256("first"), this_sha=sha256("second"),
                note="second note",
            ).to_json())


def test_load_snapshot_content_by_full_ts():
    fs = FakeFs()
    _seed_two_snapshots(fs)
    entry, content = load_snapshot_content(
        "persona", CWD, "2025-01-15T120000000Z", fs,
    )
    assert content == "first"
    assert entry.ts == "2025-01-15T120000000Z"


def test_load_snapshot_content_by_md_filename():
    fs = FakeFs()
    _seed_two_snapshots(fs)
    entry, content = load_snapshot_content(
        "persona", CWD, "2025-01-15T120000000Z.md", fs,
    )
    assert content == "first"


def test_load_snapshot_content_by_meta_json_filename():
    fs = FakeFs()
    _seed_two_snapshots(fs)
    entry, content = load_snapshot_content(
        "persona", CWD, "2025-01-15T130000000Z.meta.json", fs,
    )
    assert content == "second"


def test_load_snapshot_content_by_unique_prefix():
    fs = FakeFs()
    _seed_two_snapshots(fs)
    entry, content = load_snapshot_content("persona", CWD, "2025-01-15T13", fs)
    assert content == "second"
    assert entry.ts == "2025-01-15T130000000Z"


def test_load_snapshot_content_raises_when_not_found():
    fs = FakeFs()
    _seed_two_snapshots(fs)
    with pytest.raises(ValueError, match="No version of persona matches prefix"):
        load_snapshot_content("persona", CWD, "9999-01-01", fs)


def test_load_snapshot_content_raises_when_no_snapshots():
    fs = FakeFs()
    with pytest.raises(ValueError, match="No snapshots exist"):
        load_snapshot_content("persona", CWD, "2025-01-15T120000000Z", fs)


def test_load_snapshot_content_raises_when_ambiguous_prefix():
    fs = FakeFs()
    target_dir = vdir("persona")
    fs.seed(f"{target_dir}/2025-01-15T120000000Z.md", "a")
    fs.seed(f"{target_dir}/2025-01-15T130000000Z.md", "b")
    with pytest.raises(ValueError, match="matches 2"):
        load_snapshot_content("persona", CWD, "2025-01-15T1", fs)


def test_load_snapshot_content_raises_when_many_share_prefix():
    fs = FakeFs()
    target_dir = vdir("persona")
    fs.seed(f"{target_dir}/2025-01-15T120000000Z.md", "a")
    fs.seed(f"{target_dir}/2025-01-15T120100000Z.md", "b")
    fs.seed(f"{target_dir}/2025-01-15T120200000Z.md", "c")
    with pytest.raises(ValueError, match="matches 3"):
        load_snapshot_content("persona", CWD, "2025-01-15T120", fs)


# ---------------------------------------------------------------------------
# SnapshotMeta round-trip
# ---------------------------------------------------------------------------


def test_snapshot_meta_round_trips_via_json():
    fs = FakeFs()
    r = _make_snapshot(
        fs, new_content="content", prev_content="prior", note="note",
    )
    raw = fs.files[r.meta_path]
    meta = SnapshotMeta.from_json(raw)
    assert meta.ts == "2025-01-15T143022123Z"
    assert meta.command == "write"
    assert meta.scope == "cwd"
    assert meta.filename == "persona.md"
    assert meta.canonical_path == f"{CWD}/persona.md"
    assert meta.prev_sha == sha256("prior")
    assert meta.this_sha == sha256("content")
    assert meta.note == "note"


def test_snapshot_meta_from_json_requires_all_mandatory_fields():
    data = {
        "ts": "2025-01-15T120000000Z",
        "command": "write",
        # missing scope, filename, canonical_path, this_sha
    }
    with pytest.raises((ValueError, KeyError)):
        SnapshotMeta.from_json(json.dumps(data))


def test_snapshot_meta_sorts_keys_for_stable_diff():
    """Output keys sorted so sidecars diff cleanly across edits."""
    m = SnapshotMeta(
        ts="2025-01-15T120000000Z",
        command="write",
        scope="cwd",
        filename="persona.md",
        canonical_path="/x/persona.md",
        prev_sha=None,
        this_sha="abc",
        note=None,
    )
    out = m.to_json()
    parsed = json.loads(out)
    # dump with sort_keys=True yields alphabetised keys.
    assert list(parsed.keys()) == sorted(parsed.keys())
