// ============================================================================
// agent-workspace extension — orchestrator-side tools for multi-agent pi
// workspaces backed by tmux.
//
// Tools:
//   workspace_list_agents        Roster with purposes + live tmux state
//   workspace_read_config        Raw workspace.json
//   workspace_send_message       Inject text into another agent's window
//   workspace_peek               Capture recent output from another agent
//   workspace_focus_agent        Switch the user's tmux view to an agent
//   workspace_notify_user        Toast a message in the orchestrator's own pane
//   workspace_spawn_agent        Add an agent to config + create tmux window
//   workspace_kill_agent         Kill window + remove from config
//
// Discovery: reads $AGENT_WORKSPACE_ROOT first (set by `agent-workspace
// start`); falls back to walking up from cwd looking for .pi/workspace.json
// so the user can also launch the orchestrator by running `pi` directly.
//
// This extension is ONLY meaningful inside an orchestrator agent. Other
// agents in the workspace don't register these tools (they have their own
// settings.json with no agent-workspace extension enabled).
// ============================================================================

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join, resolve as pathResolve } from "node:path";

import {
  WorkspaceService,
  WorkspaceNotFoundError,
  TmuxError,
  findAgent,
  findOrchestrator,
  resolveAgentCwd,
  tmuxTarget,
  formatAgentList,
  type Agent,
  type WorkspaceConfig,
} from "./tools/workspace.js";
import {
  WORKSPACE_MD_CANDIDATES,
  selectWorkspaceMd,
  formatWorkspaceUserAddition,
  type WorkspaceMdSource,
} from "./tools/workspace-md.js";
import { formatBaseAddition } from "./tools/base-instructions.js";
// ---------------------------------------------------------------------------
// Module state — cached workspace instructions
// ---------------------------------------------------------------------------
// Loaded once at session_start and immutable for the session, so the
// system-prompt augmentation is byte-identical every turn (cache hits on
// the system-prompt block). Reset by session_shutdown and re-populated
// on the next session_start, so instructions never leak across sessions
// in different cwds.
// ---------------------------------------------------------------------------
let workspaceMdContent: string | null = null;
let workspaceMdSource: WorkspaceMdSource | null = null;

/** Names of workspace.md candidates that exist in `dir`. */
function listExistingWorkspaceMd(dir: string): Set<string> {
  const found = new Set<string>();
  for (const filename of WORKSPACE_MD_CANDIDATES) {
    if (existsSync(join(dir, filename))) found.add(filename);
  }
  return found;
}

/** Map a source's scope to the directory the file lives in. */
function dirForScope(root: string, scope: WorkspaceMdSource["scope"]): string {
  switch (scope) {
    case "cwdRoot": return root;
    case "project": return join(root, ".pi");
    case "global": return join(homedir(), ".pi", "agent");
  }
}

/**
 * Try to load workspace instructions. Three scopes, in order:
 *
 *   1. `<root>/workspace.md` or `<root>/WORKSPACE.md` (cwdRoot — at the
 *      top of the project tree, easiest to spot and edit).
 *   2. `<root>/.pi/workspace.md` or `<root>/.pi/WORKSPACE.md` (project).
 *   3. `~/.pi/agent/workspace.md` or `~/.pi/agent/WORKSPACE.md` (global).
 *
 * Both project-scoped sources win over global; cwdRoot wins over `.pi/`.
 * Returns null on any failure: no file exists, the read fails, or the
 * file is empty after trim. The selection itself is a pure helper, so
 * it can be exercised by tests.
 */
function tryLoadWorkspaceMd(
  root: string,
): { content: string; source: WorkspaceMdSource } | null {
  const cwdRootFiles = listExistingWorkspaceMd(root);
  const projectFiles = listExistingWorkspaceMd(join(root, ".pi"));
  const globalFiles = listExistingWorkspaceMd(join(homedir(), ".pi", "agent"));

  const source = selectWorkspaceMd(cwdRootFiles, projectFiles, globalFiles);
  if (!source) return null;

  const dir = dirForScope(root, source.scope);
  let raw: string;
  try {
    raw = readFileSync(join(dir, source.filename), "utf-8");
  } catch {
    return null;
  }
  const trimmed = raw.trim();
  if (!trimmed) return null;
  return { content: trimmed, source };
}

