"""Tests for ``subagent resume`` — dispatching against an EXISTING session.

A resume is a *light fork* of the normal dispatch: the same spawn
machinery, the same job records, the same classifier — only the session
addressing differs (``--session <id>`` instead of ``--session-id <id>``).

Covers:
  - Job.session_id round-trip + legacy resolution
  - argv uses --session (never --session-id) when resume=True
  - a live original job refuses to be resumed (two writers, one transcript)
  - a sync resume appends to the ORIGINAL session file, in the original cwd
  - a background resume produces a normal job record carrying session_id
  - --verify prepends the stale-context preamble (and only then)
  - status / result rendering shows the "resumed session of" hint
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from typer.testing import CliRunner

from my_extensions.subagent import cli as c
from my_extensions.subagent import jobs as j
from my_extensions.subagent import models as m
from my_extensions.subagent import render as r
from my_extensions.subagent import spawn as s

from .helpers import write_fake_pi


@pytest.fixture(autouse=True)
def fake_store_home(tmp_path, monkeypatch):
    """Point STORE_ROOT at a temp dir for all tests."""
    fake_root = tmp_path / "subagent-jobs"
    monkeypatch.setattr(j, "STORE_ROOT", fake_root)
    return fake_root


runner = CliRunner()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# Records the argv, the cwd and one appended line into the "session file",
# so a test can prove that the resume appended to the SAME file.
_PRELUDE = (
    'printf \'%s\\0\' "$@" > "$SUBAGENT_TEST_ARGV"\n'
    'pwd > "$SUBAGENT_TEST_CWD"\n'
    'printf \'%s\\n\' "$*" >> "$SUBAGENT_TEST_SESSION"\n'
)


def _make_original_job(cwd: Path, job_id: str = "s-orig01", status: str = "ok") -> j.Job:
    """Write a job record that looks like a finished run in ``cwd``."""
    job = j.Job(
        id=job_id,
        prompt="the original work",
        cwd=str(cwd),
        status=j.JobStatus(status),
    )
    job.exit_code = 0
    job.exit_recorded = True
    j.patch_job(job)
    return job


def _fake_pi(tmp_path: Path, *, text: str = "resumed answer", sleep_s: float | None = None) -> Path:
    return write_fake_pi(tmp_path / "pi", text=text, sleep_s=sleep_s, preamble=_PRELUDE)


def _wire_env(monkeypatch, tmp_path: Path, session_file: Path) -> None:
    monkeypatch.setenv("SUBAGENT_TEST_ARGV", str(tmp_path / "argv.bin"))
    monkeypatch.setenv("SUBAGENT_TEST_CWD", str(tmp_path / "cwd.txt"))
    monkeypatch.setenv("SUBAGENT_TEST_SESSION", str(session_file))


def _argv(tmp_path: Path) -> list[str]:
    raw = (tmp_path / "argv.bin").read_bytes().decode("utf-8")
    return [a for a in raw.split("\0") if a]


def _wait_for(path: Path, timeout: float = 10.0) -> bool:
    """Wait for a file to appear (the background child is asynchronous)."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.05)
    return False


# ---------------------------------------------------------------------------
# The job model: session_id round-trip + legacy resolution
# ---------------------------------------------------------------------------

def test_job_session_id_round_trips():
    """A job record keeps the session it points at."""
    job = j.Job(id="s-newjob", prompt="p", session_id="s-oldjob")
    d = job.to_dict()
    assert d["session_id"] == "s-oldjob"

    restored = j.Job.from_dict(d)
    assert restored.session_id == "s-oldjob"
    assert restored.target_session_id == "s-oldjob"
    assert restored.is_resumed is True


def test_normal_spawn_job_resolves_to_its_own_id():
    """A normal spawn has no session_id — the session id IS the job id."""
    job = j.Job(id="s-newjob", prompt="p")
    assert job.session_id is None
    assert job.target_session_id == "s-newjob"
    assert job.is_resumed is False
    # The field is absent from the record, so old readers are unaffected.
    assert "session_id" not in job.to_dict()


