/**
 * Permission Gate Extension
 *
 * Provides granular control over edit/write operations:
 * - Auto mode: all edits allowed without prompting
 * - Ask mode: prompts for confirmation before edit/write
 * - Block mode: blocks all edit/write operations
 *
 * The env var PI_PERMISSION_AUTO=1 has two effects:
 *
 * 1. **Initial-mode override** (interactive + non-interactive). When set,
 *    the session starts in "auto" mode regardless of any session-restored
 *    mode. Makes "pi-yolo" style launchers deterministic: the launcher
 *    sets the env var, pi starts in auto, no /pa slash command needed.
 *
 * 2. **Non-interactive ask-mode bypass** (pi -p, JSON mode). Ask-mode
 *    operations have no UI to prompt against and are blocked by default.
 *    The env var auto-allows them — useful for CI / scripted workflows.
 *    The block reason mentions the env var so operators discover it.
 *
 * The env var does not persist a mode to the session. Explicit /pa, /ps,
 * /pb during the run still write permission-mode entries as normal.
 *
 * Usage:
 *   /permission           - Show current mode
 *   /pa, /permission auto - Set auto mode
 *   /ps, /permission ask - Set ask mode (default)
 *   /pb, /permission block - Set block mode
 *   /toggle-permission    - Toggle between ask and auto
 *
 * Keyboard shortcuts (can be configured in keybindings.json):
 *   Ctrl+Shift+A - Auto mode
 *   Ctrl+Shift+S - Ask mode
 *   Ctrl+Shift+B - Block mode
 *   Ctrl+Shift+T - Toggle ask/auto
 */

import type {
  ExtensionAPI,
  ExtensionContext,
} from "@earendil-works/pi-coding-agent";

type PermissionMode = "auto" | "ask" | "block";

// Tool names to gate
const GATED_TOOLS = ["edit", "write"] as const;

const MODE_DESCRIPTIONS: Record<PermissionMode, string> = {
  auto: "All edits allowed",
  ask: "Confirm before edit/write",
  block: "All edits blocked",
};

const MODE_ICONS: Record<PermissionMode, string> = {
  auto: "✓",
  ask: "?",
  block: "✗",
};

// In-memory state
let currentMode: PermissionMode = "ask";

// Env var with two effects — see top-of-file doc comment for the full
// picture. Short version: PI_PERMISSION_AUTO=1 (1) starts the session in
// "auto" mode and (2) auto-allows ask-mode edits in non-interactive runs.
const AUTO_ALLOW_ENV = "PI_PERMISSION_AUTO";
function isAutoAllowEnabled(): boolean {
  return process.env[AUTO_ALLOW_ENV] === "1";
}

/**
 * Reconstruct state from session entries.
 * Scans for permission-mode entries to restore mode.
 */
function reconstructState(ctx: ExtensionContext) {
  currentMode = "ask"; // default

  for (const entry of ctx.sessionManager.getBranch()) {
    if (entry.type !== "custom") continue;
    if (entry.customType !== "permission-mode") continue;

    const data = entry.data as { mode?: PermissionMode } | undefined;
    if (data && data.mode) {
      currentMode = data.mode;
    }
  }

  // PI_PERMISSION_AUTO=1 acts as an initial-mode override. Unconditional
  // so a "pi-yolo" style launcher is deterministic: same env var → same
  // starting mode every run, regardless of any session-restored mode.
  // Not persisted to the session; explicit /pa, /ps, /pb during the run
  // still write permission-mode entries as normal.
  if (isAutoAllowEnabled()) {
    currentMode = "auto";
  }
}

/**
 * Update the status bar with current mode.
 */
function updateStatus(ctx: ExtensionContext) {
  const icon = MODE_ICONS[currentMode];
  ctx.ui.setStatus("permission", `${icon} ${currentMode.toUpperCase()}`);
}

/**
 * Persist the current mode to the session.
 */
function persistMode(ctx: ExtensionContext) {
  ctx.sessionManager.appendCustomEntry("permission-mode", { mode: currentMode });
}

/**
 * Log that an edit/write was auto-allowed under PI_PERMISSION_AUTO in
 * non-interactive mode. Writes to stderr (always visible) and, if a UI is
 * available, also notifies via ctx.ui.notify so the interactive operator
 * sees it too. Intentionally not using ctx.ui.setStatus — that only renders
 * in the TUI, which is irrelevant here.
 */
