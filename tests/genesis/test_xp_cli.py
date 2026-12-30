"""Tests for the ``genesis xp`` CLI subcommand group.

The xp feature has two commands — ``xp list`` and ``xp create`` — plus
shared CLI-side validation rules (source mutual exclusion, idempotency-
key auto-derivation, 403 → friendly error). The tests below stub the
network at the ``GenesisClient`` method boundary (matches the
convention used by :mod:`tests.genesis.test_cli`) so each test can
focus on what the CLI sends and what it prints, without touching
HTTP.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from my_extensions.genesis import api
from my_extensions.genesis.cli import app as genesis_app
from my_extensions.genesis.models import (
    STAT_IDS,
    XpEventKind,
    XpEventListOut,
    XpEventOut,
)


runner = CliRunner()


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _make_xp_event(
    uid: str = "x-1",
    *,
    stat_id: str = "discipline",
    delta: int = 10,
    kind: XpEventKind = XpEventKind.GAIN,
    source_task_id: str | None = None,
    source_session_id: str | None = None,
    reason: str = "",
    occurred_at: datetime | None = None,
    idempotency_key: str = "key",
) -> XpEventOut:
    return XpEventOut(
        uid=uid,
        stat_id=stat_id,
        delta=delta,
        kind=kind,
        source_task_id=source_task_id,
        source_session_id=source_session_id,
        reason=reason,
        occurred_at=occurred_at or datetime(2026, 1, 19, 17, 42, tzinfo=timezone.utc),
        idempotency_key=idempotency_key,
    )


@pytest.fixture
def fake_list_xp_events():
    """Patch ``GenesisClient.list_xp_events`` and capture every call.

    Returns a dict with ``calls`` (list of kwargs) and
    ``response_holder`` (a one-key dict wrapping the canned
    XpEventListOut). Tests that want events to render should set
    ``response_holder["response"]`` before invoking the CLI — the
    holder indirection lets the closure pick up the new value
    without the test having to re-yield the fixture.
    """
    calls: list[dict] = []
    response_holder: dict = {
        "response": XpEventListOut(items=[], total=0, offset=0, limit=500),
    }

    def _fake(self, **kwargs) -> XpEventListOut:
        calls.append(kwargs)
        return response_holder["response"]

    with patch.object(api.client.GenesisClient, "list_xp_events", _fake):
        yield {"calls": calls, "response_holder": response_holder}


@pytest.fixture
def fake_create_xp_event():
    """Patch ``GenesisClient.create_xp_event`` and capture every call.

    Returns a dict with ``calls`` (list of kwargs). Echoes the input
    kwargs back as a valid XpEventOut so the CLI's render path
    always succeeds.
    """
    calls: list[dict] = []

    def _fake(self, **kwargs) -> XpEventOut:
        calls.append(kwargs)
        # Echo the user's input back. ``delta`` defaults to 5 when
        # omitted (the source-backed path leaves it None for the
        # backend to infer) so the model can validate.
        delta = kwargs.get("delta")
        if delta is None:
            delta = 5
        stat_id = kwargs.get("stat_id") or "discipline"
        kind = XpEventKind.GAIN if delta >= 0 else XpEventKind.LOSS
        return _make_xp_event(
            stat_id=stat_id,
            delta=delta,
            kind=kind,
            source_task_id=kwargs.get("task_id"),
            source_session_id=kwargs.get("session_id"),
            reason=kwargs.get("reason") or "",
            idempotency_key=kwargs.get("idempotency_key") or "k",
        )

    with patch.object(api.client.GenesisClient, "create_xp_event", _fake):
        yield {"calls": calls}


# ---------------------------------------------------------------------------
# xp list
# ---------------------------------------------------------------------------


def test_xp_list_with_no_filters_passes_defaults(fake_list_xp_events):
    """No filter flags → empty call kwargs (besides the explicit
    ``offset``/``limit`` defaults), empty results → 'No XP events
    found.'"""
    result = runner.invoke(genesis_app, ["xp", "list"])
    assert result.exit_code == 0, result.output
    assert "No XP events found." in result.output
    call = fake_list_xp_events["calls"][0]
    assert call["offset"] == 0
    assert call["limit"] == 500
    assert call["stat_id"] is None
    assert call["kind"] is None


