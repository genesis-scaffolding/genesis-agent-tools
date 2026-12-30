/**
 * Bootstrap nudge prompts injected when a personalization source is absent.
 *
 * These are injected every turn via the <assistant_instruction> block
 * until the user creates the content (on GAC, on genesis, or locally).
 * The agent acts on them organically each turn, asking questions one by
 * one until the content exists.
 *
 * Plain Language standard: short sentences, active voice, direct "you/your"
 * addressing the agent, no jargon.
 */

export const PROFILE_NUDGE = `No user profile exists on genesis yet. Offer to bootstrap one by asking the user one question at a time: what to call them, their timezone, who they are and what they do, their personal context like family or work, and anything else that would help you work with them. Tell them they can share as little or as much as they like. When you have answers, write it with: \`genesis profile write profile --content "..."\``;

export const LIFE_STORY_NUDGE = `No life story exists on genesis yet. If the user ever wants to share significant experiences, relationships, or context that helps you understand them, offer to capture it and write it with: \`genesis profile write life_story --content "..."\`. Knowing this helps you handle sensitive conversations with care. This is completely optional.`;

/**
 * Injected when the genesis CLI is not on PATH or not authenticated.
 * Tells the user (via the agent) what they need to do to enable
 * profile-aware assistance. Distinct from the per-target nudges above:
 * the per-target nudges assume genesis works and just nudge content
 * creation; this one tells the user to set up the infrastructure.
 */
export const NO_PROFILE_SYSTEM = `No user profile system is configured. To enable profile-aware assistance, the user needs to install the \`genesis\` CLI and authenticate with \`genesis auth login --host <url>\`. Once that is done, profile and life_story will appear here automatically.`;

/**
 * Injected when the GAC CLI is not on PATH, is unauthenticated, or the
 * backend is unreachable. The persona, protocol, and memory blocks all
 * come from GAC, so this is the infrastructure message for that whole
 * side of the system.
 */
export const NO_GAC_SYSTEM = `No agent context system is configured. To enable persona, protocol, and memory-aware assistance, the user needs to install the \`gac\` CLI and authenticate with \`gac auth login --host <url>\`. Once that is done, the persona, protocol, and memory blocks will appear here automatically.`;

/**
 * Injected when the GAC server is reachable but has no persona document
 * yet. The persona document is the agent's own identity document.
 */
export const PERSONA_NUDGE = `No persona exists on GAC yet. Offer to bootstrap one by asking the user one question at a time: what to call yourself, your tone and personality, the mindset or framework you use to think about the world (for example: Stoicism, pragmatism, or a book that shaped you), and anything you should avoid doing or saying. You can refine this later. When you have answers, write it with: \`gac persona write --content "..."\``;

/**
 * Injected when the GAC server is reachable but has no operating
 * protocol document yet.
 */
export const PROTOCOL_NUDGE = `No operating protocol on GAC yet. If the user wants to codify how the agent should work — tone, boundaries, rituals — offer to capture it and write it with: \`gac protocol write --content "..."\`.`;
