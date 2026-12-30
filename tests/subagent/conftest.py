"""conftest: session-scoped job-store + inbox isolation for the subagent suite.

F-1 fix: the background-mode tests in test_spawn.py call
spawn._jobs.create_job() (among others) which writes to the real
~/.pi/agent/subagent-jobs unless STORE_ROOT is redirected.
This fixture patches the module-level reference that spawn.py holds
(jobs imported as _jobs at module scope) so that all background
spawns land in a temp dir, never the real store.

The callback channel needs the same isolation, and it needs it to be
visible to the *watcher process* too: the watcher is a separate process
(`python -m my_extensions.subagent.watch`), so a redirection that only
exists in this process would leave the watcher looking at the real
store.  Two knobs make the two processes agree:

- ``HOME`` is redirected, because the job store root is derived from it
  (``Path.home()/.pi/agent/subagent-jobs``), and
- ``PI_INBOX_ROOT`` is exported, because the inbox root is read from the
  environment at call time.

Both are restored when the session's tests are done.

Two further rules keep the suite hermetic:

- **No ambient pi session.** ``PI_SESSION_ID`` / ``PI_SESSION_FILE`` are
  removed from the environment for the whole session.  A background
  spawn only mints a callback watcher when the dispatch came from a pi
  session, and the ambient environment of a developer (or of an agent
  session) usually *is* a pi session.  Left in place, every background
  spawn in the suite would launch a real detached watchdog that outlives
  its test and delivers its envelope into a later test's inbox.  Tests
  that want a callback set the variable themselves.
- **No test ends with a live detached child.** The ``reap_watchers``
  fixture records every watcher the launcher mints and kills its process
  group when the test ends (before the inbox is wiped), and a
  session-scoped canary fails the run if a watcher that would deliver
  into this session's inbox is still alive at the end.

The session fixture is named ``subagent_session_env`` (not
``fake_store_home``) because a couple of test modules define their own
function-scoped ``fake_store_home`` — a session fixture must not depend
on a name that a module can shadow.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import pytest

from my_extensions.subagent import spawn as _spawn

from .helpers import kill_watcher, watcher_pids_for_inbox


@pytest.fixture(scope="session", autouse=True)
def subagent_session_env(tmp_path_factory):
    """Redirect the job store and the inbox to a session-scoped temp home."""
    fake_home = tmp_path_factory.mktemp("subagent-home")
    fake_root = fake_home / ".pi" / "agent" / "subagent-jobs"
    fake_inbox = fake_home / ".pi" / "agent" / "inbox"

    original_home = os.environ.get("HOME")
    original_inbox_root = os.environ.get("PI_INBOX_ROOT")
    original_store_root = _spawn._jobs.STORE_ROOT
    original_session_id = os.environ.pop("PI_SESSION_ID", None)
    original_session_file = os.environ.pop("PI_SESSION_FILE", None)

    os.environ["HOME"] = str(fake_home)
    os.environ["PI_INBOX_ROOT"] = str(fake_inbox)

    # spawn.py holds: "from . import jobs as _jobs" → patch the attribute on that ref
    _spawn._jobs.STORE_ROOT = fake_root

    yield fake_inbox

    # Restore so a subsequent real pi session isn't affected.
    _spawn._jobs.STORE_ROOT = original_store_root
    if original_home is None:
        os.environ.pop("HOME", None)
    else:
        os.environ["HOME"] = original_home
    if original_inbox_root is None:
        os.environ.pop("PI_INBOX_ROOT", None)
    else:
        os.environ["PI_INBOX_ROOT"] = original_inbox_root
    if original_session_id is None:
        os.environ.pop("PI_SESSION_ID", None)
    else:
        os.environ["PI_SESSION_ID"] = original_session_id
    if original_session_file is None:
        os.environ.pop("PI_SESSION_FILE", None)
    else:
        os.environ["PI_SESSION_FILE"] = original_session_file


@pytest.fixture(autouse=True)
def clean_inbox():
    """Give every test an empty inbox (the channel is shared per session)."""
    root = Path(os.environ["PI_INBOX_ROOT"])
    shutil.rmtree(root, ignore_errors=True)
    yield
    shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(autouse=True)
def reap_watchers(clean_inbox, subagent_session_env, monkeypatch):
    """No test may end with a live detached watcher.

    The background spawn path launches a detached watchdog process
    (``python -m my_extensions.subagent.watch <job-id>``).  Such a
    watchdog outlives the test that spawned it: it keeps polling for the
    job's death and delivers its envelope later — quite possibly into
    the *next* test's inbox, which is exactly the kind of cross-test
    contamination this fixture exists to prevent.

    It therefore

    1. kills any watcher left over from an earlier test (a stray would
       deliver into this test's inbox),
    2. records every watcher the launcher mints during this test, and
    3. kills those process groups when the test ends — *before* the
       inbox is wiped, so a slow watcher can never deliver into a fresh
       inbox.
    """
    from my_extensions.subagent import watch as _watch

    for pid in watcher_pids_for_inbox(subagent_session_env):
        kill_watcher(pid)

    original = _watch.launch_watcher
    pids: list[int] = []

    def recording_launcher(job_id: str):
        pid = original(job_id)
        if pid is not None:
            pids.append(pid)
        return pid

    monkeypatch.setattr(_watch, "launch_watcher", recording_launcher)

    yield

    for pid in pids:
        kill_watcher(pid)


@pytest.fixture(scope="session", autouse=True)
def assert_no_leaked_watchers(subagent_session_env):
    """The session must not end with a live watcher of this session.

    A leaked watcher is a test-hygiene bug, not a flake: it delivers
    into whatever inbox exists when its job finally dies.  Fail loudly
    instead of letting it contaminate a later run.
    """
    yield

    deadline = time.monotonic() + 5.0
    leaked = watcher_pids_for_inbox(subagent_session_env)
    while leaked and time.monotonic() < deadline:
        time.sleep(0.1)
        leaked = watcher_pids_for_inbox(subagent_session_env)

    if leaked:
        for pid in leaked:
            kill_watcher(pid)
        raise AssertionError(
            f"watcher processes leaked out of the test session: {leaked}"
        )
