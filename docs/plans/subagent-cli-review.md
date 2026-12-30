# Review: feature/subagent-cli (commits 9c7bda0, b276518)

**Reviewer:** agent review  
**Date:** 2025-01-XX  
**Branch:** feature/subagent-cli → master  
**Spec:** `docs/plans/subagent-cli.md` (design settled 2026-10-20)

---

## Verdict: **mergeable-with-fixes**

The branch is well-structured, the test suite is comprehensive (83 tests, all passing), and there are no regressions in the existing suite (1329 tests pass). Core correctness is solid: PID-reuse guard works, process-group kill is implemented, model catalog resolution covers all four branches, and job store round-trips are tested. However, three features from the spec are not implemented, two have correctness bugs, and two minor gaps exist. All are fixable without architectural changes.

---

## Findings

### Blockers

#### B-1: `render_tail` has an infinite loop with no exit condition
**File:** `src/my_extensions/subagent/render.py:260`

```python
while True:
    _os.lseek(fd, pos, _os.SEEK_SET)
    chunk = _os.read(fd, 8192)
    if not chunk:
        _time.sleep(0.5)
        pos = _os.lseek(fd, 0, _os.SEEK_CUR)
        continue
    pos += len(chunk)
    output.append(chunk.decode("utf-8", errors="replace"))
return "".join(output)
```

There is no `break`, no signal handler, and no maximum iterations. `render_tail` loops forever. Any test that calls it directly hangs. The CLI (`tail_cmd`) would also block indefinitely, but this is arguably acceptable for an interactive CLI — the human Ctrl-Cs out. The hang is a problem for programmatic use.

**Fix needed:** Accept a `max_iterations` or `timeout_s` parameter, or restructure as a generator/yielding function. At minimum, add a hard timeout (e.g., 60s) and a note that `tail` is for human use only.

---

#### B-2: TTL sweep not implemented (Section 3 of spec)
**Files:** `jobs.py`, `cli.py` (absent)

The spec explicitly requires two bounded-growth mechanisms:

1. **TTL sweep:** Any command touching the store (`spawn`, `list`, `status`) runs an O(jobs) sweep deleting terminal-state job directories older than `--retention` (default 7 days; orphans get 30 days).
2. **Truncate-on-completion:** At lazy exit patch, after extracting the final answer, `events.jsonl` is truncated to its last 500 events.

Neither is implemented. Job directories accumulate forever. `events.jsonl` is never truncated. The "bounded, self-cleaning, zero new machinery" guarantee from the spec is unmet.

**Fix needed:** Add `sweep_old_jobs(retention_days: int = 7, orphan_days: int = 30)` called from `create_job`, `list_jobs`, and `patch_exit`. Add truncation logic to `patch_exit` (count boundary events, keep last 500).

---

### Major

#### M-1: `peek` renders all events, not boundary-only events (Section 6 of spec)
**File:** `src/my_extensions/subagent/render.py:273–300`

The spec says:
> `peek` (default): build a compact activity log from **boundary events only** — `message_start`/`message_end`, `tool_execution_start`/`end`, `turn_start`/`end`. Deltas are ignored.

The implementation reads and displays every event type from `events.jsonl` including `message_update` delta fragments. This directly contradicts the design intent ("the jsonl is ~90% delta noise") and will make `peek` output token-heavy and noisy compared to the spec.

**Fix needed:** Filter events by type: only pass through `message_start`, `message_end`, `tool_execution_start`, `tool_execution_end`, `turn_start`, `turn_end`. Everything else is ignored by `render_peek`.

---

#### M-2: `peek --full` not implemented (Section 6 of spec)
**File:** `src/my_extensions/subagent/cli.py`

The spec defines:
- `peek` (default): boundary events only, truncated ~120 chars per item.
- `peek --full`: same structure, includes tool result payloads truncated to **2KB each**.

Neither the `--full` flag in the CLI (`peek_cmd`) nor the 2KB tool-result truncation in `render_peek` exists. The CLI only has `--lines/-n`.

**Fix needed:** Add `--full/--no-full` option to `peek_cmd`. In `render_peek`, when `--full` is set, include `tool_result` blocks with a 2KB truncation (currently they are abbreviated to 80 chars).

---

#### M-3: `result_cmd` will loop forever on a "killed" job
**File:** `src/my_extensions/subagent/cli.py:310`