def test_xp_list_with_filters_passes_through(fake_list_xp_events, monkeypatch):
    """All filter flags reach the client verbatim. ``--since`` and
    ``--until`` are converted to UTC ISO with ``Z`` (date-only inputs
    become start-of-day / end-of-day in the local TZ). Runs in UTC so
    the wire string matches the input date verbatim — the local-TZ
    conversion is exercised separately in test_xp_list_since_until_local_tz."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        result = runner.invoke(
            genesis_app,
            [
                "xp", "list",
                "--stat-id", "discipline",
                "--kind", "gain",
                "--source-task-id", "t-abc",
                "--source-session-id", "l-xyz",
                "--since", "2026-01-13",
                "--until", "2026-01-20",
            ],
        )
        assert result.exit_code == 0, result.output
        call = fake_list_xp_events["calls"][0]
        assert call["stat_id"] == "discipline"
        assert call["kind"] == "gain"
        assert call["source_task_id"] == "t-abc"
        assert call["source_session_id"] == "l-xyz"
        # In UTC, ``since`` for ``2026-01-13`` is 00:00:00Z and
        # ``until`` for ``2026-01-20`` is 23:59:59Z (parse_user_datetime
        # produces second-precision for end-of-day, no microseconds).
        assert call["since"] == "2026-01-13T00:00:00Z"
        assert call["until"] == "2026-01-20T23:59:59Z"
    finally:
        reset_timezone_cache()


def test_xp_list_rejects_invalid_stat_id(fake_list_xp_events):
    """A typo'd stat id is rejected at the CLI layer before any
    network call. The CLI's ``_resolve_stat_id`` lists the valid set
    in the error so the agent can correct without guessing."""
    result = runner.invoke(
        genesis_app, ["xp", "list", "--stat-id", "wisdom"]
    )
    assert result.exit_code != 0
    assert "wisdom" in result.output
    assert all(s in result.output for s in STAT_IDS)
    assert fake_list_xp_events["calls"] == []  # no network call


def test_xp_list_rejects_invalid_kind(fake_list_xp_events):
    """``--kind`` accepts ``gain`` or ``loss`` only."""
    result = runner.invoke(
        genesis_app, ["xp", "list", "--kind", "transfer"]
    )
    assert result.exit_code != 0
    assert "transfer" in result.output
    assert "gain" in result.output and "loss" in result.output
    assert fake_list_xp_events["calls"] == []


def test_xp_list_renders_events_with_signed_delta(fake_list_xp_events):
    """Each event renders on its own line: stat id, signed delta
    (with ``+`` / ``−``), kind label, source attribution, and the
    occurred_at timestamp. The minus glyph is U+2212."""
    fake_list_xp_events["response_holder"]["response"] = XpEventListOut(
        items=[
            _make_xp_event(
                uid="x-1",
                stat_id="discipline",
                delta=10,
                kind=XpEventKind.GAIN,
                source_task_id="t-abc",
                reason="",
            ),
            _make_xp_event(
                uid="x-2",
                stat_id="vitality",
                delta=-5,
                kind=XpEventKind.LOSS,
                source_task_id=None,
                source_session_id="l-xyz",
                reason="",
            ),
            _make_xp_event(
                uid="x-3",
                stat_id="knowledge",
                delta=10,
                kind=XpEventKind.GAIN,
                source_task_id=None,
                source_session_id=None,
                reason="manual reward",
            ),
        ],
        total=3,
        offset=0,
        limit=500,
    )
    result = runner.invoke(genesis_app, ["xp", "list"])
    assert result.exit_code == 0, result.output
    assert "[XP Event ID: x-1] **discipline** +10 (gain) task: t-abc" in result.output
    # Loss uses U+2212 (the minus glyph), not ASCII hyphen-minus.
    assert "−5" in result.output
    assert "(loss)" in result.output
    assert "[XP Event ID: x-3] **knowledge** +10 (gain) reason: manual reward" in result.output
    # Pagination footer echoes the filters actually applied.
    assert "_Showing 3 of 3 total" in result.output


def test_xp_list_json_output(fake_list_xp_events):
    """``--json`` returns a machine-readable dict (items + pagination)."""
    fake_list_xp_events["response_holder"]["response"] = XpEventListOut(
        items=[_make_xp_event(uid="x-1", stat_id="courage", delta=5)],
        total=1, offset=0, limit=500,
    )
    result = runner.invoke(genesis_app, ["xp", "list", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["total"] == 1
    assert data["items"][0]["uid"] == "x-1"
    assert data["items"][0]["stat_id"] == "courage"
    assert data["items"][0]["delta"] == 5


def test_xp_list_403_game_disabled_emits_friendly_message():
    """A 403 from ``list_xp_events`` is rendered as a clear
    ``game.enabled = false`` message rather than the raw HTTP envelope
    — matches the spec's request that the user know which config knob
    to flip."""
    from my_extensions.genesis.api.client import GenesisAPIError

    def _raise(self, **kwargs):
        raise GenesisAPIError(403, {"detail": "game disabled"}, "GET /game/character/xp-events failed")

    with patch.object(api.client.GenesisClient, "list_xp_events", _raise):
        result = runner.invoke(genesis_app, ["xp", "list"])
    assert result.exit_code != 0
    assert "Game layer is disabled" in result.output
    assert "game.enabled" in result.output


def test_xp_list_other_api_errors_surface_raw_message():
    """Non-403 GenesisAPIErrors are surfaced as-is (matches every
    other CLI command's behaviour — only the 403 case gets the
    custom "set game.enabled" treatment)."""
    from my_extensions.genesis.api.client import GenesisAPIError

    def _raise(self, **kwargs):
        raise GenesisAPIError(500, {"detail": "server boom"}, "GET failed")

    with patch.object(api.client.GenesisClient, "list_xp_events", _raise):
        result = runner.invoke(genesis_app, ["xp", "list"])
    assert result.exit_code != 0
    assert "HTTP 500" in result.output


# ---------------------------------------------------------------------------
# xp show
# ---------------------------------------------------------------------------


def _make_character_state() -> "object":
    from my_extensions.genesis.models import (
        CharacterStateOut,
        StatProgressOut,
    )

    return CharacterStateOut(
        progress=[
            StatProgressOut(
                stat_id="discipline", name="Discipline",
                xp=150, level=4, label="Steady", xp_to_next=100,
            ),
            StatProgressOut(
                stat_id="vitality", name="Vitality",
                xp=1620, level=10, label="Unstoppable", xp_to_next=None,
            ),
        ]
    )


def _make_curve() -> "list":
    from my_extensions.genesis.models import XpCurvePointOut

    return [
        XpCurvePointOut(level=1, cumulative_xp=0),
        XpCurvePointOut(level=2, cumulative_xp=30),
        XpCurvePointOut(level=3, cumulative_xp=80),
        XpCurvePointOut(level=4, cumulative_xp=150),
        XpCurvePointOut(level=5, cumulative_xp=250),
        XpCurvePointOut(level=10, cumulative_xp=1550),
    ]


@pytest.fixture
def fake_character():
    """Patch ``get_character`` + ``get_curve`` with canned payloads.

    ``response_holder`` wraps the canned state so tests can swap it
    out (e.g. to make the 403 test raise instead). ``calls`` records
    the kwargs of both calls.
    """
    calls: list[dict] = []
    response_holder: dict = {"state": _make_character_state(), "curve": _make_curve()}

    def _fake_character(self) -> "object":
        calls.append({"method": "get_character"})
        state = response_holder["state"]
        if isinstance(state, Exception):
            raise state
        return state

    def _fake_curve(self) -> "list":
        calls.append({"method": "get_curve"})
        return response_holder["curve"]

    with patch.object(api.client.GenesisClient, "get_character", _fake_character), \
         patch.object(api.client.GenesisClient, "get_curve", _fake_curve):
        yield {"calls": calls, "response_holder": response_holder}


def test_xp_show_renders_per_stat_level_label_and_next(fake_character):
    """The report shows per-stat level, label, total XP, progress to
    the next level (omitted at max), the total, and the threshold
    line from the fetched curve."""
    result = runner.invoke(genesis_app, ["xp", "show"])
    assert result.exit_code == 0, result.output
    assert "# XP — current levels" in result.output
    # Character order: the server's config order, not alphabetical.
    assert result.output.index("- discipline:") < result.output.index("- vitality:")
    assert "- discipline: level 4 (Steady) — 150 XP, 100 to next" in result.output
    # Max level: no "to next" tail.
    assert "- vitality: level 10 (Unstoppable) — 1620 XP" in result.output
    assert ", 1620 to next" not in result.output
    assert "Total: 1770 XP" in result.output
    # Threshold line comes from the curve (not a hardcoded table):
    # total 1770 reaches level 10 (1550) → the max-level wording.
    assert "Max level (10) reached at 1550 cumulative XP." in result.output
    assert {"method": "get_character"} in fake_character["calls"]
    assert {"method": "get_curve"} in fake_character["calls"]


def test_xp_show_next_level_line_when_below_max(fake_character):
    """When the total is below the max threshold, the line names the
    next level's cumulative XP (and the one after, when the curve
    has it) — the detection hook for level-ups between runs."""
    from my_extensions.genesis.models import StatProgressOut

    state = _make_character_state()
    state.progress[0].xp = 60   # below level 2 (30)? no: 60 ≥ 30 → level 3
    state.progress[1].xp = 60   # total 120 → level 4 (150) not yet
    fake_character["response_holder"]["state"] = state
    result = runner.invoke(genesis_app, ["xp", "show"])
    assert result.exit_code == 0, result.output
    assert "Total: 120 XP" in result.output
    # 120 ≥ 80 (level 3) but < 150 (level 4): the line names level 4
    # and, since the curve carries level 5 (250), that one too.
    assert (
        "Next level: Level 4 at 150 cumulative XP "
        "(level 5 at 250)." in result.output
    )


def test_xp_show_zero_stat_renders_plus_zero(fake_character):
    """A stat at 0 XP renders level 1 with its label, and the total
    line is 0."""
    from my_extensions.genesis.models import StatProgressOut

    state = _make_character_state()
    state.progress = [
        StatProgressOut(
            stat_id="knowledge", name="Knowledge",
            xp=0, level=1, label="Unaware", xp_to_next=30,
        )
    ]
    fake_character["response_holder"]["state"] = state
    result = runner.invoke(genesis_app, ["xp", "show"])
    assert result.exit_code == 0, result.output
    assert "- knowledge: level 1 (Unaware) — 0 XP, 30 to next" in result.output
    assert "Total: 0 XP" in result.output


def test_xp_show_json_payload(fake_character):
    result = runner.invoke(genesis_app, ["xp", "show", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert len(data["progress"]) == 2
    assert data["progress"][0]["stat_id"] == "discipline"
    assert data["progress"][0]["xp_to_next"] == 100
    assert data["progress"][1]["xp_to_next"] is None
    assert len(data["curve"]) == 6
    assert data["curve"][0] == {"level": 1, "cumulative_xp": 0}


def test_xp_show_403_game_disabled_emits_friendly_message(fake_character):
    """A 403 from ``get_character`` gets the same friendly treatment
    as every other xp command: name the config knob to flip."""
    from my_extensions.genesis.api.client import GenesisAPIError

    fake_character["response_holder"]["state"] = GenesisAPIError(
        403, {"detail": "game disabled"}, "GET /game/character failed"
    )
    result = runner.invoke(genesis_app, ["xp", "show"])
    assert result.exit_code != 0
    assert "Game layer is disabled" in result.output
    assert "game.enabled" in result.output


def test_xp_show_transport_error_surfaces(fake_character):
    """A non-403 API error surfaces its message (no custom handling)."""
    from my_extensions.genesis.api.client import GenesisAPIError

    fake_character["response_holder"]["state"] = GenesisAPIError(
        500, {"detail": "server boom"}, "GET /game/character failed"
    )
    result = runner.invoke(genesis_app, ["xp", "show"])
    assert result.exit_code != 0
    assert "HTTP 500" in result.output


# ---------------------------------------------------------------------------
# xp create
# ---------------------------------------------------------------------------


def test_xp_create_requires_exactly_one_source():
    """No source flag at all is a CLI error (no network call)."""
    result = runner.invoke(
        genesis_app, ["xp", "create", "--stat-id", "discipline", "--delta", "5"]
    )
    assert result.exit_code != 0
    assert "--reason" in result.output
    assert "--task-id" in result.output
    assert "--session-id" in result.output


def test_xp_create_rejects_multiple_sources(fake_create_xp_event):
    """More than one of (--reason, --task-id, --session-id) is an
    immediate CLI error — a bad combination never reaches the wire."""
    result = runner.invoke(
        genesis_app,
        [
            "xp", "create",
            "--reason", "manual",
            "--task-id", "t-1",
            "--stat-id", "discipline", "--delta", "5",
        ],
    )
    assert result.exit_code != 0
    assert "multiple" in result.output.lower()
    assert fake_create_xp_event["calls"] == []


def test_xp_create_with_reason_requires_all_three_flags(fake_create_xp_event):
    """--reason path: --stat-id, --delta, and --idempotency-key are
    all required (no auto-derivation for ad-hoc)."""
    result = runner.invoke(
        genesis_app, ["xp", "create", "--reason", "manual reward"]
    )
    assert result.exit_code != 0
    assert "--stat-id" in result.output
    assert "--delta" in result.output
    assert "--idempotency-key" in result.output
    assert fake_create_xp_event["calls"] == []


def test_xp_create_with_reason_succeeds(fake_create_xp_event):
    """--reason happy path: all required flags supplied, exact kwargs
    on the wire."""
    result = runner.invoke(
        genesis_app,
        [
            "xp", "create",
            "--reason", "manual reward",
            "--stat-id", "courage",
            "--delta", "5",
            "--idempotency-key", "reward-2026-01-19-1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Created XP event" in result.output
    call = fake_create_xp_event["calls"][0]
    assert call["reason"] == "manual reward"
    assert call["stat_id"] == "courage"
    assert call["delta"] == 5
    assert call["idempotency_key"] == "reward-2026-01-19-1"
    assert call["task_id"] is None
    assert call["session_id"] is None


def test_xp_create_with_task_id_auto_derives_key(fake_create_xp_event):
    """--task-id without --idempotency-key: CLI derives
    ``task:{uid}:completed`` and does NOT error."""
    result = runner.invoke(
        genesis_app, ["xp", "create", "--task-id", "t-abc123"]
    )
    assert result.exit_code == 0, result.output
    call = fake_create_xp_event["calls"][0]
    assert call["task_id"] == "t-abc123"
    assert call["idempotency_key"] == "task:t-abc123:completed"
    assert call["stat_id"] is None  # backend infers
    assert call["delta"] is None    # backend infers


def test_xp_create_with_session_id_auto_derives_key(fake_create_xp_event):
    """--session-id without --idempotency-key: CLI derives
    ``session:{uid}:stopped``."""
    result = runner.invoke(
        genesis_app, ["xp", "create", "--session-id", "l-xyz789"]
    )
    assert result.exit_code == 0, result.output
    call = fake_create_xp_event["calls"][0]
    assert call["session_id"] == "l-xyz789"
    assert call["idempotency_key"] == "session:l-xyz789:stopped"


def test_xp_create_with_task_id_explicit_key_wins(fake_create_xp_event):
    """When the user supplies --idempotency-key alongside --task-id,
    the user's key wins (no auto-derivation). Lets the agent
    override the canonical key for, e.g., a retry."""
    result = runner.invoke(
        genesis_app,
        [
            "xp", "create",
            "--task-id", "t-abc123",
            "--idempotency-key", "custom-key",
        ],
    )
    assert result.exit_code == 0, result.output
    call = fake_create_xp_event["calls"][0]
    assert call["idempotency_key"] == "custom-key"


def test_xp_create_with_task_id_explicit_stat_and_delta(fake_create_xp_event):
    """--task-id with --stat-id and --delta: the explicit values
    reach the wire (the agent can override what the backend would
    otherwise infer)."""
    result = runner.invoke(
        genesis_app,
        [
            "xp", "create",
            "--task-id", "t-abc123",
            "--stat-id", "vitality",
            "--delta", "15",
            "--idempotency-key", "task:t-abc123:override",
        ],
    )
    assert result.exit_code == 0, result.output
    call = fake_create_xp_event["calls"][0]
    assert call["task_id"] == "t-abc123"
    assert call["stat_id"] == "vitality"
    assert call["delta"] == 15
    assert call["idempotency_key"] == "task:t-abc123:override"


def test_xp_create_with_negative_delta_succeeds(fake_create_xp_event):
    """Negative --delta is allowed (penalty / loss). The CLI passes
    it through unchanged; the backend classifies it as ``loss``."""
    result = runner.invoke(
        genesis_app,
        [
            "xp", "create",
            "--reason", "missed deadline",
            "--stat-id", "discipline",
            "--delta", "-10",
            "--idempotency-key", "missed-deadline-2026-01-19",
        ],
    )
    assert result.exit_code == 0, result.output
    call = fake_create_xp_event["calls"][0]
    assert call["delta"] == -10


def test_xp_create_rejects_invalid_stat_id(fake_create_xp_event):
    """Stat id validation applies to all three source modes."""
    result = runner.invoke(
        genesis_app,
        [
            "xp", "create",
            "--reason", "manual",
            "--stat-id", "wisdom",
            "--delta", "5",
            "--idempotency-key", "k1",
        ],
    )
    assert result.exit_code != 0
    assert "wisdom" in result.output
    assert fake_create_xp_event["calls"] == []


def test_xp_create_json_output(fake_create_xp_event):
    """``--json`` echoes the created event back."""
    result = runner.invoke(
        genesis_app,
        [
            "xp", "create",
            "--reason", "manual reward",
            "--stat-id", "courage",
            "--delta", "5",
            "--idempotency-key", "k-1",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["stat_id"] == "courage"
    assert data["delta"] == 5


def test_xp_create_403_game_disabled_emits_friendly_message():
    """A 403 from ``create_xp_event`` is rendered with the same
    friendly ``game.enabled`` hint as the list command."""
    from my_extensions.genesis.api.client import GenesisAPIError

    def _raise(self, **kwargs):
        raise GenesisAPIError(403, {"detail": "game disabled"}, "POST failed")

    with patch.object(api.client.GenesisClient, "create_xp_event", _raise):
        result = runner.invoke(
            genesis_app,
            [
                "xp", "create",
                "--reason", "manual",
                "--stat-id", "discipline",
                "--delta", "5",
                "--idempotency-key", "k",
            ],
        )
    assert result.exit_code != 0
    assert "Game layer is disabled" in result.output


def test_xp_create_help_documents_source_modes():
    """Help text explicitly calls out the three mutually exclusive
    source modes and their flag requirements — the agent needs to
    see this without reading the code."""
    result = runner.invoke(genesis_app, ["xp", "create", "--help"])
    assert result.exit_code == 0
    assert "--reason" in result.output
    assert "--task-id" in result.output
    assert "--session-id" in result.output
    assert "exactly one" in result.output.lower() or "Mutually exclusive" in result.output

# ---------------------------------------------------------------------------
# xp create --reason-file
# ---------------------------------------------------------------------------


def test_xp_create_accepts_a_reason_file(fake_create_xp_event, tmp_path):
    """``--reason-file`` reaches the same code path as ``--reason``."""
    src = tmp_path / "reason.md"
    src.write_text("manual reward", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "xp", "create",
            "--reason-file", str(src),
            "--stat-id", "courage",
            "--delta", "5",
            "--idempotency-key", "reward-1",
        ],
    )
    assert result.exit_code == 0, result.output
    assert fake_create_xp_event["calls"][0]["reason"] == "manual reward"


def test_xp_create_reads_a_reason_file_from_stdin(fake_create_xp_event):
    result = runner.invoke(
        genesis_app,
        [
            "xp", "create",
            "--reason-file", "-",
            "--stat-id", "courage",
            "--delta", "5",
            "--idempotency-key", "reward-1",
        ],
        input="piped reason\n",
    )
    assert result.exit_code == 0, result.output
    assert fake_create_xp_event["calls"][0]["reason"] == "piped reason\n"


def test_xp_create_rejects_both_reason_sources(fake_create_xp_event, tmp_path):
    src = tmp_path / "reason.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "xp", "create",
            "--reason", "inline", "--reason-file", str(src),
            "--stat-id", "courage", "--delta", "5",
            "--idempotency-key", "k",
        ],
    )
    assert result.exit_code == 1
    assert "Exactly one of --reason or --reason-file" in result.output
    assert fake_create_xp_event["calls"] == []


def test_xp_create_reason_file_with_task_id_is_a_source_conflict(
    fake_create_xp_event, tmp_path
):
    """The reason is resolved before the source check, so a file-backed
    reason plus --task-id reports the real conflict (not "no source")."""
    src = tmp_path / "reason.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        genesis_app,
        [
            "xp", "create",
            "--reason-file", str(src),
            "--task-id", "t-abc",
        ],
    )
    assert result.exit_code == 1
    assert "exactly one source" in result.output.lower()
    assert "multiple" in result.output.lower()
    assert fake_create_xp_event["calls"] == []
