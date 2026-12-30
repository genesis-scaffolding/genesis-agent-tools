"""Tests for the ``<XP>`` block in the ``genesis overview`` report.

Covers the six cases from the spec:
  1. ``overview --period week`` emits a ``<XP>`` block when there are
     XP events in the window.
  2. ``overview --period week`` omits the ``<XP>`` block when the game
     layer is disabled (no ``/game/character`` handler \u2192 404).
  3. ``<XP>`` block lists all five stats from config, in config order.
  4. ``<XP>`` block correctly sums gains minus losses per stat.
  5. ``<XP>`` block renders negative net XP for a stat with only losses.
  6. Overview completes successfully even if ``list_xp_events`` raises
     (failure surfaces as a one-line note, not a fatal error).

Plus the pure aggregation helper (:func:`aggregate_xp_by_stat`) is
unit-tested directly so the math is provable without going through
``build_overview``.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import httpx
import pytest

from my_extensions.genesis.api.client import GenesisClient
from my_extensions.genesis.api_paths import API_PREFIX
from my_extensions.genesis.auth import AuthClient, TokenStore
from my_extensions.genesis.formatters import (
    _xp_event_noun,
    render_xp_block,
    xp_signed,
)
from my_extensions.genesis.models import (
    StatConfigOut,
    XpEventKind,
    XpEventOut,
)
from my_extensions.genesis.overview import (
    aggregate_xp_by_stat,
    build_overview,
)


# ---------------------------------------------------------------------------
# Mock router (same shape as in test_overview.py / test_api_client.py)
# ---------------------------------------------------------------------------


class _MockRouter:
    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.handlers: list[tuple[str, "callable"]] = []

    def add_json(self, method: str, path: str, body, status: int = 200) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            return httpx.Response(status, json=body, request=request)
        self.handlers.append((f"{method.upper()} {path}", handler))

    def add_error(self, method: str, path: str, status: int, body) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            return httpx.Response(status, json=body, request=request)
        self.handlers.append((f"{method.upper()} {path}", handler))

    def handler(self, request: httpx.Request) -> httpx.Response:
        # The router only serves the versioned API: a request whose path
        # does not carry the prefix is a client bug, not a routing miss,
        # so it is failed loudly. Every route registration therefore
        # enforces the prefix.
        path = request.url.path
        if path != API_PREFIX and not path.startswith(API_PREFIX + "/"):
            return httpx.Response(
                500,
                json={"detail": f"missing API prefix: {path}"},
                request=request,
            )
        # The API version prefix is stripped before matching: the
        # registered patterns describe the route, not the version.
        target = f"{request.method.upper()} {_strip_prefix(path)}"
        for pattern, h in self.handlers:
            if _matches(pattern, target):
                return h(request)
        return httpx.Response(404, json={"detail": f"unmocked: {target}"}, request=request)


def _strip_prefix(path: str) -> str:
    """Drop the API version prefix from a request path."""
    if path == API_PREFIX:
        return "/"
    if path.startswith(API_PREFIX + "/"):
        return path[len(API_PREFIX):]
    return path


def _matches(pattern: str, target: str) -> bool:
    p_parts = pattern.split(" ")
    t_parts = target.split(" ", 1)
    if len(p_parts) != len(t_parts):
        return False
    if p_parts[0] != t_parts[0]:
        return False
    p_path = p_parts[1].split("/")
    t_path = t_parts[1].split("/")
    if len(p_path) != len(t_path):
        return False
    for p, t in zip(p_path, t_path):
        if p.startswith("{") and p.endswith("}"):
            continue
        if p != t:
            return False
    return True


# ---------------------------------------------------------------------------
# Fixtures (mirror test_overview.py)
# ---------------------------------------------------------------------------


@pytest.fixture
def base_url() -> str:
    return "http://genesis.test"


@pytest.fixture
def stored_token(tmp_path: Path) -> Path:
    p = tmp_path / "tokens.json"
    p.write_text(json.dumps({
        "access_token": "test",
        "refresh_token": "test-r",
        "token_type": "bearer",
        "expires_at": 9_999_999_999.0,
    }))
    return p


@pytest.fixture
def router() -> _MockRouter:
    return _MockRouter()


@pytest.fixture
def client(stored_token: Path, base_url: str, router: _MockRouter) -> GenesisClient:
    auth = AuthClient(base_url, store=TokenStore(stored_token))
    http_client = httpx.Client(transport=httpx.MockTransport(router.handler))
    return GenesisClient(base_url, auth, client=http_client, username="alice")


# The five stats in config order. Reused across tests; matches the
# STAT_IDS tuple in models.py.
STATS_CONFIG: list[StatConfigOut] = [
    StatConfigOut(id="courage", label="Courage"),
    StatConfigOut(id="discipline", label="Discipline"),
    StatConfigOut(id="charisma", label="Charisma"),
    StatConfigOut(id="knowledge", label="Knowledge"),
    StatConfigOut(id="vitality", label="Vitality"),
]


# Minimal statistics payload so the overview's ``<STATISTICS>`` block
# renders. Copied from test_overview.py to keep this file self-contained.
def _statistics_payload(period: str = "this-week") -> dict:
    return {
        "period": period,
        "kpis": {
            "total_minutes": 0.0,
            "session_count": 0,
            "avg_minutes": 0.0,
            "tasks_touched": 0,
            "minutes_by_category": {
                "work": 0.0, "play": 0.0, "workout": 0.0,
                "personal": 0.0, "other": 0.0,
            },
        },
        "daily": [],
        "by_task": [],
        "by_category": [],
        "recent": [],
    }


def _xp_event(
    stat_id: str,
    delta: int,
    *,
    uid: str = "x",
    source_task_id: str | None = None,
    source_session_id: str | None = None,
    occurred_at: datetime | None = None,
    idempotency_key: str = "k",
) -> XpEventOut:
    kind = XpEventKind.GAIN if delta >= 0 else XpEventKind.LOSS
    return XpEventOut(
        uid=uid,
        stat_id=stat_id,
        delta=delta,
        kind=kind,
        source_task_id=source_task_id,
        source_session_id=source_session_id,
        reason="",
        occurred_at=occurred_at or datetime(2026, 1, 19, 17, 42, tzinfo=timezone.utc),
        idempotency_key=idempotency_key,
    )


# ---------------------------------------------------------------------------
# Pure-function tests (no HTTP, no build_overview)
# ---------------------------------------------------------------------------


def test_xp_signed_zero_is_positive_zero():
    """A stat that gained and lost equal XP renders as ``+0`` (zero is
    framed as 'no net change', not 'negative')."""
    assert xp_signed(0) == "+0"


def test_xp_signed_positive_uses_plus():
    assert xp_signed(30) == "+30"
    assert xp_signed(1) == "+1"


def test_xp_signed_negative_uses_unicode_minus():
    """Negative values use the proper minus glyph (U+2212) so the
    output reads ``−5`` rather than ``-5`` \u2014 matches the rest of
    the CLI's signed-number convention."""
    out = xp_signed(-5)
    assert out == "\u22125"
    # Defensive: confirm it's not the ASCII hyphen-minus.
    assert "-" not in out


