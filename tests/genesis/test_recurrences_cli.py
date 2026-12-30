"""Tests for the ``genesis recurrences ...`` sub-app."""

from __future__ import annotations

import json
from datetime import date
from unittest.mock import patch

from typer.testing import CliRunner

from my_extensions.genesis.api.client import GenesisAPIError, GenesisClient
from my_extensions.genesis.cli import app as genesis_app
from my_extensions.genesis.models import (
    CancelSeriesOut,
    RecurrenceSeriesListOut,
    RecurrenceSeriesOut,
    RecurrenceSeriesSummaryOut,
    RecurrenceSeriesUpdateOut,
)


runner = CliRunner()


def _summary(
    uid: str = "r-abc",
    *,
    title: str = "Pay rent",
    status: str = "Active",
) -> RecurrenceSeriesSummaryOut:
    return RecurrenceSeriesSummaryOut(
        uid=uid,
        title=title,
        project_id="p-1",
        frequency="monthly",
        interval=1,
        anchor="assigned_date",
        start_date=date(2026, 11, 21),
        end_date=None,
        materialized_future_count=4,
        active=status == "Active",
        stop_reason="cancelled" if status == "Cancelled" else None,
        status=status,
        current_task_uid="t-current",
        current_occurrence_date=date(2026, 11, 21),
        next_occurrence_date=date(2026, 12, 21),
        open_occurrence_count=5,
        history_count=2,
    )


def _series(uid: str = "r-abc") -> RecurrenceSeriesOut:
    return RecurrenceSeriesOut(
        uid=uid,
        frequency="monthly",
        interval=1,
        anchor="assigned_date",
        start_date=date(2026, 11, 21),
        end_date=None,
        materialized_future_count=4,
        active=True,
        stop_reason=None,
        current_task_uid="t-current",
        next_occurrence_date=date(2026, 12, 21),
        future_occurrences=[
            {
                "uid": "t-future-1",
                "index": 1,
                "occurrence_date": "2026-12-21",
            },
            {
                "uid": "t-future-2",
                "index": 2,
                "occurrence_date": "2027-01-21",
            },
        ],
        template={
            "title": "Pay rent",
            "description": "Monthly rent",
            "project_id": "p-1",
            "priority": 2,
            "scheduled_duration": 30,
            "deadline_local_time": None,
            "scheduled_local_time": None,
            "assigned_offset_days": 0,
            "deadline_offset_days": None,
            "scheduled_offset_days": None,
        },
    )


def _update_result() -> RecurrenceSeriesUpdateOut:
    return RecurrenceSeriesUpdateOut(
        series_uid="r-abc",
        active=True,
        end_date=None,
        materialized_future_count=4,
        current_task_uid="t-current",
        next_occurrence_date=date(2027, 1, 21),
        updated_task_uids=["t-current", "t-future-1"],
        created_task_uids=["t-future-4"],
        canceled_task_uids=[],
    )


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


def test_recurrences_list_shows_active_and_finished_by_default():
    summaries = [
        _summary("r-active", status="Active"),
        _summary("r-finished", status="Finished"),
        _summary("r-cancelled", status="Cancelled"),
        _summary("r-inactive", status="Inactive"),
    ]
    with patch.object(
        GenesisClient,
        "list_recurrence_series",
        return_value=RecurrenceSeriesListOut(items=summaries, total=4),
    ):
        result = runner.invoke(genesis_app, ["recurrences", "list"])
    assert result.exit_code == 0, result.output
    assert "r-active" in result.output
    assert "r-finished" in result.output
    assert "r-cancelled" not in result.output
    assert "r-inactive" not in result.output


def test_recurrences_list_line_contains_the_series_summary_fields():
    with patch.object(
        GenesisClient,
        "list_recurrence_series",
        return_value=RecurrenceSeriesListOut(
            items=[_summary()], total=1
        ),
    ):
        result = runner.invoke(genesis_app, ["recurrences", "list"])
    assert result.exit_code == 0, result.output
    line = result.output.strip()
    assert "[Series ID: r-abc]" in line
    assert "**Active**" in line
    assert "monthly/1" in line
    assert "anchor assigned_date" in line
    assert "horizon 4" in line
    assert "current t-current" in line
    assert "next 2026-12-21" in line
    assert "open 5" in line
    assert "history 2" in line


def test_recurrences_list_all_includes_cancelled_and_inactive():
    summaries = [
        _summary("r-active", status="Active"),
        _summary("r-cancelled", status="Cancelled"),
        _summary("r-inactive", status="Inactive"),
    ]
    with patch.object(
        GenesisClient,
        "list_recurrence_series",
        return_value=RecurrenceSeriesListOut(items=summaries, total=3),
    ):
        result = runner.invoke(genesis_app, ["recurrences", "list", "--all"])
    assert result.exit_code == 0, result.output
    assert "r-active" in result.output
    assert "r-cancelled" in result.output
    assert "r-inactive" in result.output


