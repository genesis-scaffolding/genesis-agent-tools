import { test } from "node:test";
import assert from "node:assert/strict";

import { formatAssistantBlock } from "./format-block.js";
import {
  NO_GAC_SYSTEM,
  NO_PROFILE_SYSTEM,
  PERSONA_NUDGE,
  PROTOCOL_NUDGE,
} from "./bootstrap-prompts.js";

const baseBlocks = {
  persona: null,
  profile: null,
  infoHierarchy: null,
  memory: null,
  protocol: null,
  noProfileSystem: NO_PROFILE_SYSTEM,
};

// ---------------------------------------------------------------------------
// <persona> — now sourced from GAC
// ---------------------------------------------------------------------------

test("formatAssistantBlock renders the persona from GAC with gac hints", () => {
  const out = formatAssistantBlock({
    ...baseBlocks,
    persona: {
      content: "# Max\n\nI am Max.",
      host: "http://127.0.0.1:8766",
      unavailable: false,
      nudge: PERSONA_NUDGE,
    },
  });
  assert.ok(out.includes("<persona>"));
  assert.ok(out.includes("host: http://127.0.0.1:8766  (source: gac)"));
  assert.ok(out.includes("gac persona edit --old ... --new ..."));
  assert.ok(out.includes("gac persona write --content ..."));
  assert.ok(out.includes("# Max\n\nI am Max."));
});

test("formatAssistantBlock nudges when the GAC persona document is missing", () => {
  const out = formatAssistantBlock({
    ...baseBlocks,
    persona: {
      content: null,
      host: "http://127.0.0.1:8766",
      unavailable: false,
      nudge: PERSONA_NUDGE,
    },
  });
  assert.ok(out.includes(PERSONA_NUDGE));
  assert.ok(out.includes("gac persona write --content ..."));
});

test("formatAssistantBlock renders NO_GAC_SYSTEM when GAC is unavailable", () => {
  const out = formatAssistantBlock({
    ...baseBlocks,
    persona: {
      content: null,
      host: "(unknown gac host)",
      unavailable: true,
      nudge: NO_GAC_SYSTEM,
    },
  });
  assert.ok(out.includes(NO_GAC_SYSTEM));
  assert.ok(out.includes("gac auth login --host <url>"));
  // No edit hints inside the persona block when the system is
  // unreachable — they would not work.
  const personaBlock = out.slice(out.indexOf("<persona>"), out.indexOf("</persona>"));
  assert.ok(!personaBlock.includes("gac persona edit"));
});

// ---------------------------------------------------------------------------
// <user_profile> — unchanged, still genesis-sourced
// ---------------------------------------------------------------------------

test("formatAssistantBlock renders the genesis no-profile message when genesis is down", () => {
  const out = formatAssistantBlock({
    ...baseBlocks,
    profile: { state: "unavailable", message: NO_PROFILE_SYSTEM },
  });
  assert.ok(out.includes("<user_profile>"));
  assert.ok(out.includes(NO_PROFILE_SYSTEM));
  assert.ok(out.includes("genesis auth login --host <url>"));
});

test("formatAssistantBlock renders the genesis profile with its hint line", () => {
  const out = formatAssistantBlock({
    ...baseBlocks,
    profile: {
      state: "available",
      host: "http://p3:8765",
      profileContent: "# User Profile",
      profileNudge: "nudge",
      lifeStoryExists: true,
      lifeStoryNudge: "life nudge",
    },
  });
  assert.ok(out.includes("host: http://p3:8765  (source: genesis)"));
  assert.ok(out.includes("genesis profile edit profile --old ... --new ..."));
  assert.ok(out.includes("<life_story>"));
});

// ---------------------------------------------------------------------------
// <protocol> — rendered FIRST among the blocks
// ---------------------------------------------------------------------------

test("formatAssistantBlock renders the protocol before the persona block", () => {
  const out = formatAssistantBlock({
    ...baseBlocks,
    persona: {
      content: "# Max",
      host: "http://127.0.0.1:8766",
      unavailable: false,
      nudge: PERSONA_NUDGE,
    },
    profile: {
      state: "available",
      host: "http://p3:8765",
      profileContent: "# User Profile",
      profileNudge: "nudge",
      lifeStoryExists: false,
      lifeStoryNudge: "life nudge",
    },
    memory: {
      dir: "http://127.0.0.1:8766",
      scope: "project",
      day: { date: "2026-07-01", kind: "synthesis", content: "- one bullet" },
    },
    protocol: {
      host: "http://127.0.0.1:8766",
      content: "# Protocol\n\nBe direct.",
      nudge: PROTOCOL_NUDGE,
    },
  });
  assert.ok(out.includes("<protocol>"));
  assert.ok(out.includes("# Protocol\n\nBe direct."));
  assert.ok(out.includes("gac protocol edit --old ... --new ..."));
  assert.ok(out.includes("gac protocol write --content ..."));
  assert.ok(out.indexOf("<protocol>") < out.indexOf("<persona>"));
  assert.ok(out.indexOf("<protocol>") < out.indexOf("<memory>"));
  assert.ok(out.indexOf("<protocol>") < out.indexOf("<user_profile>"));
  // The protocol block is the first injection in the section.
  assert.ok(out.indexOf("<protocol>") > out.indexOf("<assistant_instruction>"));
  assert.ok(out.indexOf("<protocol>") < out.indexOf("</assistant_instruction>"));
  assert.ok(out.lastIndexOf("</protocol>") < out.indexOf("</assistant_instruction>"));
});

test("formatAssistantBlock nudges when the protocol document is missing", () => {
  const out = formatAssistantBlock({
    ...baseBlocks,
    protocol: {
      host: "http://127.0.0.1:8766",
      content: null,
      nudge: PROTOCOL_NUDGE,
    },
  });
  assert.ok(out.includes("<protocol>"));
  assert.ok(out.includes(PROTOCOL_NUDGE));
  assert.ok(out.includes("gac protocol write --content ..."));
});

test("formatAssistantBlock omits the protocol block when it is null", () => {
  const out = formatAssistantBlock({ ...baseBlocks, protocol: null });
  assert.ok(!out.includes("<protocol>"));
});

test("formatAssistantBlock renders blocks in a stable order", () => {
  const blocks = {
    ...baseBlocks,
    persona: {
      content: "p", host: "h", unavailable: false, nudge: PERSONA_NUDGE,
    },
    profile: { state: "unavailable", message: NO_PROFILE_SYSTEM } as const,
    memory: {
      dir: "d", scope: "project" as const,
      day: { date: "2026-07-01", kind: "raw" as const, content: "m" },
    },
    protocol: { host: "h", content: "pr", nudge: PROTOCOL_NUDGE },
  };
  const out = formatAssistantBlock(blocks);
  const order = ["<protocol>", "<persona>", "<user_profile>", "<memory>"];
  const positions = order.map((tag) => out.indexOf(tag));
  for (let i = 1; i < positions.length; i++) {
    assert.ok(positions[i] > positions[i - 1], `expected ${order[i]} after ${order[i - 1]}`);
  }
  assert.equal(formatAssistantBlock(blocks), out);
});
