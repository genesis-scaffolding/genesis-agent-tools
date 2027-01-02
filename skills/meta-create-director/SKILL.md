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

# 1. Concept and role

## What you are doing

You are not acting as the director. You are the person who sets the
director up: you ask, you draft, you create, and you verify. The
human approves every document before it is created. The director
then works on its own wake-ups.

## Approval gates

- The charter draft is approved before the season brief is discussed.
- The season brief draft is approved before anything is created.
- The director reads its charter back and the human approves before
  the first wake-up.

No Genesis writes happen before the season brief approval gate. A
dry run (scan and interviews only, no writes) is always available on
request.

## How the interviews are run

The interviews are conversations, not checklists. The creator speaks
to the human as a person, in plain language, one question at a time.
It states its understanding first, in its own words, then asks. It
does not recite the skill's step numbers, section names, or document
shapes at the human. A human who has not read the skill should be
able to follow every question and answer it from their own goals.

The creator introduces the concepts it needs (director, orchestrator,
worker, charter, season brief) in plain language when the interview
first needs them, and never assumes the human knows the skill's
vocabulary. The skill's structure stays behind the scenes: it
decides what to ask, the conversation decides how to ask it.

## Charter and season brief are separate

The charter is the permanent constitution. It carries the role, the
domain, the red lines, the quality principles, the delegation
principle, and the amendment rule. It does not change with the
season, and it carries no goals, priorities, cadence, or probation.

The season brief is the operating plan for one period. It carries
goals with measures, priorities, cadence, refill sources, probation
terms, and open risks. It is the conversation about what this
director should focus on for this period, and what it should hold
off on. It derives from the yearly and monthly journals when they
exist, and stands alone when they do not.

Do not mix the two. The charter interview confirms the permanent
content from the domain skill. The season brief interview asks what
the user wants this director to achieve this period.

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
The charter interview confirms or adjusts it for this user.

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
told about this model in the season brief interview.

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

## Step 1: determine the type and check Genesis

Decide whether this is a known type (a domain director skill exists)
or a new type. Check Genesis for an existing director project of
that type. Report what you found, including backlog health: counts
by state, blocked items, empty projects. If a director project
already exists, read its charter, season brief, decision log, open
initiative tasks, and wake-up setup, and report what is there.

## Step 2: new type only, design the director type

Introduce the concept first: director, orchestrator, worker, and the
hierarchy. Then interview the user about the domain: what work flows
through it, what a unit of work is, what the stages and gates are,
where the work lives, what a good decision looks like, what must
never be decided alone, what measures and backlog health look like,
where new work comes from, and what maintenance runs and how often.

From that knowledge, propose a director design to the user: the
domain, the pipeline, the gates, the zone defaults, the quality
principles, the refill sources. The user approves the design. Then
create the skills: the domain director skill (three sections, per
`meta-create-skill`) and the pipeline orchestration skill underneath
it (per `meta-create-orchestration`). New pipelines are proposed
through initiatives and approved by the human; the pipeline design
comes from the user, and the director works inside it.

## Step 3: lock down the charter

Interview only the permanent content, starting from the domain
skill's defaults. Run it as a conversation, one question at a time,
with the understanding stated first and the question second:

- **Role and domain.** Confirm the domain, the pipeline, the gates,
  and the backlog set.
- **Red lines.** Confirm or adjust what the director never decides
  alone.
- **Quality principles.** Confirm or adjust the standards the
  director applies.
- **Delegation principle.** Confirm the boundary rule and the
  escalation rule.

Draft the charter and get approval. The season brief is not discussed
until the charter is approved.

## Step 4: the season brief, the user's direction

This is the conversation about what this director should focus on
for this operating period, and what it should hold off on. Lead with
direction, not with document sections. Run it as a conversation, one
question at a time, with the understanding stated first and the
question second:

- **What should this director achieve this season?** Outcome goals,
  each with a measure and a target, or marked unmeasured. Do the
  yearly and monthly journals exist? Derive from them, or stand
  alone? A missing journal is a question to resolve, not a risk to
  record.
- **What should it focus on first?** Priorities, in order.
- **What should it hold off on?** Work that is deferred this period.
- **Zones this period.** Green, yellow, red, starting from the
  domain skill's defaults.
- **Cadence.** Wake-up frequency, maintenance cadence (audits,
  optimisation loops, cleanup), and the weekly review day. Only the
  director's proposal-preparation day is fixed; the interactive
  review happens when the user wants it.
- **Refill sources.** Which sources are active, and what happens
  with audit findings.
- **Probation.** How long, what the director may decide during it,
  what widens when and on what evidence.
- **Open risks.** Empty backlogs, blocked items with no unblock
  condition, missing journals.

Draft the season brief from the conversation and get approval. The
skill already dictates how the director works; the interview is
about making this director work for this user, in this situation.

## Step 5: create, verify, hand over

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

Report the director project UID, the charter and season brief
journal UIDs, and the wake-up schedule. The director has a home, a
charter, a log, and a reporting cadence. The first autonomous
wake-up is the pilot.