```python
if job.status.value == "running":
    # wait loop...
    while True:
        # ...
        if job.status.value != "running":
            break
```

If a job was killed (SIGTERM via `subagent kill`), its status becomes `"killed"` (or `"orphaned"`). The `while True` loop only breaks on `!= "running"`, so it would correctly break. Wait — actually it would break correctly since `"killed" != "running"`. Let me re-check... yes, this is fine. Removing from findings.

(Apologies for the false alarm — the break condition is `!= "running"` which catches all non-running states.)

---

### Missing vs. Design Doc

#### D-1: `truncate-on-completion` not implemented (Section 3 of spec)
**File:** `src/my_extensions/subagent/jobs.py`

Spec says: "truncate `events.jsonl` to its last **500 boundary events**" at lazy exit patch.

The `patch_exit` function derives the final answer but never touches `events.jsonl`. The file grows without bound.

Additionally: the spec says 500 *boundary events*, but even a line-count truncation would be better than nothing. The current implementation has no truncation at all.

**Fix needed:** In `patch_exit`, after deriving the final answer, count boundary events in `events.jsonl` and truncate to last 500.

---

#### D-2: `skills/subagent/SKILL.md` not created (Phase 4 of spec)
**File:** `skills/subagent/` (absent)

Phase 4 requires: "`skills/subagent/SKILL.md`: command grammar, the sync-vs-background doctrine, the pre-work `list --active` check, model vocabulary."

The skill directory does not exist. The agent will not have on-demand guidance for using `subagent`. This is explicitly Phase 4, which is arguably post-merge, but the spec lists it as part of the delivery.

**Fix needed:** Create `skills/subagent/SKILL.md` per the spec's Phase 4 description.

---

#### D-3: `subagent` not added to `optin-catalog.json`
**File:** `optin-catalog.json` (absent from diff)

The spec says nothing about opt-in status, but the repo's convention (CLAUDE.md Hard Rule 5) requires that new extensions/skills be listed in `optin-catalog.json`. The branch adds `subagent` to `SUBPACKAGES` and `pyproject.toml` but never adds it to the catalog. Since the skill is absent (D-2), this is a cascade — both need to be done together.

**Fix needed:** Add entry to `optin-catalog.json` once the skill exists.

---

#### D-4: `extensions/subagent/` deletion deferred (Phase 4 of spec)
**File:** `extensions/subagent/` (still present)

Phase 4 says: "Delete/archive `extensions/subagent/`; note in repo docs."

The TS extension is still in place. This is Phase 4 — arguably post-merge — but if the plan is to merge this as the definitive implementation, the TS extension becomes dead code that could confuse future developers. The spec explicitly calls for deletion.

**Fix needed:** Archive or delete `extensions/subagent/` per Phase 4. If deferred, document the deprecation timeline.

---

### Minor

#### m-1: Default `n=10` in `render_peek` vs spec `n=20`
**Files:** `src/my_extensions/subagent/render.py:271`, `src/my_extensions/subagent/cli.py:339`

The design doc spec for `peek` says "Last N events (default 20)". The actual default is 10 in both the function signature and the CLI option. This is a trivial cosmetic mismatch.

---

#### m-2: `derive_exit_from_events` return type includes "killed" but `patch_exit` discards it
**File:** `src/my_extensions/subagent/jobs.py:257`

`derive_exit_from_events` can return `"killed"` as a status, but `patch_exit` only handles `"ok"` and `"failed"` in the non-orphaned path:

```python
job.status = JobStatus(status)   # "killed" is valid here
job.exit_code = exit_code
```

This actually works — `"killed"` is a valid `JobStatus` value. No bug, just odd that the function can return a value that only gets set in this specific branch path.

---

#### m-3: `render_tail` has a redundant `import os` inside the function body
**File:** `src/my_extensions/subagent/render.py:253`

```python
import os as _os  # shadows top-level import
```

Minor style issue. The top-level `os` import exists but is shadowed. Pre-existing in the branch; not a new issue.

---

#### m-4: `spawn.py` has duplicate `from dataclasses import` lines
**File:** `src/my_extensions/subagent/spawn.py:57–58`

```python
from dataclasses import dataclass
...
from dataclasses import dataclass
from typing import Literal
```