def test_xp_event_noun_all_tasks():
    assert _xp_event_noun(1, 0, 1) == "task"
    assert _xp_event_noun(3, 0, 3) == "tasks"


def test_xp_event_noun_all_sessions():
    assert _xp_event_noun(0, 1, 1) == "session"
    assert _xp_event_noun(0, 5, 5) == "sessions"


def test_xp_event_noun_mixed_falls_back_to_events():
    """The renderer picks the dominant source when one clearly wins
    (e.g. 2 task events + 1 session event -> 'tasks', because most
    events came from tasks). It falls back to 'events' only when
    task and session counts are equal -- there's no compelling reason
    to prefer one source over another when they're tied."""
    # Tie -> 'events'. Two reasons drive this: (a) the user can't tell
    # which source dominated, and (b) the rendering avoids implying
    # causation that isn't there.
    assert _xp_event_noun(2, 2, 4) == "events"
    # All-reason events (no task or session attribution) -> 'events'.
    assert _xp_event_noun(0, 0, 0) == "events"
    assert _xp_event_noun(0, 0, 1) == "event"
    # When one source clearly wins (strict majority), it wins.
    assert _xp_event_noun(2, 1, 3) == "tasks"
    assert _xp_event_noun(1, 0, 1) == "task"  # single task still wins