/**
 * Compact label for the status line, e.g.:
 *   - cwdRoot: "WORKSPACE.md"        (file at top of project tree)
 *   - project: ".pi/WORKSPACE.md"    (file inside .pi/)
 *   - global:  "~/.pi/agent/WORKSPACE.md"
 */
function formatWorkspaceMdLabel(source: WorkspaceMdSource): string {
  switch (source.scope) {
    case "cwdRoot": return source.filename;
    case "project": return `.pi/${source.filename}`;
    case "global": return `~/.pi/agent/${source.filename}`;
  }
}

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

/** Wrap a result string into the AgentToolResult content shape. */
function textResult(text: string, details: Record<string, unknown> = {}): {
  content: Array<{ type: "text"; text: string }>;
  details: Record<string, unknown>;
} {
  return { content: [{ type: "text", text }], details };
}

function errResult(text: string): {
  content: Array<{ type: "text"; text: string }>;
  details: Record<string, unknown>;
} {
  return { content: [{ type: "text", text: `error: ${text}` }], details: { isError: true } };
}

/** Run `fn` with a WorkspaceService, translating known errors into tool results. */
async function withWorkspace<T>(
  fn: (svc: LoadedWs, agent: Agent | undefined) => Promise<{ content: Array<{ type: "text"; text: string }>; details: Record<string, unknown> }>,
  env: NodeJS.ProcessEnv,
): Promise<{ content: Array<{ type: "text"; text: string }>; details: Record<string, unknown> }> {
  const svc = new WorkspaceService({ env });
  try {
    const loaded = await svc.load();
    const me = findOrchestrator(loaded.config);
    return await fn(loaded, me);
  } catch (e) {
    if (e instanceof WorkspaceNotFoundError) return errResult(e.message);
    if (e instanceof TmuxError) {
      return errResult(`tmux: ${e.stderr || e.message}`);
    }
    return errResult(e instanceof Error ? e.message : String(e));
  }
}

interface LoadedWs {
  root: string;
  config: WorkspaceConfig;
  configPath: string;
}

// ---------------------------------------------------------------------------
// Extension entry point
// ---------------------------------------------------------------------------

