import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  probeGac,
  parseGacEntry,
  parseGacReadOutput,
  readGacHost,
  readHostFromTokens,
} from "./gac.js";

/** Write a token file into a fresh temp dir and return its path. */
function writeTokenFile(json: string): string {
  const dir = mkdtempSync(join(tmpdir(), "gac-tokens-"));
  const path = join(dir, "tokens.json");
  writeFileSync(path, json, "utf-8");
  return path;
}

function cleanup(path: string) {
  rmSync(join(path, ".."), { recursive: true, force: true });
}

// ---------------------------------------------------------------------------
// probeGac — no reachability probe, reads go straight to the documents
// ---------------------------------------------------------------------------

/** A runner that answers persona/protocol reads and records every call. */
function makeRunner(overrides: Record<string, string | null> = {}) {
  const calls: string[][] = [];
  const answers: Record<string, string | null> = {
    "persona read --json": JSON.stringify({
      target: "profile",
      path: "/srv/profile.md",
      content: "# Max\n\nIn this session, your persona is Max.",
    }),
    "protocol read --json": JSON.stringify({
      target: "protocol",
      path: "/srv/protocol.md",
      content: "# Protocol\n\nBe direct.",
    }),
    ...overrides,
  };
  return {
    calls,
    run: (args: string[]) => {
      calls.push(args);
      return answers[args.join(" ")] ?? null;
    },
  };
}

test("probeGac reads persona and protocol directly, with no probe call", () => {
  const runner = makeRunner();

  const state = probeGac("/tmp/ws", {
    run: runner.run,
    cliInstalled: true,
    host: "http://127.0.0.1:8766",
  });

  assert.equal(state.state, "available");
  assert.deepEqual(runner.calls, [
    ["persona", "read", "--json"],
    ["protocol", "read", "--json"],
  ]);
  // The reachability probe is gone; nothing asks the backend "are you up?"
  // before reading the documents.
  assert.equal(
    runner.calls.some((args) => args[0] === "memory" && args[1] === "list"),
    false,
  );
});

test("probeGac surfaces the document contents and the host", () => {
  const state = probeGac("/tmp/ws", {
    run: makeRunner().run,
    cliInstalled: true,
    host: "http://127.0.0.1:8766",
  });

  assert.equal(state.state, "available");
  if (state.state !== "available") return;
  assert.equal(state.host, "http://127.0.0.1:8766");
  assert.equal(state.personaContent, "# Max\n\nIn this session, your persona is Max.");
  assert.equal(state.protocolContent, "# Protocol\n\nBe direct.");
});

test("probeGac reports unavailable only when the CLI is missing", () => {
  const runner = makeRunner();

  const state = probeGac("/tmp/ws", { run: runner.run, cliInstalled: false });

  assert.deepEqual(state, { state: "unavailable" });
  assert.deepEqual(runner.calls, []); // nothing is read at all
});

test("a failed persona read renders as missing content, not as an outage", () => {
  const runner = makeRunner({ "persona read --json": null });

  const state = probeGac("/tmp/ws", { run: runner.run, cliInstalled: true });

  assert.equal(state.state, "available");
  if (state.state !== "available") return;
  assert.equal(state.personaContent, null);
  // The protocol read still happened — a persona problem is not a
  // protocol problem.
  assert.deepEqual(runner.calls, [
    ["persona", "read", "--json"],
    ["protocol", "read", "--json"],
  ]);
});

test("a failed protocol read renders as missing content", () => {
  const runner = makeRunner({ "protocol read --json": null });

  const state = probeGac("/tmp/ws", { run: runner.run, cliInstalled: true });

  assert.equal(state.state, "available");
  if (state.state !== "available") return;
  assert.equal(state.protocolContent, null);
});

// ---------------------------------------------------------------------------
// readHostFromTokens / readGacHost (token-file host hint)
// ---------------------------------------------------------------------------

test("readHostFromTokens reads api_host (the current token-file schema)", () => {
  const p = writeTokenFile(
    JSON.stringify({ api_host: "http://127.0.0.1:8766", ui_host: "https://gac.example" }),
  );
  try {
    assert.equal(readHostFromTokens(p), "http://127.0.0.1:8766");
  } finally {
    cleanup(p);
  }
});

test("readHostFromTokens falls back to the legacy host key", () => {
  const p = writeTokenFile(JSON.stringify({ host: "http://legacy:8766" }));
  try {
    assert.equal(readHostFromTokens(p), "http://legacy:8766");
  } finally {
    cleanup(p);
  }
});