def test_legacy_record_without_session_id_resolves_to_the_job_id():
    """A record written before resume existed loads and resolves to its id."""
    legacy = {
        "id": "s-legacy",
        "prompt": "old prompt",
        "status": "ok",
        "exit_code": 0,
    }
    job = j.Job.from_dict(legacy)
    assert job.session_id is None
    assert job.target_session_id == "s-legacy"
    assert job.is_resumed is False


def test_create_job_records_the_session_id():
    """create_job() stores the session a resumed job points at."""
    job = j.create_job("resume me", session_id="s-orig01")
    assert job.session_id == "s-orig01"
    assert job.id != "s-orig01"

    reloaded = j.read_job(job.id)
    assert reloaded is not None
    assert reloaded.session_id == "s-orig01"
    assert reloaded.target_session_id == "s-orig01"


# ---------------------------------------------------------------------------
# argv: --session (not --session-id) for a resume
# ---------------------------------------------------------------------------

def test_build_argv_uses_session_flag_when_resuming():
    """A resume opens an EXISTING session: --session, never --session-id."""
    resolved = m.ResolvedModel(provider=None, model=None, thinking=None, source="pi-default")
    argv = m.build_pi_argv("go on", resolved, session_id="s-orig01", resume=True)

    assert "--session" in argv
    assert "--session-id" not in argv
    assert argv[argv.index("--session") + 1] == "s-orig01"


def test_build_argv_without_resume_uses_session_id():
    """A normal spawn still creates-or-opens its own session."""
    resolved = m.ResolvedModel(provider=None, model=None, thinking=None, source="pi-default")
    argv = m.build_pi_argv("go on", resolved, session_id="s-newjob")

    assert "--session-id" in argv
    assert "--session" not in argv
    assert argv[argv.index("--session-id") + 1] == "s-newjob"


def test_build_argv_refuses_a_resume_without_a_session():
    resolved = m.ResolvedModel(provider=None, model=None, thinking=None, source="pi-default")
    with pytest.raises(ValueError):
        m.build_pi_argv("go on", resolved, session_id=None, resume=True)


# ---------------------------------------------------------------------------
# Guards
# ---------------------------------------------------------------------------

