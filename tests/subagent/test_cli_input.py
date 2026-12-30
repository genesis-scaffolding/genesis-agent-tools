"""CLI-level tests for the subagent's file-backed text flags.

``subagent spawn --prompt-file`` and ``subagent resume --message-file``
let a long prompt travel through a file (or stdin) instead of a shell
argument. These tests pin the flag plumbing: the file reaches pi
verbatim, and the mutually exclusive pairs are rejected.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from my_extensions.subagent import cli as c
from my_extensions.subagent import jobs as j
from my_extensions.subagent import spawn as s

from .helpers import write_fake_pi


@pytest.fixture(autouse=True)
def fake_store_home(tmp_path, monkeypatch):
    """Point STORE_ROOT at a temp dir for all tests."""
    fake_root = tmp_path / "subagent-jobs"
    monkeypatch.setattr(j, "STORE_ROOT", fake_root)
    return fake_root


runner = CliRunner()


# Records the prompt pi was handed, so a test can assert the file
# contents reached the subagent verbatim. The prompt is argv[2]
# (``pi -p <prompt> --mode json``).
_PRELUDE = "printf '%s' \"$2\" > \"$SUBAGENT_TEST_PROMPT\"\n"


@pytest.fixture
def fake_pi(tmp_path, monkeypatch):
    """A fake ``pi`` on PATH that records the prompt it was given."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    path = write_fake_pi(
        bin_dir / "pi", text="done", preamble=_PRELUDE
    )
    monkeypatch.setattr(s, "pi_which", lambda: str(path))
    monkeypatch.setenv(
        "SUBAGENT_TEST_PROMPT", str(tmp_path / "prompt.txt")
    )
    return path


# ---------------------------------------------------------------------------
# spawn --prompt-file
# ---------------------------------------------------------------------------


def test_spawn_accepts_a_prompt_file(fake_pi, tmp_path):
    """``--prompt-file`` hands pi the file's contents verbatim."""
    src = tmp_path / "prompt.md"
    src.write_text("do the thing\nwith details", encoding="utf-8")
    result = runner.invoke(
        c.app, ["spawn", "--prompt-file", str(src)], catch_exceptions=False
    )
    assert result.exit_code == 0, result.output
    recorded = (tmp_path / "prompt.txt").read_text(encoding="utf-8")
    assert recorded == "do the thing\nwith details"


def test_spawn_accepts_stdin_via_dash(fake_pi, tmp_path):
    result = runner.invoke(
        c.app, ["spawn", "--prompt-file", "-"], input="piped prompt"
    )
    assert result.exit_code == 0, result.output
    recorded = (tmp_path / "prompt.txt").read_text(encoding="utf-8")
    assert recorded == "piped prompt"


def test_spawn_rejects_both_prompt_sources(fake_pi, tmp_path):
    src = tmp_path / "prompt.md"
    src.write_text("from a file", encoding="utf-8")
    result = runner.invoke(
        c.app, ["spawn", "--prompt", "inline", "--prompt-file", str(src)]
    )
    assert result.exit_code == 1
    assert "not both" in result.output


def test_spawn_rejects_prompt_file_with_prompts(fake_pi, tmp_path):
    src = tmp_path / "prompt.md"
    src.write_text("from a file", encoding="utf-8")
    batch = tmp_path / "batch.json"
    batch.write_text(json.dumps(["one"]), encoding="utf-8")
    result = runner.invoke(
        c.app,
        ["spawn", "--prompt-file", str(src), "--prompts", str(batch)],
    )
    assert result.exit_code == 1
    assert "not both" in result.output


def test_spawn_requires_a_prompt_source(fake_pi):
    result = runner.invoke(c.app, ["spawn"])
    assert result.exit_code == 1
    assert "--prompt" in result.output


def test_spawn_reports_an_unreadable_prompt_file(fake_pi, tmp_path):
    result = runner.invoke(
        c.app, ["spawn", "--prompt-file", str(tmp_path / "nope.md")]
    )
    assert result.exit_code == 1
    assert "--prompt-file" in result.output


# ---------------------------------------------------------------------------
# resume --message-file
# ---------------------------------------------------------------------------


def _finished_job(cwd: Path, job_id: str = "s-orig01") -> j.Job:
    job = j.Job(
        id=job_id,
        prompt="the original work",
        cwd=str(cwd),
        status=j.JobStatus("ok"),
    )
    job.exit_code = 0
    job.exit_recorded = True
    j.patch_job(job)
    return job


def test_resume_accepts_a_message_file(fake_pi, tmp_path):
    """``--message-file`` hands pi the file's contents verbatim."""
    workdir = tmp_path / "proj"
    workdir.mkdir()
    _finished_job(workdir)

    src = tmp_path / "message.md"
    src.write_text("keep going", encoding="utf-8")
    result = runner.invoke(
        c.app, ["resume", "s-orig01", "--message-file", str(src)]
    )
    assert result.exit_code == 0, result.output
    recorded = (tmp_path / "prompt.txt").read_text(encoding="utf-8")
    assert recorded == "keep going"


def test_resume_rejects_both_message_sources(fake_pi, tmp_path):
    workdir = tmp_path / "proj"
    workdir.mkdir()
    _finished_job(workdir)
    src = tmp_path / "message.md"
    src.write_text("keep going", encoding="utf-8")
    result = runner.invoke(
        c.app,
        ["resume", "s-orig01", "--message", "inline", "--message-file", str(src)],
    )
    assert result.exit_code == 1
    assert "Exactly one of --message or --message-file" in result.output


def test_resume_requires_a_message_source(fake_pi, tmp_path):
    workdir = tmp_path / "proj"
    workdir.mkdir()
    _finished_job(workdir)
    result = runner.invoke(c.app, ["resume", "s-orig01"])
    assert result.exit_code == 1
    assert "Exactly one of --message or --message-file" in result.output


def test_spawn_reports_file_errors_with_the_subagent_prefix(fake_pi, tmp_path):
    """The shared resolver must not change the CLI's error format: the
    ``[subagent] error:`` prefix stays on every file-input failure."""
    result = runner.invoke(
        c.app, ["spawn", "--prompt-file", str(tmp_path / "nope.md")]
    )
    assert result.exit_code == 1
    assert "[subagent] error:" in result.output
    assert "--prompt-file" in result.output
