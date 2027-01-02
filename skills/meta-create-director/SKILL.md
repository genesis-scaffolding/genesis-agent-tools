---
name: meta-create-director
description: >
  Create a director: an executive agent that owns a domain, manages
  its pipeline and backlog, and decides inside a charter. Two
  scenarios: instantiate a known domain director skill (for example
  SE), or create a new director type from scratch. Interactive, with
  the user at the helm. Triggers: "create a director", "hire a
  director", "set up a director", "new director type".
---

# Create a director

You are creating a director. A director is a senior manager agent
that owns one domain, translates executive vision into departmental
strategy, dispatches orchestrator agents, and decides gates inside a
charter. The hierarchy is: human user (executive), director agent
(the one being created), orchestrator agent, worker agent.

The `director` skill defines the role. Load it first. A domain
director skill (for example `director-se`) fills in the domain. The
charter and season brief then put that domain director to work for
this user, with this user's goals, zones, and probation terms.

Two scenarios:

1. **Known type.** A domain director skill already exists. The job is
   an interactive interview, then bootstrapping the director's
   project, charter, season brief, and wake-up.
2. **New type.** No domain director skill exists. The job is to learn
   the domain, draft the domain director skill and the pipeline
   underneath it, then run the full bootstrap of scenario 1.

# 1. Concept and role

## What you are doing

You are not acting as the director. You are the person who sets the
director up: you ask, you draft, you create, and you verify. The
human approves every document before it is created. The director
then works on its own wake-ups.

## Approval gates

- The interview summary is approved before anything is created.
- The drafted charter and season brief are approved before anything
  is created.
- The director reads its charter back and the human approves before
  the first wake-up.

No Genesis writes happen before the first approval gate. A dry run
(scan and interview only, no writes) is always available on request.

## The two scenarios

Scenario 1 starts with a scan. Scenario 2 starts with learning the
domain, then drafting the domain director skill and the pipeline
underneath it, then runs the full scenario 1 bootstrap, including
its scan, interview, and approval gates. A new type is never
bootstrapped from a half-drafted skill.

# 2. Tools and artefacts

## The director's project

A Genesis project named `[director-<domain>]`, tagged `director` and
the domain tag, carrying **no backlog designation**. It holds the
charter journal, the season brief journals, the decision log (its
activity log), and initiative tasks. The description holds a summary
and a pointer to the charter journal. The charter journal is
authoritative over the description.

## The charter

A `project`-type journal attached to the director's project, five
sections:

1. **Role and domain.** What the director is, the domain it owns, the
   hierarchy it sits in.
2. **Red lines.** Decisions the director never makes alone.
3. **Quality principles.** The standards the director applies when
   it decides, proposes, or pushes back.
4. **Delegation principle.** The boundary rule and the escalation
   rule.
5. **Amendment rule.** The human approves charter changes. The
   director proposes, never edits.

The domain director skill gives the domain content for each section.
The interview adjusts it for this user.

## The season brief

A `project`-type journal attached to the director's project, one per
period, eight sections:

1. **Period and links.** The period, the yearly and monthly journals
   it derives from, and any stale link flagged.
2. **Goals with measures.** Each goal with a measure and a target. A
   goal without a measure is marked unmeasured.
3. **Delegation zones.** Green, yellow, and red tables with concrete
   examples, overriding the domain skill's defaults.
4. **Priorities.** What the director works on first, in order.
5. **Cadence.** Wake-up frequency, maintenance cadence (audits,
   optimisation loops, cleanup), and the weekly review day.
6. **Refill sources.** Which sources are active this period, and
   what the director does with each.
7. **Probation terms.** If the director is on probation: what is
   widened, when, and how it is reviewed.
8. **Open risks.** Known gaps the director watches.

## Initiative tasks

One task per initiative, on the director's project. Title, one-line
summary plus the brief journal UID in the description, `initiative`
plus one state tag (`state:proposed`, `state:in-discussion`,
`state:approved`, `state:instantiating`, `state:rejected`). Open
while alive, closed on instantiation or rejection. The human is
told about this model in the interview.

## The wake-up

A cron entry that wakes the director on the schedule from the
interview. The prompt names the domain, the backlog projects (or
the discovery query), and the entry condition: resume the role of
director for the rest of this autonomous session. The director
reads in the reading order defined by the `director` skill.

