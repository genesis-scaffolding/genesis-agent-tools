/**
 * Assistant Extension — turns a pi agent into a personalized assistant
 * for the user by injecting persona, profile, info hierarchy, memory,
 * and the operating protocol into the system prompt on every turn.
 *
 * Source-of-truth split (post-gac-cutover):
 *   - persona + protocol + memory: the GAC backend
 *     (http://127.0.0.1:8766 by default), edited via the `gac` CLI
 *     through the bash tool.
 *   - info_hierarchy: a local MD file in <cwd>/ or <cwd>/.pi/, edited
 *     via the `personalize` CLI through the bash tool.
 *   - profile + life_story: the genesis server, edited via the
 *     `genesis profile ...` CLI through the bash tool.
 *
 * Session-start behavior:
 *   - Loads info_hierarchy from the local file.
 *   - Probes the genesis CLI (`which genesis`, then runs
 *     `genesis profile list --json`). If the CLI is on PATH and the
 *     call succeeds, fetches `genesis profile read profile --json` and
 *     `genesis profile read life_story --json` for the system-prompt
 *     blocks. Otherwise the profile / life_story block renders the
 *     "no profile system" message — we never silently fall back to
 *     local files for these two targets.
 *   - Uses the GAC CLI (`which gac`, then `gac persona read --json` and
 *     `gac protocol read --json`, then yesterday's memory entry
 *     (`gac synthesis read`, falling back to `gac memory read`)).
 *     There is no reachability probe in front of those reads: the CLI
 *     caches what it fetched (<cwd>/.pi/gac-cache/, 24 h), so a warm
 *     read is a local file read and cannot flip on a network blip. If
 *     the CLI isn't installed at all, the persona block renders the
 *     "no GAC system" message, the memory block renders its unavailable
 *     variant, and the protocol block is omitted. A read that fails for
 *     any other reason renders as missing content.
 *
 * System prompt injection (before_agent_start):
 *   A single NAMED SECTION "agent_context" on systemPromptOptions.sections,
 *   holding the <assistant_instruction> block:
 *     Setup frame: ...      (fixed text; what this session is, the
 *                             instruction layers it receives, and the
 *                             precedence between them — layer 2 of the
 *                             hierarchy)
 *     Usage hint: edit persona / protocol / memory via the gac CLI;
 *                 edit profile / life_story via the genesis CLI;
 *                 edit info_hierarchy via the personalize CLI.
 *     <protocol>         (rendered FIRST among the blocks; GAC document,
 *                         nudge when missing, omitted when GAC is down)
 *     <persona>          (always; GAC document, nudge when missing,
 *                         "no GAC system" message when GAC is down)
 *     <user_profile>     (always; one of: no-system, content+hint, or nudge)
 *       <life_story>     (only when genesis is up; content+hint or nudge)
 *     </user_profile>
 *     <info_hierarchy>   (only when local file exists)
 *     <memory>           (yesterday's GAC entry — synthesis wins over
 *                         raw — else a short "no memory from yesterday"
 *                         mention; today never inlined)
 *
 *   CACHE SAFETY (important — see 13 Oct incident): the block is
 *   built ONCE at session_start and patched into the transcript as a
 *   named section. Pi only persists a section patch when the content
 *   CHANGES, so an unchanged block produces no transcript churn and
 *   the cached prefix is never invalidated by this extension. The old
 *   implementation returned a full `systemPrompt` replacement every
 *   turn — it only cached well by luck (the string happened to be
 *   stable); any per-turn nondeterminism (network blip flipping a
 *   token, reordering a section) invalidated 100k+ token caches.
 *
 * This extension is INJECTION ONLY — no tools registered.
 *
 * Tools live in three Python subpackages reached through the bash tool:
 *   - `gac` (persona + protocol + memory; server-stored + snapshots)
 *   - `personalize` (info_hierarchy; local files + versioning)
 *   - `genesis profile ...` (profile + life_story; server-stored + snapshots)
 *
 * History: This extension used to also own the memory journal tools.
 * Those were retired when the standalone `memory` extension was ported
 * to the Python `memory` subpackage. Then the personalization tools
 * themselves were ported to the Python `personalize` subpackage.
 * After the genesis integration, `personalize` handles only the
 * local-only targets (info_hierarchy); profile and life_story moved to
 * the genesis CLI, and persona / protocol / memory moved to the GAC CLI.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

import {
  LIFE_STORY_NUDGE,
  NO_GAC_SYSTEM,
  NO_PROFILE_SYSTEM,
  PERSONA_NUDGE,
  PROFILE_NUDGE,
  PROTOCOL_NUDGE,
} from "./tools/bootstrap-prompts.js";

import { formatAssistantBlock } from "./tools/format-block.js";
import { probeGac, readHostFromTokens, type GacState } from "./tools/gac.js";
import { loadMemoryBlock, type MemoryBlock } from "./tools/memory.js";

// ---------------------------------------------------------------------------
// Candidate filenames — must match the convention used by the Python
// `personalize` subpackage (src/my_extensions/personalize/paths.py).
// Duplicated here intentionally: the extension and the subpackage both
// need to know the layout, and the convention is documented in CLAUDE.md.
// ---------------------------------------------------------------------------

// The local persona.md file is no longer read by this extension — the
// persona document now comes from the GAC backend. The file stays on
// disk; only the read path is disabled.
const INFO_HIERARCHY_CANDIDATES = ["info_hierarchy.md", "INFO_HIERARCHY.md"] as const;

type FileKind = "info_hierarchy";
type FileScope = "cwd" | "project";

function candidatesFor(kind: FileKind): readonly string[] {
  switch (kind) {
    case "info_hierarchy": return INFO_HIERARCHY_CANDIDATES;
  }
}

/**
 * Pick the active file for a kind. Pure.
 * Precedence: cwd wins over project; within a scope, candidates are
 * tried in order (lowercase wins over uppercase).
 */
