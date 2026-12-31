"""CLI-level tests for the pisess commands."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from my_extensions.pisess.cli import app


runner = CliRunner()


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------


def test_list_without_sessions_for_the_cwd_is_a_one_liner(session_root):
    result = runner.invoke(app, ["list", "--cwd", "/tmp/no-such-workspace"])
    assert result.exit_code == 0
    assert "No pi sessions for /tmp/no-such-workspace." in result.output


def test_list_without_sessions_for_the_cwd_emits_an_empty_json_list(session_root):
    result = runner.invoke(app, ["list", "--cwd", "/tmp/no-such-workspace", "--json"])
    assert result.exit_code == 0
    assert json.loads(result.output) == []


def test_list_shows_one_row_per_session(installed, workspace):
    result = runner.invoke(app, ["list", "--cwd", str(workspace)])
    assert result.exit_code == 0, result.output
    assert "s-basic01" in result.output
    assert "s-multi01" in result.output
    assert "s-edit001" in result.output
    assert "msgs" in result.output
    # Newest session first.
    assert result.output.index("s-edit001") < result.output.index("s-multi01")
    assert result.output.index("s-multi01") < result.output.index("s-basic01")
    # House footer.
    assert "_Showing 3 of 3 total (" in result.output


def test_list_json_shape(installed, workspace):
    result = runner.invoke(app, ["list", "--cwd", str(workspace), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert isinstance(data, list)
    assert len(data) == 3
    first = data[0]
    assert set(first) == {"id", "start", "cwd", "messages", "first_user_text"}
    assert first["id"] == "s-edit001"
    assert first["cwd"] == str(workspace)
    assert isinstance(first["messages"], int)
    assert first["first_user_text"] == "keep this one"


def test_list_since_filters_on_the_session_start_date(installed, workspace):
    result = runner.invoke(app, ["list", "--cwd", str(workspace), "--since", "2026-10-24", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert {row["id"] for row in data} == {"s-multi01", "s-edit001"}


def test_list_since_rejects_a_bad_date(installed, workspace):
    result = runner.invoke(app, ["list", "--cwd", str(workspace), "--since", "23-10-2026"])
    assert result.exit_code == 1
    assert "Invalid --since date" in result.output


def test_list_limit_caps_the_rows(installed, workspace):
    result = runner.invoke(app, ["list", "--cwd", str(workspace), "--limit", "1"])
    assert result.exit_code == 0, result.output
    assert "s-edit001" in result.output
    assert "s-basic01" not in result.output
    assert "_Showing 1 of 3 total (" in result.output


# ---------------------------------------------------------------------------
# show
# ---------------------------------------------------------------------------


def test_show_renders_the_short_transcript(installed, workspace, monkeypatch):
    monkeypatch.chdir(str(workspace))
    result = runner.invoke(app, ["show", "s-basic01"])
    assert result.exit_code == 0, result.output
    assert "=== session s-basic01 (" in result.output
    assert "USER" in result.output
    assert "Add a pisess CLI subpackage." in result.output
    assert "[thinking]" not in result.output
    assert "[tool]" not in result.output


def test_show_full_renders_thinking_and_tools(installed, workspace, monkeypatch):
    monkeypatch.chdir(str(workspace))
    result = runner.invoke(app, ["show", "s-basic01", "--full"])
    assert result.exit_code == 0, result.output
    assert "[thinking]" in result.output
    assert "[tool] read(" in result.output
    assert "[toolResult read ok]" in result.output


def test_show_json_shape(installed, workspace, monkeypatch):
    monkeypatch.chdir(str(workspace))
    result = runner.invoke(app, ["show", "s-basic01", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert set(data) == {"id", "cwd", "start", "messages"}
    assert data["id"] == "s-basic01"
    assert data["cwd"] == str(workspace)
    roles = [m["role"] for m in data["messages"]]
    # The short form carries user and assistant text only.
    assert set(roles) == {"user", "assistant"}
    assert all(set(m) == {"role", "ts", "text"} for m in data["messages"])


def test_show_json_full_carries_block_types(installed, workspace, monkeypatch):
    monkeypatch.chdir(str(workspace))
    result = runner.invoke(app, ["show", "s-basic01", "--full", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    blocks = [b["type"] for m in data["messages"] for b in m.get("blocks", [])]
    assert "text" in blocks
    assert "thinking" in blocks
    assert "toolCall" in blocks


def test_show_since_filters_messages(installed, workspace, monkeypatch):
    monkeypatch.chdir(str(workspace))
    result = runner.invoke(app, ["show", "s-basic01", "--since", "2026-10-24", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["messages"] == []


def test_show_output_writes_the_transcript(installed, workspace, tmp_path, monkeypatch):
    monkeypatch.chdir(str(workspace))
    target = tmp_path / "dump.md"
    result = runner.invoke(app, ["show", "s-basic01", "--output", str(target)])
    assert result.exit_code == 0, result.output
    # stdout only confirms; the transcript goes to the file.
    assert "Add a pisess CLI subpackage." not in result.output
    assert f"Wrote 6 message(s) to {target}." in result.output
    written = target.read_text(encoding="utf-8")
    assert "=== session s-basic01 (" in written
    assert "USER" in written
    assert "Add a pisess CLI subpackage." in written


def test_show_accepts_a_file_path(installed, workspace, monkeypatch):
    monkeypatch.chdir(str(workspace))
    path = installed["basic"]
    result = runner.invoke(app, ["show", str(path)])
    assert result.exit_code == 0, result.output
    assert "=== session s-basic01 (" in result.output


def test_show_finds_a_session_from_another_cwd(installed, workspace, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["show", "s-basic01"])
    assert result.exit_code == 0, result.output
    assert "=== session s-basic01 (" in result.output
    assert "belongs to" in result.stderr


def test_show_unknown_session_fails(installed, workspace, monkeypatch):
    monkeypatch.chdir(str(workspace))
    result = runner.invoke(app, ["show", "s-nope"])
    assert result.exit_code == 1
    assert "No pi session 's-nope' found" in result.stderr


# ---------------------------------------------------------------------------
# find
# ---------------------------------------------------------------------------


def test_find_reports_matching_sessions(installed, workspace):
    result = runner.invoke(app, ["find", "pisess", "--cwd", str(workspace)])
    assert result.exit_code == 0, result.output
    assert "=== session s-basic01 (" in result.output
    assert "user:" in result.output
    assert "Add a pisess CLI subpackage." in result.output


def test_find_without_a_match_exits_zero(installed, workspace):
    result = runner.invoke(app, ["find", "no-such-text-anywhere", "--cwd", str(workspace)])
    assert result.exit_code == 0
    assert "No matches." in result.output


def test_find_json_shape(installed, workspace):
    result = runner.invoke(app, ["find", "pisess", "--cwd", str(workspace), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert isinstance(data, list)
    assert data
    entry = data[0]
    assert set(entry) == {"session_id", "hits"}
    hit = entry["hits"][0]
    assert set(hit) == {"role", "ts", "excerpt"}
    assert "pisess" in hit["excerpt"].lower()


def test_find_roles_restrict_the_search(installed, workspace):
    result = runner.invoke(app, ["find", "subpackage", "--cwd", str(workspace), "--roles", "assistant"])
    assert result.exit_code == 0, result.output
    assert "assistant:" in result.output
    assert "user:" not in result.output


def test_find_rejects_an_unknown_role(installed, workspace):
    result = runner.invoke(app, ["find", "pisess", "--cwd", str(workspace), "--roles", "system"])
    assert result.exit_code == 1
    assert "Unknown role" in result.stderr


def test_find_since_filters_sessions(installed, workspace):
    result = runner.invoke(app, ["find", "pisess", "--cwd", str(workspace), "--since", "2026-10-24"])
    assert result.exit_code == 0, result.output
    # The only session mentioning pisess started on the 23rd.
    assert "s-basic01" not in result.output
    assert "No matches." in result.output


def test_find_in_a_directory_without_sessions(installed, workspace):
    result = runner.invoke(app, ["find", "pisess", "--cwd", "/tmp/no-such-workspace"])
    assert result.exit_code == 0
    assert "No matches." in result.output