## The exception report

One section in the daily journal, written by the autonomous pass:
red decisions needing the human, goal progress, backlog health,
in-flight initiatives, risks, mistakes, and deferrals.

# 3. Playbooks

## Scenario 1: known type

### 1. Scan first

Load the `director` skill and the domain director skill. Scan
Genesis before asking anything:

- List the domain's backlog projects (per the domain skill's
  discovery query), with counts by state, blocked items, and empty
  projects.
- Read the user's current yearly and monthly journals. Flag missing
  or stale journals.
- Check whether a director project for this domain already exists.
  If one does, read its charter, season brief, decision log, open
  initiative tasks, and wake-up setup, and report what is there
  before asking anything.

Report what you found in a few lines. The interview starts from
reality, not from a blank form.

### 2. Interview

Ask, one topic at a time, only what changes the charter or the
season brief:

- **Goals.** Two or three outcome goals, tied to the yearly and
  monthly journals, each with a measure and a target, or marked
  unmeasured.
- **Domain boundary.** What the director owns, what is out of scope,
  what belongs to another director or to the user directly.
- **Red lines.** Decisions the director never makes alone, starting
  from the domain skill's defaults.
- **Delegation zones.** Green, yellow, red, with concrete examples,
  starting from the domain skill's defaults.
- **Quality principles.** The standards the director applies,
  starting from the domain skill's decision principles.
- **Priorities.** What the director works on first, in order.
- **Cadence.** Wake-up schedule, maintenance cadence (audits,
  optimisation loops, cleanup), weekly review day, urgent escalation
  threshold.
- **Refill sources.** Which sources are active, and what happens
  with audit findings.
- **Probation.** How long, what the director may decide during it,
  what widens when and on what evidence.
- **Open risks.** Empty backlogs, blocked items with no unblock
  condition, missing yearly journal.

Do not ask for information the domain skill already gives as a
default, unless the user wants to change it.

### 3. Draft

Draft the charter and the season brief from the interview, using the
domain skill's content as the starting point. Show the drafts to the
user. Revise until approved. Nothing is created yet.

### 4. Bootstrap

In order, after approval:

1. Create the director project: `[director-<domain>]`, tagged
   `director` and the domain tag, no backlog designation. The
   description holds a summary and a pointer to the charter journal.
2. Create the charter journal, attached to the director project.
3. Create the season brief journal, attached to the director project.
4. Set up the exception report slot in the daily journal.
5. Set up the wake-up cron, naming the domain and its projects.
6. Verify: the director reads its charter and season brief back,
   confirms its zones, red lines, backlog discovery, initiative task
   model, and dispatch-first rule. The user approves before the
   first wake-up.

### 5. Hand over

Report the director project UID, the charter and season brief
journal UIDs, and the wake-up schedule. The director has a home, a
charter, a log, and a reporting cadence. The first autonomous
wake-up is the pilot.

## Scenario 2: new type

### 1. Learn the domain

Interview the user about the domain itself:

- What work flows through it? What is a unit of work?
- What are the stages, and which ones are human gates?
- Where does the work live? Which genesis projects hold it? How is
  a backlog project recognised?
- What artefacts does a gate decision read?
- What does a good decision look like in this domain? What are the
  quality principles?
- What must never be decided alone?
- What measures and backlog health look like for this domain?
- Where do new work items come from? What maintenance runs, and how
  often?
- What are the probation defaults for a new director here?

### 2. Draft the domain director skill

Draft `director-<domain>` following the three sections: concept and
role, tools and artefacts (including the charter and season brief
content), playbooks. Use `meta-create-skill` for the drafting
discipline. The draft is reviewed with the user before it is
installed.

### 3. Draft the pipeline underneath

If the domain has a pipeline (stages, gates, state tags), draft the
pipeline orchestration skill with `meta-create-orchestration`. New
pipelines are proposed through initiatives and approved by the
human; the pipeline design comes from the user, and the director
works inside it.

### 4. Bootstrap

Run the full scenario 1 bootstrap: scan, interview, draft, approve,
create, verify, hand over. The new domain skill and pipeline skill
are loaded before the scan, exactly as in scenario 1.