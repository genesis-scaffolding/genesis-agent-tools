/**
 * Pure helpers for the WORKSPACE.md loader.
 *
 * The agent-workspace extension reads workspace instructions from disk
 * on session_start and injects them into the orchestrator's system
 * prompt. The selection rule (cwdRoot vs project vs global; workspace.md
 * vs WORKSPACE.md) is a pure function so it can be unit-tested without
 * touching the filesystem. The I/O wrapper that does the actual read
 * lives in index.ts.
 *
 * The same selector shape lives in the Python `personalize` subpackage
 * (`src/my_extensions/personalize/paths.py` — `select_file()` and
 * `select_active_location()`); copy-paste that shape when adding a new
 * file. Kept separate from tools/workspace.ts (which handles
 * workspace.json and tmux) so the two concerns don't tangle.
 */

/**
 * Candidate workspace-instructions filenames, tried in order within each
 * scope. Lowercase `workspace.md` wins over `WORKSPACE.md` when both
 * exist in the same scope.
 */
export const WORKSPACE_MD_CANDIDATES = ["workspace.md", "WORKSPACE.md"] as const;

/**
 * Where the selected workspace instructions were loaded from.
 *
 * - `cwdRoot`: `<workspace-root>/WORKSPACE.md` — at the top of the
 *   project tree, easiest to discover/edit (the user's preferred location
 *   for per-project customization).
 * - `project`: `<workspace-root>/.pi/WORKSPACE.md` — same project, but
 *   inside the hidden `.pi/` directory.
 * - `global`:  `~/.pi/agent/WORKSPACE.md` — fallback shared across
 *   projects.
 *
 * Both `cwdRoot` and `project` are project-scoped: either takes
 * precedence over `global`. Within a single project, `cwdRoot` wins.
 */
export interface WorkspaceMdSource {
  filename: string;
  scope: "cwdRoot" | "project" | "global";
}

/**
 * Pick the workspace instructions file to use, given the files that
 * exist in each scope. Precedence:
 *
 *   1. cwdRoot (visible at `<workspace-root>/`) — the recommended
 *      location for per-project customization.
 *   2. project (`<workspace-root>/.pi/`) — same project, hidden dir.
 *   3. global (`~/.pi/agent/`) — fallback shared across projects.
 *
 * Within a single scope, candidates are tried in WORKSPACE_MD_CANDIDATES
 * order (lowercase `workspace.md` wins over uppercase `WORKSPACE.md`).
 *
 * Returns null if no candidate exists in any scope. Pure: the caller
 * supplies the existence facts, so the logic is unit-testable without
 * touching the filesystem.
 */
export function selectWorkspaceMd(
  cwdRootFiles: ReadonlySet<string>,
  projectFiles: ReadonlySet<string>,
  globalFiles: ReadonlySet<string>,
): WorkspaceMdSource | null {
  for (const filename of WORKSPACE_MD_CANDIDATES) {
    if (cwdRootFiles.has(filename)) return { filename, scope: "cwdRoot" };
  }
  for (const filename of WORKSPACE_MD_CANDIDATES) {
    if (projectFiles.has(filename)) return { filename, scope: "project" };
  }
  for (const filename of WORKSPACE_MD_CANDIDATES) {
    if (globalFiles.has(filename)) return { filename, scope: "global" };
  }
  return null;
}

/**
 * Wrap user-authored workspace instructions as a delimited overlay on the
 * base orchestration rules. The clarifier tells the LLM that this content
 * is user-authored and should be treated as an override or extension of
 * the base rules in <workspace_base>.
 *
 * The output must be byte-identical every turn (no timestamps, no
 * session-specific data) so provider prompt caches hit.
 */
export function formatWorkspaceUserAddition(content: string): string {
  return (
    "\n\n<workspace_user>\n" +
    "These are user-authored instructions for this workspace. Treat them " +
    "as overlays or extensions to the base rules in <workspace_base> above.\n" +
    content +
    "\n</workspace_user>\n"
  );
}