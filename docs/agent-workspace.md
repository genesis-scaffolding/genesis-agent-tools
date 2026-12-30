# Agent Workspace

A multi-agent pi workspace backed by tmux. One workspace = one tmux session
where each window is a separate pi TUI process running in its own cwd.
One of those agents is the **orchestrator** — a chat agent that knows
about its peers and can route tasks to them.

This doc covers installation, day-to-day usage, and what's happening under
the hood.

---

## 1. Installation

`agent-workspace` ships in this monorepo as a bash script at `bin/agent-workspace`.
`install.sh` copies it to `~/.local/bin/agent-workspace` (alongside the
`optin` helper). No npm dependencies, no global state beyond a single
binary.

```bash
cd my-agent-skills   # this repo
bash install.sh                  # copy if missing or out of date
bash install.sh --force          # overwrite existing
bash install.sh --dry-run        # preview
```

The script picks up **any** executable under `bin/`, so dropping a new
helper there and re-running `install.sh` deploys it.

### What ends up where

| Source | Destination | Purpose |
|---|---|---|
| `bin/agent-workspace` | `~/.local/bin/agent-workspace` | The CLI (must be on PATH) |
| `extensions/opt-in/agent-workspace/` | `~/.pi/agent/extensions/agent-workspace/` | Orchestrator-side tools (registered only when explicitly enabled in a project's `.pi/settings.json`) |
| `skills/opt-in/agent-workspace/SKILL.md` | `~/.agents/skills/agent-workspace/SKILL.md` | The orchestrator playbook (auto-loaded when the user asks about routing / delegation) |

The extension and skill are **opt-in**: `install.sh` writes them to the
install paths but adds exclusions to `~/.pi/agent/settings.json` so they
don't auto-load. They're enabled per-workspace by `agent-workspace init`,
which writes a project-level `.pi/settings.json` that opts in.

---

## 2. Quick start

```bash
cd ~/Documents                          # any directory you want to turn into a workspace
agent-workspace init                    # interactive: pick subdirs as peer agents, name workspace
agent-workspace start                   # boot the tmux session, attach to it
# In the orchestrator window:
/worker on                              # enable worker mode (optional but recommended)
/help                                   # see available commands
# Try a routing task: "process https://arxiv.org/abs/2401.01234 into the knowledge base"
agent-workspace attach kb               # jump to a peer agent's window
agent-workspace status                  # from any shell — show running state
agent-workspace stop                    # tear down the session
```

### A note on window selection

When `start` boots a fresh session, the orchestrator's window is selected
as active so the auto-attach lands on the chat surface, not the last
peer-agent window that was created. Subsequent `attach` calls (without an
agent arg) go to whatever was last active — that's the expected "resume
where you left off" behavior.

---

## 3. Commands reference

| Command | Description |
|---|---|
| `agent-workspace init [DIR]` | Interactive setup. Writes `.pi/workspace.json` and `.pi/settings.json` (orchestrator-only) in `<DIR>`. Prompts for workspace name, which subdirs become agents, and a `purpose` for each. |
| `agent-workspace start [DIR]` | Boot the tmux session. Creates one window per agent, runs `pi` in each, sets per-session env vars, selects the orchestrator window as active, and attaches. If the session already exists, just attaches. Set `AGENT_WORKSPACE_NO_ATTACH=1` to skip the attach. |
| `agent-workspace stop [DIR]` | Kill the tmux session. No-op if not running. |
| `agent-workspace attach [DIR] [AGENT]` | Attach to the session. With `AGENT`, jump directly to that agent's window. |
| `agent-workspace status [DIR]` | Print per-agent running state from tmux (running/stopped). |
| `agent-workspace list [DIR]` | Print `.pi/workspace.json` as a table. |
| `agent-workspace edit [DIR]` | Open `.pi/workspace.json` in `$EDITOR`. |
| `agent-workspace add NAME [opts]` | Add a peer to the workspace. See below. |
| `agent-workspace remove NAME` | Remove a peer. Refuses to remove the orchestrator. |
| `agent-workspace --help` / `--version` | Self-explanatory. |

### `add` options

```
agent-workspace add NAME --cwd PATH --purpose TEXT [--role ROLE] [--capabilities CSV]
```

- `NAME` — short identifier (no spaces, dots, or colons — tmux reserves those)
- `--cwd PATH` — relative to workspace root, or absolute
- `--purpose TEXT` — **the routing signal**. One sentence describing what this agent handles. Future routing decisions match against this.
- `--role ROLE` — `orchestrator` or `subagent` (default `subagent`)
- `--capabilities CSV` — optional tags for finer routing

If the tmux session is running, `add` also creates the new window and
starts `pi` in it. If not, only the config is updated.

### `remove`

Kills the tmux window (if running) and removes the agent from
`.pi/workspace.json`. Refuses to remove the orchestrator.

---

## 4. Workspace config schema

`.pi/workspace.json` is the source of truth for the workspace structure.
The bash tool writes it; the extension reads it. Hand-edit it freely — the
schema is small and forgiving.

```json
{
  "name": "documents",
  "tmuxSession": "piws-documents",
  "agents": [
    {
      "name": "orchestrator",
      "cwd": ".",
      "role": "orchestrator",
      "purpose": "Top-level coordinator. Routes tasks to peer agents based on purpose match.",
      "capabilities": ["routing", "delegation", "chat"]
    },
    {
      "name": "kb",
      "cwd": "Commonplace-Knowledgebase",
      "role": "subagent",
      "purpose": "Personal commonplace knowledge base. Reads papers, writes structured notes."
    }
  ]
}
```

**Constraints enforced by `agent-workspace` and the extension:**

- `name` (workspace) — non-empty string
- `tmuxSession` — non-empty string, must not contain `:` (tmux reserves it)
- `agents` — non-empty array of unique-name agents
- Each agent: `name` (unique, tmux-safe), `cwd` (string), `role` (`orchestrator` or `subagent`), `purpose` (non-empty string)
- At most one `orchestrator` per workspace

The `capabilities` field is optional free-form — currently it's
documentation only (the orchestrator reads `purpose` for routing
decisions).

---

## 5. The orchestration pattern

The orchestrator is fundamentally a **chat agent that also acts as a
router**. When you send it a task, it:

1. Reads its standing instructions (loaded into its system prompt by the
   extension at session start) — the base orchestration rules from the
   extension code, plus any user-authored customizations from
   `WORKSPACE.md`.
2. Calls `workspace_list_agents` to see the current roster and live state.
3. Matches your task against each peer's `purpose` field.
4. Calls `workspace_send_message <peer> "<task>"` to type the task into
   that peer's pi TUI as if you were typing it yourself.
5. Optionally calls `workspace_focus_agent <peer>` to jump your tmux view
   there so you can watch the peer work.
6. Reports back: what it did, where to look.

Peer agents don't have the `agent-workspace` extension or skill loaded —
they're just regular pi sessions with their own settings, focused on
their own cwd. They don't know they're peers. They don't need to.

This is a deliberate split: the orchestrator is the only thing that
holds the cross-agent state. Peers stay simple, isolated, and individually
debuggable.

### Worker mode

The orchestrator runs the **worker extension** (also opted in by `init`)
so the user can flip `/worker on` and have it process tasks autonomously
when idle. The routing rules don't change in worker mode — the
orchestrator still routes by purpose — but it picks up tasks itself
instead of waiting for input.

---

## 6. Under the hood

### Tmux layout

```
piws-documents                 (one tmux session per workspace)
├── orchestrator               ← cwd: <workspace_root>; active on first attach
├── kb                         ← cwd: <workspace_root>/Commonplace-Knowledgebase
├── skills                     ← cwd: <workspace_root>/my-agent-skills
└── research                   ← cwd: <workspace_root>/research
```

- Session name: `piws-<workspace_name>` (hyphen, not colon — tmux reserves
  `:` as a target separator)
- One window per agent, named after the agent
- `start` uses `select-window` after creating all windows so the
  orchestrator is the active window on first attach
- Each window runs `exec pi` so pi replaces the shell cleanly (no
  zombie shell on exit)

### Per-session env vars

`start` sets these on the tmux session (inherited by every window):

| Var | Value | Used by |
|---|---|---|
| `AGENT_WORKSPACE_ROOT` | absolute path to workspace root | extension's discovery fallback |
| `AGENT_WORKSPACE_NAME` | workspace name | extension |
| `AGENT_WORKSPACE_SESSION` | tmux session name | extension (when shelling out to tmux) |

The extension reads these first, then walks up from `cwd` looking for
`.pi/workspace.json` if the env vars are unset. So you can also launch
the orchestrator by running `pi` directly in the workspace root — no
`agent-workspace start` required.

### The orchestrator's instruction file

The orchestrator's standing instructions come from **two layered blocks**
injected by the extension's `before_agent_start` hook:

- **`<workspace_base>`** — always-on, code-controlled. Lives in
  `extensions/opt-in/agent-workspace/tools/base-instructions.ts`. Contains
  the orchestrator role definition, the handle-vs-route decision
  framework, the tool list, and the don'ts. Updated via git commit, not
  by editing a file.

- **`<workspace_user>`** — user-authored overlay. Loaded from `WORKSPACE.md`
  (or `workspace.md`) at the project root, in `.pi/`, or in
  `~/.pi/agent/` (highest-precedence wins). Created by `agent-workspace
  init` at the project root. Edits take effect on the next session start.

If `WORKSPACE.md` is missing, the extension injects only the base — the
orchestrator still works, just with no user customizations.

Peer agents don't see these blocks because:

- They're not in pi's auto-discovered candidates (`AGENTS.md`, `CLAUDE.md` only)
- Even if they had the extension loaded, the `before_agent_start` hook
  gates on `process.cwd() === workspace_root` — true only for the
  orchestrator

### The extension's tools

| Tool | What it does |
|---|---|
| `workspace_list_agents` | Roster with purposes + live tmux state |
| `workspace_read_config` | Raw `.pi/workspace.json` |
| `workspace_send_message` | Inject text into a peer's tmux pane + Enter |
| `workspace_peek` | Capture last N lines from a peer's pane |
| `workspace_focus_agent` | `tmux switch-client` to jump your view |
| `workspace_notify_user` | Transient toast in the orchestrator's own pane |
| `workspace_spawn_agent` | Add to config + create tmux window + start pi |
| `workspace_kill_agent` | Kill tmux window + remove from config |

The tools shell out to `tmux` via `child_process.execFile` (the
`ExecTmuxRunner` adapter in `tools/workspace.ts`). All other logic is
pure and unit-tested.

---

## 7. Customizing the orchestrator

Two layers of customization are available:

**User customizations (WORKSPACE.md)** — edit the file at the project
root (or `.pi/`, or `~/.pi/agent/`). The content is injected as
`<workspace_user>` on every turn. Common things to put here:

- Routing preferences (e.g. always prefer `kb` for anything
  knowledge-base related)
- Tone of hand-off messages (terse vs verbose)
- Whether to auto-`workspace_focus_agent` after sending, or just report
  text and let the user move themselves
- Project-specific conventions (naming, file layout, review process)

Restart the orchestrator window after editing (the file is read once per
session_start). To remove the file entirely, just delete it — the base
rules still apply on their own.

**Base rules (code)** — the always-on rules in
`extensions/opt-in/agent-workspace/tools/base-instructions.ts`. Edit
these only when the orchestrator's fundamental behaviour needs to
change (routing framework, role definition, etc.). Changes are deployed
via `bash install.sh --update extensions` and take effect on the next
session start in every workspace.

The skill (`~/.agents/skills/agent-workspace/SKILL.md`) is the
on-demand docs the agent consults when reasoning about routing — edit
it if you want to teach the agent new patterns.

---

## 8. Troubleshooting

**The orchestrator tries to handle tasks itself instead of routing.**
Either `WORKSPACE.md` is missing (extension will notify) or the user
customizations in it are absent, or the extension isn't enabled. Verify
`~/.pi/agent/extensions/agent-workspace/` is on disk and that the
workspace's `.pi/settings.json` opts in (this is what `agent-workspace
init` writes).

**`agent-workspace start` says "tmux not found".**
Install tmux: `sudo pacman -S tmux` (or your distro's equivalent).

**`workspace_send_message` fails with "agent is not running".**
The peer's tmux window doesn't exist. Either `agent-workspace start`
wasn't run, or the session was stopped. Restart with
`agent-workspace start`.

**I attached and landed on a peer window, not the orchestrator.**
That's because you last had a peer active. Run `agent-workspace attach
orchestrator` to jump back. (Subsequent attaches default to "last
active window" — only the initial boot lands on orchestrator.)

**I want to change which subdirectories are agents.**
Re-run `agent-workspace init` (it will confirm overwrite) or use
`agent-workspace add` / `agent-workspace remove` while the session is
running.

**I want to restructure the workspace fundamentally (different
orchestrator, different peer set).**
Stop the session, hand-edit `.pi/workspace.json`, then `start` again.

---

## 9. Known limitations (v1)

- **No shared memory between agents.** Each agent has its own pi session
  and conversation. Cross-agent state lives only in the
  orchestrator's context window and the `.pi/workspace.json` file.
- **No task queue / persistent cross-agent tasks.** Worker mode on the
  orchestrator processes tasks it has in its own context. A shared
  task file (e.g. `tasks.md` at workspace root) would be a natural v2.
- **No persona file per agent.** The orchestrator has standing
  instructions via the `<workspace_base>` block (code) plus
  `<workspace_user>` (from `WORKSPACE.md`), but peers only get the base
  system prompt. Per-agent persona files would be a natural v2.
- *Historical.* The workspace used to integrate with a worker extension
  that woke the orchestrator on a watchdog and spliced a `scheduled.md`
  routine into the wake message. The worker extension has been removed;
  the `agent-workspace` extension no longer participates in that loop.
- **`workspace_spawn_agent` doesn't restart an already-stopped session
  automatically.** If the session isn't running, the config is updated
  but no window is created; the user needs to `start` afterward.