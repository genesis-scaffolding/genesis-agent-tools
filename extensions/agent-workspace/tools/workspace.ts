// ============================================================================
// Workspace core — pure logic + thin tmux adapter
// ============================================================================
//
// This module is split into:
//   1. Pure functions: parseConfig, findAgent, tmuxTarget, resolveAgentCwd,
//      formatAgentList — no I/O, no globals. Trivial to unit-test.
//   2. Tmux adapter:   `runTmux(args, opts)` — execFile wrapper around the
//      `tmux` binary. The only impure surface. Tests can substitute a fake.
//
// The tools in index.ts compose these. They discover the workspace via
// $AGENT_WORKSPACE_ROOT (set by `agent-workspace start`) and fall back to
// walking up from cwd if not set (handy when the user runs `pi` directly
// in the workspace root without `agent-workspace start`).
// ============================================================================

import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { readFile, writeFile, access } from "node:fs/promises";
import { constants as fsConstants } from "node:fs";
import { join, dirname, resolve as pathResolve } from "node:path";

const execFileAsync = promisify(execFile);

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

export type AgentRole = "orchestrator" | "subagent";

export interface Agent {
  name: string;
  cwd: string;
  role: AgentRole;
  purpose: string;
  capabilities?: string[];
}

export interface WorkspaceConfig {
  name: string;
  tmuxSession: string;
  agents: Agent[];
}

// ---------------------------------------------------------------------------
// Pure functions
// ---------------------------------------------------------------------------

export function parseConfig(raw: string): WorkspaceConfig {
  const cfg = JSON.parse(raw) as WorkspaceConfig;
  if (!cfg || typeof cfg !== "object") {
    throw new Error("workspace.json root is not an object");
  }
  if (typeof cfg.name !== "string" || cfg.name.length === 0) {
    throw new Error("workspace.json missing required field: name");
  }
  if (typeof cfg.tmuxSession !== "string" || cfg.tmuxSession.length === 0) {
    throw new Error("workspace.json missing required field: tmuxSession");
  }
  if (!Array.isArray(cfg.agents)) {
    throw new Error("workspace.json missing required field: agents[]");
  }
  for (const a of cfg.agents) {
    if (typeof a.name !== "string" || !a.name) {
      throw new Error("agent missing required field: name");
    }
    if (typeof a.cwd !== "string") {
      throw new Error(`agent '${a.name}' missing required field: cwd`);
    }
    if (a.role !== "orchestrator" && a.role !== "subagent") {
      throw new Error(
        `agent '${a.name}' has invalid role '${a.role}' (expected orchestrator|subagent)`,
      );
    }
    if (typeof a.purpose !== "string") {
      throw new Error(`agent '${a.name}' missing required field: purpose`);
    }
  }
  // Enforce: unique names (check first so this fires before ambiguous role issues).
  const seen = new Set<string>();
  for (const a of cfg.agents) {
    if (seen.has(a.name)) {
      throw new Error(`duplicate agent name: ${a.name}`);
    }
    seen.add(a.name);
  }
  // Enforce: at most one orchestrator.
  const orchCount = cfg.agents.filter((a) => a.role === "orchestrator").length;
  if (orchCount > 1) {
    throw new Error(`workspace has ${orchCount} orchestrators; expected at most 1`);
  }
  return cfg;
}

export function findAgent(config: WorkspaceConfig, name: string): Agent | undefined {
  return config.agents.find((a) => a.name === name);
}

export function findOrchestrator(config: WorkspaceConfig): Agent | undefined {
  return config.agents.find((a) => a.role === "orchestrator");
}

/** Resolve an agent's cwd to an absolute path against the workspace root. */
export function resolveAgentCwd(workspaceRoot: string, agent: Agent): string {
  return pathResolve(workspaceRoot, agent.cwd);
}

/** Build a tmux target string like "piws-documents:kb". */
export function tmuxTarget(session: string, agentName: string): string {
  // tmux rejects '.' and ':' inside session names — the `agent-workspace`
  // bash script uses '-' as the separator. Defensive against user
  // hand-edits: refuse anything that would be ambiguous in tmux syntax.
  if (session.includes(":")) {
    throw new Error(`tmux session name '${session}' contains ':' which is reserved`);
  }
  if (agentName.includes(":") || agentName.includes(".")) {
    throw new Error(`agent name '${agentName}' contains reserved tmux characters`);
  }
  return `${session}:${agentName}`;
}