function selectFile(
  cwdFiles: ReadonlySet<string>,
  projectFiles: ReadonlySet<string>,
  candidates: readonly string[],
): { filename: string; scope: FileScope } | null {
  for (const filename of candidates) {
    if (cwdFiles.has(filename)) return { filename, scope: "cwd" };
  }
  for (const filename of candidates) {
    if (projectFiles.has(filename)) return { filename, scope: "project" };
  }
  return null;
}

function listExistingCandidateFiles(dir: string, candidates: readonly string[]): Set<string> {
  const found = new Set<string>();
  for (const filename of candidates) {
    if (existsSync(join(dir, filename))) found.add(filename);
  }
  return found;
}

// ---------------------------------------------------------------------------
// Local file loading (info_hierarchy only)
// ---------------------------------------------------------------------------

interface LoadedFile {
  content: string | null;  // null means file doesn't exist (path is always set)
  path: string;
}

function tryLoadFile(kind: FileKind, cwd: string): LoadedFile {
  const projectDir = join(cwd, ".pi");
  const candidates = candidatesFor(kind);
  const cwdFiles = listExistingCandidateFiles(cwd, candidates);
  const projectFiles = listExistingCandidateFiles(projectDir, candidates);
  const source = selectFile(cwdFiles, projectFiles, candidates);
  const path = source
    ? join(source.scope === "cwd" ? cwd : projectDir, source.filename)
    : join(projectDir, candidates[0]);
  if (!source) return { content: null, path };
  try {
    const raw = readFileSync(path, "utf-8").trim();
    return { content: raw || null, path };
  } catch {
    return { content: null, path };
  }
}

// ---------------------------------------------------------------------------
// Genesis probing + loading (profile + life_story)
// ---------------------------------------------------------------------------

/**
 * Three mutually exclusive states for the profile / life_story section:
 *  - "unavailable": genesis CLI is not available OR not authenticated.
 *    The <user_profile> block renders the NO_PROFILE_SYSTEM message;
 *    no nested <life_story> block.
 *  - "available": genesis CLI is on PATH and authenticated.
 *    - profileContent: the actual content, inlined into the system
 *      prompt (profile is small, ~3 KB, useful for context).
 *    - lifeStoryExists: just a presence flag — the actual life_story
 *      content is NEVER inlined. life_story is too large (currently
 *      ~40 KB) to inject on every turn, so the agent reads it on
 *      demand via `genesis profile read life_story --json` only when
 *      context actually requires it. This was the design intent from
 *      the original local-file persona extension — match it.
 *  - (no third state — we don't fall back to local MDs for these.)
 */
interface GenesisUnavailable {
  state: "unavailable";
}

interface GenesisAvailable {
  state: "available";
  host: string;
  profileContent: string | null;       // null when server has no file yet
  lifeStoryExists: boolean;            // true iff server has a life_story file
}

type GenesisState = GenesisUnavailable | GenesisAvailable;

/**
 * Run a genesis CLI subcommand synchronously and return stdout. Returns
 * null if the CLI is missing, exits non-zero, or returns empty output.
 *
 * Why execFileSync (and not spawn or async): session_start runs once at
 * startup, blocking it briefly is acceptable. execFileSync also surfaces
 * non-zero exits via thrown ExecException so we can treat auth errors
 * the same way as "CLI not installed".
 */
