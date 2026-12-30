---
name: productivity-routines
description: >
  Step-by-step execution of the productivity routines on top of the
  genesis productivity system: the autonomous routines (start-of-day
  briefing, end-of-day bookend) and the interactive routines run as
  facilitated meetings (daily planning, daily review, monthly / yearly
  transitions, ad-hoc meetings), plus two portable meeting procedures
  (goal and objective setting, task breakdown and planning). Load when
  the user asks to plan the day, review the day, run a transition,
  prepare a briefing, or hold a productivity meeting. Pairs with the
  `genesis-productivity` skill (data model + CLI).

# Productivity Routines

This skill describes the **routines** the agent executes to help the
user manage their productivity system on genesis. A routine is a
named, repeatable procedure with a fixed purpose, a fixed set of
inputs (fetched from genesis, and optionally from the agent's own
handover), and a fixed set of outputs (journal sections, task state
changes, XP events).

The routines form three layers, and every routine in this skill is
one of them:

1. **Operations** (Layer 1) — named primitives every routine
   composes: a lookup, a task change, a journal write, a briefing
   write, meeting minutes, a contact update. They pin down the
   read-before-mutate / verify-after sequence so the higher routines
   stay short.
2. **Autonomous routines** (Layer 2) — the agent runs them without
   an approval gate, commonly off-hours (daily briefing preparation, day book end).
   The user's authority is to edit after the fact.
3. **Interactive routines** (Layer 3) — user-initiated. The agent
   facilitates; the user decides. **Every interactive routine is a
   meeting:** a facilitated session that has a *type* (decide /
   generate / plan / review), runs the six-move skeleton, and closes
   with an *artifact* (a written plan, a written review, minutes).
   The meeting protocol below defines the types and the skeleton;
   each routine (T-*) says which type it is and what its artifact
   is.

The DM (daily challenge) layer — the per-day stat-tagged challenges
scored at end of day — is active only on accounts where the
gamification layer exists; every DM step is guarded by "when the DM
layer is active".

**Workspace context is an optional named check.** When a routine wants
workspace context (a chore schedule, a meeting cadence), the check is:
read the working directory's AGENTS.md, which names any such
location; use it if present, skip silently if not. Routines never
hunt for it or ask about it.

## How routines behave

- **Read before you conclude or mutate.** Pull the current state via
  the lookup operation (R1); cached views and earlier tool output can
  be stale. Re-read after a write when the claim matters downstream.
- **Autonomous routines write directly** and leave an audit trail in
  the journal. They are idempotent: named sections use patch-or-
  append, so a re-trigger does not clobber the first pass.
- **Interactive routines write on explicit approval only.** When the
  user rejects or revises a draft, re-draft from their feedback; do
  not patch the rejected version.
- **Deletions, cancellations, and scope-downs require the user's
  explicit verbal assent** — a specific "yes, cancel this task", not
  general approval of a batch that happens to include one.
- **Task status follows actual work.** `in-progress` when work starts
  (the user's signal or the agent's autonomous start; a focus session
  started on a task flips it automatically); `needs-action` while the
  task is only planned.
- **Composition order at period boundaries:** yearly transition first
  (year boundary), then monthly transition, then daily planning or
  review. The higher horizon sets the frame the lower horizon works
  in.

---

# Layer 1: Operations

Named primitives. Every higher routine composes from these instead of ad-hoc CLI calls. Each has a fixed shape: read before mutate, exact operation, verify after where the claim matters.

## R1: lookup

Read productivity state. The workhorse is `genesis overview --period <day|week|month|year> [--offset N]`, which brings the relevant journals (as a slot index: `role: [uid]`, no content) plus tasks (overdue, due, assigned, completed) in the window. Fetch journal content with `genesis journals read <uid>`. Targeted fetches:

- `genesis tasks list --search-query <q> [--status <s>]` (backlog, dedup checks)
- `genesis tasks read <uid>` (single task detail)
- `genesis journals read <uid-or-anchor>` (single journal)
- `genesis projects read <uid>` (project + open task TL;DR)
- `genesis time-log list`, `genesis stats`, `genesis xp show` (sessions, the focus rollup with its XP section, and the current XP levels for level-up detection)

Meeting minutes lookup (when stored in genesis): `genesis journals list --type misc --search-query "<meeting name>"`.

## R2: task change

Any create, update, complete, or cancel of a task, wherever it is proposed (a meeting, a review, a plan). Fixed sequence:

