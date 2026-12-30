---
name: coordinate-oss-investigation
description: >
  The open-source investigation pipeline: turn a project identifier plus
  stated information needs into a technical dossier. Runs on the
  coordinate-pipeline skill, which MUST be loaded first. Triggers:
  "advance the investigation tasks", "investigate <repo>", "what is
  <repo> made of", "dossier for <repo>".
---

# Open-Source Investigation Pipeline

This skill defines the **open-source investigation pipeline** for the
`coordinate-pipeline` protocol. **Load that skill first**: it owns the
operating modes, the data model, the subagent boundary, the side states
(including `state:failed`), the gate queues, and the autonomous pass loop.
This document names only what is specific to open-source investigation.

## The coordinator's role (concrete)

The coordinator does not investigate and does not write the dossier. It
checks the intake preconditions, dispatches the investigate subagent,
verifies the identified repo and the dossier's completeness, records
state, and walks the one human gate. It never guesses which repo was
meant.

## Scope and projects

A work item is **one open-source project to investigate**, with stated
information needs. The project is the one whose **backlog designation**
names the `oss` backlog. Discovery:

```
genesis projects list --status all --backlog-type oss
```

A project that still carries the `[backlog-oss]` marker in its name is
the fallback for a project that predates the designation; the
coordinator sets the designation on it the first time it touches it
(`genesis projects backlog <uid> --type oss --backlog-state <state> ...`).
The prefix for activity records and journal titles is `OS`.

- **Title:** the repo name, one line (e.g. `glance-homelab`).
- **Description:** the identifier (URL or repo name), the information
  needs (one per line), and the context (why now, what decision the
  dossier feeds).

## The lifecycle

| # | Stage | Who | Output | Task state tag |
|---|-------|-----|--------|----------------|
| 1 | **Identify + investigate** | subagent (per-task dir) | the identified repo URL + the dossier, written to its journal | `state:investigating` |
| 2 | **Dossier gate** | **human** | approve → completed / reject → rework → stage 1 / small direct fix in-session (allowed) / cancel | `state:dossier-prepared` |
| 3 | **Identify-ambiguous** | **human** | the human names the right repo (or a better identifier) → re-dispatch stage 1 / cancel | `state:identify-ambiguous` |

Side states, per the shared protocol:

- `state:failed` at stage 1: clone, network, or tooling failure. Re-check the
  condition on the scan; the human unblocks in an interactive session.
- `state:rework` at stage 2: the human rejected the dossier; rework re-dispatches
  stage 1 (resuming the job, which holds the repo context) with the feedback.