def test_aggregate_xp_by_stat_sums_gains_and_losses():
    """The aggregator sums positive deltas into ``gained`` and negative
    deltas into ``lost``. Net = gained + lost (signed)."""
    events = [
        _xp_event("discipline", 10, source_task_id="t-1"),
        _xp_event("discipline", 20, source_task_id="t-2"),
        _xp_event("discipline", -5, source_session_id="l-1"),
        _xp_event("vitality", 12, source_session_id="l-2"),
    ]
    agg = aggregate_xp_by_stat(events, STATS_CONFIG)

    assert agg["discipline"]["gained"] == 30
    assert agg["discipline"]["lost"] == -5
    assert agg["discipline"]["events"] == 3
    assert agg["discipline"]["task_events"] == 2
    assert agg["discipline"]["session_events"] == 1
    assert agg["vitality"]["gained"] == 12
    assert agg["vitality"]["events"] == 1
    # Stats with no events still get a zeroed bucket so the renderer
    # doesn't have to handle missing keys.
    assert agg["courage"] == {
        "gained": 0, "lost": 0, "events": 0,
        "task_events": 0, "session_events": 0,
    }


def test_aggregate_xp_by_stat_handles_unknown_stat():
    """An event for a stat not in the config (defensive against
    config drift) is still aggregated \u2014 dropped silently would
    lose data."""
    events = [_xp_event("brand-new-stat", 10, source_task_id="t-1")]
    agg = aggregate_xp_by_stat(events, STATS_CONFIG)
    assert agg["brand-new-stat"]["gained"] == 10


def test_render_xp_block_list_all_five_in_config_order():
    """Stats appear in config order, regardless of event frequency.
    Stats with no events render as ``+0`` so the user can see 'no
    movement' rather than missing data."""
    agg = aggregate_xp_by_stat([], STATS_CONFIG)
    block = render_xp_block(
        period_label="Week of 2026-01-13 \u2192 2026-01-19",
        stats_config=STATS_CONFIG,
        by_stat=agg,
    )
    # Every stat appears as its own bullet.
    for s in STATS_CONFIG:
        assert f"- {s.id}: +0" in block
    # Config order is preserved: courage \u2192 discipline \u2192 \u2026
    lines = [ln for ln in block.split("\n") if ln.startswith("- ")]
    assert [ln.split(":", 1)[0].lstrip("- ") for ln in lines] == [
        s.id for s in STATS_CONFIG
    ]


def test_render_xp_block_renders_gains_with_task_noun():
    """All-task events \u2192 noun 'tasks' (plural for >1)."""
    agg = aggregate_xp_by_stat(
        [
            _xp_event("discipline", 10, source_task_id="t-1"),
            _xp_event("discipline", 20, source_task_id="t-2"),
            _xp_event("discipline", 0, source_task_id="t-3"),
        ],
        STATS_CONFIG,
    )
    block = render_xp_block(
        period_label="Week of 2026-01-13 \u2192 2026-01-19",
        stats_config=STATS_CONFIG,
        by_stat=agg,
    )
    # net = 10 + 20 + 0 = 30. loss = 0. events = 3. noun = "tasks".
    assert "- discipline: +30 (\u22120 loss, 3 tasks)" in block


def test_render_xp_block_renders_mixed_loss_for_one_stat():
    """A stat with both gains and losses: net reflects the difference
    and the loss total is shown as the absolute magnitude."""
    agg = aggregate_xp_by_stat(
        [
            _xp_event("discipline", 30, source_task_id="t-1"),
            _xp_event("discipline", -5, source_task_id="t-2"),
        ],
        STATS_CONFIG,
    )
    block = render_xp_block(
        period_label="Week of 2026-01-13 \u2192 2026-01-19",
        stats_config=STATS_CONFIG,
        by_stat=agg,
    )
    # net = 30 + (-5) = 25. loss = 5.
    assert "- discipline: +25 (\u22125 loss, 2 tasks)" in block


