# Subagent dispatch — fault tolerance & recovery audit

**Date:** 2026-11-05
**Task:** t-wulm8l — "Add fault tolerance and recovery to the agent dispatch tool"
**Scope:** `src/my_extensions/subagent/` (`cli.py`, `spawn.py`, `jobs.py`, `models.py`, `render.py`) plus `tests/subagent/`, `skills/subagent/SKILL.md`, `docs/plans/subagent-cli*.md`.
**Method:** read-only code review + read-only probes (see [Appendix A](#appendix-a--how-these-claims-were-verified)). **No code was changed.** All probes ran in `/tmp` with `STORE_ROOT` redirected to a temp dir.

Line numbers refer to the files as of commit `c483ebd` ("fix(subagent): review fixes…").

Severity scale used throughout:
**S1** = silently reports success for work that did not succeed, or hides work entirely ·
**S2** = leaks state/processes, or loses results · **S3** = wrong/degraded output, no crash · **S4** = cosmetic / doc drift.

---

## TL;DR

The subagent CLI has good *process* hygiene (own session, process-group kill, PID-reuse guard, lazy exit patching) and almost no *outcome* hygiene. The dangerous gap is not crashes — it is **false success**. A background subagent that is OOM-killed 40 minutes into a task is reported as `status: OK, exit_code: 0`, with its last mid-task sentence presented as the final answer. I reproduced this deterministically (§F-01). The cause is a fallback in the completion classifier (`jobs.py:326-327`) that treats "the agent said something" as "the run completed", and the same completion marker (`agent_settled`) is **deleted by the store's own bounded-growth mechanism** (`_BOUNDARY_TYPES` at `jobs.py:471-479` doesn't include it), which has already happened to 7 of the 34 jobs in the live store.

Three more clusters, roughly in order of blast radius:

1. **Sync mode — the default — is the least fault-tolerant path.** It writes *no* job record and *no* session id (`spawn.py:291`), so a failed long sync job is invisible to `list`, unkillable from another shell, unresumable, and has no event log. Its final-answer extractor (`spawn.py:232-280`) parses a JSON shape real pi never emits, so it returns `None` for every real production stream — verified against 4 live event files totalling 17.6 MB (§F-26, §F-27, §F-28).
2. **Background `--timeout` is documented as enforced and is not enforced at all.** It is stored in `job.json` and read by nothing (§F-07). The skill tells the agent it will SIGTERM the group at the deadline (`SKILL.md:185`).
3. **The store is not crash-safe or race-safe.** `job.json` is written with a bare `path.write_text` (`jobs.py:170-172`), so a concurrent reader can see a half-written file and get "Job not found"; unreadable records are silently skipped by *both* `list` and the TTL sweep (`jobs.py:406`, `jobs.py:450-452`), so they live forever — two such legacy directories are in the store today, one of them 7.2 MB (§F-05, §F-16).

There is **no idempotency, dedup, or resume at all**: re-dispatching the same prompt after a crash mints a new job id and re-executes every side effect from scratch (§F-17). That is expected and, I'd argue, acceptable — but it should be a documented decision rather than an accident, because the "crash" here is now *routinely misreported as success*, which is what makes a retry dangerous.

None of this requires a new architecture. Roughly **10 small changes** buy detection + cleanup + honest exit codes; the genuinely large questions (resume, side-effect ledger, batch checkpointing) should be scoped separately and probably not in t-wulm8l.

---

## Inventory

| # | Failure mode | Current behaviour (evidence) | Sev | Proposed direction | Size |
|---|---|---|---|---|---|
| F-01 | Background job dies mid-run after emitting a message | Reported `ok` / exit `0`, partial text as final answer (`jobs.py:326-327`, `jobs.py:362-365`) — **reproduced** | **S1** | Require a positive completion marker; absence ⇒ `failed`/`incomplete`, never `ok` | small |
| F-02 | `agent_settled` deleted by truncation | Not a boundary event (`jobs.py:471-479`); 7 live jobs already stripped of it | **S1** | Add `agent_settled`/`agent_end` to the keep-set | small |
| F-03 | `patch_exit` not idempotent for `failed`+`exit_code:None` | Re-derives + rewrites every call (`jobs.py:334`, `jobs.py:343-344`); 2 live jobs affected | S2 | Track "exit recorded" separately from `exit_code is not None` | small |
| F-04 | `pending` records never heal or expire | `patch_exit` returns early on `unknown` (`jobs.py:351-353`); sweep skips non-terminal (`jobs.py:454-455`) | S2 | Sweep `pending`/`running` records older than N hours | small |
| F-05 | Unreadable `job.json` invisible + unsweepable | `read_job` swallows `TypeError` (`jobs.py:160-163`); both `list` and sweep skip `None` (`jobs.py:406`, `jobs.py:450-452`); 2 live dirs | S2 | Log-and-quarantine unknown schema; sweep the quarantine | small |
| F-06 | `"killed"` never produced by the classifier | Signature allows it (`jobs.py:257`), body can't return it (`jobs.py:306-334`) | S3 | Derive from a recorded kill intent, or delete the branch | small |
| F-07 | Background `--timeout` never enforced | Stored (`jobs.py:67`), no consumer; skill claims enforcement (`SKILL.md:185`) | **S2** | Enforce in a sweeper, or reject the flag with a clear message | medium |
| F-08 | Sync timeout kills the child, not the group | `proc.kill()` (`spawn.py:466`) vs. docstring (`spawn.py:4-6`) and plan §4 | S2 | `os.killpg` + grace + SIGKILL | small |
| F-09 | `kill` = SIGTERM only, no escalation, no confirmation | (`spawn.py:590-609`, `cli.py:388-397`) | S2 | SIGTERM → wait → SIGKILL; report verified death | small |
| F-10 | `kill` can signal a recycled process group | `kill_job` never calls `check_liveness` (`spawn.py:590-600`) | S2 | Refuse to signal a job whose PID is dead/reused | small |
| F-11 | PID-reuse guard silently disabled | `start_time=None` accepted (`spawn.py:576-580`), guard skipped (`jobs.py:243-245`) | S3 | Treat missing `start_time` as `unknown`, not `live` | small |
| F-12 | `os.getpgid` unguarded | (`spawn.py:572`) | S3 | Wrap; degrade to pid-only | small |
| F-13 | `stderr.log` written, never read | Written (`spawn.py:543`), zero readers (only `spawn.py` uses `stderr_path`) | S2 | Surface in `status`/`result`/`peek --full` | small |
| F-14 | No boot identity recorded | `start_time` is boot-relative (`jobs.py:187-208`), `boot_id` never stored | S3 | Store boot id; label cross-reboot deaths distinctly | small |
| F-15 | Event log grows in bytes, not events | Truncation counts boundary events (`jobs.py:481-519`); live dir is 72 MB / 34 jobs, largest 9.2 MB | S2 | Byte-based cap or rotation | medium |
| F-16 | `job.json` written non-atomically, no lock | (`jobs.py:170-172`); repo already has `utils/fs.py:16 write_json(atomic=True)` | S2 | Use the existing atomic helper | small |
| F-17 | No idempotency / dedup / resume | New id every time (`jobs.py:37-40`, `jobs.py:120-122`); no prompt hash, no `--resume` | *design* | Document as accepted, or add `--resume`/dedup window | large |
| F-18 | No store-path override (env) | `STORE_ROOT` bound at import (`jobs.py:32`) | S4 | `SUBAGENT_STORE` env var | small |
| F-19 | TTL sweep runs only on `list` | (`jobs.py:397`); docstring + plan claim spawn/status too (`jobs.py:424`, `docs/plans/subagent-cli.md:63-70`) | S3 | Sweep in `create_job` as the docstring promises | small |
| F-20 | Empty batch crashes | `ValueError: max_workers must be greater than 0` (`spawn.py:396-397`) — **reproduced** | S2 | Guard `total == 0` | small |
| F-21 | One task's exception discards the whole batch | No `try` in `worker` (`spawn.py:346-393`); queued siblings still run (`spawn.py:398`); traceback, no results — **reproduced** | S2 | Catch per task → `failed` row | small |
| F-22 | `--on-failure abort` doesn't stop in-flight work | Flag checked only at worker entry (`spawn.py:348`), all submitted up front (`spawn.py:398`) | S2 | Cancel pending futures + kill running children | medium |
| F-23 | Per-task `duration_ms` hardcoded 0 in batch | (`spawn.py:355`, `spawn.py:390`) — **reproduced** `[0, 0, 0]` | S3 | Measure per task | small |
| F-24 | No partial-progress record for batches | Sync batch never touches the store (`spawn.py:330-413`) | *design* | Per-task job records / batch manifest | large |
| F-25 | Background batch ignores `--parallelism` | Serial loop (`spawn.py:200-215`) | S3 | Spawn concurrently or reject the flag | small |
| F-26 | Sync spawn leaves no job record / no session id | (`spawn.py:291` vs `spawn.py:536`) | **S1** | Always mint a job id + `--session-id`, in both modes | medium |
| F-27 | Sync success = exit code only | (`spawn.py:303-308`); background uses the event stream — the two disagree | **S1** | One shared classifier | medium |
| F-28 | Sync final-answer extraction matches no real event | (`spawn.py:232-280`) returns `None` on 4 real streams totalling 17.6 MB | **S1** | Reuse the background parser (which is correct, `jobs.py:299-307`) | small |
| F-29 | Sync stdout fully buffered per task, uncapped | (`spawn.py:436-455`) — 9.5 MB observed per job; ×16 parallel | S2 | Stream to a spill file with a byte cap | medium |
| F-30 | CLI exits 0 even when every task failed | No failure→exit-code mapping (`cli.py:251-252` handles only `SpawnError`) | S3 | Non-zero when no task succeeded | small |
| F-31 | `--json` declared and unimplemented | Declared `cli.py:168-169`, never referenced; skill claims all commands (`SKILL.md:28`) | S3 | Implement or delete | medium |
| F-32 | Orphan warning says the opposite of what orphan means | (`cli.py:438-439`) vs. verified-dead semantics (`jobs.py:230-234`); counted after `[:limit]` (`cli.py:431-435`) | S3 | Reword + count before the limit | small |
| F-33 | `tail --timeout 0` yields nothing | Deadline checked before first read (`render.py:349-355`) — **reproduced** | S4 | Read once, then poll | small |
| F-34 | `peek`/`tail` never heal a stale job | (`cli.py:285-303`, `render.py:321+`) — yet the skill recommends `peek` for polling | S3 | Call `patch_exit` in both | small |
| F-35 | `models --all` unquoted `os.system`, no timeout | (`cli.py:126`) | S4 | `subprocess.run([...], timeout=…)` | small |
| F-36 | `result` prints "(waited 0s)" on a fast finish | `waited` assigned after `break` (`cli.py:365-369`) | S4 | Move the assignment up | small |
| F-37 | `tail` completion detection is a substring grep | (`render.py:368-371`); live file `s-1dc1i` contains 13 substring hits but 1 real event | S3 | Parse events, don't grep | small |
| F-38 | `error` events never observed in the wild | 0 occurrences across 34 live event files; the branch at `jobs.py:330-332` is dead | info | Don't rely on it | — |

---

## Detailed findings

### A. Completion detection — the core fault

#### F-01 · Mid-run death is reported as success · **S1**

`derive_exit_from_events` treats pi's `agent_settled` event as the authoritative completion signal (`jobs.py:261-266`), and `patch_exit` promotes whatever it returns to a final status (`jobs.py:362-365`). But the fallback when that marker is absent is:

```python
# jobs.py:326-327
# No agent_settled but we found an assistant message — treat as ok.
if final_answer is not None:
    return "ok", 0, final_answer
```

`final_answer` is populated from **any** assistant `message_end` anywhere in the file (`jobs.py:299-303`) — including one emitted 90 minutes into a 4-turn task, immediately before the process was killed. `patch_exit`'s `definite = status in ("ok","killed","failed")` (`jobs.py:362`) then treats that guess as fact.

Reproduced deterministically (fake pi emits one assistant `message_end`, then sleeps; the process group is SIGKILLed, simulating OOM):

```
[emits-text] after SIGKILL, BEFORE any command: status=running exit_code=None
[emits-text] after `subagent status`:         status=ok exit_code=0
              final_answer='partial: I started the refactor...'
[no-text]    after `subagent status`:         status=orphaned exit_code=None
```

Two subagents, identical failure, opposite verdicts — decided purely by whether the agent happened to speak before dying. The agent consuming `subagent result` gets `Exit code: 0` and a confident-sounding truncated sentence.

**Fault tolerance means:** the classifier must be *absence-of-signal positive*. `agent_settled` present ⇒ `ok`. Absent ⇒ `incomplete` (new terminal status), never `ok`. An exit code can promote `incomplete` → `failed`, never → `ok`.

#### F-02 · The completion marker is destroyed by bounded-growth · **S1**

`truncate_events_file` keeps only `_BOUNDARY_TYPES` (`jobs.py:481-519`), and that set is:

```python
# jobs.py:471-479
_BOUNDARY_TYPES = frozenset([
    "message_start", "message_end",
    "tool_execution_start", "tool_execution_end",
    "turn_start", "turn_end",
])
```

`agent_settled` is not in it. So after a large job completes, the only evidence it completed cleanly is deleted. Live-store evidence — 7 job dirs are exactly 500 lines of boundary events with zero non-boundary types:

```
s-3lycp 500 lines  turn_start/message_*/tool_execution_*/turn_end only   → status ok, exit 0
s-49o21, s-dwcz1, s-hg2aj, s-pfbuk, s-wgp0e, s-xvbop  (same shape)
```

Their `ok` verdicts came from the *fallback above*, not from the marker. Today that is masked by ordering (`patch_exit` derives → patches → truncates, `jobs.py:356-385`), so first classification is usually safe. It stops being safe the moment anything re-derives: a repair command, a manual `job.json` edit, `patch_exit` after F-03, or a `tail` whose completion test greps for a marker that no longer exists (`render.py:368-371`). The same job becomes un-classifiable — and would be classified differently — from an identical file.

**Fix:** add `agent_settled` and `agent_end` to `_BOUNDARY_TYPES` (2 lines). Do it before F-01 so the two compose correctly.

#### F-03 · `patch_exit` is not idempotent · **S2**

The docstring promises idempotence (`jobs.py:338`), and the guard is `if job.has_exit: return job` (`jobs.py:343-344`), where `has_exit` is `exit_code is not None` (`jobs.py:90-91`). But `derive_exit_from_events` can return `("failed", None, None)` (`jobs.py:334`) and `patch_exit` writes that through (`jobs.py:363-365`), leaving `exit_code = None`. Result: every subsequent `status`/`list`/`result` re-reads the whole events file, re-derives, rewrites `job.json`, and re-runs truncation — for up to 30 days (`_ORPHAN_DAYS`, `jobs.py:421`). Live: `s-42er9` and `s-q48mx` are both `failed` / `exit_code=None`. Verified: second `patch_exit` call rewrites the file.

**Fix:** add an explicit `exit_recorded: bool` (or write a sentinel like `-999`) and gate on that.

#### F-04 · `pending` records are immortal · **S2**

`_spawn_background` writes a `pending` job *before* spawning (`spawn.py:515-526`) and only sets `running` + pid after (`spawn.py:571-581`). If the CLI is killed in that window, or `Popen` raises (`spawn.py:561-567` re-raises after closing fds), the record stays `pending` with `pid=None` forever:

- `patch_exit` → `check_liveness` → `"unknown"` (no pid, `jobs.py:221-222`) → returns without patching (`jobs.py:351-353`).
- `sweep_old_jobs` skips non-terminal statuses (`jobs.py:454-455`).
- `list` renders it as `PENDING` forever.

There is no env-var test seam for this path either (see F-18), so it is untestable without patching module globals. Fix: sweep `pending`/`running` records with no live PID older than a threshold, and mark them `failed` with a `spawn_failed` reason before the sweep removes them.

#### F-05 · Unreadable records are invisible *and* unsweepable · **S2**

`read_job` catches `(JSONDecodeError, TypeError, KeyError)` and returns `None` (`jobs.py:153-163`). Every caller then skips `None` — `list_jobs` (`jobs.py:406-407`) and `sweep_old_jobs` (`jobs.py:450-452`). A `job.json` written by a different schema version is therefore permanent: not listed, not swept, not diagnosable. Two live directories are in exactly this state, written by an older record format:

```
s-8l121  keys=['id','prompt_file','cwd','mode','model','spawned_at','task','pid','proc_start_time']   → read_job() -> None
s-enhcl  same schema, 7.2 MB of events                                     → read_job() -> None
```

**Fix:** distinguish "absent" from "present but unreadable"; log/quarantine the latter into a directory the sweeper *will* delete.

### B. Process lifecycle

#### F-07 · Background `--timeout` is a no-op · **S2**

`--timeout` is accepted by `spawn_cmd` (`cli.py:148-150`), stored on the job (`spawn.py:519`, `jobs.py:67`), displayed in the model, and read by nothing: the only enforcement in the package is `proc.wait(timeout=...)` inside `_run_pi` (`spawn.py:463`), which only runs in sync mode. `grep -rn "\.timeout" src/my_extensions/subagent/` finds no consumer.

The skill asserts the opposite — *"Use `--timeout` to set an explicit bound (CLI enforces via SIGTERM to the group at the deadline)"* (`SKILL.md:185`) — and the module docstring claims `AbortSignal.timeout` is forwarded as SIGTERM to the group (`spawn.py:12-13`), which is also untrue (`spawn.py:465-467` does `proc.kill()`, i.e. SIGKILL to the child PID).

An agent that reads the skill will believe a background job is bounded. It is not. Live job `s-02ayk` carries `timeout: 600` in its record; nothing would have stopped it.

**Cheapest correct fix (no daemon needed):** have the store-touching commands (`list`, `status`) enforce deadlines during their existing `patch_exit` pass — if `status == running` and `now - spawn_time > timeout`, SIGTERM the group, then SIGKILL after a grace period. Without a daemon this is lazy, not timely: the bound holds as long as somebody looks. Document that honestly. The alternative is a `subagent supervise --watch` daemon — larger, and the design doc explicitly rejected a daemon (`docs/plans/subagent-cli.md:213-217`).

#### F-08 · Sync timeout kills one process, leaks the tree · **S2**

```python
# spawn.py:463-467
try:
    code = proc.wait(timeout=timeout_s)
except subprocess.TimeoutExpired:
    proc.kill()          # SIGKILL to the child PID only
    code = proc.wait()
```

The child is a session/group leader (`start_new_session=True`, `spawn.py:491`), so its grandchildren are in the same group — and `proc.kill()` does not reach them. The CLI then abandons the pipe readers after 1 s (`spawn.py:470-471`) and exits, so the survivors get `EPIPE`/`SIGPIPE` at best and keep running at worst, with the side effects (file writes, background commands) the timeout was supposed to stop. This contradicts `spawn.py:4-6`, `docs/plans/subagent-cli.md:145-150` ("SIGTERMs the recorded process group… No orphan class remains by accident") and `SKILL.md:190-196`.

**Fix:** `os.killpg(os.getpgid(proc.pid), SIGTERM)`, join readers, then `SIGKILL` the group after a grace period. Same code should serve F-09.

#### F-09 / F-10 · `kill` is best-effort and unguarded · **S2**

`kill_job` sends `SIGTERM` to `job.pgrp`, falls back to `job.pid`, and returns `True` if the signal was *delivered* (`spawn.py:596-606`). It never escalates to `SIGKILL`, never re-checks liveness, and `kill_cmd` reports "Sent SIGTERM" without confirming death (`cli.py:392-397`). A subagent that installs a `SIGTERM` handler (or is blocked in an uninterruptible syscall) is reported as killed and remains running — and `list` will keep showing it `RUNNING`, because it is.

Worse, `kill_job` never consults `check_liveness` before `os.killpg` (`spawn.py:590-600`). The PID path is guarded by `start_time` (`jobs.py:241-245`); **the process-group path has no equivalent guard**. A stale `pgrp` that the kernel has recycled gets SIGTERMed along with whatever now lives there. Combined with the misleading orphan hint (F-32), an agent asked to "kill the orphaned job" is being pointed at exactly this path.

**Fix:** check liveness first; refuse (with a distinct message) if the PID is dead/reused; SIGTERM → poll → SIGKILL; report the verified outcome.

#### F-11 · PID-reuse guard degrades silently · **S3**

```python
# spawn.py:576-580
try:
    start_time = _jobs._read_proc_start_time(proc.pid)   # private symbol
    job.start_time = start_time
except Exception:
    job.start_time = None
```

and

```python
# jobs.py:243-245
if recorded_start is not None and current_start != recorded_start:
    return "dead"
```

If the read fails, the guard is skipped and a recycled PID reads as `live` — the job stays `RUNNING` indefinitely. A missing guard should mean `unknown`, not `live`. (Reaching into `jobs._read_proc_start_time` from `spawn.py` also means a rename in `jobs.py` breaks `spawn.py` silently.)

#### F-13 · `stderr.log` is a write-only file · **S2**

Background mode redirects pi's stderr to `<job>/stderr.log` (`spawn.py:543`) and stores the path helper (`jobs.py:179-180`). No command ever reads it — `grep -rn stderr_path src/my_extensions/subagent/` matches only `spawn.py`. For a crashed or misbehaving pi, stderr is *the* diagnostic, and the CLI's own `peek`/`result`/`status` all omit it. Cheap fix, disproportionate value.

#### F-15 · Bounded growth is bounded in events, not bytes · **S2**

Truncation keeps the last 500 *boundary* events (`jobs.py:483`, `jobs.py:516`). The delta stream dominates bytes: `s-jsa3g` has 348 boundary events and 776 `message_update` deltas across 9.2 MB, so it is **not truncated at all** despite being the second-largest file in the store. The store is currently 72 MB for 34 jobs, of which 9 directories are permanently unsweepable (F-05). Combined with F-07 (no background timeout), a job that loops for days writes an unbounded log.

### C. Store, reentrancy, idempotency

#### F-16 · The store is not atomic and not locked · **S2**

```python
# jobs.py:170-172
def _write_job(job: Job) -> None:
    path = _job_dir(job.id) / "job.json"
    path.write_text(json.dumps(job.to_dict(), indent=2), encoding="utf-8")
```

`write_text` truncates then writes. A concurrent reader — a second terminal running `status`, or the poll loop inside `result` (`cli.py:356-363`, which re-reads every second) — can observe a truncated file. `read_job` swallows the decode error and returns `None` (`jobs.py:160-163`), and the three callers each respond differently and badly:

| caller | consequence |
|---|---|
| `status_cmd` (`cli.py:270-271`) | "Job s-xxxxx not found." — the job exists |
| `list_jobs` (`jobs.py:406-407`) | silently vanishes from the listing |
| `result_cmd` (`cli.py:361-362`) | "Job disappeared" + exit 1 — after a possibly 10-minute wait |

There is no lock, so the read-derive-write cycle in `patch_exit` (`jobs.py:346-385`) is not atomic either: two callers can both derive, both patch, and the second write wins; `truncate_events_file` is a read-modify-write on a file a live child may still be appending to.

This repo already solved this: `src/my_extensions/utils/fs.py:16 write_json(..., atomic=True)` writes to a sibling temp file and `os.replace`s. The subagent store predates it and does not use it. **Fix: one-line swap** plus a `flock` on the job dir if concurrent patchers matter.

#### F-17 · No idempotency, no dedup, no resume · *design*

`_generate_id` is `random.choices` over 37 chars (`jobs.py:37-40`), called unconditionally by `create_job` (`jobs.py:120-122`). There is no prompt hash, no cwd scoping, no `--resume`. `pi --resume <job-id>` works because the job id *is* the pi session id (`spawn.py:536`, `models.py:176-177`), but the CLI exposes no way to use it, and only for background jobs (`SKILL.md:307`).

So: agent dispatches a task → session dies → agent re-dispatches the identical prompt → a new session redoes every side effect, including the commits the first run had already made. This is the ordinary "safe retry" question and the answer today is **no guard whatsoever** — there is nothing to dedup against and no partial state to resume from.

I would *not* solve this in t-wulm8l. The preconditions are wrong: with F-01 unfixed, a retry decision is made on data ("it said ok") that is unreliable, so dedup would compound the error rather than contain it. Fix detection first, then revisit. If Gen wants a stopgap, the cheap 80% is a prompt-hash lookup against jobs younger than N minutes with a clear "an equivalent job `s-xxxxx` is <status>" message — advisory, not a block.

#### F-19 · The TTL sweep runs in one place, not three · **S3**

`sweep_old_jobs`'s docstring says *"Run on any command that touches the store (create_job, list_jobs)"* (`jobs.py:424-431`), and the design doc says `spawn`/`list`/`status` (`docs/plans/subagent-cli.md:63-70`). Only `list_jobs` calls it (`jobs.py:397`). `create_job` (`jobs.py:114-149`) and `status_cmd` (`cli.py:259-283`) never sweep, so `--retention` on those commands (`cli.py:183`, `cli.py:268`) sets a module global that only affects a future `list`.

### D. Batch

#### F-20 · Empty batch is an uncaught `ValueError` · **S2**

`workers = min(parallelism, total)` (`spawn.py:396`) is `0` for an empty prompt list, and `ThreadPoolExecutor(max_workers=0)` raises. Validation upstream accepts it: `isinstance(prompt_list, list)` is true for `[]` and `all(...)` over an empty list is vacuously true (`cli.py:200-202`). Reproduced:

```
--- empty batch, parallelism=1 (default):
  RAISED ValueError: max_workers must be greater than 0
```

`subagent spawn --prompts '[]'` → Python traceback, exit 1. Two-line fix.

#### F-21 · One task's exception destroys the whole batch · **S2**

`worker` has no exception handling (`spawn.py:346-393`), and `future.result()` re-raises into the main loop (`spawn.py:401`). `ThreadPoolExecutor.__exit__` then *waits for every already-queued task* — so the remaining tasks run to completion, burning the full timeout budget — before the traceback is printed and **all** results are discarded. Reproduced with a spawn function that raises on the first call:

```
RAISED FileNotFoundError; spawn attempts=3 (queued siblings ran: True)
```

The realistic trigger is narrow but real: `pi_which()` succeeds at pre-flight (`spawn.py:108-114`) and the binary disappears or becomes non-executable before `Popen` — `uv tool install` running concurrently, a mise switch, the SEA-binary class documented in `CLAUDE.md`. **Fix:** wrap the body of `worker` in `try/except`, record `status="failed"` with `error_message`, and let the batch finish. This one also unblocks testing F-04 and F-07.

#### F-22 · `--on-failure abort` doesn't stop anything in flight · **S2**

Every task is submitted up front (`spawn.py:397-398`) and the abort flag is only consulted at worker entry (`spawn.py:348`). Consequences: with `--parallelism >= total` (e.g. `--parallelism 4` on a 3-task batch — a likely agent choice), `aborted` is always `False` at entry and `abort` is a no-op; with `parallelism < total`, up to `parallelism - 1` already-running tasks are unaffected. Nothing is ever cancelled or killed. The existing test (`tests/subagent/test_spawn.py:243-266`) asserts `"skipped" in statuses or "failed" in statuses`, which passes under either behaviour — it does not actually pin the contract.

#### F-24 · No partial-progress record · *design*

Sync batch never touches the job store (`spawn.py:330-413`), so a batch killed by a crashed CLI or a reboot leaves no artefact of which tasks completed. There is no batch id, no manifest, no per-task job record, no retry. The agent's only recovery is to re-run the whole batch and double-execute every side effect from the tasks that *did* finish. This is the batch analogue of F-17 and belongs in the same "later" bucket — but note it interacts with `--on-failure`: today the only partial-progress information is the rendered markdown, which is gone the moment the CLI dies.

### E. Sync mode — the least protected path, and the default

#### F-26 · Sync spawns are invisible and unkillable · **S1**

`_spawn_sync_single` builds argv **without** a session id and never creates a job:

```python
# spawn.py:291
argv = build_pi_argv(prompt, resolved, pi_bin=pi_bin)   # no session_id=…
```

(background passes `session_id=job.id` at `spawn.py:536`.) Consequences for the default mode: no job id → `list` cannot show it, `status`/`peek`/`result`/`kill` cannot address it; no `--session-id` → no `pi --resume`; no `events.jsonl` → no post-mortem; the whole run is a single blocking bash call. When a 25-minute sync job goes wrong, the agent's only options are "wait" or "kill the bash tool call" — and per `docs/plans/subagent-cli.md:145-150` the intent was that killing the CLI takes the child with it, which F-08 shows it does not (only the direct child).

**Fix:** mint the job id in both modes; write a record before spawning in both modes. This is the single highest-leverage change for recoverability and it also unifies F-27/F-28.

#### F-27 / F-28 · Sync success is judged differently, and the judge is broken · **S1**

Sync status comes from the exit code alone (`spawn.py:303-308`):

```python
if killed:      status = "killed"
elif code == 0: status = "ok"
else:           status = "failed"
```

Background status comes from the event stream (`jobs.py:257-334`). Same child, same flags, two definitions of success — and neither consults the other's evidence. (Observed live divergence: `s-49o21` was recorded `yolo=False` and hit `[permission-gate] … edits will be BLOCKED` on stderr, yet finished `ok`.)

Worse, sync's final-answer extractor parses a shape pi does not emit. `_extract_final_answer` looks for:

```python
# spawn.py:251-261
if last_event is None: return None
if last_event.get("type") == "message" and last_event.get("role") == "assistant":
```

Real pi `--mode json` emits `message_start` / `message_end` / `message_update`, with the role inside a nested `message` object — which is exactly what the *background* parser reads (`jobs.py:299-307`). Across the 34 live event files the whole corpus contains exactly **one** `{"type":"message"}` event, and it came from a test fake. Result, measured against four real production streams:

```
s-02ayk  1.6 MB -> _extract_final_answer (SYNC path): None
s-jsa3g  9.6 MB -> None
s-rb7es  3.8 MB -> None
s-zmfjd  4.1 MB -> None
```

So **sync spawn has never surfaced a final answer in production** — `render_single` falls through to dumping the raw JSON event stream, truncated at 200 KB (`render.py:96-107`, `render.py:12-13`). An agent consuming sync results is scraping megabytes of JSON to find the answer, and there is no machine-readable mode to make that reliable (F-31).

**Fix:** delete `_extract_final_answer` and reuse the (correct) event parser. Small change, removes a whole class of "the answer looks empty/wrong" confusion.

#### F-29 · Uncapped in-memory buffering under parallelism · **S2**

`_run_pi` accumulates stdout into a list of chunks until the child exits (`spawn.py:436-455`), then joins the reader threads with a 1 s cap (`spawn.py:470-471`). Real streams reach 9.5 MB; at `--parallelism 16` that is ~150 MB of Python `bytes` objects plus the JSON decode in `derive`/`extract`, in a process that may itself be inside a memory-pressured agent host. The 200 KB cap is applied only at render time (`render.py:96-107`), long after the memory is spent. This is an OOM path that ends as an OOM-killed subagent — i.e. it feeds F-01.

#### F-30 / F-31 · Exit codes and `--json` · **S3**

`spawn_cmd` maps only `SpawnError` to exit 1 (`cli.py:251-252`). A run where every task failed still exits 0 with a markdown body saying `❌ FAILED`; an agent gating on `$?` cannot detect it. And `--json` is declared (`cli.py:168-169`) and never referenced in the function body — a no-op flag, while the skill advertises `--json` on every command (`SKILL.md:28`).

### F. Surfacing

#### F-32 · The orphan warning says the opposite of the truth · **S3**

```python
# cli.py:438-439
typer.echo(f"⚠️  {len(orphaned)} orphaned job(s) detected — these processes may still be running.")
typer.echo("   Run `subagent kill <id>` to terminate them.")
```

`orphaned` is assigned only after `check_liveness` returned `dead`/`unknown` (`jobs.py:346-370`), i.e. the recorded PID was **verified gone**. Following the advice produces "Could not signal job s-xxxxx (process already gone)" (`cli.py:396`) — or, worse, hits F-10's unguarded `killpg`. The count is also computed *after* the `[:limit]` slice (`cli.py:431-435`) with running jobs sorted first (`cli.py:426-430`), so under `--limit 20` the orphans are exactly the rows that get pushed out.

#### F-33 / F-34 / F-37 · The polling path is the least repairing one · **S3/S4**

`peek` reads the events file directly (`cli.py:285-303` → `render.py:196`), never calling `patch_exit`. `tail` reads `job.json` but never patches it (`render.py:321-381`). Only `status`, `result` and `list` heal a stale record (`cli.py:274`, `cli.py:364`, `jobs.py:402`). The skill tells the agent to use `peek` for progress checks (`SKILL.md:129-152`) — so the recommended polling loop is the one that keeps reporting a dead job as `RUNNING`.

`tail --timeout 0`, documented as "read once and exit immediately" (`SKILL.md:160`), yields nothing — the deadline is evaluated before the first read (`render.py:349-355`). Verified: 0 chunks at `0.0`, 1 chunk at `0.2`. The legacy `render_tail` wrapper (`render.py:386-392`) takes no timeout parameter at all, so it always blocks for up to 60 s.

And tail's completion test is a raw substring scan:

```python
# render.py:368-371
content = events_file.read_text(...)
if "agent_settled" in content:
    os.close(fd); return
```

Any assistant message that merely *mentions* the string ends the follow early. This is not hypothetical: the live file `s-1dc1i` contains **13** occurrences of the substring `agent_settled` and exactly **one** real `agent_settled` event — the extra 12 are inside tool payloads from the agent reading this very codebase.

---

## What is unclear from the code

Stated rather than guessed:

- **Is `agent_settled` universal for clean completion?** No. Across the 34 live job directories there are 21 `agent_start` but only 18 `agent_end` and 18 `agent_settled` events. Some streams end at `turn_end`. I could not determine from the store alone whether those three terminated cleanly or were killed — which is precisely F-01. The fallback at `jobs.py:326-327` was presumably added because the marker proved unreliable; that instinct was right, but the fallback is the wrong shape (it guesses "ok" instead of "unknown").
- **Does pi emit an `error` event on crash?** Never observed: **zero** `{"type":"error"}` events across all 34 files. The three real production failures (`s-42er9`, `s-cysqj`, `s-q48mx`) were all classified via the *no-final-answer* path (`jobs.py:334`), never the error branch (`jobs.py:330-332`). That branch should not be treated as a safety net.
- **Was any job actually lost?** Unanswerable from the store — there is no exit-code record for background jobs by construction (`spawn.py` never waits on the child), so the only forensic evidence is `events.jsonl`, which truncation has already rewritten for the largest jobs (F-02).
- **`s-tm52m` and `s-xokk0` are genuinely running** (PIDs 358139 / 372615 alive, `comm` = `pi`), so the current store has no false `RUNNING` at this moment. That is luck of timing, not a guarantee: nothing reaps stale records unless a command looks.
- **Is the 200 KB inline cap (`render.py:12`) enough for an agent?** Unclear and not a fault-tolerance question; flagged only because F-28 makes it the *only* thing a sync caller gets.

---

## Recommended sequencing for t-wulm8l

### Phase 1 — honest detection & cleanup (all small; ~1 focused pass)

Do these first and together. They are individually tiny, they mutually reinforce (F-01 needs F-02 to not regress), and until Phase 1 lands nothing else can be trusted — including any retry/dedup work.

| Order | Item | Size | Why here |
|---|---|---|---|
| 1 | **F-02** add `agent_settled` + `agent_end` to `_BOUNDARY_TYPES` | small | Two lines; stops the evidence from being destroyed. Must precede any change to the classifier's inputs. |
| 2 | **F-01** require the completion marker; introduce `incomplete` (or drop the "final answer ⇒ ok" fallback) | small | The headline defect. Reproduced; the fix is a 3-line change in `derive_exit_from_events` + one status in the `Literal` (`jobs.py:50`). |
| 3 | **F-16** atomic `job.json` writes via `utils/fs.py:16 write_json(atomic=True)` | small | The helper already exists and is tested; this is a swap. Removes "job not found" during concurrent use. |
| 4 | **F-03** separate "exit recorded" from `exit_code is not None` | small | Makes `patch_exit` actually idempotent as documented, stops per-poll rewrite churn on failed jobs. |
| 5 | **F-04 + F-05** sweep/quarantine `pending`, `running`-without-pid, and unreadable records | small | Closes the permanent store leaks. Also bounds disk for the two 7 MB legacy dirs. |
| 6 | **F-13** surface `stderr.log` in `status`/`result` | small | Highest diagnostic yield per line changed; agents stop guessing from a truncated event tail. |
| 7 | **F-28** delete `_extract_final_answer`, reuse the event parser | small | Makes sync mode return an actual answer. Depends on nothing. |
| 8 | **F-20 + F-21** empty-batch guard + per-task exception capture | small | Two crash-to-traceback paths in batch; also the prerequisite for testing 9. |
| 9 | **F-30** non-zero exit when no task succeeded | small | Gives the agent a machine-readable failure signal without `--json`. |

### Phase 2 — cleanup correctness & lifecycle (small–medium)

| Item | Size | Note |
|---|---|---|
| **F-08** kill the process group on sync timeout (SIGTERM → grace → SIGKILL) | small | One shared helper with F-09; also closes the "killed the CLI, orphaned the tree" hole the design doc claims is closed. |
| **F-09 + F-10** `kill`: liveness check, escalation, verified-death reporting | small–medium | Needs the helper from F-08. |
| **F-07** background `--timeout` | medium | Minimum viable: enforce lazily inside the existing `patch_exit` pass in `list`/`status`, and **fix the skill text** in the same change so it stops promising daemon-grade enforcement. |
| **F-26 + F-27** job record + session id + one shared classifier for sync | medium | The structural fix for sync mode. Sequence after Phase 1 so the classifier is already correct. |
| **F-22** real abort semantics (cancel pending, kill running) | medium | Needs the group-kill helper. |
| **F-19** sweep from `create_job` as documented | small | Trivial; do it whenever, but it's a behavioural change to spawn, so it belongs in a reviewed commit. |
| **F-32 + F-34 + F-37 + F-33 + F-36 + F-30/F-31** | small each | Surface/diagnostics cleanup batch; do last so it documents the final behaviour. |
| **F-11 + F-12 + F-14 + F-15 + F-23 + F-25 + F-35** | small each | Individually trivial; no sequencing constraints. |
| **F-18** `SUBAGENT_STORE` env override | small | Also fixes the remaining test-hygiene hazard from `docs/plans/subagent-cli-review.md:255-263` (F-1) without patching module globals. |

### Phase 3 — bigger design questions (**not** t-wulm8l; propose separately)

1. **Resume / idempotency (F-17).** Now that job id == pi session id for background jobs, `subagent resume <id>` is cheap to *expose* (`pi --resume <id>`), but deciding when to resume vs. re-dispatch — and what "already done" means for a task with side effects — is a product decision. Needs the Phase 1 detector to be trustworthy first.
2. **Batch manifests (F-24).** Per-task job records + a batch id so an interrupted fan-out is resumable and a retry doesn't double-execute. Genuinely a new subsystem.
3. **A supervisory timeout mechanism (F-07, properly).** If lazy enforcement on `list`/`status` is deemed too weak, this is a daemon — which `docs/plans/subagent-cli.md:213-217` deliberately rejected. Reopening that decision should be explicit.
4. **Streaming instead of buffering (F-29)**, for very long jobs at high parallelism.
5. **`--json` done properly (F-31)** — the right surface for structured fault reporting, but it's a feature, not a patch.

---

## Appendix A — how these claims were verified

Read-only. No repository file was modified (`git status` shows only pre-existing unrelated modifications from other work).

- **Static:** full read of `cli.py` (447 L), `spawn.py` (623 L), `jobs.py` (519 L), `models.py` (202 L), `render.py` (440 L), `tests/subagent/` (1 245 L), `skills/subagent/SKILL.md` (317 L), `docs/plans/subagent-cli.md` (277 L), `docs/plans/subagent-cli-review.md` (263 L). Grep sweeps for every claim of the form "nothing reads/writes X".
- **Live store inspection** (`~/.pi/agent/subagent-jobs/`, 34 dirs, 72 MB): per-job dump of `job.json` status/exit/pid/pgrp plus a full event-type histogram. This is where F-02 (7 truncated dirs with no `agent_settled`), F-03 (2 `failed`/`exit_code:None` jobs), F-05 (2 unreadable legacy records), F-07 (`timeout:600` stored, unenforced), F-15 (9.2 MB file under the boundary threshold) and F-37 (13 substring hits vs 1 real event) come from.
- **Runtime probes** in `/tmp`, all with `jobs.STORE_ROOT` monkeypatched to a temp dir so the real store was never written:
  - `spawn_batch([])` → `ValueError: max_workers must be greater than 0` (F-20).
  - 3-task batch with a raising spawn function → `FileNotFoundError` propagates, 3 spawn attempts made, all results lost (F-21).
  - per-task `duration_ms` → `[0, 0, 0]` (F-23).
  - background SIGKILL mid-run, two variants (with/without a prior assistant message) → `ok`/0 vs `orphaned` (F-01).
  - `_fetch_impl` passed to a background spawn was ignored — a real child spawned despite the injected failure (the DI seam at `spawn.py:538` is dead; `spawn.py:561` calls the closure instead).
  - `patch_exit` twice on a `failed`/`exit_code:None` job → file rewritten (F-03).
  - `tail_events(timeout_s=0)` → 0 chunks; `timeout_s=0.2` → 1 chunk (F-33).
  - `_extract_final_answer` on 4 real event files (1.6–9.5 MB) → `None` for all (F-28).
- **Not verified empirically** (no safe way to do so without code changes or disturbing live state): the non-atomic `job.json` read race (F-16 — argued from `write_text` semantics and the three callers' error paths), PGID recycling under `kill` (F-10 — argued from the absence of any guard in `kill_job`), and cross-reboot PID/start-time coincidence (F-14 — reasoned from `/proc/<pid>/stat` field 19 being boot-relative).