function tryGenesis(args: string[], cwd: string): string | null {
  try {
    const stdout = execFileSync("genesis", args, {
      cwd,
      encoding: "utf-8",
      timeout: 10_000,
      stdio: ["ignore", "pipe", "pipe"],
    });
    return stdout;
  } catch {
    return null;
  }
}

/**
 * Probe whether the genesis CLI is installed. Cheap, network-free: just
 * spawn `which genesis` (POSIX) or `command -v genesis` (POSIX fallback).
 *
 * Returns true iff a path was printed.
 */
function isGenesisCliInstalled(): boolean {
  try {
    const out = execFileSync("sh", ["-c", "command -v genesis"], {
      encoding: "utf-8",
      timeout: 5_000,
      stdio: ["ignore", "pipe", "ignore"],
    });
    return out.trim().length > 0;
  } catch {
    return false;
  }
}

/**
 * Read the genesis host from the tokens file, if present. Used as a
 * hint in the system prompt so the user knows which server is the
 * source of their profile data — they may have multiple genesis
 * accounts across projects.
 *
 * ``api_host`` supersedes the legacy ``host`` key (the two-host
 * config migration renamed the field; see the genesis CLI's own
 * StoredTokens tolerance, mirrored by readHostFromTokens). Returns
 * null when the tokens file is missing, malformed, or carries no
 * usable host. Never throws.
 */
function readGenesisHost(cwd: string): string | null {
  return readHostFromTokens(join(cwd, ".pi", "genesis-tokens.json"));
}

function probeGenesis(cwd: string): GenesisState {
  if (!isGenesisCliInstalled()) return { state: "unavailable" };

  // `genesis profile list --json` is the canonical "is genesis up AND
  // authenticated AND reachable" probe. It hits the server, which
  // requires a valid access token; the CLI handles refresh internally.
  //
  // The list response also tells us whether each target exists
  // server-side (the `exists` boolean per row), which is all we need
  // for life_story. We deliberately do NOT also run
  // `genesis profile read life_story --json` — the content is large
  // (currently ~40 KB) and we never inline it into the system prompt;
  // the agent reads it on demand via the bash tool only when context
  // actually requires it. Saving a subprocess call here is a nice
  // side-effect.
  const listOutput = tryGenesis(["profile", "list", "--json"], cwd);
  if (listOutput === null) return { state: "unavailable" };

  const host = readGenesisHost(cwd) ?? "(unknown genesis host)";
  const existence = parseListOutput(listOutput);

  // We still fetch profile content because it IS small enough (~3 KB)
  // and useful as inline context for every turn. life_story is the
  // outlier — see comment above.
  const profileJson = tryGenesis(["profile", "read", "profile", "--json"], cwd);

  return {
    state: "available",
    host,
    profileContent: parseReadOutput(profileJson, "profile"),
    lifeStoryExists: existence.lifeStoryExists,
  };
}

/**
 * Extract the per-target ``exists`` flags from a
 * ``genesis profile list --json`` response. Defensive against
 * malformed output: anything missing collapses to "doesn't exist".
 */
function parseListOutput(stdout: string): { lifeStoryExists: boolean } {
  try {
    const parsed = JSON.parse(stdout) as {
      rows?: Array<{ target?: unknown; exists?: unknown }>;
    };
    const lifeStoryRow = (parsed.rows ?? []).find(
      (r) => r.target === "life_story",
    );
    return {
      lifeStoryExists: lifeStoryRow?.exists === true,
    };
  } catch {
    return { lifeStoryExists: false };
  }
}

/**
 * Extract the `content` field from a `genesis profile read <target> --json`
 * stdout. Returns null if the JSON is malformed or missing the field.
 * The genesis CLI itself surfaces "file does not exist" as a non-zero
 * exit (caught by tryGenesis → null) — so a non-null stdout means the
 * file exists server-side.
 */