def test_render_xp_block_renders_negative_net_for_loss_only_stat():
    """A stat with only losses renders with a leading ``\u2212`` on
    the net (not the loss count)."""
    agg = aggregate_xp_by_stat(
        [_xp_event("discipline", -10, source_task_id="t-1")],
        STATS_CONFIG,
    )
    block = render_xp_block(
        period_label="Week of 2026-01-13 \u2192 2026-01-19",
        stats_config=STATS_CONFIG,
        by_stat=agg,
    )
    # net = -10. loss = 10 (absolute).
    assert "- discipline: \u221210 (\u221210 loss, 1 task)" in block


def test_render_xp_block_note_path():
    """When ``note`` is supplied, the body is replaced with a single
    italic line \u2014 used when ``list_xp_events`` failed but the game
    layer is enabled. The renderer just prepends ``_``; the caller is
    responsible for the 'XP unavailable for this run: ...' prefix
    (matches the convention used elsewhere in the overview)."""
    block = render_xp_block(
        period_label="Week of 2026-01-13 \u2192 2026-01-19",
        stats_config=STATS_CONFIG,
        by_stat={},
        note="XP unavailable for this run: HTTP 503: service unavailable",
    )
    assert "_XP unavailable for this run: HTTP 503: service unavailable" in block
    # No stat bullets render in the note path.
    assert "- courage:" not in block


# ---------------------------------------------------------------------------
# Integration tests (go through build_overview with a mock router)
# ---------------------------------------------------------------------------


def test_overview_emits_xp_block_when_events_present(client, router, monkeypatch):
    """``overview --period week`` emits a ``<XP>`` block when the game
    layer is enabled and there are XP events in the window. The block
    sits between ``<STATISTICS>`` and ``<COMPLETED_IN_PERIOD>``."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})
        router.add_json("GET", "/productivity/statistics", _statistics_payload())
        router.add_json(
            "GET", "/game/character",
            {"progress": [s.model_dump(mode="json") for s in STATS_CONFIG]},
        )
        router.add_json(
            "GET", "/game/character/xp-events",
            {
                "items": [
                    _xp_event("discipline", 10, uid="x-1", source_task_id="t-1").model_dump(mode="json"),
                    _xp_event("discipline", 20, uid="x-2", source_task_id="t-2").model_dump(mode="json"),
                ],
                "total": 2, "offset": 0, "limit": 500,
            },
        )

        result = build_overview(client, "week", today="2026-01-15")
        md = result.markdown

        # Block present, in the right position (between STATISTICS and COMPLETED_IN_PERIOD).
        assert "<XP period=" in md
        stats_pos = md.index("<STATISTICS")
        xp_pos = md.index("<XP")
        completed_pos = md.index("<COMPLETED_IN_PERIOD>")
        assert stats_pos < xp_pos < completed_pos, (
            f"Block order wrong: stats={stats_pos} xp={xp_pos} completed={completed_pos}"
        )
        # Per-stat line in the rendered block.
        assert "- discipline: +30 (\u22120 loss, 2 tasks)" in md
        # The unused stats still render with zero values.
        assert "- courage: +0" in md
    finally:
        reset_timezone_cache()


def test_overview_omits_xp_block_when_game_disabled(client, router, monkeypatch):
    """When ``GET /game/character`` returns 404 (or any error), the
    game layer is treated as disabled and the ``<XP>`` block is
    omitted entirely \u2014 no one-line note, no empty block."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})
        router.add_json("GET", "/productivity/statistics", _statistics_payload())
        # No /game/character handler \u2192 mock router returns 404 \u2192
        # list_stats() raises GenesisAPIError \u2192 game disabled.

        result = build_overview(client, "week", today="2026-01-15")
        md = result.markdown
        assert "<XP" not in md
        # stats_config on the result is empty.
        assert result.stats_config == []
        # xp_error is None (the disabled case isn't an error to surface).
        assert result.xp_error is None
    finally:
        reset_timezone_cache()