def test_recurrences_list_json_is_machine_readable():
    with patch.object(
        GenesisClient,
        "list_recurrence_series",
        return_value=RecurrenceSeriesListOut(items=[_summary()], total=1),
    ):
        result = runner.invoke(genesis_app, ["recurrences", "list", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["total"] == 1
    assert payload["items"][0]["uid"] == "r-abc"
    assert payload["items"][0]["frequency"] == "monthly"


def test_recurrences_list_empty_is_explicit():
    with patch.object(
        GenesisClient,
        "list_recurrence_series",
        return_value=RecurrenceSeriesListOut(items=[], total=0),
    ):
        result = runner.invoke(genesis_app, ["recurrences", "list"])
    assert result.exit_code == 0, result.output
    assert "No recurrence series found." in result.output


def test_recurrences_list_old_server_is_explained():
    with patch.object(
        GenesisClient,
        "list_recurrence_series",
        side_effect=GenesisAPIError(404, {"detail": "Not Found"}, "failed"),
    ):
        result = runner.invoke(genesis_app, ["recurrences", "list"])
    assert result.exit_code == 1
    assert "ADR-033" in result.output
    assert "does not expose the recurrence endpoints" in result.output


# ---------------------------------------------------------------------------
# read
# ---------------------------------------------------------------------------


def test_recurrences_read_renders_the_inspection_state():
    with patch.object(
        GenesisClient, "read_recurrence_series", return_value=_series()
    ):
        result = runner.invoke(genesis_app, ["recurrences", "read", "r-abc"])
    assert result.exit_code == 0, result.output
    assert "# Series r-abc: Pay rent" in result.output
    assert "**rule:** monthly every 1 (anchor assigned_date)" in result.output
    assert "**status:** active" in result.output
    assert "**start date:** 2026-11-21" in result.output
    assert "**end date:** — (open-ended)" in result.output
    assert "**horizon:** 4 future occurrences materialized" in result.output
    assert "**current occurrence:** t-current" in result.output
    assert "**next occurrence:** 2026-12-21" in result.output
    assert "## Template" in result.output
    assert "**title:** Pay rent" in result.output
    assert "## Future occurrences" in result.output
    assert "- [1] t-future-1 — 2026-12-21" in result.output


def test_recurrences_read_not_found_is_clean():
    with patch.object(
        GenesisClient, "read_recurrence_series", return_value=None
    ):
        result = runner.invoke(genesis_app, ["recurrences", "read", "r-x"])
    assert result.exit_code == 1
    assert "Recurrence series r-x not found." in result.output


def test_recurrences_read_json_returns_the_payload():
    with patch.object(
        GenesisClient, "read_recurrence_series", return_value=_series()
    ):
        result = runner.invoke(genesis_app, ["recurrences", "read", "r-abc", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["uid"] == "r-abc"
    assert payload["template"]["title"] == "Pay rent"
    assert len(payload["future_occurrences"]) == 2


# ---------------------------------------------------------------------------
# update
# ---------------------------------------------------------------------------


def test_recurrences_update_maps_each_flag_to_one_wire_key():
    calls = []

    def _fake(self, series_uid, body):
        calls.append((series_uid, body))
        return _update_result()

    with patch.object(GenesisClient, "update_recurrence_series", _fake):
        result = runner.invoke(
            genesis_app,
            [
                "recurrences", "update", "r-abc",
                "--recurrence-frequency", "weekly",
                "--recurrence-interval", "2",
                "--recurrence-anchor", "scheduled_start",
                "--start-date", "2026-12-01",
                "--recurrence-end-date", "2027-12-01",
                "--title", "Pay rent on time",
                "--description", "Paid by the first",
                "--project-id", "p-2",
                "--priority", "4",
                "--duration-minutes", "45",
                "--recurrence-count", "6",
            ],
        )
    assert result.exit_code == 0, result.output
    assert len(calls) == 1
    series_uid, body = calls[0]
    assert series_uid == "r-abc"
    payload = body.model_dump(mode="json", exclude_unset=True)
    assert payload == {
        "frequency": "weekly",
        "interval": 2,
        "anchor": "scheduled_start",
        "start_date": "2026-12-01",
        "end_date": "2027-12-01",
        "title": "Pay rent on time",
        "description": "Paid by the first",
        "project_id": "p-2",
        "priority": 4,
        "duration_minutes": 45,
        "materialized_future_count": 6,
    }


def test_recurrences_update_clear_end_date_sends_an_explicit_null():
    calls = []

    def _fake(self, series_uid, body):
        calls.append(body)
        return _update_result()

    with patch.object(GenesisClient, "update_recurrence_series", _fake):
        result = runner.invoke(
            genesis_app,
            ["recurrences", "update", "r-abc", "--clear-end-date"],
        )
    assert result.exit_code == 0, result.output
    payload = calls[0].model_dump(mode="json", exclude_unset=True)
    # A deliberate clear is an explicit null on the field.
    assert payload == {"end_date": None}
    assert "clear_end_date" not in payload


def test_recurrences_update_without_end_date_never_clears_it():
    calls = []

    def _fake(self, series_uid, body):
        calls.append(body)
        return _update_result()

    with patch.object(GenesisClient, "update_recurrence_series", _fake):
        result = runner.invoke(
            genesis_app,
            ["recurrences", "update", "r-abc", "--recurrence-interval", "3"],
        )
    assert result.exit_code == 0, result.output
    payload = calls[0].model_dump(mode="json", exclude_unset=True)
    assert payload == {"interval": 3}
    assert "end_date" not in payload
    assert "clear_end_date" not in payload


def test_recurrences_update_end_date_and_clear_are_mutually_exclusive():
    with patch.object(GenesisClient, "update_recurrence_series") as update:
        result = runner.invoke(
            genesis_app,
            [
                "recurrences", "update", "r-abc",
                "--recurrence-end-date", "2027-01-01",
                "--clear-end-date",
            ],
        )
    assert result.exit_code == 1
    assert "not both" in result.output
    update.assert_not_called()


def test_recurrences_update_reports_created_updated_and_canceled_uids():
    with patch.object(
        GenesisClient, "update_recurrence_series", return_value=_update_result()
    ):
        result = runner.invoke(
            genesis_app,
            ["recurrences", "update", "r-abc", "--recurrence-interval", "2"],
        )
    assert result.exit_code == 0, result.output
    assert "Updated series r-abc." in result.output
    assert "created:  t-future-4" in result.output
    assert "updated:  t-current, t-future-1" in result.output
    assert "canceled: (none)" in result.output
    assert "horizon 4" in result.output


def test_recurrences_update_on_cancelled_series_is_final():
    with patch.object(
        GenesisClient,
        "update_recurrence_series",
        side_effect=GenesisAPIError(
            409,
            {"detail": "Recurrence series is cancelled and cannot be changed"},
            "failed",
        ),
    ):
        result = runner.invoke(
            genesis_app,
            ["recurrences", "update", "r-abc", "--recurrence-interval", "2"],
        )
    assert result.exit_code == 1
    assert "cancelled series is final" in result.output
    assert "create a new series" in result.output


def test_recurrences_update_422_surfaces_the_server_detail():
    with patch.object(
        GenesisClient,
        "update_recurrence_series",
        side_effect=GenesisAPIError(
            422, {"detail": "end_date must not precede start_date"}, "failed"
        ),
    ):
        result = runner.invoke(
            genesis_app,
            [
                "recurrences", "update", "r-abc",
                "--start-date", "2026-12-01",
                "--recurrence-end-date", "2026-11-01",
            ],
        )
    assert result.exit_code == 1
    assert "end_date must not precede start_date" in result.output


def test_recurrences_update_count_alias_is_accepted():
    calls = []

    def _fake(self, series_uid, body):
        calls.append(body)
        return _update_result()

    with patch.object(GenesisClient, "update_recurrence_series", _fake):
        result = runner.invoke(
            genesis_app,
            [
                "recurrences", "update", "r-abc",
                "--materialized-future-count", "8",
            ],
        )
    assert result.exit_code == 0, result.output
    payload = calls[0].model_dump(mode="json", exclude_unset=True)
    assert payload == {"materialized_future_count": 8}


# ---------------------------------------------------------------------------
# cancel
# ---------------------------------------------------------------------------


def test_recurrences_cancel_reports_canceled_uids_and_state():
    result_model = CancelSeriesOut(
        series_uid="r-abc",
        canceled_uids=["t-future-1", "t-future-2"],
        active=False,
    )
    with patch.object(
        GenesisClient, "cancel_recurrence_series", return_value=result_model
    ):
        result = runner.invoke(genesis_app, ["recurrences", "cancel", "r-abc"])
    assert result.exit_code == 0, result.output
    assert "Cancelled series r-abc." in result.output
    assert "canceled: t-future-1, t-future-2" in result.output
    assert "state: inactive (stop reason: cancelled)" in result.output


def test_recurrences_cancel_is_idempotent():
    calls = []

    def _fake(self, series_uid):
        calls.append(series_uid)
        return CancelSeriesOut(
            series_uid=series_uid,
            canceled_uids=[],
            active=False,
        )

    with patch.object(GenesisClient, "cancel_recurrence_series", _fake):
        first = runner.invoke(genesis_app, ["recurrences", "cancel", "r-abc"])
        second = runner.invoke(genesis_app, ["recurrences", "cancel", "r-abc"])
    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert calls == ["r-abc", "r-abc"]
    assert "canceled: (none)" in second.output
