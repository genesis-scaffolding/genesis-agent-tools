/**
 * System-prompt formatter for the assistant extension.
 *
 * Renders the <assistant_instruction> block that gets appended to the
 * system prompt on every turn. Contains the agent's persona (GAC), the
 * user's profile (genesis), info_hierarchy (local file), yesterday's
 * memory (GAC), and the operating protocol (GAC), with per-target CLI
 * hints that teach the agent to use the right tool through the bash tool.
 *
 * Block contents (render order):
 *   - (setup frame)        fixed text: what this session is, the
 *                          instruction layers it receives, and the
 *                          precedence between them.
 *   - <protocol>           GAC operating protocol (rendered FIRST among
 *                          the blocks, so it reads as the general frame
 *                          the more specific blocks refine). Omitted when
 *                          GAC is unreachable; nudge when the document
 *                          is missing.
 *   - <persona>            GAC persona document (always render; nudge
 *                          when the document is missing, system message
 *                          when GAC is unreachable)
 *   - <user_profile>       genesis-sourced; profile content INLINED
 *                          (small, ~3 KB). life_story block is a
 *                          read-on-demand reference — never inlined.
 *   - <info_hierarchy>     local file (only render when file exists)
 *   - <memory>             yesterday's GAC entry (synthesis wins over
 *                          raw). Today is never inlined — the agent
 *                          uses the `gac` CLI.
 *
 * Pure: no I/O. The caller (extensions/assistant/index.ts) probes the
 * genesis and GAC backends and passes everything in.
 */

/**
 * The setup frame: what this session is, the instruction layers the
 * agent receives, and the precedence between them. This is layer 2 of
 * the hierarchy — the fixed text that turns a pi coding agent into a
 * personal assistant and worker of this setup.
 *
 * It deliberately carries NO style rule (voice, register, tone). The
 * persona governs manner; the operating protocol's interactive-mode
 * section carries the session-conduct rules.
 */
const SETUP_FRAME = `This session runs an assistant and a worker, not a bare coding agent.

Your instructions arrive in layers, from the most general to the most specific:

1. The harness instruction for a CLI coding agent: how to use the tools.
2. This frame: what this session is, and the map below.
3. The operating protocol: how an assistant works in this setup. General across users.
4. The persona: the voice and manner you wear with this user.
5. The user profile and life story: who you work for, and the history behind them.
6. The workspace AGENTS.md: what this directory holds and how to work in it.
7. Skills: procedures for specific tools and workflows, loaded on demand.
8. CLI tools: your hands and eyes.
9. Recent memory entries: yesterday's observations and handover.

Where two layers disagree, the more specific one wins: a skill beats the protocol on its own procedure, the persona beats the protocol on manner, and the user's own words in this session beat everything.

Each block below says how to edit it.`;

/**
 * Top-of-block usage hint. Three CLIs, one per source of truth:
 * `gac` for the agent-context documents (persona, protocol, memory),
 * `genesis` for the genesis-stored profile / life_story, `personalize`
 * for the local info_hierarchy file.
 */
const USAGE_HINT = `Edit the persona, protocol and memory with the \`gac\` CLI, the profile and life story with \`genesis profile ...\`, and info_hierarchy with \`personalize ...\`, all through the bash tool. Direct file edits bypass versioning; the CLIs are the supported path.`;

/**
 * Five-line hint for the GAC persona document, one line per command.
 */
function gacPersonaHintLines(): string[] {
  return [
    `read_via: \`gac persona read --json\``,
    `edit_via: \`gac persona edit --old ... --new ...\``,
    `overwrite_via: \`gac persona write --content ...\``,
    `history_via: \`gac persona history --json\``,
    `restore_via: \`gac persona restore --version <ts>\``,
  ];
}

/**
 * One-line GAC hint per tag whose content IS inlined — the agent
 * doesn't need a read hint.
 */
function gacHintLine(group: string): string {
  return `edit_via: \`gac ${group} edit --old ... --new ...\` | overwrite_via: \`gac ${group} write --content ...\``;
}

/**
 * Five-line personalize hint, one line per command. Matches the
 * info_hierarchy ergonomics the agent already learned to expect.
 */
function personalizeHintLines(target: string): string[] {
  return [
    `read_via: personalize read ${target}`,
    `edit_via: personalize edit ${target} --old ... --new ...`,
    `overwrite_via: personalize write ${target} --content ...`,
    `history_via: personalize history ${target}`,
    `restore_via: personalize restore ${target} --version <ts>`,
  ];
}

