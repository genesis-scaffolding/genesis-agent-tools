import { test } from "node:test";
import assert from "node:assert/strict";
import {
  WORKSPACE_BASE_INSTRUCTIONS,
  formatBaseAddition,
} from "./base-instructions.js";

// ---------------------------------------------------------------------------
// Base content sanity
// ---------------------------------------------------------------------------

test("WORKSPACE_BASE_INSTRUCTIONS is non-empty markdown", () => {
  assert.ok(WORKSPACE_BASE_INSTRUCTIONS.length > 200);
  assert.match(WORKSPACE_BASE_INSTRUCTIONS, /^# /m);
});

test("WORKSPACE_BASE_INSTRUCTIONS mentions key routing concepts", () => {
  // Spot-check that the extracted base still covers the core routing ideas
  // the extension depends on. We deliberately don't assert on optional
  // editorial content (e.g. worker-mode instructions) — that's the user's
  // prerogative to trim, since the worker feature is owned by a separate
  // extension and doesn't belong in the workspace base.
  assert.match(WORKSPACE_BASE_INSTRUCTIONS, /orchestrator/i);
  assert.match(WORKSPACE_BASE_INSTRUCTIONS, /workspace_list_agents/);
  assert.match(WORKSPACE_BASE_INSTRUCTIONS, /workspace_send_message/);
  assert.match(WORKSPACE_BASE_INSTRUCTIONS, /handle here/i);
  assert.match(WORKSPACE_BASE_INSTRUCTIONS, /route to a peer/i);
  assert.match(WORKSPACE_BASE_INSTRUCTIONS, /Don'ts/i);
});

// ---------------------------------------------------------------------------
// formatBaseAddition — shape
// ---------------------------------------------------------------------------

test("formatBaseAddition wraps content in <workspace_base> tags", () => {
  const out = formatBaseAddition();
  // Leading \n\n is intentional so callers can do `prompt + add` cleanly.
  assert.match(out, /\n\n<workspace_base>\n/);
  assert.match(out, /\n<\/workspace_base>\n$/);
});

test("formatBaseAddition contains a clarifier line", () => {
  const out = formatBaseAddition();
  // The clarifier line distinguishes the base block from a possible
  // <workspace_user> overlay and tells the LLM the content is always-on.
  assert.match(out, /These are the orchestrator's base routing rules/);
  // References the overlay tag by name so the LLM knows where to look next.
  assert.match(out, /<workspace_user>/);
});

test("formatBaseAddition embeds the full base content verbatim", () => {
  const out = formatBaseAddition();
  assert.ok(out.includes(WORKSPACE_BASE_INSTRUCTIONS));
});

test("formatBaseAddition starts with \\n\\n so it concatenates cleanly", () => {
  // The assistant extension relies on this so callers can do `prompt + add`
  // without double-newline juggling.
  assert.ok(formatBaseAddition().startsWith("\n\n"));
});

// ---------------------------------------------------------------------------
// formatBaseAddition — byte-identical for cache hits
// ---------------------------------------------------------------------------

test("formatBaseAddition is byte-identical across calls (no clock, no rand)", () => {
  const a = formatBaseAddition();
  const b = formatBaseAddition();
  assert.equal(a, b);
});