/** Format the agent list as a readable markdown table. */
export function formatAgentList(
  config: WorkspaceConfig,
  runningNames: ReadonlySet<string>,
): string {
  if (config.agents.length === 0) {
    return "*(no agents defined)*";
  }
  const cols = [
    { name: "name", w: 20 },
    { name: "role", w: 13 },
    { name: "state", w: 9 },
    { name: "purpose", w: 0 },
  ] as const;

  const rows = config.agents.map((a) => ({
    name: a.name,
    role: a.role,
    state: runningNames.has(a.name) ? "running" : "stopped",
    purpose: a.purpose,
  }));

  const pad = (s: string, w: number) => (w > 0 ? s.padEnd(w) : s);
  const header = cols.map((c) => pad(c.name.toUpperCase(), c.w)).join(" ");
  const sep = cols
    .map((c) => (c.w > 0 ? "-".repeat(c.w) : "---------------"))
    .join(" ");
  const body = rows
    .map((r) =>
      [pad(r.name, cols[0].w), pad(r.role, cols[1].w), pad(r.state, cols[2].w), r.purpose].join(
        " ",
      ),
    )
    .join("\n");

  return `${header}\n${sep}\n${body}`;
}

// ---------------------------------------------------------------------------
// Workspace discovery
// ---------------------------------------------------------------------------

/**
 * Walk up from `startDir` looking for .pi/workspace.json. Returns the
 * directory containing it, or null if not found within 16 levels.
 */
export async function findWorkspaceRoot(startDir: string): Promise<string | null> {
  let dir = pathResolve(startDir);
  for (let i = 0; i < 16; i++) {
    const candidate = join(dir, ".pi", "workspace.json");
    try {
      await access(candidate, fsConstants.R_OK);
      return dir;
    } catch {
      // not here — go up
    }
    const parent = dirname(dir);
    if (parent === dir) return null; // hit fs root
    dir = parent;
  }
  return null;
}

/**
 * Discover the workspace from environment variables first, then walk-up.
 * Returns the workspace root path or null.
 */
export async function discoverWorkspaceRoot(env: NodeJS.ProcessEnv): Promise<string | null> {
  const fromEnv = env.AGENT_WORKSPACE_ROOT;
  if (fromEnv) {
    try {
      await access(join(fromEnv, ".pi", "workspace.json"), fsConstants.R_OK);
      return fromEnv;
    } catch {
      // env var set but config missing — fall through to walk-up
    }
  }
  return findWorkspaceRoot(env.PWD ?? process.cwd());
}

// ---------------------------------------------------------------------------
// Tmux adapter (the only impure surface)
// ---------------------------------------------------------------------------

export interface TmuxResult {
  stdout: string;
  stderr: string;
}

export interface TmuxRunner {
  /** True if the session exists. */
  hasSession(session: string): Promise<boolean>;
  /** List window names in a session. Empty if session doesn't exist. */
  listWindows(session: string): Promise<string[]>;
  /** Capture the last `lines` of pane output. */
  capturePane(target: string, lines: number): Promise<string>;
  /** Type `message` into the target pane + Enter. */
  sendKeys(target: string, message: string): Promise<void>;
  /** Switch the calling client's view to target. Returns false if no client. */
  switchClient(target: string): Promise<boolean>;
  /** Show a transient message in the target pane's mode line. */
  displayMessage(target: string, message: string, ms?: number): Promise<void>;
  /** Create a new window running `command` (e.g. `exec pi`). */
  newWindow(session: string, name: string, cwd: string, command: string): Promise<void>;
  /** Kill a window by target. */
  killWindow(target: string): Promise<void>;
  /** Kill an entire session. */
  killSession(session: string): Promise<void>;
}

class ExecTmuxRunner implements TmuxRunner {
  constructor(private env: NodeJS.ProcessEnv) {}

  private async run(args: string[]): Promise<TmuxResult> {
    try {
      const r = await execFileAsync("tmux", args, {
        env: this.env,
        maxBuffer: 4 * 1024 * 1024,
      });
      return { stdout: r.stdout ?? "", stderr: r.stderr ?? "" };
    } catch (e: unknown) {
      const err = e as { stdout?: string; stderr?: string; code?: number; message?: string };
      // Exit code 1 from `has-session` / `list-windows` when target doesn't
      // exist is expected; surface it as a typed throw with stderr.
      throw new TmuxError(
        err.stderr ?? err.message ?? "tmux failed",
        err.code ?? 1,
        err.stdout ?? "",
        err.stderr ?? "",
      );
    }
  }

  async hasSession(session: string): Promise<boolean> {
    try {
      await this.run(["has-session", "-t", session]);
      return true;
    } catch (e) {
      if (e instanceof TmuxError && e.code === 1) return false;
      throw e;
    }
  }