test("readHostFromTokens prefers api_host over the legacy host key", () => {
  const p = writeTokenFile(
    JSON.stringify({ api_host: "http://api:8766", host: "http://legacy:8766" }),
  );
  try {
    assert.equal(readHostFromTokens(p), "http://api:8766");
  } finally {
    cleanup(p);
  }
});

test("readHostFromTokens returns null for missing, malformed, or host-less files", () => {
  assert.equal(readHostFromTokens(join(tmpdir(), "no-such-file.json")), null);

  const malformed = writeTokenFile("{not json");
  try {
    assert.equal(readHostFromTokens(malformed), null);
  } finally {
    cleanup(malformed);
  }

  const noHost = writeTokenFile(JSON.stringify({ access_token: "abc" }));
  try {
    assert.equal(readHostFromTokens(noHost), null);
  } finally {
    cleanup(noHost);
  }
});

test("readGacHost reads the per-cwd gac token file", () => {
  const dir = mkdtempSync(join(tmpdir(), "gac-cwd-"));
  const cwd = join(dir, "ws");
  const tokensDir = join(cwd, ".pi");
  mkdirSync(tokensDir, { recursive: true });
  writeFileSync(
    join(tokensDir, "gac-tokens.json"),
    JSON.stringify({ api_host: "http://127.0.0.1:8766" }),
    "utf-8",
  );
  try {
    assert.equal(readGacHost(cwd), "http://127.0.0.1:8766");
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

// ---------------------------------------------------------------------------
// parseGacReadOutput (document reads: persona / protocol)
// ---------------------------------------------------------------------------

test("parseGacReadOutput reads content on the real persona shape", () => {
  const stdout = JSON.stringify({
    target: "profile",
    path: "/home/gac/.local/share/agent-context/gentran1991/profile/profile.md",
    content: "# Max\n\nIn this session, your persona is Max",
  });
  assert.equal(parseGacReadOutput(stdout, "profile"), "# Max\n\nIn this session, your persona is Max");
});

test("parseGacReadOutput reads content on the real protocol shape", () => {
  const stdout = JSON.stringify({
    target: "protocol",
    path: "/home/gac/.local/share/agent-context/gentran1991/protocol/protocol.md",
    content: "# Protocol\n\nBe direct.",
  });
  assert.equal(parseGacReadOutput(stdout, "protocol"), "# Protocol\n\nBe direct.");
});

test("parseGacReadOutput returns null on malformed JSON", () => {
  assert.equal(parseGacReadOutput("not json", "profile"), null);
});

test("parseGacReadOutput returns null on a target mismatch", () => {
  const stdout = JSON.stringify({ target: "protocol", content: "x" });
  assert.equal(parseGacReadOutput(stdout, "profile"), null);
});

test("parseGacReadOutput returns null on null stdout", () => {
  assert.equal(parseGacReadOutput(null, "profile"), null);
});

test("parseGacReadOutput returns null when content is not a string", () => {
  const stdout = JSON.stringify({ target: "profile", content: 42 });
  assert.equal(parseGacReadOutput(stdout, "profile"), null);
});

test("parseGacReadOutput returns null on a blank document", () => {
  const stdout = JSON.stringify({ target: "profile", content: "   \n" });
  assert.equal(parseGacReadOutput(stdout, "profile"), null);
});

// ---------------------------------------------------------------------------
// parseGacEntry (journal entries: memory / synthesis)
// ---------------------------------------------------------------------------

test("parseGacEntry reads content from the real memory shape", () => {
  const stdout = JSON.stringify({
    uid: "j-2dm87o",
    type: "memory",
    date: "2026-10-22",
    reference_date: "2026-10-22",
    title: null,
    content: "# Thursday, 2026/10/22\n\nRaw observations for the day.",
    created: "2026-10-22T04:51:25.169000Z",
    modified: "2026-10-22T04:51:25.169000Z",
  });
  assert.equal(
    parseGacEntry(stdout),
    "# Thursday, 2026/10/22\n\nRaw observations for the day.",
  );
});

test("parseGacEntry reads content from the synthesis shape", () => {
  const stdout = JSON.stringify({
    uid: "j-9",
    type: "memory-synthesis",
    date: "2026-10-21",
    content: "# Synthesis",
  });
  assert.equal(parseGacEntry(stdout), "# Synthesis");
});

test("parseGacEntry returns null on malformed JSON", () => {
  assert.equal(parseGacEntry("{oops"), null);
});

test("parseGacEntry returns null on null stdout", () => {
  assert.equal(parseGacEntry(null), null);
});

test("parseGacEntry returns null when content is missing or blank", () => {
  assert.equal(parseGacEntry(JSON.stringify({ uid: "j-1" })), null);
  assert.equal(parseGacEntry(JSON.stringify({ uid: "j-1", content: "  " })), null);
});
