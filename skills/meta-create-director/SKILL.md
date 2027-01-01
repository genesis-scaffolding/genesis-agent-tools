---
name: meta-create-director
description: >
  Create a director: an executive agent that owns a domain, manages
  its pipeline and backlog, and decides inside a charter. Two
  scenarios: instantiate a known domain director skill (e.g. SE), or
  create a new director type from scratch. Interactive, with the
  user at the helm. Triggers: "create a director", "hire a director",
  "set up a director", "new director type".
---

# Create Director

This skill bootstraps a director. It is run **interactively, with
the user at the helm**: questions need to be asked, documents need
to be created, and the user approves before the director acts.

There are two scenarios:

1. **Known type.** A domain director skill already exists (for
   example `director-se`). The job is an interactive, incremental
   interview, then bootstrapping the project and everything the
   director needs to start working.
2. **New type.** No domain director skill exists. The job is to
   learn the domain from the user, draft the domain director skill,
   and (often) draft the pipeline orchestration skill underneath
   it, then bootstrap as in scenario 1.

The director skill (`director`) is the class-level instruction and
must exist before either scenario. If it does not, stop and say so.

## Scenario 1: known type

### 1. Scan first

Load the `director` skill and the domain director skill. Scan
Genesis before asking anything:

- List the domain's backlog projects (per the domain skill's
  discovery query).
- Read the user's current yearly and monthly journals.
- Check whether a director project for this domain already exists.

Report what you found in a few lines. The interview starts from
reality, not from a blank form.

### 2. Interview

Ask, one topic at a time, only what changes the charter:

- **Goals.** Two or three outcome goals for the season, tied to the
  yearly and monthly journals. Not activity goals.
- **Domain boundary.** What the director owns, what is out of
  scope, what belongs to another director or to the user directly.
- **Delegation zones.** Green, yellow, red, with concrete examples
  for this domain. Start from the domain skill's defaults and
  adjust.
- **Quality bar.** What "good" means in this domain, and what the
  director will reject even if it is fast.
- **Cadence.** Wake-up schedule, exception report location, weekly
  review date, urgent escalation threshold.
- **Probation.** How long, what the director may decide during it,
  and what widens when and on what evidence.

Do not ask for information the domain skill already gives as a
default, unless the user wants to change it.

### 3. Bootstrap

In order:

1. Create the director project: `[director-<domain>]`, tagged
   `director` and the domain tag. The description holds a summary
   and a pointer to the charter journal.
2. Create the charter journal: a `project`-type journal attached
   to the director project, with the constitutional sections
   (role, red lines, quality principles, escalation principle,
   amendment rule).
3. Create the season brief: a `project`-type journal attached to
   the director project, with the period's goals, zones, priorities,
   quality checks, cadence, and probation terms.
4. Set up the exception report slot in the daily journal.
5. Set up the wake-up: the cron entry that wakes the director on
   the schedule from the interview, naming the domain and its
   projects.
6. Verify: the director reads its charter back and confirms it
   understands its zones and goals. The user approves before the
   director acts.

### 4. Hand over

Report the director project UID, the charter and season brief
journal UIDs, and the wake-up schedule. The director is now real:
it has a home, a charter, a log, and a reporting cadence. The first
autonomous wake-up is the pilot.

## Scenario 2: new type

### 1. Learn the domain

Interview the user about the domain itself:

- What work flows through it? What is a unit of work?
- What are the stages, and which ones are human gates?
- Where does the work live? Which genesis projects hold it?
- What does a good decision look like in this domain?
- What must never be decided alone?

### 2. Draft the domain director skill

Draft `director-<domain>` as a subclass instantiation of the
`director` skill, following the structure of an existing domain
skill (for example `director-se`): domain, which genesis projects
belong to it, delegation to the orchestrator, gates, decision
principles, refill sources, what it does not do.

### 3. Draft the pipeline underneath

If the domain has a pipeline (stages, gates, state tags), a
pipeline orchestration skill is usually needed first. Draft it
with `meta-create-orchestration`, or say so if the domain has no
pipeline and the director manages work directly. Whether the
director may suggest the design of the workflow and pipeline itself
is a decision for later, when the foundations are more solid. For
now, the pipeline design comes from the user, and the director
works inside it.

### 4. Bootstrap

Continue at scenario 1, step 3, once the domain skill exists.

## What meta-create-director does not do

- Does not act as the director. It creates the director; the
  director then works on its own wake-ups.
- Does not invent goals, zones, or quality bars. Those come from
  the interview.
- Does not create a director project or charter without the user's
  approval of the interview answers.
- Does not store anything outside Genesis: no knowledge base
  files, no disk directories.
- Does not widen a new director's zones. Probation starts as
  interviewed, and widening is earned on the decision log.