function logNonInteractiveAllow(
  ctx: ExtensionContext,
  toolName: string,
  input: Record<string, unknown>,
): void {
  const path =
    typeof input?.path === "string" ? input.path : "(no path)";
  const line = `[permission-gate] auto-allowed ${toolName} on ${path} (${AUTO_ALLOW_ENV}=1)`;
  process.stderr.write(`${line}\n`);
  if (ctx.hasUI) {
    ctx.ui.notify(line, "info");
  }
}

/**
 * Show a confirmation dialog for the tool call.
 */
async function promptConfirmation(
  toolName: string,
  args: Record<string, unknown>,
  ctx: ExtensionContext,
): Promise<"allow" | "allow_all" | "block"> {
  let summary = "";

  if (toolName === "edit") {
    const path = args.path || "unknown file";
    const oldText = (args.edits as Array<{ oldText?: string }> | undefined)?.[0]?.oldText;
    const newText = (args.edits as Array<{ newText?: string }> | undefined)?.[0]?.newText;

    if (oldText && newText) {
      const oldPreview = oldText.length > 50 ? oldText.slice(0, 50) + "..." : oldText;
      const newPreview = newText.length > 50 ? newText.slice(0, 50) + "..." : newText;
      summary = `Edit ${path}:\n\nOLD:\n${oldPreview}\n\nNEW:\n${newPreview}`;
    } else {
      summary = `Edit ${path}`;
    }
  } else if (toolName === "write") {
    const path = args.path || "unknown file";
    const content = args.content as string | undefined;
    const lineCount = content ? content.split("\n").length : 0;
    summary = `Write to ${path}${lineCount > 0 ? ` (${lineCount} lines)` : ""}`;
  }

  const choice = await ctx.ui.select(`⚠️ Permission Required\n\n${summary}`, [
    "Allow",
    "Allow All (Auto)",
    "Block",
  ]);

  if (choice === "Allow All (Auto)") {
    currentMode = "auto";
    persistMode(ctx);
    updateStatus(ctx);
    return "allow_all";
  }

  return choice === "Allow" ? "allow" : "block";
}

