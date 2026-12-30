# Subagent CLI: design & coding plan

> **⚠️ Deprecation notice (2026-10-21):** The TypeScript pi extension at
> `extensions/subagent/` has been retired and deleted. The subagent CLI is now
> a Python subpackage in the my-extensions package (`subagent` command, see
> `src/my_extensions/subagent/`). All functionality is preserved and extended:
> stateless background jobs, live event logs, model catalog, process-group
> kill semantics, and TTL-sweep bounded growth. Use `uv tool install -e .` from
> the repo root to install. The skill at `skills/subagent/SKILL.md` documents
> the full command surface.

Status: design settled 2026-10-20, not yet coded.

Replaces the `extensions/subagent` pi TS extension with a stateless Python
CLI in the my-extensions package. Tasks covered: t-1ef7hr (thin CLI),
t-0drcug (background spawn + caller checks progress/output), t-et8sq6
(configurable models per spawn). Companion queued: t-sy1nwx (agent
self-callback / timed wake-up) is the natural pairing for the no-daemon
polling model.

## 1. Problems with the current tool

1. **Extension-coupled.** All logic (validation, pooling, timeout,
   rendering) is TypeScript inside a pi extension; unusable from scripts,
   cron, other agents, or other harnesses.
2. **Blocking-only.** A tool call blocks up to the 30-min timeout cap. No
   progress is visible while it runs — the "is it hung?" failure: a job on
   a cloud model shows no output and no GPU activity, looks dead.
3. **Orphaning on force-stop.** `proc.kill("SIGTERM")` targets the child's
   own PID; killing the *tool process* orphans the child, which keeps
   working and clobbering the same tree the main agent edits. Observed
   incident 2026-10 (subagent and main agent overriding each other).
4. **No resume, no identity.** Each `pi -p` run is ephemeral; there is no
   job id, no record, no way to inspect what a delegated agent did.

## 2. Design posture

- **Stateless CLI, stateful job store.** One-shot commands; state on disk;
  the OS process table is the liveness source of truth. No daemon.
- **Blocking is a flag, not a property.** `spawn` (sync) replicates today's
  block-and-return; `spawn --background` returns a job id immediately and
  the caller keeps working.
- **Job id = pi session id.** The CLI mints a short id (genesis-style,
  `s-` + 5 lowercase alphanumerics, e.g. `s-7k2mf`) and passes it to pi as
  `--session-id`, so the subagent's full conversation lands in a known
  session file. Bonus: `pi --resume <job-id>` becomes possible.
- **Live events via fd redirection, not a pump.** pi is spawned with
  `--mode json`; its stdout is opened directly to the job's
  `events.jsonl`. Pi writes the file itself. No pipe, no writer process.
  `--mode json` is *required* in the design: without it the file would be
  empty until completion and peek/liveness are impossible.
- **Peek is structured.** Last N JSON events (tool calls, messages) —
  better than screen text, no tmux pane parsing.

## 3. Job store layout

Global registry (jobs reference arbitrary cwds):

```
~/.pi/agent/subagent-jobs/<jobid>/
  job.json        # id, prompt, params, resolved model, cwd, PID,
                  # process start time, spawn time, mode, status,
                  # exit code (absent until exit detected)
  events.jsonl    # pi --mode json stream (stdout redirection)
  stderr.log      # pi stderr
```

Liveness: check `os.kill(pid, 0)` + compare `/proc/<pid>` start time
against the recorded start (PID-reuse guard).