def test_resume_refuses_while_the_original_job_is_live(tmp_path, monkeypatch):
    """Two writers on one transcript corrupt it — a live job is not resumable."""
    monkeypatch.setattr(s, "pi_which", lambda: str(_fake_pi(tmp_path)))

    proc = subprocess.Popen(
        ["sleep", "30"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        job = j.create_job("still running")
        job.pid = proc.pid
        job.pgrp = os.getpgid(proc.pid)
        job.start_time = j.read_proc_start_time(proc.pid)
        job.status = j.JobStatus("running")
        j.patch_job(job)

        result = runner.invoke(c.app, ["resume", job.id, "--message", "hi"])

        assert result.exit_code == 1
        assert "still running" in result.output
        # No new job was minted for the refused resume.
        assert len(j.list_jobs()) == 1
    finally:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:
            pass


def test_resume_of_an_unknown_job_is_a_clean_error(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "pi_which", lambda: str(_fake_pi(tmp_path)))
    result = runner.invoke(c.app, ["resume", "s-nope12", "--message", "hi"])
    assert result.exit_code == 1
    assert "not found" in result.output


def test_resume_requires_a_message(tmp_path, monkeypatch):
    monkeypatch.setattr(s, "pi_which", lambda: str(_fake_pi(tmp_path)))
    result = runner.invoke(c.app, ["resume", "s-orig01"])
    assert result.exit_code != 0


# ---------------------------------------------------------------------------
# The happy path: a sync resume appends to the ORIGINAL session file
# ---------------------------------------------------------------------------

def test_sync_resume_appends_to_the_original_session_file(tmp_path, monkeypatch):
    """The resumed run appends to the original session, in the original cwd."""
    workdir = tmp_path / "proj"
    workdir.mkdir()

    session_file = tmp_path / "session.jsonl"
    session_file.write_text('{"type":"message_start"}\n', encoding="utf-8")
    before = session_file.read_text(encoding="utf-8").splitlines()

    _make_original_job(workdir, "s-orig01")

    fake_pi = _fake_pi(tmp_path)
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))
    _wire_env(monkeypatch, tmp_path, session_file)

    result = runner.invoke(
        c.app, ["resume", "s-orig01", "--message", "keep going", "--json"]
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    new_job_id = payload["job_id"]
    assert new_job_id and new_job_id != "s-orig01"
    assert payload["session_id"] == "s-orig01"

    # pi was told to open the EXISTING session.
    argv = _argv(tmp_path)
    assert "--session" in argv
    assert "--session-id" not in argv
    assert argv[argv.index("--session") + 1] == "s-orig01"

    # The session file GREW — it was appended to, not replaced.
    after = session_file.read_text(encoding="utf-8").splitlines()
    assert len(after) == len(before) + 1
    assert "keep going" in after[-1]

    # The child ran in the ORIGINAL job's cwd (sessions are per-project).
    assert (tmp_path / "cwd.txt").read_text(encoding="utf-8").strip() == str(workdir)

    # The new job is a normal job that points at the original session.
    new_job = j.read_job(new_job_id)
    assert new_job is not None
    assert new_job.session_id == "s-orig01"
    assert new_job.target_session_id == "s-orig01"
    assert new_job.status.value == "ok"


def test_background_resume_produces_a_normal_job_record(tmp_path, monkeypatch):
    """The background path mints a job record carrying the session id."""
    workdir = tmp_path / "proj"
    workdir.mkdir()
    session_file = tmp_path / "session.jsonl"
    session_file.write_text("", encoding="utf-8")

    _make_original_job(workdir, "s-orig01")

    fake_pi = _fake_pi(tmp_path, sleep_s=30)
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))
    _wire_env(monkeypatch, tmp_path, session_file)

    try:
        result = runner.invoke(
            c.app, ["resume", "s-orig01", "--message", "keep going", "--background"]
        )
        assert result.exit_code == 0, result.output
        new_job_id = result.output.strip()
        assert new_job_id.startswith("s-")
        assert new_job_id != "s-orig01"

        job = j.read_job(new_job_id)
        assert job is not None
        assert job.session_id == "s-orig01"
        assert job.target_session_id == "s-orig01"
        assert job.is_resumed is True
        assert job.cwd == str(workdir)

        assert _wait_for(tmp_path / "argv.bin"), "the background child never started"
        argv = _argv(tmp_path)
        assert "--session" in argv
        assert argv[argv.index("--session") + 1] == "s-orig01"
    finally:
        try:
            s.kill_job(new_job_id)
        except Exception:
            pass


def test_resume_can_be_chained(tmp_path, monkeypatch):
    """A resumed job points at the ROOT session, so it can be resumed again."""
    workdir = tmp_path / "proj"
    workdir.mkdir()
    session_file = tmp_path / "session.jsonl"
    session_file.write_text("", encoding="utf-8")

    _make_original_job(workdir, "s-orig01")

    fake_pi = _fake_pi(tmp_path)
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))
    _wire_env(monkeypatch, tmp_path, session_file)

    first = runner.invoke(
        c.app, ["resume", "s-orig01", "--message", "one", "--json"]
    )
    assert first.exit_code == 0, first.output
    first_job = json.loads(first.output)["job_id"]

    second = runner.invoke(
        c.app, ["resume", first_job, "--message", "two", "--json"]
    )
    assert second.exit_code == 0, second.output
    second_job_id = json.loads(second.output)["job_id"]

    second_job = j.read_job(second_job_id)
    assert second_job is not None
    assert second_job.session_id == "s-orig01"

    argv = _argv(tmp_path)
    assert argv[argv.index("--session") + 1] == "s-orig01"