def test_overview_emits_xp_block_in_config_order(client, router, monkeypatch):
    """The five stats render in the order returned by ``list_stats()``,
    not by event frequency."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})
        router.add_json("GET", "/productivity/statistics", _statistics_payload())
        router.add_json(
            "GET", "/game/character",
            {"progress": [s.model_dump(mode="json") for s in STATS_CONFIG]},
        )
        # Only knowledge has events \u2014 but all 5 stats should appear
        # in the configured order, not just knowledge.
        router.add_json(
            "GET", "/game/character/xp-events",
            {
                "items": [
                    _xp_event("knowledge", 10, uid="x-1", source_task_id="t-1").model_dump(mode="json"),
                ],
                "total": 1, "offset": 0, "limit": 500,
            },
        )

        result = build_overview(client, "week", today="2026-01-15")
        md = result.markdown
        # Pull out the stat lines from the block.
        # Find the <XP> block, then iterate the bullet lines within it.
        block_start = md.index("<XP")
        block_end = md.index("</XP>", block_start) + len("</XP>")
        block = md[block_start:block_end]
        lines = [ln.strip() for ln in block.split("\n") if ln.startswith("- ")]
        ids_in_order = [ln.split(":", 1)[0].lstrip("- ") for ln in lines]
        assert ids_in_order == [s.id for s in STATS_CONFIG]
    finally:
        reset_timezone_cache()


def test_overview_renders_negative_net_in_xp_block(client, router, monkeypatch):
    """A stat with only losses renders as ``\u2212N`` in the net
    column \u2014 visible end-to-end through ``build_overview``."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})
        router.add_json("GET", "/productivity/statistics", _statistics_payload())
        router.add_json(
            "GET", "/game/character",
            {"progress": [s.model_dump(mode="json") for s in STATS_CONFIG]},
        )
        router.add_json(
            "GET", "/game/character/xp-events",
            {
                "items": [
                    _xp_event("discipline", -10, uid="x-1", source_task_id="t-1").model_dump(mode="json"),
                    _xp_event("discipline", -5, uid="x-2", source_session_id="l-1").model_dump(mode="json"),
                ],
                "total": 2, "offset": 0, "limit": 500,
            },
        )

        result = build_overview(client, "week", today="2026-01-15")
        md = result.markdown
        # Net = -15. Loss = 15. The line uses U+2212 for both numbers.
        assert "- discipline: \u221215 (\u221215 loss, 2 events)" in md
    finally:
        reset_timezone_cache()


def test_overview_survives_xp_events_failure(client, router, monkeypatch):
    """If ``list_xp_events`` raises but ``list_stats`` succeeded, the
    overview still renders \u2014 the ``<XP>`` block is present with a
    one-line note instead of the per-stat table. The rest of the
    overview is unchanged."""
    from my_extensions.genesis.api.client import GenesisAPIError
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})
        router.add_json("GET", "/productivity/statistics", _statistics_payload())
        # ``list_stats`` succeeds (game layer is enabled) ...
        router.add_json(
            "GET", "/game/character",
            {"progress": [s.model_dump(mode="json") for s in STATS_CONFIG]},
        )
        # ... but ``list_xp_events`` fails (e.g. transient 503).
        router.add_error(
            "GET", "/game/character/xp-events",
            503, {"detail": "service unavailable"},
        )

        result = build_overview(client, "week", today="2026-01-15")
        md = result.markdown
        # Overview rendered (no exception bubbled out).
        assert "# Status overview" in md
        # The block is present (game layer enabled), but the body is
        # the failure note rather than the per-stat table.
        assert "<XP period=" in md
        assert "_XP unavailable for this run:" in md
        assert "503" in md
        # No per-stat bullet lines.
        assert "- discipline:" not in md
        # ``xp_error`` carries the message for the JSON surface.
        assert result.xp_error is not None
        assert "503" in result.xp_error
        # stats_config is still populated (game is enabled).
        assert len(result.stats_config) == 5
    finally:
        reset_timezone_cache()