Lazy status patch: because the spawning CLI exits (background mode),
nothing records the exit code. `status`/`peek`/`list` detect
"process gone, no exit recorded", derive the outcome from the last event
in `events.jsonl` (pi's final message), and idempotently patch
`job.json`. Write-on-read is the price of no-daemon; it is idempotent.

**Bounded growth (no daemon, lazy):** `events.jsonl` is a live peek
window, not the archive — the archive is the pi session file (job id =
session id), resumable via `pi --resume <id>`. Two mechanisms, both on the
same lazy paths:

1. **Truncate-on-completion.** At the lazy exit patch (first command after
   the process dies), after extracting the final answer into `job.json`,
   truncate `events.jsonl` to its last 500 events. `peek` keeps working as
   a post-mortem tail; the full replay lives in the session file.
2. **TTL sweep.** Any command touching the store (`spawn`, `list`,
   `status`) runs a cheap O(jobs) sweep: terminal-state job directories
   older than the retention window (default 7 days, `--retention` flag)
   are deleted outright. Orphans get 30 days (they're worth investigating).

Steady state: a handful of live jobs plus up to a week of completed jobs,
each truncated. Bounded, self-cleaning, zero new machinery.

**Orphans:** `job.json` says running, PID check says dead, no exit
recorded → surfaced as `ORPHANED` by `list`. The 2026-10 zombie class
becomes visible instead of silently clobbering trees.

## 4. Kill semantics (fixes orphaning)

Spawn the child in **its own process group** (`start_new_session=True`).
The CLI traps SIGINT/SIGTERM and forwards SIGTERM to the *group*, so
force-stopping the CLI takes the child with it. `subagent kill <id>`
SIGTERMs the recorded process group. No orphan class remains by accident.

## 5. Model catalog (t-et8sq6)

pi's CLI already exposes `--provider`, `--model` ("provider/id", optional
`:<thinking>`), `--thinking`, `--list-models`. The CLI layer is a
convenience mapping over that.

Catalog file, two fixed locations (no directory traversal), first found
wins:

```
<cwd>/.pi/subagent/models.yaml        # workspace
~/.pi/agent/subagent/models.yaml      # global
```

YAML (matches `external-clis.yaml` convention):

```yaml
default: big-cloud
models:
  big-cloud:
    provider: openai
    model: gpt-x-large
    thinking: low
  local-fast:
    model: archdesktop/dirk-qwen3-8-27b-ud
```

Resolution chain:

1. `--model` given, name found in catalog → resolve to
   `--provider`/`--model`/`--thinking`, pass to pi.
2. `--model` given, no catalog or name not found → pass the raw string
   straight to pi `--model`. Warn on stderr if a catalog exists but the
   name wasn't in it (typo visibility). If pi rejects it, it fails —
   that's fine.
3. `--model` omitted, catalog exists with `default:` → use the default
   entry.
4. No catalog, or catalog without `default:` → pass **nothing** to pi;
   pi's system default applies (today's behaviour). Deliberately *not*
   "first entry in file" — file order must never silently pick a model.

`subagent models` prints the configured catalog (and which location it
read from, or that none was found); `subagent models all` additionally
wraps `pi --list-models` to show the raw resolvable universe.

## 6. Command surface

```
subagent spawn       [--prompt TEXT | --prompts FILE/JSON]
                     [--model NAME] [--provider P] [--thinking L]
                     [--cwd DIR] [--timeout S] [--yolo]
                     [--background] [--parallelism N] [--on-failure continue|abort]
subagent status <id>        # derived state, last event, elapsed, model, cwd
subagent peek <id>          # digest: last N boundary events (default 20), rendered
subagent tail <id>          # human view: live-rendered stream (blocks, tail -f)
subagent result <id>        # final output + exit code (waits if running)
subagent kill <id>          # SIGTERM the process group
subagent list [--active]    # running (live) + recent (≤20) + orphans
subagent models [all]       # catalog / catalog + pi --list-models
```

Spawn keeps today's validated semantics: exactly one of prompt/prompts,
per-task timeout (no hard cap in background mode; the 1800s cap was a
property of blocking tool calls, not of jobs), yolo =
`PI_PERMISSION_AUTO=1` env injection, batch via `concurrent.futures`
ThreadPoolExecutor.

**Peek rendering — digest, not raw stream.** The jsonl is ~90% delta
noise (`message_update` fragments; measured: 1071 of 1323 events in one
40-min job), and `tool_execution_end` carries full tool *results*
(file contents). Never return raw lines to the agent:

- `peek` (default): build a compact activity log from **boundary events
  only** — `message_start`/`message_end`, `tool_execution_start`/`end`,
  `turn_start`/`end`. Deltas are ignored. One line per item: time, tool
  name + args summary (or assistant text truncated ~120 chars). ~50 lines
  for a 40-min job is the token budget.
- `peek --full`: same structure, includes tool result payloads truncated
  to 2KB each ("what did it just see?").
- `status`: one cheap line — turn count, last tool started, elapsed,
  bytes streamed. Safe to poll constantly.
- `tail`: the *human* view — renders deltas live in a terminal. Agents
  get the digest; humans get the over-the-shoulder feel.

Consequences: the truncate-on-completion keeps the last 500 **boundary**
events, not raw lines; final-answer extraction reads the last
`message_end` (assistant role), which is self-contained.