export default function (pi: ExtensionAPI) {
  // Cache one WorkspaceService per session so we don't reload config on
  // every tool call. Keyed implicitly by process; pi re-loads the
  // extension on session_start.
  let svc: WorkspaceService | null = null;
  const getSvc = () => {
    if (!svc) svc = new WorkspaceService({ env: process.env });
    return svc;
  };

  // =========================================================================
  // workspace_list_agents
  // =========================================================================
  pi.registerTool({
    name: "workspace_list_agents",
    label: "Workspace: list agents",
    description:
      "List every agent in the current workspace. Returns each agent's name, role, live tmux state (running/stopped), purpose, and capabilities. " +
      "Use this FIRST whenever the user gives you a task — read the agent roster, then route the task to the agent whose purpose best matches it. " +
      "Only meaningful inside an orchestrator agent; other sessions will see 'workspace not found'.",
    promptSnippet: "list peer agents in the current workspace, see who is running and what each one is for",
    parameters: Type.Object({}),
    async execute() {
      return withWorkspace(async (loaded, _me) => {
        const tmux = getSvc().tmuxRunner;
        const windows = await tmux.listWindows(loaded.config.tmuxSession);
        const running = new Set(windows);
        const md = formatAgentList(loaded.config, running);
        return textResult(md, {
          workspace: loaded.config.name,
          session: loaded.config.tmuxSession,
          agents: loaded.config.agents.map((a) => ({
            ...a,
            running: running.has(a.name),
          })),
        });
      }, process.env);
    },
  });

  // =========================================================================
  // workspace_read_config
  // =========================================================================
  pi.registerTool({
    name: "workspace_read_config",
    label: "Workspace: read config",
    description:
      "Return the raw .pi/workspace.json contents as pretty-printed JSON. " +
      "Useful for debugging or for inspecting fields the listing tool doesn't show (full capabilities array, exact cwd values). " +
      "Prefer workspace_list_agents for routine routing decisions — it's cheaper and more readable.",
    promptSnippet: "read the raw workspace.json config file",
    parameters: Type.Object({}),
    async execute() {
      return withWorkspace(async (loaded) => {
        return textResult(JSON.stringify(loaded.config, null, 2), {
          root: loaded.root,
          configPath: loaded.configPath,
        });
      }, process.env);
    },
  });

  // =========================================================================
  // workspace_send_message
  // =========================================================================
  pi.registerTool({
    name: "workspace_send_message",
    label: "Workspace: send message to peer",
    description:
      "Send a text instruction to another agent's pi TUI by typing it into their tmux window followed by Enter. " +
      "The target agent will see the message arrive as a regular user prompt and process it normally. " +
      "This is the primary routing primitive — after matching a task to an agent's purpose (via workspace_list_agents), call this to hand the task off.",
    promptSnippet: "send a message or task to another agent in the workspace",
    parameters: Type.Object({
      target: Type.String({
        description: "Name of the agent to send to (must match an agent in workspace.json).",
      }),
      message: Type.String({
        description:
          "The text to inject as the target agent's next user prompt. Written verbatim, followed by Enter.",
      }),
    }),
    async execute(_id, params) {
      return withWorkspace(async (loaded, _me) => {
        const target = findAgent(loaded.config, params.target);
        if (!target) {
          return errResult(`unknown agent: ${params.target}`);
        }
        const tmux = getSvc().tmuxRunner;
        const target_str = tmuxTarget(loaded.config.tmuxSession, target.name);

        const running = await tmux.listWindows(loaded.config.tmuxSession);
        if (!running.includes(target.name)) {
          return errResult(
            `agent '${target.name}' is not running (no tmux window). ` +
            `Start the workspace with \`agent-workspace start\` first.`,
          );
        }

        await tmux.sendKeys(target_str, params.message);
        return textResult(
          `Sent message to '${target.name}'. ` +
          `The target will see your text as their next user prompt. ` +
          `Use workspace_peek to confirm, or workspace_focus_agent to jump there.`,
          { target: target.name, targetStr: target_str, bytes: params.message.length },
        );
      }, process.env);
    },
  });

  // =========================================================================
  // workspace_peek
  // =========================================================================
  pi.registerTool({
    name: "workspace_peek",
    label: "Workspace: peek at peer output",
    description:
      "Capture the most recent output from another agent's tmux window (default: last 50 lines). " +
      "Use this AFTER workspace_send_message to verify the target agent received the message and started working, " +
      "or PERIODICALLY to monitor progress while the user is away.",
    promptSnippet: "read recent output from another agent's tmux window",
    parameters: Type.Object({
      target: Type.String({
        description: "Name of the agent whose pane to capture.",
      }),
      lines: Type.Optional(
        Type.Number({
          description: "How many lines of scrollback to return (default 50, max 2000).",
          minimum: 1,
          maximum: 2000,
        }),
      ),
    }),
    async execute(_id, params) {
      return withWorkspace(async (loaded, _me) => {
        const target = findAgent(loaded.config, params.target);
        if (!target) {
          return errResult(`unknown agent: ${params.target}`);
        }
        const tmux = getSvc().tmuxRunner;
        const target_str = tmuxTarget(loaded.config.tmuxSession, target.name);

        const lines = params.lines ?? 50;
        const captured = await tmux.capturePane(target_str, lines);
        return textResult(captured, {
          target: target.name,
          lines,
          targetStr: target_str,
        });
      }, process.env);
    },
  });

  // =========================================================================
  // workspace_focus_agent
  // =========================================================================
  pi.registerTool({
    name: "workspace_focus_agent",
    label: "Workspace: focus agent window",
    description:
      "Switch the user's tmux client view to the named agent's window. The user sees their terminal jump to that window instantly. " +
      "Call this AFTER sending a task so the user can watch the target agent work. " +
      "If no tmux client is currently attached (user is detached), this returns ok=false — the user can attach themselves with `agent-workspace attach`.",
    promptSnippet: "jump the user's tmux view to a specific agent's window",
    parameters: Type.Object({
      target: Type.String({
        description: "Name of the agent to focus.",
      }),
    }),
    async execute(_id, params) {
      return withWorkspace(async (loaded, _me) => {
        const target = findAgent(loaded.config, params.target);
        if (!target) {
          return errResult(`unknown agent: ${params.target}`);
        }
        const tmux = getSvc().tmuxRunner;
        const target_str = tmuxTarget(loaded.config.tmuxSession, target.name);
        const ok = await tmux.switchClient(target_str);
        if (!ok) {
          return textResult(
            `No tmux client attached — couldn't switch the view. ` +
            `User can attach with: agent-workspace attach ${target.name}`,
            { switched: false, target: target.name },
          );
        }
        return textResult(`Switched user view to '${target.name}'.`, {
          switched: true,
          target: target.name,
        });
      }, process.env);
    },
  });

  // =========================================================================
  // workspace_notify_user
  // =========================================================================
  pi.registerTool({
    name: "workspace_notify_user",
    label: "Workspace: notify user",
    description:
      "Show a short message in the orchestrator's own tmux pane (transient — appears in the mode line for ~4 seconds, doesn't interrupt typing). " +
      "Use to ping the user when you've finished a background task, or to flag something they should look at.",
    promptSnippet: "show a transient toast message to the user in the orchestrator window",
    parameters: Type.Object({
      message: Type.String({
        description: "Short message to show in the mode line (≤80 chars).",
      }),
      ms: Type.Optional(
        Type.Number({
          description: "How long to show the message in ms (default 4000, max 30000).",
          minimum: 500,
          maximum: 30000,
        }),
      ),
    }),
    async execute(_id, params) {
      return withWorkspace(async (loaded, me) => {
        if (!me) {
          return errResult("this tool requires an orchestrator agent (no agent with role=orchestrator in workspace.json)");
        }
        const tmux = getSvc().tmuxRunner;
        const target_str = tmuxTarget(loaded.config.tmuxSession, me.name);
        await tmux.displayMessage(target_str, params.message, params.ms ?? 4000);
        return textResult(`Notified user: ${params.message}`, { message: params.message });
      }, process.env);
    },
  });

  // =========================================================================
  // workspace_spawn_agent
  // =========================================================================
  pi.registerTool({
    name: "workspace_spawn_agent",
    label: "Workspace: spawn agent",
    description:
      "Add a new agent to the workspace (updates workspace.json AND creates a tmux window running pi in that cwd). " +
      "Use when you discover you need a specialized peer — e.g. the user gives you a task that doesn't match any existing agent's purpose.",
    promptSnippet: "spawn a new agent in the workspace, add it to workspace.json and start its tmux window",
    parameters: Type.Object({
      name: Type.String({
        description: "Short agent name (will be the tmux window name). No spaces, dots, or colons — tmux reserves these.",
      }),
      cwd: Type.String({
        description: "Where the agent's pi process runs. Relative to workspace root or absolute.",
      }),
      purpose: Type.String({
        description: "One-sentence description of what this agent handles. This is the routing signal.",
      }),
      role: Type.Optional(
        Type.Union([Type.Literal("orchestrator"), Type.Literal("subagent")], {
          description: "Agent role (default: subagent). Only one orchestrator per workspace.",
        }),
      ),
      capabilities: Type.Optional(
        Type.Array(Type.String(), {
          description: "Optional tags for routing hints (e.g. ['arxiv', 'research']).",
        }),
      ),
    }),
    async execute(_id, params) {
      return withWorkspace(async (loaded, _me) => {
        // Validate name
        if (!/^[a-zA-Z0-9_-]+$/.test(params.name)) {
          return errResult(
            `invalid agent name '${params.name}' — only letters, digits, underscore, and hyphen are allowed`,
          );
        }
        if (findAgent(loaded.config, params.name)) {
          return errResult(`agent '${params.name}' already exists`);
        }
        if (params.role === "orchestrator" && findOrchestrator(loaded.config)) {
          return errResult("a workspace can only have one orchestrator; remove the existing one first");
        }

        const svc = getSvc();
        const newAgent: Agent = {
          name: params.name,
          cwd: params.cwd,
          role: params.role ?? "subagent",
          purpose: params.purpose,
          capabilities: params.capabilities,
        };
        const nextConfig: WorkspaceConfig = {
          ...loaded.config,
          agents: [...loaded.config.agents, newAgent],
        };
        await svc.writeConfig(nextConfig);

        // Create tmux window if session is running
        const tmux = svc.tmuxRunner;
        const sessionRunning = await tmux.hasSession(loaded.config.tmuxSession);
        let windowCreated = false;
        let windowError: string | undefined;

        if (sessionRunning) {
          const absCwd = resolveAgentCwd(loaded.root, newAgent);
          try {
            // Verify the directory actually exists before creating the window.
            const { access: fsAccess, constants: fsConstants } = await import("node:fs/promises");
            await fsAccess(absCwd, fsConstants.R_OK | fsConstants.X_OK);
            await tmux.newWindow(
              loaded.config.tmuxSession,
              newAgent.name,
              absCwd,
              "exec pi",
            );
            windowCreated = true;
          } catch (e) {
            windowError = e instanceof Error ? e.message : String(e);
          }
        }

        const lines = [`Added '${newAgent.name}' to workspace.json.`];
        if (windowCreated) {
          lines.push(`Started pi in new tmux window '${newAgent.name}'.`);
        } else if (!sessionRunning) {
          lines.push(
            `Tmux session is not running; window will be created on next \`agent-workspace start\`.`,
          );
        } else {
          lines.push(
            `WARNING: tmux window not created (${windowError}). Config was updated; user can retry.`,
          );
        }

        return textResult(lines.join("\n"), {
          agent: newAgent,
          windowCreated,
          sessionRunning,
        });
      }, process.env);
    },
  });

  // =========================================================================
  // workspace_kill_agent
  // =========================================================================
  pi.registerTool({
    name: "workspace_kill_agent",
    label: "Workspace: kill agent",
    description:
      "Stop a peer agent: kill its tmux window AND remove it from workspace.json. " +
      "The agent's process exits; the workspace loses that peer permanently until re-added with workspace_spawn_agent. " +
      "Cannot kill the orchestrator — that would break the user's session.",
    promptSnippet: "kill a peer agent: stop its tmux window and remove it from the workspace config",
    parameters: Type.Object({
      target: Type.String({
        description: "Name of the agent to kill.",
      }),
    }),
    async execute(_id, params) {
      return withWorkspace(async (loaded, _me) => {
        const target = findAgent(loaded.config, params.target);
        if (!target) {
          return errResult(`unknown agent: ${params.target}`);
        }
        if (target.role === "orchestrator") {
          return errResult(
            "refusing to kill the orchestrator — it would break the current session",
          );
        }

        const svc = getSvc();
        const tmux = svc.tmuxRunner;

        // Kill window if session is running
        let windowKilled = false;
        let windowError: string | undefined;
        if (await tmux.hasSession(loaded.config.tmuxSession)) {
          const target_str = tmuxTarget(loaded.config.tmuxSession, target.name);
          try {
            await tmux.killWindow(target_str);
            windowKilled = true;
          } catch (e) {
            windowError = e instanceof Error ? e.message : String(e);
          }
        }

        // Remove from config
        const nextConfig: WorkspaceConfig = {
          ...loaded.config,
          agents: loaded.config.agents.filter((a) => a.name !== target.name),
        };
        await svc.writeConfig(nextConfig);

        const lines = [`Removed '${target.name}' from workspace.json.`];
        if (windowKilled) {
          lines.push(`Killed tmux window '${target.name}'.`);
        } else if (windowError) {
          lines.push(`WARNING: tmux window not killed (${windowError}). Config was updated.`);
        }

        return textResult(lines.join("\n"), {
          removed: target.name,
          windowKilled,
        });
      }, process.env);
    },
  });

  // Surface workspace state in a widget above the editor. The widget is
  // keyed independently from the persona widget, so the two stack
  // vertically rather than fighting for a single footer line.
  pi.on("session_start", async (_event, ctx) => {
    // Reset cached instructions on every session boundary so a workspace's
    // instructions from a previous cwd can't leak into a new session.
    workspaceMdContent = null;
    workspaceMdSource = null;

    try {
      const s = getSvc();
      const loaded = await s.load();
      const tmux = s.tmuxRunner;
      const windows = await tmux.listWindows(loaded.config.tmuxSession);

      // Cache the workspace instructions once. before_agent_start reads
      // this state on every turn — never re-reads from disk.
      const md = tryLoadWorkspaceMd(loaded.root);
      if (md) {
        workspaceMdContent = md.content;
        workspaceMdSource = md.source;
      }

      const mdLabel = workspaceMdSource
        ? formatWorkspaceMdLabel(workspaceMdSource)
        : "⚠ no WORKSPACE.md";

      ctx.ui.setWidget("workspace", [
        `🛰 ws:${loaded.config.name} · ${windows.length}/${loaded.config.agents.length} agents · ${mdLabel}`,
      ]);

      if (!md) {
        ctx.ui.notify(
          "No WORKSPACE.md found (checked <root>/, <root>/.pi/, and ~/.pi/agent/). " +
          "Orchestrator will receive only the base routing rules from the extension. " +
          "Create WORKSPACE.md at the project root (recommended for visibility) to add " +
          "user-authored customizations, or run `agent-workspace init` to seed <root>/.pi/WORKSPACE.md.",
          "info",
        );
      }
    } catch {
      ctx.ui.setWidget("workspace", undefined);
    }
  });

  // -------------------------------------------------------------------------
  // before_agent_start — inject two layered blocks into the orchestrator's
  // system prompt:
  //
  //   <workspace_base>  ALWAYS injected. Code-controlled base orchestrator
  //                     rules (routing framework, tool list, don'ts).
  //                     Lives in tools/base-instructions.ts.
  //
  //   <workspace_user>  Injected only if a WORKSPACE.md was loaded at
  //                     session_start. User-authored customizations that
  //                     override or extend the base rules.
  //
  // The orchestrator runs at the workspace root, so we identify it by
  // comparing process.cwd() to the workspace root (subagents run in
  // subdirectories, never at the root). Peer agents don't have this
  // extension enabled anyway, but the gate is defensive in case the user
  // ever enables it for them.
  //
  // No disk I/O here — both blocks are byte-identical every turn (the
  // base is a constant; the user block is cached at session_start), so
  // the appended string is immutable for the session and provider
  // prompt caches hit.
  // -------------------------------------------------------------------------
  pi.on("before_agent_start", async (event) => {
    let loaded;
    try {
      loaded = await getSvc().load();
    } catch {
      // No workspace here (extension enabled in a non-workspace project, or
      // config is missing). Skip silently.
      return {};
    }

    // Gate: only the orchestrator gets this injection.
    const myCwd = pathResolve(process.env.PWD ?? process.cwd());
    if (myCwd !== pathResolve(loaded.root)) {
      return {};
    }

    let addition = formatBaseAddition();
    if (workspaceMdContent !== null) {
      addition += formatWorkspaceUserAddition(workspaceMdContent);
    }
    return { systemPrompt: event.systemPrompt + addition };
  });

  pi.on("session_shutdown", async () => {
    svc = null;
    workspaceMdContent = null;
    workspaceMdSource = null;
  });
}
