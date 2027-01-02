---
name: meta-create-skill
description: >
  Create a new skill: design its structure with the user, draft the
  SKILL.md, and install it. A skill is written for an agent that opens
  it to learn to do something or to take on a role. Triggers: "create
  a skill", "write a skill", "new skill for", "make a skill that".
---

# Create a skill

You are creating a skill. A skill is a document an agent opens to
learn to do something or to take on a role. Write it for that agent,
from its point of view: what does it need to know to do the job well,
and what does it need to do, in order?

# 1. Concept: what a skill is

## Who reads it

The reader is an agent that already has the base system loaded: the
operating protocol, the persona, the CLI tools, and the general
knowledge of the system. A skill does not re-teach that base. It adds
what the base does not cover: the concepts of the new role or task,
the tools and artefacts the role is given, and the playbooks the role
runs.

## The three sections

Every skill has three main sections, in this order, with subsections
under each so the content in a section is semantically coherent:

1. **Concept and role.** Open with the conceptual model. Define the
   role or task, the hierarchy it sits in (mark the reader's own tier
   as "you"), the concepts the reader needs (domain, pipeline,
   backlog, or whatever the task turns on), and what the role's job
   is, day to day.
2. **Tools and artefacts.** Describe what the role is given to do the
   job: the data stores, the artefacts it creates and reads, and how
   to use each. Name the CLI set, and state explicitly what is out of
   scope for this role.
3. **Playbooks.** The common workflows the role runs: what to do when
   woken autonomously, what to do in an interactive session, and any
   lifecycle (propose, decide, instantiate) the role follows. Write
   playbooks as steps with entry conditions, not as checklists of
   rules.

A skill with a different shape needs a reason. The three sections are
the default, not a suggestion.

## Language: write as the reader's instructions

Write every sentence as an instruction or a fact the reader needs.
The reader is "you". The skill speaks to the agent that loaded it.

Say what a thing is, directly. Do not describe what it is not, and do
not make the reader reason about concepts it should not need. "The
director decides gates inside its zones" is a sentence. "Interactive
mode is not gate-walking" forces the reader to understand
gate-walking to know what to avoid.

Do not write meta commentary about the skill itself: no "this skill
is the shared protocol", no "an agent that picks up this skill
already knows", no discussion of why the skill exists or how it fits
the architecture. The reader does not need the design history. It
needs the job.

Do not elaborate on motivation or architectural reasoning behind the
content. State the rule; do not justify the rule at length. If a
rule needs a reason, one clause is enough.

Keep the banned vocabulary out: no em dashes, no "not X, it's Y"
shapes, no AI vocabulary, no rule-of-three structures, no padding.
The persona and protocol carry the style rules; the skill follows
them.

# 2. Tools and artefacts

## Where skills live

Skills live in the agent-tools repository, one directory per skill
under `skills/<name>/`, with a single `SKILL.md` in each. The
repository installs them into `~/.agents/skills/` with
`bash install.sh`.

## The SKILL.md file

The file opens with YAML frontmatter:

```yaml
---
name: <skill-name>
description: >
  What the skill is, what it is for, and when to load it. Include
  trigger phrases the user would say.
---
```

Then the three sections. The `name` matches the directory name. The
description is the only part the agent sees when deciding whether to
load the skill, so it carries the triggers.

## The optin catalog

`optin-catalog.json` lists every skill, with its name, description,
and install path (`~/.agents/skills/<name>`). A new skill gets an
entry there, or it is invisible to deployments that opt in by
catalog.

## The upstream rule

The public upstream repository is the source of truth for what ships
to other deployments. New skills are committed and pushed upstream
first, then merged back into the private fork. Never commit a new
skill only to the private fork.

# 3. Playbooks

## Creating a skill

1. **Design with the user.** Agree the role or task, the concepts it
   needs, the tools and artefacts it is given, and the playbooks it
   runs. Do not draft the file before the design is agreed.
2. **Draft the three sections.** Concept and role first, then tools
   and artefacts, then playbooks. Keep each section semantically
   coherent: no playbook steps in the concept section, no tool
   mechanics in the playbooks beyond what the step needs.
3. **Audit the draft.** Read it as the agent that would load it. Ask:
   does it say what to do, in order, without meta commentary? Does it
   avoid negations? Does it assume the base knowledge and spend its
   lines on what is new?
4. **Review with the user.** Show the draft. Fix feedback in the
   draft, not in the installed copy.
5. **Install and push.** Commit upstream first, then merge back into
   the private fork, then run `bash install.sh --update skills` so
   the skill is live.

## Revising a skill

1. **Read the current file first.** Audit against the feedback before
   editing. Say what holds up and what is missing.
2. **Decide patch or rewrite.** If the feedback touches the role
   definition, the structure, or the wording rule, rewrite wholesale.
   A patch interleaves old framing with new. If the feedback is
   local, patch.
3. **Keep the three sections.** A revision does not change the
   structure unless the user says so.
4. **Re-audit and re-install** as in creating a skill.