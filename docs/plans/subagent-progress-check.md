# Subagent progress check: the ACTIVE / NO-PROGRESS rule

> **Canonical definition.** This note pins the exact semantics of
> `subagent check <id>` — the loop-detection verdict the SE coordinator
> acts on. The tool side lives in `src/my_extensions/subagent/progress.py`;
> the procedure ("when do I call it, and what do I do with the verdict")
> lives in the SE skill (`skills/coordinate-software-engineering/`).
> If the two ever disagree, **this note is the contract** and the tool is
> what must change.

Status: implemented 2026-11-30 (task `t-ha0k8p`).

## 1. What it is

`subagent check <id>` reads a job's event stream and prints one of two
verdicts plus a one-line evidence trail:

- **ACTIVE** — the job is producing new tool output, or new turn content.
- **NO-PROGRESS** — the same tool result repeats across M consecutive
  windows and no new turn content appeared in them.

It replaces "call `peek` twice and diff the tails by eye".

## 2. The report, not the action

The check **never acts**:

- the verdict never kills a job (no auto-kill, no "kill after N
  NO-PROGRESS verdicts");
- it never writes to the job record *because of* the verdict;
- it never polls in a loop — one call, one report;
- it never modifies `events.jsonl`.

The kill decision stays with the coordinator, consistent with the CLI's
existing no-daemon / lazy-enforcement design.

The one side effect it shares with `peek`, `status`, `list` and `result`
is the **lazy exit patch** (`jobs.patch_exit`): a stale record is healed
before the report is rendered, and a background job's `--timeout` bound is
enforced lazily at that point — a job that is already past its
`--timeout` is stopped there (the record is patched to `killed`, reason
`timeout`). That is the pre-existing lazy path shared with every other
store-touching command, **not** a verdict-driven kill.

Exit codes: **0 for both verdicts** (a NO-PROGRESS report is not a tool
failure), **1** for real errors only (unknown job, missing events file,
out-of-range flag), using the existing `[subagent] error: …` convention.

## 3. Command surface

```
subagent check <id> [--results K] [--windows M] [--json]
```

| Flag | Default | Bound | Meaning |
|------|---------|-------|---------|
| `--results K` | 5 | 1–20 | Tool results compared **per window** (the last K results inside each compared window). |
| `--windows M` | 3 | 1–20 | Consecutive windows compared. |
| `--json` | off | — | Machine-readable payload. |

`K` is **per window**, not a global budget. A global budget of 5 results
stops spanning M=3 windows as soon as a turn issues more than ~2 tool
calls, and the check would then report "insufficient evidence" exactly in
the busy loops it exists to catch. Per-window K always compares M windows
and still bounds the work (M×K = 15 results by default).

## 4. The rule

Inputs: the job's `events.jsonl` (live file or truncated file — the same
reader), `M` (windows), `K` (results per window).

1. **Scan.** One pass over the file, line by line. A cheap substring
   pre-filter skips the ~94% `message_update` delta noise before any JSON
   is parsed (a 19 MB file: ~50 ms). Memory is bounded — only the last M
   comparable windows are retained.
2. **Windows.** A window opens at every `turn_start` **and** at every
   assistant `message_end`. With pi's real ordering that yields, per turn,
   one empty window (`turn_start` → assistant message) and one window
   holding that turn's tool results and text (assistant message → next
   `turn_start`). Empty windows are not comparable and are skipped. A
   leading segment (a truncated file cut mid-turn) forms an implicit first
   window. Using both markers means the rule also works on streams that
   carry no `turn_start` at all.
3. **Per window** collect:
   - *results*: tool results in stream order. Primary source = `message_end`
     with `role=toolResult` (text + Unix-ms `timestamp` + `toolName`);
     fallback = `tool_execution_end` (`result.content[].text`) when no
     toolResult message exists for that `toolCallId`. Results with **empty**
     text are dropped — empty output is not evidence of a loop. Only the
     last **K** results per window are kept.
   - *turn content*: non-empty assistant **text** blocks in the window
     (`thinking` is excluded, matching `render._summarize_content`).
   - *timestamps*: the window's earliest/latest result timestamp (ms).
4. **Select** the last **M** comparable windows (≥1 usable result each).
   Fewer than M ⇒ verdict **ACTIVE**, reason "insufficient windows" — the
   check never accuses a job of looping without evidence.