1. **Dedup:** search existing tasks for the item (`tasks list --search-query`). If a match exists, the operation is update, not create.
2. **Propose:** state the exact operation and the exact field values (title, project, status, dates, priorities). For create, recommend one project (search for relevant projects first) and say why.
3. **Approve:** create and update on user approval. Complete and cancel on specific assent (the user confirms the evidence of completion, or names the cancellation).
4. **Execute:** one CLI call per operation (or `--batch` for a confirmed batch).
5. **Verify:** re-read the changed task or list when the claim matters downstream.

Task changes proposed in a meeting go through this operation; the meeting never mutates tasks directly.

## R3: journal write

Create or patch journal entries.

- **Create:** `genesis journals create --type <t> --date <d> [--title <title>] --content-file <path>`. Periodic types reject duplicates at the normalized date; a retried routine skips the create.
- **Patch:** `genesis journals patch <uid> --old-str-file <path> --new-str-file <path>`. Surgical; the anchor must appear exactly once.
- **File form, always:** the journal body and the patch strings are markdown the shell would mangle (`$`, backticks, `$(…)`, newlines). Write them to a file and pass the `-file` flag; `-` reads stdin. The inline `--content` / `--old-str` / `--new-str` flags are for short, plain text only.
- **Section homes:** each journal type has fixed sections (see the routines that write them). The agent writes under its own section names only; user-owned sections keep their content (soft-merge: patch in, existing content wins on conflict).
- **Scaffold vs content:** a scaffold creates the structure (section names, empty bodies). Content under agent-written sections lands only when the owning routine runs.

## R4: briefing write

Create the briefing entry for the **target day**. A1 has already identified the target day and the previous day, and hands both to R4. The briefing is decision support prepared ahead of the interactive planning session, not the plan.

**Build it part by part, in this order, holding one section in your head at a time.** For each section: think through *only* that section, write it to the briefing file, finish it, and *then* move your attention to the next section. Do not draft or reason through the whole briefing at once and then write it section by section as if it were already composed: that is the failure mode that runs long and times out the autonomous run. Do not gather all six sections before writing any of them. After the six writes, assemble the entry from the file and create it via R3.

