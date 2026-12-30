/**
 * Tests for the user-timestamp extension.
 *
 * The extension registers a single `input` handler; these tests invoke
 * the handler directly with synthetic events and check the action +
 * transformed text. Uses node:test to match the repo convention
 * (extensions/assistant/tools/memory.test.ts).
 */

import { test } from "node:test";
import assert from "node:assert/strict";

import ext from "./index.js";

function makeHandler() {
  const handlers = new Map<string, (event: unknown) => unknown>();
  const pi = {
    on(event: string, handler: (event: unknown) => unknown) {
      handlers.set(event, handler);
    },
  } as unknown as Parameters<typeof ext>[0];
  ext(pi);
  return handlers.get("input") as (
    event: { type: string; text: string; source: string; streamingBehavior?: string },
  ) => { action: string; text?: string };
}

function inputEvent(text: string, streamingBehavior?: string) {
  return { type: "input", text, source: "interactive", streamingBehavior };
}

// Weekday optional: new stamps carry it, old ones (pre-weekday) don't.
const STAMP_LINE_RE = /^\[\d{4}-\d{2}-\d{2}( \((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\))? \d{2}:\d{2} (?:[A-Z]{2,5}|GMT[+-]\d{2}:\d{2})\]$/;

test("prepends a leading stamp line to plain text", () => {
  const handler = makeHandler();
  const result = handler(inputEvent("hello there"));
  assert.equal(result.action, "transform");
  const lines = result.text!.split("\n");
  assert.match(lines[0], STAMP_LINE_RE);
  assert.equal(lines.slice(1).join("\n"), "hello there");
});

test("preserves multi-line text verbatim below the stamp", () => {
  const handler = makeHandler();
  const text = "line one\nline two\n  indented";
  const result = handler(inputEvent(text));
  assert.equal(result.text!, `${result.text!.split("\n", 1)[0]}\n${text}`);
});

test("does not stamp steering input", () => {
  const handler = makeHandler();
  const result = handler(inputEvent("stop, do X", "steer"));
  assert.deepEqual(result, { action: "continue" });
});

test("does not double-stamp text whose first line is already a stamp (new format)", () => {
  const handler = makeHandler();
  const result = handler(inputEvent("[2026-10-13 (Mon) 09:00 ACDT]\nquoted message"));
  assert.deepEqual(result, { action: "continue" });
});

test("does not double-stamp text whose first line is a pre-weekday stamp", () => {
  const handler = makeHandler();
  const result = handler(inputEvent("[2026-10-13 09:00 ACDT]\nquoted message"));
  assert.deepEqual(result, { action: "continue" });
});

test("stamps text that merely mentions a stamp later in the body", () => {
  const handler = makeHandler();
  const result = handler(inputEvent("why is [2026-10-13 09:00 ACDT] in my history?"));
  assert.equal(result.action, "transform");
  assert.match(result.text!.split("\n")[0], STAMP_LINE_RE);
});

test("does not stamp command input starting with /", () => {
  const handler = makeHandler();
  const result = handler(inputEvent("/skill:memory do a thing"));
  assert.deepEqual(result, { action: "continue" });
});

test("uses the local timezone abbreviation in the stamp", () => {
  const handler = makeHandler();
  const result = handler(inputEvent("tz check"));
  assert.match(result.text!.split("\n")[0], STAMP_LINE_RE);
});