# ---------------------------------------------------------------------------
# --verify
# ---------------------------------------------------------------------------

def test_verify_preamble_is_prepended_when_requested(tmp_path, monkeypatch):
    workdir = tmp_path / "proj"
    workdir.mkdir()
    session_file = tmp_path / "session.jsonl"
    session_file.write_text("", encoding="utf-8")
    _make_original_job(workdir, "s-orig01")

    fake_pi = _fake_pi(tmp_path)
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))
    _wire_env(monkeypatch, tmp_path, session_file)

    result = runner.invoke(
        c.app, ["resume", "s-orig01", "--message", "do the thing", "--verify"]
    )
    assert result.exit_code == 0, result.output

    argv = _argv(tmp_path)
    prompt = argv[argv.index("-p") + 1]
    assert prompt.startswith(c.RESUME_VERIFY_PREAMBLE)
    assert prompt.endswith("do the thing")
    assert "verify the current state" in prompt


def test_no_preamble_without_verify(tmp_path, monkeypatch):
    workdir = tmp_path / "proj"
    workdir.mkdir()
    session_file = tmp_path / "session.jsonl"
    session_file.write_text("", encoding="utf-8")
    _make_original_job(workdir, "s-orig01")

    fake_pi = _fake_pi(tmp_path)
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))
    _wire_env(monkeypatch, tmp_path, session_file)

    result = runner.invoke(c.app, ["resume", "s-orig01", "--message", "do the thing"])
    assert result.exit_code == 0, result.output

    argv = _argv(tmp_path)
    prompt = argv[argv.index("-p") + 1]
    assert prompt == "do the thing"
    assert "verify the current state" not in prompt


# ---------------------------------------------------------------------------
# Rendering: the "resumed session of" hint
# ---------------------------------------------------------------------------

def test_status_rendering_shows_the_resumed_hint():
    job = j.Job(id="s-newjob", prompt="p", session_id="s-orig01")
    out = r.render_job_status(job, elapsed_s=1.0)
    assert "Resumed session of" in out
    assert "s-orig01" in out


def test_status_of_a_normal_job_has_no_resumed_hint():
    job = j.Job(id="s-newjob", prompt="p")
    out = r.render_job_status(job, elapsed_s=1.0)
    assert "Resumed session of" not in out


def test_cli_status_shows_the_resumed_hint(tmp_path):
    job = j.Job(id="s-newjob", prompt="p", session_id="s-orig01", cwd=str(tmp_path))
    job.exit_recorded = True
    j.patch_job(job)

    result = runner.invoke(c.app, ["status", "s-newjob"])
    assert result.exit_code == 0, result.output
    assert "Resumed session of" in result.output
    assert "s-orig01" in result.output


def test_cli_result_shows_the_resumed_hint(tmp_path):
    job = j.Job(id="s-newjob", prompt="p", session_id="s-orig01", cwd=str(tmp_path))
    job.exit_code = 0
    job.exit_recorded = True
    job.final_answer = "the answer"
    j.patch_job(job)

    result = runner.invoke(c.app, ["result", "s-newjob"])
    assert result.exit_code == 0, result.output
    assert "resumed session of s-orig01" in result.output


def test_sync_resume_output_names_the_resumed_session(tmp_path, monkeypatch):
    workdir = tmp_path / "proj"
    workdir.mkdir()
    session_file = tmp_path / "session.jsonl"
    session_file.write_text("", encoding="utf-8")
    _make_original_job(workdir, "s-orig01")

    fake_pi = _fake_pi(tmp_path)
    monkeypatch.setattr(s, "pi_which", lambda: str(fake_pi))
    _wire_env(monkeypatch, tmp_path, session_file)

    result = runner.invoke(c.app, ["resume", "s-orig01", "--message", "go on"])
    assert result.exit_code == 0, result.output
    assert "Resumed session of" in result.output
    assert "s-orig01" in result.output
