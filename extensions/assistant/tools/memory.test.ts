import { test } from "node:test";
import assert from "node:assert/strict";

import {
  localDateStr,
  loadMemoryBlock,
  subtractDays,
} from "./memory.js";
import type { GacRunner } from "./gac.js";
import { formatAssistantBlock } from "./format-block.js";

// ---------------------------------------------------------------------------
// localDateStr / subtractDays
// ---------------------------------------------------------------------------

test("localDateStr formats local time, zero-padded", () => {
  assert.equal(localDateStr(new Date(2026, 0, 5, 9, 3)), "2026-01-05");
});

test("subtractDays handles month boundary", () => {
  assert.equal(subtractDays("2026-07-01", 1), "2026-06-30");
});

test("subtractDays handles year boundary", () => {
  assert.equal(subtractDays("2026-01-01", 1), "2025-12-31");
});

// ---------------------------------------------------------------------------
// loadMemoryBlock (GAC loader — CLI runner is injected)
// ---------------------------------------------------------------------------

/**
 * Build a stub runner. Keys are "group:date" pairs so a test can hand
 * back a JSON payload (or null for "the CLI exited 1") per command.
 */
function stubRunner(responses: Record<string, string | null>): GacRunner & { calls: string[][] } {
  const calls: string[][] = [];
  const run = ((args: string[]) => {
    calls.push(args);
    const key = `${args[0]}:${args[3] ?? ""}`;
    return key in responses ? responses[key] : null;
  }) as GacRunner & { calls: string[][] };
  run.calls = calls;
  return run;
}

test("loadMemoryBlock prefers synthesis over raw", () => {
  const run = stubRunner({
    "synthesis:2026-07-01": JSON.stringify({
      uid: "j-1", type: "memory-synthesis", date: "2026-07-01",
      content: "# synthesised entry\n",
    }),
    "memory:2026-07-01": JSON.stringify({
      uid: "j-2", type: "memory", date: "2026-07-01",
      content: "# raw entry\n",
    }),
  });
  const b = loadMemoryBlock("/tmp", { today: "2026-07-02", run, host: "http://gac" });
  assert.deepEqual(b, {
    dir: "http://gac",
    scope: "project",
    day: { date: "2026-07-01", kind: "synthesis", content: "# synthesised entry" },
  });
  // Only one CLI call: synthesis wins, so raw is never fetched.
  assert.equal(run.calls.length, 1);
  assert.deepEqual(run.calls[0], ["synthesis", "read", "--date", "2026-07-01", "--json"]);
});

test("loadMemoryBlock falls back to raw when there is no synthesis", () => {
  const run = stubRunner({
    "memory:2026-07-01": JSON.stringify({
      uid: "j-2", type: "memory", date: "2026-07-01", content: "# raw entry",
    }),
  });
  const b = loadMemoryBlock("/tmp", { today: "2026-07-02", run, host: "http://gac" });
  assert.equal(b.day?.kind, "raw");
  assert.equal(b.day?.content, "# raw entry");
  assert.equal(run.calls.length, 2);
});

test("loadMemoryBlock returns day: null when yesterday has no entry", () => {
  const run = stubRunner({});
  const b = loadMemoryBlock("/tmp", { today: "2026-07-02", run, host: "http://gac" });
  assert.deepEqual(b, { dir: "http://gac", scope: "project", day: null });
});

test("loadMemoryBlock never asks for today's entry", () => {
  const run = stubRunner({});
  loadMemoryBlock("/tmp", { today: "2026-07-02", run, host: "http://gac" });
  for (const call of run.calls) {
    assert.ok(!call.includes("2026-07-02"), `today leaked into ${JSON.stringify(call)}`);
  }
});

test("loadMemoryBlock ignores malformed JSON", () => {
  const run = stubRunner({ "synthesis:2026-07-01": "not json" });
  const b = loadMemoryBlock("/tmp", { today: "2026-07-02", run, host: "http://gac" });
  assert.equal(b.day, null);
});

test("loadMemoryBlock ignores a blank content field", () => {
  const run = stubRunner({
    "synthesis:2026-07-01": JSON.stringify({ type: "memory-synthesis", content: "   " }),
  });
  const b = loadMemoryBlock("/tmp", { today: "2026-07-02", run, host: "http://gac" });
  assert.equal(b.day, null);
});

// ---------------------------------------------------------------------------
// formatAssistantBlock <memory> section
// ---------------------------------------------------------------------------

const baseBlocks = {
  persona: null,
  profile: null,
  infoHierarchy: null,
  protocol: null,
  noProfileSystem: "no profile",
};

test("formatAssistantBlock omits everything when only memory is absent", () => {
  assert.equal(formatAssistantBlock({ ...baseBlocks, memory: null }), "");
});

test("formatAssistantBlock renders memory-only block", () => {
  const out = formatAssistantBlock({
    ...baseBlocks,
    memory: {
      dir: "http://127.0.0.1:8766",
      scope: "project",
      day: { date: "2026-07-01", kind: "synthesis", content: "- one bullet" },
    },
  });
  assert.ok(out.includes("<memory>"));
  assert.ok(out.includes("source: http://127.0.0.1:8766  (scope: project)"));
  assert.ok(out.includes("### 2026-07-01  [synthesis]"));
  assert.ok(out.includes("- one bullet"));
  assert.ok(out.includes("gac memory read"));
  assert.ok(out.includes("</memory>"));
});

test("formatAssistantBlock renders no-yesterday mention when day is null", () => {
  const out = formatAssistantBlock({
    ...baseBlocks,
    memory: { dir: "/d", scope: "global", day: null },
  });
  assert.ok(out.includes("<memory>"));
  assert.ok(out.includes("No memory from yesterday"));
  assert.ok(out.includes("gac memory read"));
  assert.ok(!out.includes("###"));
});

test("formatAssistantBlock distinguishes unavailable memory from an empty day", () => {
  const out = formatAssistantBlock({
    ...baseBlocks,
    memory: { dir: "/d", scope: "project", day: null, unavailable: true },
  });
  assert.ok(out.includes("memory system is unavailable"));
  assert.ok(!out.includes("No memory from yesterday"));
});

test("formatAssistantBlock memory output is deterministic", () => {
  const blocks = {
    ...baseBlocks,
    memory: {
      dir: "/d",
      scope: "global" as const,
      day: { date: "2026-07-01", kind: "raw" as const, content: "- x" },
    },
  };
  assert.equal(formatAssistantBlock(blocks), formatAssistantBlock(blocks));
});