Dead code (second import never used since it's already imported). No functional impact.

---

## Test Quality Assessment

**83 subagent tests, all passing.** Coverage is good:

- **Hermetic:** `fake_store_home` monkeypatches `STORE_ROOT` to a temp dir. Fake pi binaries are temp files. No real pi is spawned in the test suite (all use `_pi_bin` override or `_fetch_impl`). ✅
- **4 catalog branches:** All four resolution branches are tested with explicit fixture setups. ✅
- **PID-reuse guard:** `test_check_liveness_dead_on_pid_reuse` explicitly sets `start_time = 0.0` and verifies the job reads as "dead". ✅
- **Process-group kill:** `test_kill_job_sends_sigterm` spawns a real background job with a SIGTERM handler, kills it, and verifies liveness goes dead. ✅

**Gaps:**
- `render_tail` is not tested (it would hang — consistent with B-1).
- TTL sweep is not tested (not implemented — consistent with B-2).
- Truncate-on-completion is not tested (not implemented).
- `derive_exit_from_events` with "killed" status is not explicitly tested.
- The orphan detection edge case (pending → dead, never was running) is not tested.

---

## Summary Table

| ID | Severity | File | Line(s) | Issue |
|----|----------|------|---------|-------|
| B-1 | **blocker** | `render.py` | 260 | `render_tail` infinite loop — no exit condition |
| B-2 | **blocker** | `jobs.py` | — | TTL sweep not implemented; directories grow forever |
| M-1 | **major** | `render.py` | 273–300 | `peek` renders all events, not boundary-only |
| M-2 | **major** | `cli.py` | `peek_cmd` | `peek --full` flag and 2KB tool-result truncation absent |
| D-1 | **major** | `jobs.py` | `patch_exit` | Truncate-on-completion not implemented |
| D-2 | minor | `skills/subagent/` | — | `SKILL.md` not created (Phase 4) |
| D-3 | minor | `optin-catalog.json` | — | Not updated for new subpackage+skill |
| D-4 | minor | `extensions/subagent/` | — | TS extension not deleted (Phase 4) |
| m-1 | minor | `render.py`, `cli.py` | 271, 339 | Default `n=10` vs spec `n=20` |
| m-2 | minor | `spawn.py` | 57–58 | Duplicate import line |
| m-3 | minor | `render.py` | 253 | Redundant `import os` shadow in `render_tail` |

---

## What Was Done Well

- PID-reuse guard is correctly implemented: reads `_read_proc_start_time` from `/proc/<pid>/stat` (field 20, reboot-invariant), compares against recorded value in `check_liveness`. This is the right approach.
- Process-group kill (`start_new_session=True`, `os.killpg`) is correct and tested.
- The 4-branch model resolution chain is fully implemented and tested.
- The job store layout matches the spec exactly (`~/.pi/agent/subagent-jobs/<jobid>/{job.json,events.jsonl,stderr.log}`).
- ID format (`s-` + 5 lowercase alphanumerics) matches genesis style as specified.
- `--mode json` is always passed, as required by the spec.
- `events.jsonl` is written via fd redirection to a file (not a pipe), which is the correct approach for live peek.
- The test suite is hermetic and uses `_fetch_impl` / `_pi_bin` overrides throughout — no accidental real pi spawns in tests.
- `patch_exit` is idempotent (`has_exit` guard) — multiple calls are safe.
- `spawn_single` / `spawn_batch` pre-flight is solid: pi availability check, batch size cap (32), timeout bounds (1–1800s), parallelism bounds (1–16).

---

## Recommendation

**Mergeable-with-fixes.** Fix B-1 (infinite loop) and B-2 (TTL sweep + truncate-on-completion) before merging — these are functional correctness issues. M-1 and M-2 (peek rendering) should also be addressed before merging as they violate the spec contract. D-2, D-3, D-4 are Phase 4 items that can be tracked separately but should not block merge if a Phase 4 follow-up is scheduled.

No changes are needed to the existing suite (tests pass; the web screenshot failure is pre-existing and unrelated).

---

## Post-review finding (2026-10-20, observed in production)

#### F-1: background-mode acceptance tests ran against the real job store
The fixer job (s-3lycp) ran its background-mode tests against
`~/.pi/agent/subagent-jobs/` instead of a temp dir, creating ~128 junk job
directories ("kill test", "bg child test", "bg pid test", ...) over 3 hours.
All manually cleaned. **Fix required before merge:** tests must set the job
store to a tmp path (env override or fixture), never the real store. This is
the same hermeticity class as the genesis-agent-backend tmux-leakage audit
(t-eadrlp) — the tooling must not touch live state from tests.