/**
 * One-line genesis hint per tag. Per the user's instruction: a single
 * line teaching the agent the two commands it needs (edit / overwrite)
 * for the given target. Used for tags whose content IS inlined into the
 * system prompt — the agent doesn't need a read hint.
 */
function genesisHintLine(target: string): string {
  return `edit_via: \`genesis profile edit ${target} --old ... --new ...\` | overwrite_via: \`genesis profile write ${target} --content ...\``;
}

/**
 * One-line genesis hint for tags whose content is NOT inlined — the
 * agent must read it on demand before doing anything with it. The read
 * hint carries an "(only on demand)" qualifier so the agent doesn't
 * preload the file gratuitously.
 */
function genesisHintLineReadEdit(target: string): string {
  return `read_via: \`genesis profile read ${target} --json\` (only on demand) | edit_via: \`genesis profile edit ${target} --old ... --new ...\``;
}

/**
 * Build the <user_profile> / nested <life_story> section.
 *
 * Returns "" to indicate "no <user_profile> block at all", which never
 * happens in practice (both states render the parent block). Returns
 * the joined lines otherwise.
 */
function renderProfileSection(profile: ProfileBlock): string {
  if (profile.state === "unavailable") {
    return profile.message;
  }

  // Available branch — all fields are guaranteed by the type.
  const lines: string[] = [];
  lines.push(`host: ${profile.host}  (source: genesis)`);
  lines.push("");

  if (profile.profileContent !== null) {
    // Profile content is small (~3 KB) so we inline it for context.
    lines.push(genesisHintLine("profile"));
    lines.push("");
    lines.push(profile.profileContent);
  } else {
    lines.push(profile.profileNudge);
  }

  // <life_story> renders only when genesis is available — when the
  // whole profile system is missing we collapse the message above and
  // don't surface a nested block.
  //
  // IMPORTANT: life_story is NEVER inlined into the system prompt.
  // The file is large (currently ~40 KB) and re-injecting it on every
  // turn is wasteful (cost + context window) and unnecessary — the
  // agent only needs it for sensitive conversations. Instead, we
  // surface the source and tell the agent to read on demand. This
  // matches the original local-file persona extension's design.
  lines.push("");
  lines.push("  <life_story>");
  lines.push(`  host: ${profile.host}  (source: genesis)`);
  if (profile.lifeStoryExists) {
    lines.push(`  ${genesisHintLineReadEdit("life_story")}`);
    lines.push("");
    lines.push(`  Read this file only when the conversation needs deep context —`);
    lines.push(`  difficult moments, emotional topics, or history that would help you`);
    lines.push(`  respond with appropriate care. Do not preload or summarize unless`);
    lines.push(`  directly relevant to the current turn.`);
  } else {
    lines.push(`  ${profile.lifeStoryNudge}`);
  }
  lines.push("  </life_story>");

  return lines.join("\n");
}

export interface PersonaBlockInput {
  content: string | null;   // null when the document is missing or the system is down
  host: string;             // GAC host (or a placeholder when unavailable)
  unavailable: boolean;      // true when the GAC system could not be reached
  nudge: string;            // rendered in place of the content when content is null
}

export interface MemoryBlockInput {
  dir: string;
  scope: "project" | "global";
  day: { date: string; kind: "synthesis" | "raw"; content: string } | null; // null = no entry for yesterday
  unavailable?: boolean;   // true when the GAC system could not be reached
}

export interface ProtocolBlockInput {
  host: string;
  content: string | null;   // null when the document has not been written yet
  nudge: string;            // rendered in place of the content when content is null
}

const MEMORY_POINTER = `Today is intentionally not in this block. Use the \`gac\` CLI through the bash tool for today's notes (\`gac memory read\`) and older history (\`gac memory search "<query>"\`).`;

