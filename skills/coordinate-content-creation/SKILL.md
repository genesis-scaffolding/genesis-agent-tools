---
name: coordinate-content-creation
description: >
  The content-creation pipeline for producing and publishing content from
  a topic. Runs on the coordinate-pipeline skill, which MUST be loaded
  first. Triggers: "advance the content tasks", "publish <topic>",
  "what's ready to distribute".
---

# Content Creation Pipeline

This skill defines the **content-creation pipeline** for the
`coordinate-pipeline` protocol. **Load that skill first**: it owns the
operating modes, the data model, the subagent boundary, the side states
(including `state:failed` and setup guides), the gate queues, and the
autonomous pass loop. This document names only what is specific to
content creation.

## The coordinator's role (concrete)

The coordinator does not write content: no outlines, no articles, no
channel posts. It dispatches the outline, write, publish, and
distribution subagents, verifies their output, records state, and walks
the gates. The two human gates (outline, draft, distribution) are the
voice: what is said, and in whose voice, is the human's call, not the
coordinator's.

## Scope and projects

A content task is a content topic, held in the content-creation genesis
project: the project whose **backlog designation** names the `cc`
backlog. Discovery:

```
genesis projects list --status all --backlog-type cc
```

A project that still carries the `[backlog-cc]` marker in its name is
the fallback for a project that predates the designation; the
coordinator sets the designation on it the first time it touches it
(`genesis projects backlog <uid> --type cc --backlog-state <state> ...`).
The wake prompt may name the project. The title is
the topic itself (e.g. `Summary and TL;DR of <paper> — new idea for
local LLMs`); the description carries the topic's thoughts and
suggestions, entered by the human or by another agent (a briefing, a
radar finding, a journal pointer). The prefix for activity records and
journal titles is `CC`.

## The lifecycle

Seven stages per task, in order. Human gates are marked.

| # | Stage | Who | Output | Task state tag |
|---|-------|-----|--------|----------------|
| 1 | **Investigate + outline** | subagent (topic dir) | reference material + one or more candidate outlines, each with its sources and gathered investigation content | `state:outline-prepared` |
| 2 | **Outline gate** | **human** | approves one or more outlines / pushes back (`state:rework` + feedback journal) / cancels; small direct fixes allowed in-session | `state:outline-approved` |
| 3 | **Write** | subagent (topic dir) | the article MD + any images, in the topic dir | `state:draft-ready` |
| 4 | **Draft gate** | **human** | reviews, edits, approves, or pushes back (`state:rework`) | `state:draft-approved` |
| 5 | **Publish** | subagent (content/ dir, per the setup guide) | the post live on the blog; URL recorded | `state:published` |
| 6 | **Distribute (prep only)** | subagent (content/ dir, per the setup guide) | channel-specific posts for each guide channel, written to the topic dir. **Nothing is posted.** | `state:distribution-ready` |
| 7 | **Distribution gate** | **human** | reminded which posts are ready; revises them, then approves and **posts them themselves**; the task completes | *(completed)* |

Side states, per the shared protocol:

- `state:rework` at stages 2 and 4: feedback journal + rework dispatch with
  the feedback; re-enters at the same gate.
- `state:failed` at stages 5 and 6: the setup guide (`publication-guide.md`,
  `distribution-guide.md`) is missing or the run failed. Notification +
  handover alert; the scan re-checks the condition; unblocked by the
  human in an interactive session (fixes the guide or the tooling);
  re-enters at the failed stage.
- `state:blocked` per the shared protocol (rare here: a topic waiting on
  another task's output, e.g. a paper's acceptance).

**Automated posting is out of scope for this version.** Stage 6 stops
at writing the channel posts; stage 7's human posts them themselves.
Automated posting is a later investigation, not a stage here.

## Working directories

- **Pipeline dir:** `business-ops/content/` — the home of the
  pipeline: the setup guides live here, and this is the subagent's
  `--cwd` for stages 5 and 6, so those subagents inherit the
  publishing/distribution tooling and credentials the human set up
  here.
- **Topic dir:** `business-ops/content/<task-uid>-<short-slug>/` — one
  per task, the subagent's `--cwd` for stages 1 and 3, and the home of
  all of that task's artefacts:
  - reference material gathered during investigation
  - the outline doc(s), each named after the task
    (`<task-uid-short-slug>` + a suffix when there are several, e.g.
    `-outline-2`), sources and gathered content inside or linked
  - the draft MD, with embedded images in the same dir
  - the channel posts (stage 6), one per guide channel
- The coordinator creates the topic dir before the first dispatch.
  A topic dir from an earlier session is recovered, not recreated
  (shared protocol).
- **Cleanup on completion or cancellation:** the topic dir is kept —
  the published post, its images, and the channel posts are the
  record of what went out the door. Cancellation is a status, not a
  deletion.

## Setup guides (this pipeline's two)