`list` output sketch:

```
s-7k2mf  RUNNING   14m02s  big-cloud   /home/gentran/.../genesis-productivity
         "Audit test suite for tmux leakage"
s-3aa02  OK        11m38s  local-fast  "Fix ntfy CLI tagging"
s-81mzp  ORPHANED  unknown exit  43m   "Refactor auth module"
```

## 7. Rejected options (recorded deliberately)

- **tmux per job.** Live TUI pane and human `attach` are its real values,
  but pane text is lossy, tmux sessions are a new leak surface (see the
  2026-10 tmux-leakage audit on the test suite), and everything it shows
  is available structured via `events.jsonl`. Keep as a possible later
  `--watch` flag if Gen wants peering-over-the-shoulder; not in v1.
- **Folder lock (refuse to start a job in a cwd with a live job).**
  Rejected 2026-10-20 on Gen's call ("bad vibe"). Consequence accepted:
  clobber protection rests on process-group kill + discipline (agent runs
  `subagent list --active` before working in a repo with subagent
  history). Parallel jobs in one cwd are now explicitly allowed. If an
  actual clobber incident happens, resurrect the lock deliberately.
- **Resident daemon.** Not needed: registry, liveness, kill, and peek are
  all derivable from files + /proc. Push is unavailable (no daemon); the
  agent polls, or t-sy1nwx (self-callback) provides timed wake-ups later.
- **Keeping the TS extension as a thin adapter.** Rejected for
  consistency: every other tool in this stack is a Python subpackage used
  via bash; the extension's promptGuidelines migrate to a skill + the
  bootstrap snapshot. The extension directory is deleted (or archived)
  when the CLI lands.

## 8. Coding plan

Phase 0 — package scaffold
- New subpackage `my_extensions/subagent/`: `cli.py` (typer app),
  `jobs.py` (store: create/read/patch job.json, liveness, orphan
  detection), `spawn.py` (child process, process group, env injection,
  redirection), `models.py` (catalog load + resolution chain),
  `render.py` (markdown/text for status/peek/list).
- Register in `SUBPACKAGES` in `__init__.py` (cli_command `subagent`);
  zero other plumbing needed (umbrella dispatch is generic).
- Tests first: `tests/subagent/` — job store round-trip, liveness
  detection with fake PIDs, PID-reuse guard, catalog resolution (all 4
  chain branches), argv building. Liveness tests must be hermetic
  (no real pi, no real long-running children — use `sleep`/`cat` as
  stand-in executables via a test-only override of the pi binary).

Phase 1 — sync spawn (parity)
- `subagent spawn` blocking, single + batch, timeout, yolo, parallelism,
  on_failure — port behaviour from `tools/spawn.ts` (its `spawn.test.ts`
  is the spec). `--mode json` always; final result = last event's final
  answer, falling back to the session's last assistant message.
- Acceptance: today's extension use cases reproduce from bash.

Phase 2 — background + inspection
- `--background`: return job id; `status`, `peek`, `tail`, `result`,
  `kill`, `list` (running/recent/orphaned).
- Lazy exit patch; orphan surfacing.
- Acceptance: spawn a 30s job in the background, peek at 10s (see live
  events), kill at 20s (child group dies, no orphan), list shows it
  cleanly. Force-kill the *CLI* mid-sync-spawn: child must not survive.

Phase 3 — models
- Catalog file parsing, 4-branch resolution chain, `models` /
  `models all` commands, stderr warnings.
- Acceptance: all four chain branches covered in tests with a temp
  catalog; `models all` works with real pi.

Phase 4 — docs, skill, migration
- `skills/subagent/SKILL.md`: command grammar, the sync-vs-background
  doctrine (long work = background + peek; blocking only for short
  jobs), the pre-work `list --active` check, model vocabulary.
- Bootstrap snapshot entry (auto via `my-extensions info`).
- Delete/archive `extensions/subagent/`; note in repo docs.
- Update `spawn_pi_agent` references in any skills/AGENTS.md that teach
  the old tool.

## 9. Open questions (settled unless noted)

- Job id charset: `s-` + 5 lowercase alnum — settled, matches genesis
  style.
- Store location: global `~/.pi/agent/subagent-jobs/` — settled (matches
  the `~/.pi/agent/memory` convention; singular "agent").
- Background timeout: no cap by default; `--timeout` still available as
  an explicit bound (CLI enforces by SIGTERM to the group).
