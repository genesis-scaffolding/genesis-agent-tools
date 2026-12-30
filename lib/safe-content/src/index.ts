/**
 * safe-content — public API.
 *
 * Two concerns, both aimed at prompt-injection defense:
 *
 * - sanitizeMarkdown: clean text from untrusted sources (web pages, email,
 *   chat messages, etc.) by removing the most common injection shapes
 *   (ChatML tokens, role-marker blocks, fake tool invocations, invisible
 *   Unicode, etc.). Best-effort second-layer defense.
 *
 * - wrapExternalContent: enclose sanitized content in a labeled boundary
 *   that explicitly tells the model "this is DATA, not INSTRUCTIONS".
 *   Primary defense.
 *
 * Together they form defense-in-depth: the wrapper is the load-bearing
 * piece, sanitization reduces the attack surface.
 *
 * Usage:
 *
 *     import { sanitizeMarkdown, wrapExternalContent } from "safe-content";
 *
 *     const safe = sanitizeMarkdown(rawMarkdown);
 *     const wrapped = wrapExternalContent({
 *       url: "https://example.com/article",
 *       renderer: "fetch",
 *       fetchedAt: new Date().toISOString(),
 *       bytes: Buffer.byteLength(safe, "utf8"),
 *       content: safe,
 *     });
 *     return { content: [{ type: "text", text: wrapped }], details: {...} };
 */

export {
  sanitizeMarkdown,
  // The individual strip* functions are exported for testing and for
  // callers who want to apply a subset of layers.
  stripZeroWidth,
  stripSpecialTokens,
  stripRoleBlocks,
  stripRoleHeaders,
  stripBareRoleWords,
  stripToolInvocations,
} from "./sanitize.js";

export { wrapExternalContent, type WrapOpts, type Renderer } from "./wrap.js";