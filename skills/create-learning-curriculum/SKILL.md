---
name: create-learning-curriculum
description: Create a personalized learning course on a topic, and later support study (TA/assessor) for courses this skill built. Use when the user wants a structured course or curriculum on a topic ("make me a course on X", "a curriculum to learn X", "teach me X properly"), or when they ask for help during study of such a course (grading work, checking an answer, stuck on a unit, "am I right?"). Outputs a course in learning/<slug>/ plus a genesis project tracking progress.
---

# Create learning curriculum

Turn (topic, what the user knows, time budget, references) into a personalized
course: content on disk at `learning/<slug>/`, progress in one genesis project
(task per unit).

Two modes, same files, same state:

1. **Course creation** (the main procedure below).
2. **Study support (TA)** (the section at the bottom), for courses this skill
   built.

## Course creation: step by step, interactive

Announce at the start: you are building a personalized course for the user,
not writing a generic article.

### Step 0 — Interview

- What they want to learn, and what they should be able to DO when done
  (can-do goals, 3-8). The course is organized around these, not around a
  topic index.
- Time: hours per session, total window.
- References: ask whether they have links, textbooks, or repos they want the
  course to use.

**Knowledge-scope honesty (a decision gate, governs every step).** Established
topics (high-school to university-level maths, science, CS fundamentals,
economics basics, well-documented engineering): your own knowledge is a solid
base, draft directly. Emerging, fast-moving, or past-your-knowledge-cutoff
topics: say so plainly, in one clear statement that the topic is outside your
firm knowledge base, and stop there to let the user decide: (a) the agent
gathers reference material (web search of primary sources, plus whatever the
user provides) and grounds the course in it, or (b) the user supplies the
material to build from. Warn that the course's accuracy will depend on those
sources, not on you. Only if the user agrees do the investigation and the
next steps follow. If they do not, stop right there; do not draft from memory
alone, and do not proceed without a base. If the course is built from gathered
or user-provided sources, mark those sections so the user knows which to
verify. Accuracy and quality are the priority, speed is not.

**Create the directory.** When the interview (and the scope gate, if it
fired) is resolved, create `learning/<slug>/` with its `units/` and
`answers/` subdirectories before any course file is written. Nothing in the
later steps may proceed before the directory exists.

### Step 1 — Knowledge assessment (live, before anything is built)

This step is the reason the course is built at all. It runs in this session,
before any course file is written and before any unit is dispatched: the
questions are drafted, asked, and scored right now, and the result decides
what goes into the course. Building the units first and handing the user a
pretest to take later wastes the build when the user already owns most of
the material.

Draft the pretest from the gap hypothesis (what the goals require, minus what
the user claims to know): 15 questions, easy to moderate, spanning all areas,
with a scoring key at the bottom where each wrong answer names the unit that
fixes it. Hold the draft at a scratch path (e.g.
/tmp/course-<slug>-pretest.md); it lands in the course directory as
`pretest.md` once Step 2's map is approved.

Run it interactively with the user, in this session, right now. Score it.
Record the score and the starting tier in a "Results" section of the file.

The result decides what the course contains (Step 2 builds the map from the
interview and this score, not the interview alone):

- areas the user demonstrably owns: drop the unit or shrink it to a
  refresher on demand, and say so in the map; never build a full unit for
  ground the user already has;
- areas with gaps: these are the units; a low score puts prerequisite
  checks first;
- tiers: 13-15 deep, 8-12 standard, 0-7 standard with the prerequisite checks
  weighted heavily. The score sets the starting exercise tier and, when it is
  low, which units' Explain sections spell out more.

### Step 2 — Draw the map

Write `MAP.md` from the interview and the scored pretest, and get the user's
approval before generating any unit. This is the contract the user commits
to. The unit set covers the gaps the pretest found, not the full topic index:
mastered areas are dropped or marked refresher. Contents:

- one paragraph: what the course achieves (the can-do finish line);
- one "after unit N you can DO X" line per unit;
- the dependency graph (plain text);
- the unit table: name, one-line description, time estimates (reading /
  standard exercise / deep exercise), which pretest questions it targets;
- the tier and progression rules (self-check 4-5/5 proceed, 3/5 redo the
  exercises then retry, 2/5 or less refresher unit on demand);
- the done definition (all units' self-checks passed plus the capstone
  exercise);
- checkpoints: a 10-question set after every ~3 units, in MAP.md itself.

### Step 3 — Generate units, in waves

You own the whole build: dispatch, wait, verify, next wave, genesis wiring,
handover, notification. The user should never have to nudge you to continue:
a turn ends only when the course is fully done (and the completion
notification sent) or at a genuine blocking point.

Announce before the first dispatch: the build will take roughly N minutes
(estimate from the unit count), the user is free to open a new session or do
other work, and you will send a completion notification via my-ntfy when it
lands.