def test_overview_xp_block_uses_window_dates(client, router, monkeypatch):
    """``list_xp_events`` is called with ``since``/``until`` derived
    from the window's start/end dates \u2014 the agent shouldn't be
    passing those manually. The wire format is UTC ISO with ``Z``."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})
        router.add_json("GET", "/productivity/statistics", _statistics_payload())
        router.add_json(
            "GET", "/game/character",
            {"progress": [s.model_dump(mode="json") for s in STATS_CONFIG]},
        )
        router.add_json(
            "GET", "/game/character/xp-events",
            {"items": [], "total": 0, "offset": 0, "limit": 500},
        )

        # Monday Jan 12 \u2192 Sunday Jan 18, 2026 is the week window.
        build_overview(client, "week", today="2026-01-15")
        xp_calls = [c for c in router.calls if "/game/character/xp-events" in str(c.url)]
        assert len(xp_calls) == 1
        url = str(xp_calls[0].url)
        # since is start-of-day on the first day, until is end-of-day on the last day.
        assert "since=2026-01-12T00" in url
        assert "until=2026-01-18T23" in url
        assert "Z" in url
    finally:
        reset_timezone_cache()


def test_stat_config_out_accepts_wire_shape_with_stat_id_and_extras():
    """Regression: the backend returns stats as ``{"stat_id": ...,
    "xp_to_next": ..., ...}`` (not ``{"id": ...}``). The model must
    accept that shape and silently drop fields we don't model. The
    Python access stays ``stat.id`` via the ``populate_by_name``
    alias so callers don't change when the wire shape changes."""
    from my_extensions.genesis.models import StatConfigOut

    # Wire shape (current): ``stat_id`` + extras the backend sends.
    m = StatConfigOut.model_validate({
        "stat_id": "courage", "xp": 5, "xp_to_next": 30,
        "description": "long descriptive text",
    })
    assert m.id == "courage"
    assert m.label is None  # not on the wire

    # Legacy / Python-side construction by field name still works.
    m2 = StatConfigOut(id="discipline", label="Discipline")
    assert m2.id == "discipline"
    assert m2.label == "Discipline"

    # Unknown fields are silently ignored (no validation error).
    m3 = StatConfigOut.model_validate({
        "stat_id": "vitality", "xp": 100, "xp_to_next": 11,
        "level": 3, "tier": "bronze",
    })
    assert m3.id == "vitality"


def test_overview_json_includes_xp_fields(client, router, monkeypatch):
    """The ``--json`` surface on ``overview`` includes the new
    ``stats_config``, ``xp_by_stat``, and ``xp_error`` fields."""
    from my_extensions.genesis.dates import reset_timezone_cache

    monkeypatch.setenv("GENESIS_TIMEZONE", "UTC")
    reset_timezone_cache()
    try:
        router.add_json("GET", "/productivity/journals", {"items": [], "total": 0, "offset": 0, "limit": 30})
        router.add_json("GET", "/productivity/tasks", {"items": [], "total": 0, "offset": 0, "limit": 50})
        router.add_json("GET", "/productivity/statistics", _statistics_payload())
        router.add_json(
            "GET", "/game/character",
            {"progress": [s.model_dump(mode="json") for s in STATS_CONFIG]},
        )
        router.add_json(
            "GET", "/game/character/xp-events",
            {
                "items": [
                    _xp_event("discipline", 10, uid="x-1", source_task_id="t-1").model_dump(mode="json"),
                ],
                "total": 1, "offset": 0, "limit": 500,
            },
        )

        result = build_overview(client, "week", today="2026-01-15")
        # Spot-check the JSON-shaped fields on the result.
        assert len(result.stats_config) == 5
        assert result.stats_config[0].id == "courage"
        assert result.xp_by_stat["discipline"]["gained"] == 10
        assert result.xp_error is None
    finally:
        reset_timezone_cache()