5. **Digest** of a result =
   `sha256(tool_name + "\x00" + normalised_text)[:16]`, where
   `normalised_text` is the result text with whitespace runs collapsed to
   single spaces and stripped. The tool name is part of the digest: the
   same text from two different tools is not a repeat.
6. **NO-PROGRESS** iff (a) M comparable windows exist, (b) some digest
   occurs in **every** one of the M windows (the repeated result), and
   (c) **no** compared window contains new turn content. Otherwise →
   **ACTIVE**.
7. **Evidence** collected for both verdicts: the repeated result (tool
   name + 120-char preview + how many of the M windows contain it), the
   window span (first compared window's earliest result timestamp → last
   compared window's latest result timestamp, plus the duration), and the
   last turn timestamp (the newest assistant `message_end` timestamp, with
   its age).

### The repeated-call hint (advisory only)

`tool_execution_start` carries the tool *arguments*. Comparing
`toolName + args` across windows yields a second, complementary signal:
"the same call repeated" even when the output carries a changing element
(a timestamp in the log line). It is reported as an extra evidence line
(`same call repeated: bash (curl -s localhost:8501/health)`); **the
verdict never depends on it**.

## 5. Output

Text (default):

```
NO-PROGRESS  s-0c9d3  (job RUNNING, 2h31m elapsed)
  3 windows compared, 3 tool results, 1 result repeated in 3/3 windows
  repeated:  bash  "562 /tmp/se-t-fo5hx8-plan.md"
  window span: 2026-11-17 13:12:03 → 13:42:11 ACST (30m08s)
  last turn:   2026-11-17 13:42:11 ACST (2m03s ago)
  no new turn content in the compared windows
  same call repeated: bash (curl -s localhost:8501/health)
```

The verdict is the **first token** of stdout, so a shell caller can read
it with a one-line test.

`--json` carries the same information:

```json
{
  "id": "s-0c9d3",
  "verdict": "NO-PROGRESS",
  "active": false,
  "reason": "same tool result in 3/3 windows; no new turn content",
  "job_status": "running",
  "elapsed_s": 9064.2,
  "windows_compared": 3,
  "results_per_window": [1, 1, 1],
  "total_results": 3,
  "repeated": {"tool": "bash", "digest": "9f2c1ab0…", "preview": "562 /tmp/…", "windows": 3},
  "new_turn_content": false,
  "window_span": {"start": "2026-11-17T03:12:03.000Z", "end": "2026-11-17T03:42:11.000Z", "seconds": 1808.0},
  "last_turn_at": "2026-11-17T03:42:11.000Z",
  "last_turn_age_s": 123.4,
  "call_hint": null
}
```

Text timestamps use the shared
`my_extensions.utils.dates.format_for_display` (local time + timezone
label); JSON timestamps are ISO-8601 UTC.

## 6. Known failure modes

| Mode | Effect | Mitigation |
|------|--------|------------|
| **False positive** — a tool whose output is a constant string repeats in every window while the agent is actually progressing. | A NO-PROGRESS report on a healthy job. | Empty results are excluded; the repeated result is printed verbatim as evidence; the verdict is advisory (the coordinator decides). Real `write`/`edit` acknowledgements carry the path, so they do not collide. |
| **False negative** — the loop's output carries a changing element (a timestamp in the log line), so the digests differ. | An ACTIVE report on a looping job. | Fail-safe direction (we do not accuse). The advisory `call_hint` surfaces exactly this case as an extra evidence line without changing the verdict. |
| **Truncated history** — a finished job's file keeps only the last 500 boundary events, so an old loop's earlier windows are gone. | The report covers a shorter span. | The check only needs the last M windows; the report states which span it measured. |
| **Missing timestamps** — some streams carry none. | No window span / last turn time. | The digest comparison is timestamp-free; the missing parts print as absent. |
| **A long job's file grows unbounded** (19 MB observed over ~40 min; ~94% delta noise). | A slower read. | One streaming pass with a substring pre-filter (19 MB → ~50 ms) and bounded memory (last M windows only). |

## 7. Deliberate non-goals

- No auto-kill, no "kill after N NO-PROGRESS verdicts", no state file.
- No change to `peek`, `tail`, `status`, `spawn`, `resume`, `kill`,
  `list` or `models` behaviour or output.
- No new persistence, no new dependency, no new external process, no
  daemon.
- The detection *procedure* (when the coordinator calls the check, and
  what it does with the verdict) belongs to the SE skill, not here.