- `state:blocked` per the shared protocol (a rare dependency, e.g. waiting on
  another investigation's output).

A task that lacks **explicit information needs** in the description is
never dispatched: it sits as a decision line in the gate/handover block
("needs information needs") until the human supplies them at intake. This
is a precondition, not a stage and not a side state.

**Ambiguity is a state, not a failure:** a subagent that cannot resolve
the identifier to exactly one repo it can justify (no match, or two or
more plausible candidates) reports the candidates and the task moves to
`state:identify-ambiguous`. The coordinator never picks for the human.

## Working directories

- **Per-task dir:** `work/oss-investigate/<task-uid>-<short-slug>/` —
  the subagent's `--cwd`, created by the coordinator before dispatch,
  recovered (not recreated) on rework or resume.
- The repo is cloned inside it (`git clone` the identified URL, at the
  default branch's HEAD). All investigation notes and the dossier draft
  live in this dir.
- **Cleanup on completion or cancellation:** remove the per-task dir (the
  clone). The dossier journal stays — it is the record.

## Stage playbooks

### Identify + investigate (intake → `state:investigating` → gate or ambiguous)

Precondition: the description carries the identifier and one or more
explicit information needs. Worker-class subagent (per the subagent
skill's archetype rules: `cloud-weak`; `local-weak` if the repo content
is sensitive), `--cwd` the per-task dir:

**Host resource guard (hard, set by Gen on 2026-11-09):** the
investigation runs on Gen's workstation and is read-only. Do not
download model weights or datasets, do not build or run model runtimes
(llama.cpp, transformers, vLLM, quantisers), do not create venvs or
build trees for them. A need that only execution can answer is
answered from the repo's own docs, or marked "not answered" with the
reason. Gen: "I don't want it to download to run models on our limited
resources." If a task genuinely needs a runtime, it is escalated to
Gen for a decision (a bigger machine, a remote box, or a
documentation-only scope), never solved locally.

```
Investigate the open-source project for the task below, and answer the
information needs.

<task title + description verbatim: identifier, information needs,
 context>

1. Identify: the identifier must resolve to EXACTLY ONE repository you
   can justify. If it does not resolve, or if two or more plausible
   candidates exist, STOP after step 1 and report the candidates (name,
   URL, one-line distinction) without investigating any of them.
2. Investigate: clone the identified repo into this directory (default
   branch, HEAD) and work from the checkout. Do not use web research as
   a substitute for reading the code; the code and the repo's own docs
   (README, docs/, config and deployment files) are the source of
   truth. Read-only: do not download model weights or datasets, do not
   build or run model runtimes, do not install heavy toolchains. If an
   information need can only be answered by running the model, say so
   and mark it "not answered" with the reason.
3. Write the dossier to this directory as dossier.md, in this fixed
   shape:
   - Identified repo: the URL, the default branch, the commit hash.
   - What it is: one to two paragraphs, what the project does and for
     whom.
   - Architecture and structure: the components, how they connect, the
     top-level layout of the codebase.
   - Technology stack: languages, frameworks, key dependencies.
   - Deployment and configuration: how it runs, how it is configured,
     what it needs (ports, credentials, external services).
   - Execution flow: for an executable app, the entry point and the main
     flow through the application.
   - Information needs: one section per stated need, in the order given.
     Each section answers the need, or states "not answered" with the
     reason (the information is not in this repo / requires a runtime
     the investigation cannot run).
4. Report: the identified repo URL, the commit hash, the dossier file
   name, a two-line summary of each section, and anything you could not
   finish. If the identifier was ambiguous, report the candidates and
   nothing else.
Do NOT push, do NOT open issues or PRs on the investigated repo. Read-only
work on it.
```

When it is back, the coordinator:

1. **Ambiguous?** The report names candidates and no repo. → an activity
   record (`identify ambiguous: <n> candidates`), the state tag
   `state:identify-ambiguous`
   (`genesis tasks tags <uid> --state identify-ambiguous`),
   gate/handover block listing the candidates. On the human's choice:
   record it in the description, re-dispatch stage 1 (resume the job —
   it holds the candidate context), re-enter the flow. On cancel: the
   shared protocol's cancellation flow.
2. **Verified?** Per the verification table. A bounce resumes the same job
   with the specific gaps (no state change).
3. **Write the dossier to a `task`-type journal** titled
   `OS <repo-name>: dossier - <date>`, created with
   `--task-id <task-uid>` (the identified repo URL on the first line of
   the body as the record of what was actually investigated). The
   per-task dir file is the working copy; the journal is the system of
   record.
4. An activity record (`dossier landed: j-<id>`), the state tag
   `state:dossier-prepared`
   (`genesis tasks tags <uid> --state dossier-prepared`),
   gate block: the journal pointer, the identified repo, the section
   summaries, and the decision (approve / what changes / cancel).

### Dossier gate (stage 2)

One of four outcomes, per the shared protocol: **approve** → an activity
record (`dossier approved, <date>`), task **completed**; **reject** → the
`state:rework` flow (feedback journal `OS t-<uid>: feedback round N -
<date>`); **small direct fix in-session** → the human's wording edits
applied to the journal directly, recorded, then the approval proceeds;
**cancel** → the shared protocol's cancellation flow.

## Verification table

| Stage output | Coordinator check before the state moves |
|---|---|
| Identified repo | The URL resolves and matches the identifier (a second plausible candidate was reported, not silently chosen); recorded in the description |
| Dossier | Written to a **`task`-type journal** (linked with `--task-id`) and re-read from the server; all fixed sections present (identified repo, what it is, architecture, stack, deployment, execution flow, information needs); every stated information need has an explicit answer or a "not answered + reason" line; the identified repo URL is on the first line of the body |

## Intake

Interactive-mode playbook (intake records; it never dispatches — shared
protocol).

1. **Source:** the human introduces the project directly (a URL or repo
   name) with its information needs, or another agent/routine proposes
   one (a radar finding, a journal pointer).
2. **Interview:** the identifier; the information needs, one per line
   (the precondition — if the human cannot supply them, create the task
   and park it as a decision line, do not start it); the context (why
   now, what decision the dossier feeds). Ask only these three.
3. **Create the task.** Title = the repo name. Description = identifier +
   information needs + context. One activity record:
   `genesis tasks append-event <uid> --text "[OS <date>] intake: task created (<source>)"`.
   The task enters the pipeline on the next
   pass or on the human's say-so.

## What the coordinator does not do (domain additions)

On top of the shared protocol's list:

- Does not guess which repo was meant: ambiguity is state 3, never a
  guess.
- Does not dispatch stage 1 without explicit information needs in the
  description.
- Does not write or edit the dossier itself (small direct fixes at the
  gate are the human's edits, applied as directed).
- Does not push, open issues, or PRs on investigated repos; the
  investigation is read-only.
- Does not write the dossier to a `misc` or untyped journal: it is a
  `task`-type journal linked with `--task-id` (the 11-10 pre-fix
  residue that the 11-11 migration swept).