function parseReadOutput(stdout: string | null, target: string): string | null {
  if (stdout === null) return null;
  try {
    const parsed = JSON.parse(stdout) as { target?: unknown; content?: unknown };
    if (parsed.target === target && typeof parsed.content === "string") {
      return parsed.content;
    }
    return null;
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------
// Module state (cached at session_start, injected every turn)
// ---------------------------------------------------------------------------

let assistantBlock: string = "";

// ---------------------------------------------------------------------------
// Extension entry point
// ---------------------------------------------------------------------------

export default function (pi: ExtensionAPI) {

  pi.on("session_start", async (_event, ctx) => {
    const infoHierarchyLoaded = tryLoadFile("info_hierarchy", ctx.cwd);
    const genesisState = probeGenesis(ctx.cwd);
    const gacState = probeGac(ctx.cwd);
    const memoryLoaded = buildMemoryBlock(gacState, ctx.cwd);
    const protocolLoaded = buildProtocolBlock(gacState);

    // Build the block ONCE per session. It is injected as a named
    // prompt section (see before_agent_start) and Pi only patches the
    // transcript when the section content changes — so a stable block
    // is cache-stable by construction, not by luck.
    assistantBlock = formatAssistantBlock({
      persona: buildPersonaBlock(gacState),
      profile: buildProfileBlock(genesisState, PROFILE_NUDGE, LIFE_STORY_NUDGE),
      infoHierarchy: infoHierarchyLoaded,
      memory: memoryLoaded,
      protocol: protocolLoaded,
      noProfileSystem: NO_PROFILE_SYSTEM,
    });
  });

  pi.on("before_agent_start", (event) => {
    if (!assistantBlock) return;
    // Named-section patch: Pi appends a section diff to the transcript
    // only when the value differs from what's already recorded
    // (diffSystemPromptSections in agent-session). An unchanged block
    // costs nothing and never invalidates the cache. (Returning
    // `systemPrompt` instead would replace the whole prompt every turn
    // — the old, luck-dependent behavior that invalidated 100k+ token
    // caches on any per-turn nondeterminism.)
    //
    // `systemPromptOptions` is NormalizedBuildSystemPromptOptions;
    // `sections` is a required Record<string, string>. pi 1.1.0's own
    // docs (docs/extensions.md) document section patching as the
    // recommended injection path.
    event.systemPromptOptions.sections["agent_context"] = assistantBlock;
  });
}

/**
 * Build the data structure the formatter expects for the
 * <user_profile> / <life_story> section.
 *
 * Behavior matrix:
 *   genesis unavailable → { state: "unavailable", message: NO_PROFILE_SYSTEM }
 *   genesis available, profile empty → { state: "available", host, content: null, nudge, lifeStory }
 *   genesis available, profile exists → { state: "available", host, content, hint, lifeStory }
 */
function buildProfileBlock(
  state: GenesisState,
  profileNudge: string,
  lifeStoryNudge: string,
): Parameters<typeof formatAssistantBlock>[0]["profile"] {
  if (state.state === "unavailable") {
    return {
      state: "unavailable",
      message: NO_PROFILE_SYSTEM,
    };
  }
  return {
    state: "available",
    host: state.host,
    profileContent: state.profileContent,
    profileNudge,
    lifeStoryExists: state.lifeStoryExists,
    lifeStoryNudge,
  };
}

/**
 * Build the <persona> block from the GAC backend.
 *
 * Behavior matrix:
 *   GAC unavailable → no content, "no GAC system" message (the user is
 *                    told to install gac and run `gac auth login`).
 *   GAC up, no persona document → no content, nudge pointing at
 *                    `gac persona write --content "..."`.
 *   GAC up, persona document present → content inlined.
 */
function buildPersonaBlock(
  state: GacState,
): NonNullable<Parameters<typeof formatAssistantBlock>[0]["persona"]> {
  if (state.state === "unavailable") {
    return {
      content: null,
      host: "(unknown gac host)",
      unavailable: true,
      nudge: NO_GAC_SYSTEM,
    };
  }
  return {
    content: state.personaContent,
    host: state.host,
    unavailable: false,
    nudge: PERSONA_NUDGE,
  };
}

/**
 * Build the <protocol> block from the GAC backend. Omitted entirely
 * when GAC is unreachable — the persona block already surfaces the
 * outage, and an empty protocol block would be misleading.
 */
function buildProtocolBlock(
  state: GacState,
): Parameters<typeof formatAssistantBlock>[0]["protocol"] {
  if (state.state === "unavailable") return null;
  return {
    host: state.host,
    content: state.protocolContent,
    nudge: PROTOCOL_NUDGE,
  };
}

/**
 * Build the <memory> block. When GAC is unreachable we skip the CLI
 * calls entirely and mark the block unavailable — "the system is down"
 * is a different claim from "yesterday had no entry".
 */
function buildMemoryBlock(state: GacState, cwd: string): MemoryBlock {
  if (state.state === "unavailable") {
    return {
      dir: "(unavailable gac host)",
      scope: "project",
      day: null,
      unavailable: true,
    };
  }
  return loadMemoryBlock(cwd, { host: state.host });
}