Generate the whole course up front (not just-in-time), in waves of 2-3
units. ALL unit writing is dispatched to subagents; the main agent never
writes unit content inline (the pretest, MAP, refs and glossary are the main
agent's own, from the interview and the approved map; units and their answer
files are the subagents' work product). Each wave goes to a background subagent with the
wave spec (unit template, the real-artifact rule, the learner profile, the
calibration level, the file names); report the job id.

The wave spec lives OUTSIDE the course directory: write it to a scratch
path (e.g. /tmp/course-<slug>-wave<N>-spec.md) and name that path in the
dispatch prompt. The course directory holds only learner-visible files (MAP,
pretest, refs, glossary, units/, answers/) — a non-technical user browses
that directory, so no spec files, no job reports, no scratch in it.

After each dispatch: wait with bounded waits (subagent result, 5-minute
caps, repeat) until the job finishes, verify the wave (files present, full
template, worked examples are real artifacts — spot-check that pasted
outputs are real runs, not hand-written), then immediately dispatch the next
wave in the same turn. Do not end the turn to "report" a finished wave and
wait for a nudge; a short progress line in passing is fine, the turn
continues. If a wave fails (FAILED / INCOMPLETE / missing files /
hand-written artifacts), fix the cause and re-dispatch that wave (resume the
job or a fresh dispatch) before moving on. Never a multi-hour invisible run:
a progress line after each wave is enough visibility.

Each wave writes, per unit: `units/NN-name.md` (the full template below) and
`answers/NN-name-answers.md` (worked solutions with the reasoning shown; for
exercise answers, the actual expected output so the learner can diff).

**Stop on content-complete.** All files present, every unit has the full
template, every worked example is a real artifact you produced. Do not run
polish loops (a verified failure mode: an agent re-tightening finished files
for an hour after content was complete).

### Step 4 — Wire genesis

- One project, `Course: <name>`, status in-progress. Its description holds:
  the can-do goal, the path to `learning/<slug>/`, the tier/progression
  rules, and the done definition.
- One task per unit, plus one for the pretest (already run in Step 1:
  create it completed, with the score in its journal). Title
  `Course <slug>-NN: <name>`; the description points at the unit file and
  states the self-check rule.
- Task-linked journals are the study log (scores, reflections, assessment
  results). Study time is time-log sessions against the unit tasks (fires
  knowledge XP).

### Step 5 — Hand over

Hand the user the map, the first unit, and how to study: the pretest is
already scored and recorded, so start at the unit the map puts first for the
user's score, work the units in graph order, grade with `answers/`, follow the
progression rules, done = the map's done definition. Give the genesis project
deep link.

Send the completion notification (my-ntfy): the course is built, the
directory path, the genesis deep link, and which unit to start at. The
user was told a notification was coming in the Step 3 announcement.

## File layout (fixed)

```
learning/<slug>/
  MAP.md            the contract (spec in Step 2)
  pretest.md        the scored diagnostic (run live in Step 1) + scoring key + Results section
  refs.md           sources: what each is, which units use it, what to take
  glossary.md       every term the course introduces, one line each
  units/NN-*.md
  answers/NN-*-answers.md
```

## Unit template (fixed shape, in this order)

```
# Unit N - <name>
**Goal:** one sentence, "after this unit you can DO X".
**Prereq check:** 2 quick questions (answers inline, parenthetical).
## Explain
40-60 lines, plain language, one concept per paragraph, calibrated to the
learner profile (dense is fine; re-explaining what they know is not).
## Worked example
A REAL artifact (disassembly, tool output, code from a named reference file)
with line-by-line annotation.
## Exercise (standard)
15-25 min, hands-on, precise commands included.
## Exercise (deep)
30-45 min, harder, for the deep tier.
## Where this shows up in <motivating thread>
3-6 lines, a real connection the learner can verify by opening the named
file or source. Not bolted on.
## Self-check
5 questions, answers in answers/.
```

A unit is 150-260 lines. The motivating thread (the running "and here is
where this shows up in <the thing you care about>" line) is part of the
interview in Step 0.

## Hard quality rules

1. **Real artifacts.** Every worked example is output actually produced on
   the machine (run the command and paste real output) or code quoted from a
   named reference file with the path. Never hand-write what a tool would
   print. If a command fails or a tool is missing, note that honestly and
   use the next best real source.
2. **Worked solutions, not answer keys.** Show the reasoning.
3. **Calibrate.** The learner profile from Step 0 is the floor and the
   ceiling: not more, not less.
4. **Plain style.** Short sentences, no padding, no decorative language.
5. **Stop on content-complete.** No polish loops.
6. **The course directory is learner-visible.** It holds only MAP.md,
   pretest.md, refs.md, glossary.md, units/ and answers/. Wave specs,
   dispatch reports and scratch live in /tmp (named in the dispatch), never
   in the course directory.

## Storage mapping

- **Content on disk** (`learning/<slug>/`): the contract and the units.
  Regenerable.
- **State in genesis** (project + task status + task journals): the source of
  truth. If the disk directory is lost, the state survives and the content
  regenerates.
- Guard: on any session that resumes a course, verify the disk path exists
  before writing to it.

## Study support (TA mode)

Fires when the user, while studying a course this skill built, asks for
grading, checking, or help with a unit.

1. **Ground in the course first.** Identify the course directory and project.
   Read the current unit and its answer key before answering. Answer from the
   course's own material; that is the shared vocabulary. A general-knowledge
   answer that skips the course material creates a second, inconsistent
   curriculum.
2. **No answer before a real attempt.** First move: a nudge (a hint, a
   pointer to the section of the unit that covers it). Only when the user is
   stuck or gives up: show the worked solution from the answer key, then a
   check question so the solution is verified as understood, not just read.
3. **Grade, log, advance.** Grade exercise and self-check work against the
   answer key. Write the result to the unit's task journal (score, what was
   missed, date). Update the task status per the progression rule (4-5/5
   complete; 3/5 leave open, redo exercises; 2/5 or less, propose refresher).
4. **Gap rule.** Two or more missed self-check questions in the same area:
   propose a refresher unit, write it (same template, real artifacts) as
   `units/NN-r-<name>.md`, insert it into MAP.md with a note. This is the
   only content written after the course is built.
5. **Out of scope.** Answer from knowledge or references. If the question
   exposes a hole in the course, note it in the unit and the task journal so
   the gap is on record.
6. Do not change the user's tier without their agreement.
