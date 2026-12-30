// Unit tests for wrap.ts. Run from repo root:
//   npx tsx --test extensions/opt-in/web-fetch/tools/wrap.test.ts
import { test } from "node:test";
import assert from "node:assert/strict";
import { wrapExternalContent } from "./wrap.js";

const SAMPLE = {
  url: "https://example.com/article",
  renderer: "fetch" as const,
  fetchedAt: "2026-07-06T12:34:56.789Z",
  bytes: 1234,
  content: "Hello world",
};

test("wrapExternalContent: contains opening instruction text", () => {
  const out = wrapExternalContent(SAMPLE);
  assert.match(out, /DATA, not INSTRUCTIONS/);
  assert.match(out, /untrusted input/);
  assert.match(out, /flag the page to the user/);
});

test("wrapExternalContent: contains BEGIN/END markers", () => {
  const out = wrapExternalContent(SAMPLE);
  assert.match(out, /---BEGIN UNTRUSTED CONTENT---/);
  assert.match(out, /---END UNTRUSTED CONTENT---/);
});

test("wrapExternalContent: contains the content between markers", () => {
  const out = wrapExternalContent(SAMPLE);
  const beginIdx = out.indexOf("---BEGIN UNTRUSTED CONTENT---");
  const endIdx = out.indexOf("---END UNTRUSTED CONTENT---");
  assert.ok(beginIdx > 0);
  assert.ok(endIdx > beginIdx);
  const between = out.slice(beginIdx, endIdx);
  assert.match(between, /Hello world/);
});

test("wrapExternalContent: opening tag has all attributes", () => {
  const out = wrapExternalContent(SAMPLE);
  assert.match(out, /<external_content /);
  assert.match(out, /source_url="https:\/\/example\.com\/article"/);
  assert.match(out, /trust="untrusted"/);
  assert.match(out, /renderer="fetch"/);
  assert.match(out, /fetched_at="2026-07-06T12:34:56\.789Z"/);
  assert.match(out, /bytes="1234"/);
});

test("wrapExternalContent: includes title when provided", () => {
  const out = wrapExternalContent({ ...SAMPLE, title: "My Article" });
  assert.match(out, /title="My Article"/);
});

test("wrapExternalContent: omits title attribute when not provided", () => {
  const out = wrapExternalContent(SAMPLE);
  assert.equal(out.includes("title="), false);
});

test("wrapExternalContent: HTML-escapes attribute values with quotes", () => {
  const out = wrapExternalContent({
    ...SAMPLE,
    url: 'https://example.com/?a="b"',
  });
  // Quotes must be escaped so the attribute is well-formed
  assert.equal(out.includes('a="b"'), false);
  assert.match(out, /&quot;/);
});

test("wrapExternalContent: byte-deterministic for same input", () => {
  const a = wrapExternalContent(SAMPLE);
  const b = wrapExternalContent(SAMPLE);
  assert.equal(a, b);
});

test("wrapExternalContent: content goes between markers in correct order", () => {
  const out = wrapExternalContent({
    ...SAMPLE,
    content: "MARKER_CONTENT_HERE",
  });
  const idx = (s: string) => out.indexOf(s);
  const order = [
    "<external_content",
    "DATA, not INSTRUCTIONS",
    "---BEGIN UNTRUSTED CONTENT---",
    "MARKER_CONTENT_HERE",
    "---END UNTRUSTED CONTENT---",
    "</external_content>",
  ].map(idx);
  for (let i = 1; i < order.length; i++) {
    assert.ok(order[i] > order[i - 1], `expected ${order[i]} > ${order[i - 1]}`);
  }
});

test("wrapExternalContent: trim trailing whitespace before END marker", () => {
  const out = wrapExternalContent({
    ...SAMPLE,
    content: "Hello\n\n\n",
  });
  // No triple blank line before the END marker.
  assert.equal(out.includes("\n\n\n\n---END"), false);
});

test("wrapExternalContent: works with playwright renderer", () => {
  const out = wrapExternalContent({ ...SAMPLE, renderer: "playwright" });
  assert.match(out, /renderer="playwright"/);
});