export default function (pi: ExtensionAPI) {
  // =========================================================================
  // Session Events - reconstruct state
  // =========================================================================
  pi.on("session_start", async (_event, ctx) => {
    reconstructState(ctx);
    updateStatus(ctx);
    ctx.ui.notify(`Permission mode: ${currentMode}`, "info");

    if (isAutoAllowEnabled()) {
      // Env var has two effects (see top-of-file doc). Surface both so
      // operators can verify the override is engaged for this run.
      if (ctx.hasUI) {
        ctx.ui.notify(`${AUTO_ALLOW_ENV}=1 → starting in auto mode`, "info");
      } else {
        process.stderr.write(
          `[permission-gate] ${AUTO_ALLOW_ENV}=1 — initial mode = auto; non-interactive ask-mode edits auto-allowed\n`,
        );
      }
    } else if (!ctx.hasUI) {
      // Env var not set and no UI: warn that ask-mode edits will be
      // blocked. (Interactive + no env var is the default — no warning.)
      const tag = `${AUTO_ALLOW_ENV} not set — non-interactive edits will be BLOCKED (ask mode)`;
      process.stderr.write(`[permission-gate] ${tag}\n`);
    }
  });

  pi.on("session_tree", async (_event, ctx) => {
    reconstructState(ctx);
    updateStatus(ctx);
  });

  // =========================================================================
  // Tool Call Events - gate edit/write operations
  // =========================================================================
  pi.on("tool_call", async (event, ctx) => {
    const toolName = event.toolName;

    // Only gate edit and write by default
    if (!GATED_TOOLS.includes(toolName as typeof GATED_TOOLS[number])) {
      return undefined;
    }

    // Block mode: block everything
    if (currentMode === "block") {
      return {
        block: true,
        reason: "Blocked by permission mode (block)",
      };
    }

    // Ask mode: prompt for confirmation
    if (currentMode === "ask") {
      // Non-interactive: no UI to prompt against. Default to blocking (fail
      // safe). The user can opt in to auto-allowing by setting
      // PI_PERMISSION_AUTO=1 in their environment.
      if (!ctx.hasUI) {
        if (isAutoAllowEnabled()) {
          logNonInteractiveAllow(ctx, toolName, event.input);
          return undefined;
        }
        return {
          block: true,
          reason:
            `Ask mode requires interactive mode. ` +
            `Set ${AUTO_ALLOW_ENV}=1 to auto-allow in non-interactive runs.`,
        };
      }

      const result = await promptConfirmation(toolName, event.input as Record<string, unknown>, ctx);
      if (result === "block") {
        return {
          block: true,
          reason: "Blocked by user",
        };
      }
    }

    // Auto mode or "allow" from prompt: allow everything
    return undefined;
  });

  // =========================================================================
  // Commands
  // =========================================================================

  // Main permission command
  pi.registerCommand("permission", {
    description: "Show or set permission mode (auto/ask/block)",
    getArgumentCompletions: (prefix: string) => {
      const modes = ["auto", "ask", "block"];
      return modes
        .filter((m) => m.startsWith(prefix.toLowerCase()))
        .map((m) => ({ value: m }));
    },
    handler: async (args, ctx) => {
      if (!args) {
        // Show current mode
        ctx.ui.notify(`Permission mode: ${currentMode} - ${MODE_DESCRIPTIONS[currentMode]}`, "info");
        return;
      }

      const mode = args.toLowerCase() as PermissionMode;
      if (!MODE_DESCRIPTIONS[mode]) {
        ctx.ui.notify(`Unknown mode: ${args}. Use auto, ask, or block.`, "error");
        return;
      }

      currentMode = mode;
      persistMode(ctx);
      updateStatus(ctx);
      ctx.ui.notify(`Permission mode set to: ${mode}`, "info");
    },
  });

  // Shortcut commands
  pi.registerCommand("pa", {
    description: "Set permission mode to auto",
    handler: async (_args, ctx) => {
      currentMode = "auto";
      persistMode(ctx);
      updateStatus(ctx);
      ctx.ui.notify("Permission mode: auto (all edits allowed)", "info");
    },
  });

  pi.registerCommand("ps", {
    description: "Set permission mode to ask",
    handler: async (_args, ctx) => {
      currentMode = "ask";
      persistMode(ctx);
      updateStatus(ctx);
      ctx.ui.notify("Permission mode: ask (confirm before edit/write)", "info");
    },
  });

  pi.registerCommand("pb", {
    description: "Set permission mode to block",
    handler: async (_args, ctx) => {
      currentMode = "block";
      persistMode(ctx);
      updateStatus(ctx);
      ctx.ui.notify("Permission mode: block (all edits blocked)", "info");
    },
  });

  pi.registerCommand("toggle-permission", {
    description: "Toggle between ask and auto mode",
    handler: async (_args, ctx) => {
      if (currentMode === "ask") {
        currentMode = "auto";
        ctx.ui.notify("Permission mode: auto", "info");
      } else {
        currentMode = "ask";
        ctx.ui.notify("Permission mode: ask", "info");
      }
      persistMode(ctx);
      updateStatus(ctx);
    },
  });

  // =========================================================================
  // Keyboard Shortcuts
  // =========================================================================
  pi.registerShortcut("ctrl+shift+a", {
    description: "Set permission mode to auto",
    handler: async (ctx) => {
      currentMode = "auto";
      persistMode(ctx);
      updateStatus(ctx);
      ctx.ui.notify("Permission mode: auto", "info");
    },
  });

  pi.registerShortcut("ctrl+shift+s", {
    description: "Set permission mode to ask",
    handler: async (ctx) => {
      currentMode = "ask";
      persistMode(ctx);
      updateStatus(ctx);
      ctx.ui.notify("Permission mode: ask", "info");
    },
  });

  pi.registerShortcut("ctrl+shift+b", {
    description: "Set permission mode to block",
    handler: async (ctx) => {
      currentMode = "block";
      persistMode(ctx);
      updateStatus(ctx);
      ctx.ui.notify("Permission mode: block", "info");
    },
  });

  pi.registerShortcut("ctrl+shift+t", {
    description: "Toggle permission mode (ask/auto)",
    handler: async (ctx) => {
      if (currentMode === "ask") {
        currentMode = "auto";
        ctx.ui.notify("Permission mode: auto", "info");
      } else {
        currentMode = "ask";
        ctx.ui.notify("Permission mode: ask", "info");
      }
      persistMode(ctx);
      updateStatus(ctx);
    },
  });
}