Both live in the pipeline dir and are **human-authored** up front in an
interactive session (the agent may help build the tooling and draft the
instructions, but the guide is the human's instruction document). The
coordinator never invents or repairs them; absent or failing guide →
`state:failed` (shared protocol).

- **`publication-guide.md`** — how to deploy an approved draft to the
  blog: the platform, the tooling invocations, where credentials are
  read from, the steps. Stage 5's subagent follows it exactly and
  reports the live URL.
- **`distribution-guide.md`** — which channels a post is promoted on
  (e.g. twitter, linkedin, specific subreddits) and pointers to the
  per-channel tone references for the content on those channels.
  Stage 6's subagent writes one channel post per named channel; it
  writes nothing for channels the guide does not name.

If a guide does not exist yet, the coordinator does not start that
stage: the task waits (or is `state:failed` if it already attempted),
and the gate/handover block says "needs the publication/distribution
guide written in a session".

## Stage playbooks

### Investigate + outline (initial → `state:outline-prepared`)

One subagent does both, in one dispatch. `--cwd` is the **topic dir**
(creator first). Cognitive-heavy per the subagent skill's archetype
rules. The prompt is the task's title + description verbatim, plus:

```
1. Investigate the topic: gather the source material (the papers,
   products, or claims the topic turns on). Keep everything you
   gather in this working directory: notes, downloads, extracts,
   each with where it came from.
2. Write ONE OR MORE candidate outlines for the piece to this
   directory. Each outline: the angle, the structure (sections and
   what each says), the key claims with their sources, and what the
   piece must NOT say. Different outlines may take genuinely
   different angles; a single confident outline is also a valid
   result — do not pad the number.
3. Name each outline file after this task (the task id and short
   slug are in your prompt), with a suffix when there is more than
   one.
Do NOT write the article. Report: what you gathered, the outline
file names, and the angle of each in two lines.
```

When it is back, the coordinator:

1. Checks the outlines per the verification table (bounce and resume
   with specific gaps if they fail).
2. **Registers the outline file names in the task description** (the
   top section — this is the gate's index; the interactive session
   lists them without a directory hop).
3. Appends the activity record (`outline landed: <names>, <n> angles`)
   and sets the state tag to `outline-prepared`
   (`genesis tasks tags <uid> --state outline-prepared`; re-read the
   task after).
4. Queues the outline gate: the outline names, one line per angle,
   and the decision to make (approve one or more / what changes /
   drop).

### Outline gate (interactive)

One of four outcomes, recorded per the shared protocol:

- **Approve one or more:** the approved outline name(s) go into the
  task description; the state tag becomes `outline-approved`
  (`genesis tasks tags <uid> --state outline-approved`). The unapproved
  outlines stay in the topic dir, unlinked (they are data, not
  waste).
- **Push back:** the rework flow — feedback journal (`CC t-<uid>:
  feedback round N - <date>` with the human's words near-verbatim; a
  **task-type journal**, created with `--task-id <task-uid>`),
  state tag `state:rework`, handover block. The rework dispatch (next
  pass or on the human's say-so) resumes the outline job with the
  feedback and the existing topic dir; new or revised outlines land,
  the names are re-registered, and the task re-enters at the gate.
- **Small direct fix in-session:** the human directs a small fix and
  the coordinator applies it to the outline file directly (an activity
  record, no `state:rework`), then the approval proceeds.
- **Cancel:** the shared protocol's cancellation flow.

### Write (`state:outline-approved` → `state:draft-ready`)

Precondition: `state:outline-approved` with the approved outline name(s)
in the description. `--cwd` the topic dir. The prompt:

```
Write the article for the task below. The approved outline is in
<outline file path(s) in this directory> — work from it; do not
change its claims or its structure without flagging why. The
gathered material from the investigation is in this same directory;
use it, and add sources in the piece.
<task title + description verbatim>
<If a tone reference exists: "Write in this voice: <path to the tone
 reference>. If it does not exist, write clean, plain prose and say
 in your report that no tone reference was available.">
Write the article as markdown in this directory, and put any images
you create or include alongside it, embedded in the markdown.
Report: the article file name, its length, what you added beyond the
outline (if anything), and anything you could not finish.
```

When it is back, the coordinator checks per the verification table,
registers the article file name in the description, appends the activity
record, and sets the state tag to `draft-ready`
(`genesis tasks tags <uid> --state draft-ready`). The gate block: the
article path, its angle, length, and the voice-pass reminder (the
draft gate is where the human's voice is applied).

### Draft gate (interactive)

The human reviews the article (reads it, asks for edits, or works with
the coordinator on them in-session). Outcomes: **approve** → the state
tag becomes `draft-approved`
(`genesis tasks tags <uid> --state draft-approved`); **push back** → the
rework flow, the rework
dispatch resumes the writer with the feedback and the current article;
**small direct fix** → applied in-session per the shared protocol;
**cancel** → cancellation flow.

### Publish (`state:draft-approved` → `state:published`)

Precondition: `state:draft-approved` and `publication-guide.md` present in
the pipeline dir. `--cwd` is the **pipeline dir** (`business-ops/
content/`), not the topic dir, so the subagent inherits the
publishing tooling. The prompt:

```
Publish the approved draft to the blog. The publication steps are in
<content dir>/publication-guide.md — read it first and follow it
exactly. The draft and its images are in <topic dir path>.
Report: the live URL, the publish date, and exactly which steps you
ran. If any step fails or the guide is incomplete, STOP and report
the failure — do not improvise a different publishing path.
```

On success: the URL and date go to the activity log, the state tag
becomes `state:published` (`genesis tasks tags <uid> --state
published`), and the distribution stage becomes actionable (the pass
may continue to stage 6 in the same run, if `distribution-guide.md`
exists). On failure: the `state:failed` side state, re-entering at
stage 5 (shared protocol): the activity record names the failed step,
the handover block says what is missing, and the task waits for the
human's session.

### Distribute, prep only (`state:published` → `state:distribution-ready`)

Precondition: `state:published` and `distribution-guide.md` present.
`--cwd` the pipeline dir (inherits the channel tooling; in this
version the tooling is used for nothing but reading the guide's
channel list and tone pointers). The prompt:

```
Prepare the channel posts for the published piece. The channels and
their tone references are in <content dir>/distribution-guide.md —
read it first. The published article is in <topic dir path>.
For EACH channel the guide names, write a channel-specific post in
<topic dir path>, named for the channel, with the voice and
structure that channel's tone reference calls for. A channel post is
a restructure, not a copy: length, register, and hooks change per
channel.
Do NOT post, send, or submit anything to any channel. Write files
only. Report: one line per channel post written, and note any guide
channel you could not write for, and why.
```

On success: the channel post files are registered in the description,
an activity record is appended, the state tag becomes
`state:distribution-ready` (`genesis tasks tags <uid> --state
distribution-ready`). On failure (guide
missing, a channel's tone pointer broken): `state:failed`, re-entering at
stage 6.

### Distribution gate (interactive)

The human is reminded which tasks are `state:distribution-ready` (the gate
block lists them: task, channel posts, the live post URL). For each,
the human revises the channel posts (direct edits, in-session) and,
when happy, **posts them themselves**. After the human confirms the
posting is done, the coordinator records the confirmation as an activity
record (`distributed by human, <date>`) and **completes the task**. If
the human says the distribution is dropped, the task completes with a
one-line activity record (the post stays published; distribution
is optional).

## Verification table

The coordinator runs these checks before any state moves (shared
protocol's verification duty, content rows):

| Stage output | Coordinator check before the state moves |
|---|---|
| Outlines | Each outline has sources + gathered material present in the topic dir; on-topic vs the description; angles actually differ (or a single outline is justified); outline file names registered in the description |
| Article | Faithful to the approved outline (claims and structure); images present and embedded; tone reference followed (or the report flags it missing); article name registered |
| Published | The live URL responds; date recorded in the activity log |
| Channel posts | One file per guide channel, no more; each visibly restructured for its channel per the guide's tone ref; nothing posted anywhere (no send of any kind) |

## Intake

Interactive-mode playbook (intake records; it never dispatches — shared
protocol).

1. **Source.** A topic enters from the human directly, or from another
   agent (a scheduled briefing, a radar finding, a journal pointer).
   The source is recorded in the description, so the gate can see
   where the topic came from.
2. **Interview (for human-entered topics).** What the topic is, why
   now, any angle the human already holds, any hard constraint (a
   deadline, a must-include, a must-not-say). Ask only the questions
   that change the outline stage's work.
3. **Create the task.** Title = the topic (one line, readable in the
   task list). Description = the thoughts and suggestions, near
   verbatim where they came from the human. No state tag yet. One
   activity record:
   `genesis tasks append-event <uid> --text "[CC <date>] intake: task created (<source>)"`.
   The task
   enters the pipeline at the next pass or on the human's say-so.
4. **Journal material is task-linked.** When the topic's supporting
   material comes from a journal, that journal is a **task-type journal**
   linked to the topic's task (`--task-id <task-uid>`), and any new
   record for the topic is created the same way — the link is in the
   data, not pasted into the task description.

## Recurring scans (autonomous pass)

On top of the shared protocol's scan:

- **`state:failed` tasks:** re-check the setup condition (does the guide
  exist now? did the human fix the tooling?) before alerting again.
- **`state:distribution-ready` tasks:** always surfaced in the gate block
  so the human sees what is waiting on their posts; they are the
  pipeline's "waiting on you" line.
- **Stale gates:** a task sitting at a gate for many days is surfaced
  once in the gate block with its age, not nagged every pass.

## What the coordinator does not do (content additions)

On top of the shared protocol's list:

- Does not post, send, or submit anything to any channel or platform,
  ever, in this version: stages 5 and 6 write and deploy per the guide
  only; distribution is the human's hands.
- Does not decide the angle, the claims, or the voice: the outline and
  draft gates are the human's, and a subagent output that preempts a
  gate decision (an article that rewrites the approved outline's
  claims) is bounced, not forwarded.
- Does not touch the pipeline dir's setup guides; their contents are
  the human's document.