  async listWindows(session: string): Promise<string[]> {
    try {
      const r = await this.run(["list-windows", "-t", session, "-F", "#{window_name}"]);
      return r.stdout
        .split("\n")
        .map((l) => l.trim())
        .filter(Boolean);
    } catch (e) {
      if (e instanceof TmuxError && e.code === 1) return [];
      throw e;
    }
  }

  async capturePane(target: string, lines: number): Promise<string> {
    const r = await this.run([
      "capture-pane",
      "-t",
      target,
      "-p", // print to stdout
      "-S",
      `-${Math.max(1, lines | 0)}`, // negative = from start of scrollback
    ]);
    return r.stdout;
  }

  async sendKeys(target: string, message: string): Promise<void> {
    // `send-keys -l` sends the literal text (avoids interpreting key names).
    await this.run(["send-keys", "-t", target, "-l", message]);
    await this.run(["send-keys", "-t", target, "Enter"]);
  }

  async switchClient(target: string): Promise<boolean> {
    try {
      await this.run(["switch-client", "-t", target]);
      return true;
    } catch (e) {
      // No client attached is not an error worth reporting loudly — the
      // user has detached and we'll just queue the message instead.
      if (e instanceof TmuxError && (e.code === 1 || /no client/i.test(e.stderr))) {
        return false;
      }
      throw e;
    }
  }

  async displayMessage(target: string, message: string, ms = 4000): Promise<void> {
    await this.run([
      "display-message",
      "-t",
      target,
      "-d",
      String(ms),
      message,
    ]);
  }

  async newWindow(session: string, name: string, cwd: string, command: string): Promise<void> {
    await this.run(["new-window", "-t", session, "-n", name, "-c", cwd, command]);
  }

  async killWindow(target: string): Promise<void> {
    await this.run(["kill-window", "-t", target]);
  }

  async killSession(session: string): Promise<void> {
    await this.run(["kill-session", "-t", session]);
  }
}

export class TmuxError extends Error {
  constructor(
    message: string,
    public readonly code: number,
    public readonly stdout: string,
    public readonly stderr: string,
  ) {
    super(message);
    this.name = "TmuxError";
  }
}

// ---------------------------------------------------------------------------
// WorkspaceService — orchestrates discovery + config + tmux for tools
// ---------------------------------------------------------------------------

export interface WorkspaceServiceOpts {
  env?: NodeJS.ProcessEnv;
  cwd?: string;
  fsReader?: typeof readFile;
  fsWriter?: typeof writeFile;
  tmux?: TmuxRunner;
}

export interface LoadedWorkspace {
  root: string;
  config: WorkspaceConfig;
  configPath: string;
}

/**
 * High-level facade used by the tool handlers in index.ts. Owns:
 *   - discovering the workspace root
 *   - loading + caching the config
 *   - calling the tmux adapter
 */
export class WorkspaceService {
  readonly env: NodeJS.ProcessEnv;
  private cwd: string;
  private tmux: TmuxRunner;
  private fsReader: typeof readFile;
  private fsWriter: typeof writeFile;

  private cached: LoadedWorkspace | null = null;

  constructor(opts: WorkspaceServiceOpts = {}) {
    this.env = opts.env ?? process.env;
    this.cwd = opts.cwd ?? this.env.PWD ?? process.cwd();
    this.tmux = opts.tmux ?? new ExecTmuxRunner(this.env);
    this.fsReader = opts.fsReader ?? readFile;
    this.fsWriter = opts.fsWriter ?? writeFile;
  }

  /** Discover + load + cache the workspace config. */
  async load(): Promise<LoadedWorkspace> {
    if (this.cached) return this.cached;
    const root = await discoverWorkspaceRoot(this.env);
    if (!root) {
      throw new WorkspaceNotFoundError(
        "Could not find .pi/workspace.json. Run `agent-workspace init` first.",
      );
    }
    const configPath = join(root, ".pi", "workspace.json");
    const raw = await this.fsReader(configPath, "utf8");
    const config = parseConfig(raw);
    this.cached = { root, config, configPath };
    return this.cached;
  }

  /** Invalidate the cache (e.g. after a write). */
  invalidate(): void {
    this.cached = null;
  }

  async writeConfig(config: WorkspaceConfig): Promise<void> {
    const { configPath } = await this.load();
    await this.fsWriter(configPath, JSON.stringify(config, null, 2) + "\n", "utf8");
    this.invalidate();
  }

  get tmuxRunner(): TmuxRunner {
    return this.tmux;
  }
}

export class WorkspaceNotFoundError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "WorkspaceNotFoundError";
  }
}

// Re-export for convenience
export { ExecTmuxRunner as RealTmuxRunner };