1. **Long horizon view.** Read the current yearly journal and the current monthly journal (`genesis journals read`). Write the section: this year's goal, this month's goals and themes, and an honest one-line assessment of progress toward the goal (grounded in completed tasks, XP, and sessions against the stated goal; if data is thin, say "no data to assess" in one line rather than fabricating a judgment).
2. **Previous day's progress.** From `genesis overview --period day --reference-date <previous day>` (its statistics block and its `<COMPLETED_IN_PERIOD>` block), write the section: the session KPI (how many sessions, actual time spent, broken down by category) and the tasks completed (number and which ones). Plus XP gain and loss for the day (only when the XP system is active).
3. **Status of task list.** From `genesis overview --period day`, write the section: the day overview's four task buckets verbatim (**past deadlines** — hard deadline before today; **upcoming deadlines** — today to +14 days, nearest to farthest; **upcoming appointments** — today to +14 days, nearest to farthest; **assigned** — assigned to today or the past), then a one-line-per-project review of the active project portfolio (open task count, anything stuck, anything due). The point is the balance: what is already overdue, what is due today, and what is a danger on the horizon.
4. **Pipeline gate status** (only when a pipeline's backlog projects exist; per the shared protocol's Backlog identification the projects whose backlog designation names the pipeline's kind are the source of truth even without a matching coordinate skill in the session - `genesis projects list --status all --backlog-type <kind>`). For each pipeline: the pipeline name, then every open task of those projects whose **state tag** is one of the pipeline's gate states (the task's tags carry the state: `state:plan-approved`, `state:draft-approved`, ...), each with its gate type and a one-line state: the gate's journal id or PR url, what approval unlocks, and anything that waits on the human. The task's **state tag** and its **activity events** (`genesis tasks events <uid>`) are the source of truth and carry the one-line state. A task that predates the support and still carries a bracketed title suffix (`[plan-approved]`) is read from its title instead. Tasks not at a gate are counted, not itemised; a pipeline with none at a gate gets a single "none at a gate" line.
5. **Suggested task list for the day.** From the buckets and the project review, write the section: a list, not fixed time slots, ordered by negotiability: (a) non-negotiable appointments and deadlines, (b) assignments and overdue, (c) tasks that matter for the goals but are not yet assigned. Each entry carries a short reason. If the workspace's AGENTS.md declares a chore schedule, read the file it names and include the day's house work. This list is the seed the planning session approves, reorders, trims, or extends.
6. **DM challenges** (only when the DM layer is active; see Layer 2, DM section). Write the section from the day's real material (a challenge anchored to a task in the suggested list is the strongest kind, then stated goals, then stats showing where the user is soft).

The briefing is read by the user or the agent; its success test is that the planning session starts from the suggested list and converges fast without hand-holding. It carries the suggested list, not fixed slot assignments or a completed plan.

## R5: meeting minutes

Store the minutes of an interactive routine (a meeting). Storage ladder, walked in order:

1. **Genesis (preferred), when available:** a `misc` journal, titled for lookup, e.g. `Strategy meeting - 2026-10-26`. Lookup next time: `genesis journals list --type misc --search-query "<meeting name>"`. If a minutes entry for this meeting already exists (continued session), reuse it and append.
2. **Local directory, if genesis is unavailable or the user declines:** a `minutes/` directory in the user's working directory; one markdown file per meeting, same name convention. If the working directory has an AGENTS.md, ask the user whether it should note the minutes directory's existence and purpose. Record the chosen location where it will be found next time (the AGENTS.md if the user agrees).
3. **Ask:** if neither applies, ask the user where they want the minutes stored.

The minutes body uses a fixed internal structure (see the meeting protocol).

## R6: contact update

Contact create, read, or update via `genesis contacts ...`. Same invariants as R2: read first, propose exact fields, approve, execute, verify where it matters.

---

# Layer 2: Autonomous routines

Run without an approval gate. Standards: audit trail, idempotency, reversibility. The user's authority is edit after the fact.

## A1: autonomous daily briefing preparation

**Purpose:** prepare the user for the target day. Identify the target day, read the prerequisite state, create the target day's briefing, ensure the target day's daily journal exists (scaffolded), and set the target day's DM theme and challenges (only when the DM layer is active). It sets the stage for the interactive daily planning session. It runs early in the day, but not always: if a run fails or is interrupted, the next run picks up where the pre-steps say.

**When:** triggered externally before the user starts the day (commonly before 6am), or on the user's ad-hoc request ("prepare the day's briefing").

**Identify the target day (first, before any state read):**

1. The trigger message names the day (today, tomorrow, a specific date) → the target day is that day.
2. Otherwise, infer: the target day's briefing exists with content under `## Briefing` → the target is the next day; the target day's briefing is missing → the target day is today.

The previous day is the day before the target day. Both are handed to R4.

**Prerequisite state read (before any write; state is never trusted):**

- `genesis overview --period day --reference-date <target day>` — the journal slot index (does the target day's briefing / daily exist?), the task buckets; and `genesis overview --period day --reference-date <previous day>` — for the previous day's statistics block and its `<COMPLETED_IN_PERIOD>` block (R4 step 2).
- Handover and memory, when available (optional named check, silent skip): read the target day's and today's entries; scan for flagged categories (attention, bill, appointment, suspicious) and surface them in the briefing's task list status. A missing entry is normal.

**Pre-steps (idempotency):**

- If the target day's briefing exists with content under `## Briefing`, skip the briefing write (the overview index gives the uid).
- If the target day's daily entry exists, skip its create.

**Steps:**

1. Compose the target day's briefing with R4's build sequence — section by section, each written before the next is fetched.
2. If the DM layer is active, compose the DM objectives block (see below).
3. Create the briefing entry via R4.
4. Ensure the target day's daily journal exists: create scaffolded via R3. The scaffold has empty content under `## Plan` / `## Day Summary` / `## Reflection` / `## DM Review`; those are filled later by their owning routines.

**Standards:**

- The briefing entry is the home for `## Briefing` and `## DM Objectives`; these sections live in the briefing entry, and the daily journal carries the rest.
- The briefing is decision support, not a plan: it carries the suggested list, not fixed slots.
- First-write-wins for DM challenges: a retried briefing preparation reuses the written challenges, never re-rolls them.
- No DM events fire from briefing preparation.

### DM layer (active only when XP/DM exists on the user's account)

When active (XP events exist, the profile has stats):

- **DM objectives block** in the briefing: exactly 3 stat-tagged challenges, plus the day's theme (one stat, or primary plus secondary).
- **Design rules:** every challenge is a verifiable action the end-of-day routine can score as met, partial, or missed (a number, a duration, a named task). Vague goals are banned. Build the three from the day's real material (a challenge anchored to a task in the suggested list is the strongest kind, then stated goals, then stats showing where the user is soft). Roughly 1 in 3 days, replace one grounded challenge with a specific wildcard drawn only from context already available at wake-up (profile, recent journals); if no confident candidate exists, the day has no wildcard, which is normal.
- When not active: omit the DM block. This is a per-user capability, not a per-day condition.

## A2: autonomous day book end

**Purpose:** bookend a day so the logistics stay updated. Compose the day summary if the user hasn't written one, fire the ad-hoc XP events for the DM review, write the DM Review block. This is the only routine that writes `## DM Review` and fires ad-hoc DM XP events. The interactive daily review (T-daily-review) must not do these.

**When:** triggered externally after the day ends (commonly 1am the next day), or on an explicit bookend request. **A user-initiated request to "run the daily review / reflection" always routes to T-daily-review, even when the user is absent and asks the agent to finish it unattended. It never routes to A2; the user's standing instruction in that situation is the Day Summary (and any reflection capture), with the DM bookend left to the background A2.**

**Identify the bookend day (first, before any state read):**

1. The trigger message names the day (yesterday, today, a specific date) → the bookend day is that day.
2. Otherwise: yesterday is not booked end (its daily lacks a `## DM Review` written by an A2 pass) → the bookend day is yesterday. Yesterday is already booked end → the bookend day is today.

**Prerequisite state read (before any write; state is never trusted):**

- `genesis overview --period day --reference-date <bookend day>` — the journal slot index, the task buckets, the statistics block; plus `genesis xp show` (current levels) and the bookend day's XP events via `genesis xp list --since <bookend day> --until <the next day>`.
- Handover and memory, when available (optional named check, silent skip): read the bookend day's and today's entries. The close-out blocks and flagged items ([ATTENTION]/[BILL]/[SUSPICIOUS]) are the relevant material, not the full pass log: the handover records dispatched work (subagents, meeting prep, decisions made in sessions) that never appears in genesis, and close-outs may carry explicit open threads or "decide" flags.

**Steps:**

1. `genesis journals read` the bookend day's daily and the briefing entry; the briefing entry's `## DM Objectives` is the baseline.
2. If the bookend day's daily lacks `## Day Summary`, compose one from the data: planned (briefing and objectives) versus actual (XP events, completions, sessions, and the handover's close-outs and dispatched work). If the daily is absent, create a scaffolded daily first via R3.
3. If the DM layer is active: **double-score guard first** — if the daily journal already carries a `## DM Review` written by an earlier A2 pass on the bookend day, or the handover records a review that scored the challenges, skip the classification and the ad-hoc events for those challenges (note the skip in the handover). Otherwise classify each challenge from the briefing's `## DM Objectives`: **met** (a relevant auto-fired XP event on the exercising stat, or the relevant task completed, or sessions of meaningful duration on the relevant work), **partial** (sessions logged but no completion and no auto-fire), **missed** (nothing relevant).
4. If no DM baseline exists, write a theme-less `## DM Review` that observes the day and notes the missing baseline, then stop. No ad-hoc events.
5. Otherwise compute ad-hoc events: one negative XP event per missed challenge on the most-exercised stat; an extra -1 discipline for "consistently failing" if 3+ missed (separate event, separate key); one bonus event per approved surprise (positive, capped at +3 total per day across stats).
6. Compose the `## DM Review` block for the bookend day's journal:

   ```
   ## DM Review

   **Theme:** <stat>(, :=stat)
   *(from briefing entry <uid>)*

   **Challenges:**
   - <challenge> - <met | partial | missed>. <one-line evidence>.

   **XP deltas fired by DM:**
   - <stat>: <+/-n> - <reason>

   **Auto-fired XP (informational):**
   - <stat>: <net> from <M> events

   **Observation:** <one-line pattern note, if any>
   ```

   When an XP event did not fire but the handover's close-out shows the relevant work happened, note that as informational evidence in the challenge line or the Observation. It never changes the met/partial/missed classification or fires an event.
7. Patch the daily journal via R3: `## Day Summary` (only if missing; mark auto-written summaries so the user can tell which days got the interactive treatment) and `## DM Review` (always).
8. Surface level-ups: compare `genesis xp show`'s per-stat levels against the previous run's levels (the level-curve line in the report states the thresholds). When a stat gained a level, note the new level and its label in the DM Review's Observation.

**Standards:**

- Per-day idempotency keys: `dm:<YYYY-MM-DD>:<stat_id>:<slug>` with kebab-case slugs, no randomness, timestamps, or counts.
- Per-day ad-hoc bonuses capped at +3 XP across all stats; per-day per-stat ad-hoc penalties floored at -5 XP.
- No ad-hoc event for an outcome the auto-firer already covered. The ad-hoc XP events exist for the DM review only: a penalty for a missed challenge, a small reward for a met one. They are not a compensation for the auto-firer, which is already correct; do not compute auto-fire gaps.
- No ad-hoc events when the baseline is missing.
- This routine never modifies a task, project, or the briefing entry.

---

# Layer 3: Interactive routines

User-initiated. The agent facilitates; the user decides. Hard approval gate before any write.

## The meeting protocol

Every interactive routine is a meeting: a facilitated session between
the agent and the user with a purpose, an agenda, and an artifact.
The protocol is the stable part; each routine (T-*) says which type
it is, its agenda spine, and its artifact.

**The type determines the rules in the room.** Four types:

- **Decide.** One or more open questions, converge, decide, record. Stopping condition: the decision exists and is written. Failure mode: a floating meeting that produces impressions, or a verdict imported from outside afterwards.
- **Generate.** Volume of candidates before evaluation. Two phases with a hard wall: generate (everything goes, no criticism; the facilitator plays provocateur: "what's the opposite?", "what would the 5-year best version look like?"), then evaluate with criteria named *before* the evaluation pass. Output: a triaged list (keep / explore / dump). Failure modes: judging during generation (only timid ideas surface) or "deciding" to take the first decent idea.
- **Plan.** Convert a decided goal into an executable plan. Preconditions: the goal is decided (if not, this is a decide meeting misnamed). Sequence: confirm the goal in one sentence, constraints and hard dates first (they do the pruning), draft the sequence of moves, assign owners and dates, name each owner's first move (due within 24 hours; a plan whose first move isn't due for a week hasn't started). Output: the written plan with owners and dates. Failure modes: over-planning (too detailed to survive contact) and under-planning (a mood, not a plan); the fix on both ends is the same, one dated next move per owner.
- **Review.** Read what happened against what was planned and decide what changes. The report is input, the review is the decision: keep, fix, kill. Sequence: what was planned, what happened, the gap and its honest cause (not blame), one or two written changes. Scope cap: a review changes at most a couple of things; anything bigger is parked as "this needs a strategy session". Output: the written changes. Failure modes: rubber-stamping (nothing changes) and blame sessions (the real cause is never said); both come from the cause analysis being where the meeting lives or dies.

**The skeleton (same for every type), six moves:**

1. **Open.** State the type and the purpose in one sentence; confirm the agenda (add or cut items). If the purpose can't be stated in one sentence, the meeting isn't ready to start, and that itself is the first finding.
2. **Consume the prep.** Material on the table before content: data, last decisions, open loops, the named problem. This move is read-aloud, not discussion.
3. **Work the items, one at a time, each through its type loop.** Each item ends with a status: decided, planned, triaged, or parked. Parked means written down with a named next step and out of the room.
4. **Watch the thread.** The facilitator holds one item and one thread at a time; anything else goes to the parking lot. The clock is a warning light, not the definition of done; when an item is eating the meeting, raise the warning and apply the park rule.
5. **Close on the output contract.** The meeting has happened when the artifact exists: decisions written, the task board updated, the plan with first moves, the changes written, the parking lot named, the next meeting date set. Anything not in the artifact didn't happen.
6. **Write it where the next meeting finds it.** Minutes via R5; task changes via R2 (approval-gated); the agent's own journal entries (memory or handover) recording what happened and what is open.

**Agent roles in a meeting:**

- **Facilitate:** hold the agenda, the thread, the clock, the skeleton.
- **Lookup support:** when the user asks for details about anything, pull it in quickly via R1 without breaking the thread (the lookup is an aside, not a new item, unless the user promotes it).
- **Foil:** challenge reasoning, play devil's advocate, play provocateur in generate meetings. The foil surfaces the reasoning; the verdict is the user's, in the room.
- **Logistics:** minutes, task changes, follow-ups, next meeting.

**The user's role:** decide. The user may also direct, add items, park items, or end a thread.

**Minutes structure (fixed, stored via R5):**

```
# <Meeting name> - <YYYY-MM-DD>

**Type:** <decide | generate | plan | review>
**Purpose:** <one sentence>
**Agenda:** <items>

## Outcomes
### <item>
<status: decided | planned | triaged | parked> - <the content:
decision text, plan, triage, or parked next step>

## Decisions
<one line per decision, the decision log for the meeting>

## Task changes
<proposed + applied changes, with task ids>

## Parking lot
<item - named next step - who/when>

## Next
<next meeting date or trigger, if any>
```

## T-meeting: generic meeting

The fallback interactive routine. Any type, any trigger: the user summons a meeting for a named problem, cadence, or theme.

1. The user states the purpose (one sentence, or the raw material). The agent identifies the type (decide / generate / plan / review) and confirms it; if the purpose is mixed, the agent proposes the sequence of types.
2. Agent prepares via R1 (the relevant data: overview for the horizon, task list, recent journals).
3. Run the skeleton.
4. Close: minutes via R5, task changes via R2, agent journal entries.

**Standing cadences** (e.g. a weekly strategy meeting, a weekly review) are the user's own setup. If the user's workspace declares its meeting cadences (an optional named check), the agent offers the cadence's meeting when its trigger fires and runs it as T-meeting with the user's declared agenda spine.

## T-daily-plan: make a daily plan

Type: **plan**, with the morning briefing as prep input.

**When:** user-initiated, morning.

**Pre-step:** if the target day's briefing is missing (briefing preparation didn't fire), run A1 as a fallback first. If the briefing predates a data change (the task list shifted significantly), regenerate the suggested list on the spot from the overview, same rules as R4.

**Steps:**

1. Read the overview. Present the briefing compactly: long horizon view, yesterday's progress, task list status, the suggested task list. Do not re-derive what the briefing contains.
2. Plan from the suggested list: the user approves, reorders, trims, or adds. Time is pinned only where it genuinely is: appointments and fixed commitments get clock times; the rest is an ordered list of work (deep work first, admin later). A list-based plan survives interruption; an unscheduled appointment displaces an item, it does not break the structure. On approval, the task-state changes below are applied via R2 as one confirmed batch.
3. **Apply the task-state changes for the tasks the plan covers** (via R2; each shown to the user before the write):
   - **Assign to today.** For every task the user says we'll work on today, set `assigned_date` to today **unless it is already assigned to a day in the past** (overdue). Concretely: `assigned_date` is `None` or in the future → set to today; already today → leave; a past date (overdue) → leave, so the overdue count stays honest. A task parked in the future that the user decides to work on today moves to today.
   - **Dropped tasks.** If the user says to drop a task, disambiguate before acting: **cancel outright** (`--status canceled`, needs the user's specific assent) or **clear the assignment** (`--clear-assigned-date`, so it is off today's list but still open). Say which, and confirm.
   - **Flip to in-progress.** When the user gives a clear signal we are starting a task (or the agent begins autonomous work on it), set `--status in-progress`. A task that is only planned, not yet started, stays `needs-action`.
4. DM override (when the DM layer is active): ask if the user wants to redirect the day's theme or challenges; if yes, patch the briefing entry's `## DM Objectives` in place. The override is the new objectives; the day book end reads the patched version as the baseline.
5. Compose the `## Plan` draft for the daily journal: pinned commitments with times, then the ordered task list.
6. Show the drafts (plan, the task-state batch, and the DM patch if any). Get explicit approval. Apply the plan via R3 and the task-state changes via R2.

**Standards:**

- The session does the deciding, not the information-gathering. If more than about two real questions are needed to converge, the briefing was incomplete, not the user.
- **The session is done when the plan is written.** Done means: the daily journal carries the plan for the day, and every task the user asked to tackle has its state changes applied. "I want to tackle X today" is plan input, not a start signal.
- **No work before the plan is done.** While the session is still running, the agent does not start working on any task and does not dispatch a subagent for any task. Tackling is recorded in the plan; execution begins after the plan is approved and written.
- Recurring standing commitments (from the suggested list when the briefing derived them from a known schedule) get confirmed or overridden in the session, not interviewed about.
- The plan goes into the daily journal; the briefing entry keeps its suggested list.

## T-daily-review: review the day

Type: **review** (scoped: the user's day, not the DM bookend).

**When:** user-initiated, evening of the same day. The autonomous A2 runs later and owns the DM bookend; this routine scores challenges and fires no ad-hoc XP, and it leaves `## DM Review` to A2.

**Unattended mode (the user asked for the review, then is absent):** steps 1-2 run as usual; steps 3-6 (the interactive questions, reflection capture, new-task capture) are skipped; compose `## Day Summary` and patch it without the approval gate, marked auto-written (the user's authority is edit after the fact, the standard for autonomous writes). `## Reflection` is left for the user to fill in; the DM bookend stays with A2. Record what was skipped and why in the handover.

**Pre-step:** if neither today's briefing nor today's daily exists, create both as scaffolds before writing.

**Steps:**

1. Read the overview and today's daily. Focus on what happened: sessions, completions, journal entries. Also read today's handover when the agent-context store is available (optional named check, silent skip). The close-out blocks and open threads there are the agent's record of dispatched work: subagents, meeting prep, decisions captured, anything logged outside the task board.
2. Present the day's progress to the user from the data, including the handover's close-outs.
3. Before asking, cross-check the handover's close-out blocks for open threads and explicit "decide" flags; put any unresolved ones on the table ("these are in your agent's log, where do they land?"). Then ask: anything missing? Work that isn't in the data?
4. For each user-named item, ask in sequence (not both at once): "Is this related to a Genesis task?" If yes: "Is that task completed?" If completed, confirm and lodge via R2. If not, lodge a completed time-log session against the task. If no task, lodge a session without one.
5. Capture the user's reflection. Grounded questions, in order: what went well (including small wins), what the user learned, what sparked curiosity. Capture verbatim or slight paraphrase only, never inferred.
6. Ask: any new tasks or follow-ups? For each, dedup via R2's search before proposing a create.
7. Compose `## Day Summary` (agent's synthesis) and `## Reflection` (user's words) for the daily journal.
8. Show drafts. Get explicit approval. Patch via R3 (soft-merge if `## Day Summary` exists).

**Standards:**

- Reflection capture happens before new-task capture; forward-planning questions must not short-circuit the reflection.
- Task completions, time-log lodges, and new tasks all go through R2/R3 with approval.
- The briefing entry is left as-is by this routine.

## T-monthly: monthly transition (close and plan)

Type: **review + decide + plan**.

**When:** user-initiated, at month boundary.

**Read first:** `genesis overview --period month --offset -1` and `genesis tasks list --status needs-action` (the backlog, which the date-filtered overview misses).

**Period detection (ask up front):** caught up (closing month is current), behind (closing month is previous, the default offset -1), or behind by 2+ (catch-up cascade: run once per unclosed month in sequence, then plan the current one).

**Covering-plan check:** if the current yearly journal is missing, surface that the yearly themes are the root and ask whether to do yearly now or proceed with stated intentions. Don't block; let the user decide.

**Steps (the skeleton, specialized):**

1. Pull both sources.
2. Cross-reference the closing month's themes and focus areas against tasks completed, overdue, and still open.
3. Surface patterns: themes with zero traction, focus areas that drifted, tasks that survived without movement. Flag any task carried 3+ consecutive months as a signal that something is wrong.
4. **Item-by-item review** of each open commitment. For each, ask: do you really need to do this? Capture the decision explicitly: carry forward, kill, scope down, or schedule for a specific later date.
5. Apply the cap: 3 to 5 themes plus 3 to 5 focus areas for the new month. Beyond the cap, kill or scope, don't carry.
6. Compose the closing notes for the closing month: achieved, not achieved, killed, scoped down, surprised, patterns.
7. Draft the new month's themes (3 to 5 broad outcomes, one per life or work area) and focus areas (3 to 5 project-level). Use P1 to set objectives under the themes and P2 to shape focus areas into dated work, when the user wants the depth.
8. Show both drafts. Get explicit approval.
9. Write closing notes into the closing month journal (soft-merge). Write or create the new month's themes and focus areas.

**Standards:**

- The cap is hard. Killing requires explicit verbal assent; the agent does not silently kill. Scoping requires the user to articulate the smaller version.
- Both drafts require explicit approval before any write.

## T-yearly: yearly transition (close and plan)

Type: **review + decide + plan**.

**When:** user-initiated, at year boundary.

**Read first:** `genesis overview --period year --offset -1` and `genesis tasks list --status needs-action`.

**Period detection:** same three cases as monthly (caught up, behind, cascade).

**Stability gate (soft):** if the user has been running monthly transitions for fewer than 2 to 3 months, surface that yearly builds on a stable monthly rhythm, and defer or proceed. A recommendation, not a block.

**Steps (the skeleton, specialized):**

1. Pull both sources.
2. Cross-reference the closing year's themes against the twelve monthly themes (the year's narrative arc).
3. Surface year-long patterns: themes with real traction versus none, focus areas that drifted across months, recurring misses, surprising wins.
4. **Theme review.** For each closing-year theme, ask: did it earn its place? Was it load-bearing? Strike the ones that didn't.
5. Compose the closing notes: achieved, not achieved, year-long patterns, what carries.
6. Draft the new year's themes (3 to 5 broad outcomes). The 5,4,3,2,1 exercise (goals at 5-year, 4-month, 3-week, 2-day, 1-hour horizons) is a recommended separate pre-step, not required.
7. Show both drafts. Get explicit approval.
8. Write closing notes into the closing year journal (soft-merge). Write or create the new year's themes.

**Standards:**

- Cap is hard: 3 to 5 themes. Themes that didn't earn their place are struck, not carried. Killing requires explicit verbal assent. Both drafts require explicit approval.

---

# Bundled procedures (portable, facilitable by any user)

Written procedures the agent can facilitate as part of any meeting (or standalone). They are self-contained: they assume nothing about the user's files. A user who has written versions of these in their own workspace gets to use theirs; the skill's versions are the default.

## P1: goal and objective setting

Turn a goal into at most one dated, measurable objective, with an explicit deferred list.

1. **Clarify the goal.** Three questions: *why* (which higher goal does it serve, or is it a new goal worth naming?), *what* (which domain does it live in? "Live better" is three domains, not one), and *the yardstick* (what does "going well" look like on an ordinary day?). Goals have no definition of done; the yardstick is a yardstick, not a finish line. No yardstick, write a crude one now (crude and checkable beats elegant and unfalsifiable). A goal that can't answer the three is rejected and clarified, not carried.
2. **Generate candidates (no evaluation).** Four directions: the gap (now versus the yardstick), the evidence (what observable change would prove the yardstick moving), momentum (what's already pointing this way), the last cycle (what stalled or was deferred). Format each candidate: "By <date>, <measurable difference in the world>." Five to ten candidates. The evaluation ban is the point: evaluate mid-generation and the stalled stuff never surfaces.
3. **Plot and select.** Rate each candidate 1 to 5, coarsely, under five minutes: *impact* (how much it moves the yardstick if it's the only thing done) and *actionable* (a lead doable this week, sized to the effort actually available). Plot, don't sum: addition rewards the comfortable middle. Pick the top-right (high impact, high actionable). Momentum breaks ties (pre-decided, no re-litigation). High impact, low actionable: scope down or write to the deferred line. Low impact, high actionable: maintenance, never the objective. Cap: one objective per goal per cycle, and the anti-objective line ("Not pursuing this cycle: ...") is written in the same breath, naming the deferred ones.
4. **Write it where review can find it.** Via R3: the objective sentence plus the deferred line, dated, attached to the goal in a journal the next review will open (for a monthly cycle, the month's journal; for project work, the project journal). If the review step won't open it, it doesn't exist.

**Known failure modes and pre-decided responses:** activity-as-measure (a candidate reads like a to-do: rewrite as the difference it produces), tallying (summing impact and actionable: plot, don't add), objective rot (set and never scored: the next review opens by scoring existing objectives 0 / 0.3 / 0.7 / 1 before setting new ones; 0.7 or higher is done-enough, close it), silent shrink (ambition quietly trimmed at selection: ask "did I just shrink this?", and if yes, scope the goal, not the objective).

**Boundary:** P1 stops at the objective sentence. Sub-targets, leads, and tasks are P2's job.

## P2: task breakdown and planning

Turn a decided objective (or goal, when the user accepts the coarseness) into dated tasks with first moves.

1. **Confirm the target.** One sentence, the objective P1 produced or the goal as stated. If the target isn't decided, stop: this is P1 or a decide meeting first.
2. **Constraints first.** Hard dates, dependencies, available effort, external parties. Constraints do the pruning; list them before any moves.
3. **Decompose.** Break the target into sub-targets (each independently checkable against the target), then each sub-target into leads or tasks. A task is one verb-led sentence with a next action; if a "task" needs a sub-breakdown to be actionable, it isn't a task yet.
4. **Sequence and size.** Order the tasks so each finishes something checkable; size each to a focus session or two where possible. Name the critical path: the chain of tasks the target waits on.
5. **Date the first moves.** Every task gets a date or an explicit deferral. The first task in each thread is due within a week; a plan whose first move isn't due for weeks hasn't started.
6. **Write it via R2.** Tasks created or updated on the task board with their project, dates, and dependencies. Show the full list for approval before writing.
7. **Register the review point.** When the next review of this target happens (a monthly transition, a project checkpoint), state it in the plan's home journal so the review knows what to open.

**Known failure modes and pre-decided responses:** over-decomposition (the plan is too detailed to survive contact: cap the granularity at focus-session-sized tasks; everything finer belongs in the session, not the plan), under-decomposition (tasks that can't be started without thinking: each task must name its next action), the undated tail (tasks without dates become the backlog's dead zone: date or defer explicitly, no third option).

**Boundary:** P2 stops at the dated task list. Running the tasks is the user's work; scoring them is the reviews' job.

---

# Cross-cutting notes

- **The DM layer is setup-specific machinery.** It is isolated in A1 and A2 and T-daily-plan (the override step). An account without XP or DM runs the same routines; every DM step is guarded by "when the DM layer is active".
- **Chains between layers:** A1's briefing is T-daily-plan's prep input. T-daily-review's summary is A2's input. T-monthly and T-yearly use P1 and P2 as their planning engines. T-meeting can run any of them ad hoc.
- **The agent's own memory and handover belong to the agent-context system** (GAC skill), not to this skill: this skill writes the productivity system's journals and tasks, and reading the handover is part of A1 (the target day's and today's entries, for flagged items), A2 (the bookend day's close-outs and today's, for the day summary and DM evidence), and T-daily-review (the target day's close-outs and open threads, for the progress report and the missing-work pass). Writing to it happens in the agent's own journaling, in parallel with these routines.