export function formatAssistantBlock(blocks: {
  persona: PersonaBlockInput | null;
  profile: ProfileBlock | null;
  infoHierarchy: { content: string | null; path: string } | null;
  memory: MemoryBlockInput | null;
  protocol: ProtocolBlockInput | null;
  noProfileSystem: string;  // unused here (the renderer pulls it via profile.message); kept for symmetry with the loader
}): string {
  const hasPersona = blocks.persona !== null;
  const hasProfile = blocks.profile !== null;
  const hasInfoHierarchy = blocks.infoHierarchy && blocks.infoHierarchy.content !== null;
  const hasMemory = blocks.memory !== null;
  const hasProtocol = blocks.protocol !== null;
  if (!hasPersona && !hasProfile && !hasInfoHierarchy && !hasMemory && !hasProtocol) {
    return "";
  }

  const lines: string[] = [];

  lines.push("<assistant_instruction>");
  lines.push("");
  lines.push(SETUP_FRAME);
  lines.push("");
  lines.push(USAGE_HINT);
  lines.push("");

  // protocol — rendered FIRST among the blocks, so it reads as the
  // general frame the more specific blocks (persona, profile) refine.
  // Omitted entirely when GAC is unreachable (the persona block already
  // surfaces the outage).
  if (blocks.protocol) {
    const p = blocks.protocol;
    lines.push("<protocol>");
    lines.push(`host: ${p.host}  (source: gac)`);
    lines.push(gacHintLine("protocol"));
    lines.push("");
    lines.push(p.content ?? p.nudge);
    lines.push("</protocol>");
    lines.push("");
  }

  // persona — always render; nudge when the GAC document is missing,
  // system message when the GAC system itself is unreachable.
  if (blocks.persona) {
    lines.push("<persona>");
    lines.push(`host: ${blocks.persona.host}  (source: gac)`);
    if (!blocks.persona.unavailable) {
      for (const h of gacPersonaHintLines()) lines.push(h);
    }
    lines.push("");
    lines.push(blocks.persona.content ?? blocks.persona.nudge);
    lines.push("</persona>");
    lines.push("");
  }

  // user_profile — always render when we have profile info (both
  // unavailable and available states render the parent block).
  if (blocks.profile) {
    lines.push("<user_profile>");
    lines.push(renderProfileSection(blocks.profile));
    lines.push("</user_profile>");
    lines.push("");
  }

  // info_hierarchy — only render if file exists
  if (blocks.infoHierarchy && blocks.infoHierarchy.content) {
    lines.push("<info_hierarchy>");
    lines.push(`path: ${blocks.infoHierarchy.path}`);
    for (const h of personalizeHintLines("info_hierarchy")) lines.push(h);
    lines.push("");
    lines.push(blocks.infoHierarchy.content);
    lines.push("</info_hierarchy>");
    lines.push("");
  }

  // memory — render whenever the memory system is reachable or known.
  // Yesterday only: the context budget is one (synthesis) entry max.
  // When yesterday has no entry, still render a short mention so the
  // agent knows the memory system is active.
  if (blocks.memory) {
    const m = blocks.memory;
    lines.push("<memory>");
    lines.push(`source: ${m.dir}  (scope: ${m.scope})`);
    lines.push("This is your own journal — first-person notes you have written with the user.");
    lines.push(MEMORY_POINTER);
    if (m.day) {
      lines.push("");
      lines.push(`### ${m.day.date}  [${m.day.kind}]`);
      lines.push(m.day.content);
    } else if (m.unavailable) {
      lines.push("");
      lines.push(`The memory system is unavailable right now — the \`gac\` backend could not be reached. Use \`gac memory read\` and \`gac memory append\` once it is back.`);
    } else {
      lines.push("");
      lines.push(`No memory from yesterday. Use \`gac memory read\` for recent entries and keep writing today's notes with \`gac memory append\`.`);
    }
    lines.push("</memory>");
    lines.push("");
  }

  lines.push("</assistant_instruction>");
  lines.push("");

  return lines.join("\n");
}

/**
 * Public type for the formatter's profile input. Two states:
 *   - "unavailable": genesis CLI missing or not authenticated.
 *   - "available": genesis wired up; profile content is inlined for
 *     context, life_story is referenced-by-source (never inlined — see
 *     renderProfileSection for why).
 *
 * Discriminated by ``state`` so the formatter can narrow with a single
 * ``if (profile.state === "unavailable") return ...`` and have the
 * compiler know the available-state fields are non-optional afterward.
 *
 * Inline in this file rather than imported from index.ts to keep the
 * formatter independent of the loader (easier to unit-test).
 */
export type ProfileBlock =
  | {
      state: "unavailable";
      message: string;
    }
  | {
      state: "available";
      host: string;
      profileContent: string | null;
      profileNudge: string;
      lifeStoryExists: boolean;
      lifeStoryNudge: string;
    };
