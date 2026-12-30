// ============================================================================
// Tests for pure workspace logic
// ============================================================================
// Run: npx tsx --test tools/workspace.test.ts
// ============================================================================

import { test } from "node:test";
import assert from "node:assert/strict";

import {
  parseConfig,
  findAgent,
  findOrchestrator,
  resolveAgentCwd,
  tmuxTarget,
  formatAgentList,
} from "./workspace.js";

// ---------------------------------------------------------------------------
// parseConfig
// ---------------------------------------------------------------------------

const VALID_CONFIG = {
  name: "docs",
  tmuxSession: "piws-docs",
  agents: [
    {
      name: "orchestrator",
      cwd: ".",
      role: "orchestrator",
      purpose: "Routes tasks.",
    },
    {
      name: "kb",
      cwd: "Commonplace-Knowledgebase",
      role: "subagent",
      purpose: "Knowledge base.",
    },
  ],
};

test("parseConfig: accepts a well-formed config", () => {
  const cfg = parseConfig(JSON.stringify(VALID_CONFIG));
  assert.equal(cfg.name, "docs");
  assert.equal(cfg.tmuxSession, "piws-docs");
  assert.equal(cfg.agents.length, 2);
});

test("parseConfig: rejects empty/missing fields", () => {
  assert.throws(() => parseConfig(JSON.stringify({ name: "x" })), /tmuxSession/);
  assert.throws(() => parseConfig(JSON.stringify({ name: "x", tmuxSession: "y" })), /agents/);
  assert.throws(() => parseConfig("null"), /not an object/);
});

test("parseConfig: rejects duplicate agent names", () => {
  const bad = {
    ...VALID_CONFIG,
    agents: [
      VALID_CONFIG.agents[0],
      { name: VALID_CONFIG.agents[0].name, cwd: ".", role: "subagent", purpose: "x" },
    ],
  };
  assert.throws(() => parseConfig(JSON.stringify(bad)), /duplicate/);
});

test("parseConfig: rejects multiple orchestrators", () => {
  const bad = {
    ...VALID_CONFIG,
    agents: [
      { name: "a", cwd: ".", role: "orchestrator", purpose: "x" },
      { name: "b", cwd: ".", role: "orchestrator", purpose: "y" },
    ],
  };
  assert.throws(() => parseConfig(JSON.stringify(bad)), /orchestrators/);
});

test("parseConfig: rejects invalid role", () => {
  const bad = {
    ...VALID_CONFIG,
    agents: [{ name: "x", cwd: ".", role: "boss", purpose: "y" }],
  };
  assert.throws(() => parseConfig(JSON.stringify(bad)), /invalid role/);
});

// ---------------------------------------------------------------------------
// findAgent / findOrchestrator
// ---------------------------------------------------------------------------

test("findAgent: returns agent when present", () => {
  const cfg = parseConfig(JSON.stringify(VALID_CONFIG));
  const kb = findAgent(cfg, "kb");
  assert.ok(kb);
  assert.equal(kb!.role, "subagent");
});

test("findAgent: returns undefined when absent", () => {
  const cfg = parseConfig(JSON.stringify(VALID_CONFIG));
  assert.equal(findAgent(cfg, "nope"), undefined);
});

test("findOrchestrator: returns the orchestrator", () => {
  const cfg = parseConfig(JSON.stringify(VALID_CONFIG));
  const orch = findOrchestrator(cfg);
  assert.ok(orch);
  assert.equal(orch!.name, "orchestrator");
});

test("findOrchestrator: returns undefined when no orchestrator", () => {
  const cfg = parseConfig(JSON.stringify(VALID_CONFIG));
  const noOrch = { ...cfg, agents: cfg.agents.filter((a) => a.role !== "orchestrator") };
  assert.equal(findOrchestrator(noOrch), undefined);
});

// ---------------------------------------------------------------------------
// resolveAgentCwd
// ---------------------------------------------------------------------------

test("resolveAgentCwd: relative cwd joins to workspace root", () => {
  const cfg = parseConfig(JSON.stringify(VALID_CONFIG));
  const kb = findAgent(cfg, "kb")!;
  assert.equal(resolveAgentCwd("/work", kb), "/work/Commonplace-Knowledgebase");
});

test("resolveAgentCwd: absolute cwd stays absolute", () => {
  const cfg = parseConfig(JSON.stringify(VALID_CONFIG));
  const absAgent = { ...cfg.agents[0], cwd: "/elsewhere" };
  assert.equal(resolveAgentCwd("/work", absAgent), "/elsewhere");
});

test("resolveAgentCwd: '.' yields the workspace root", () => {
  const cfg = parseConfig(JSON.stringify(VALID_CONFIG));
  const orch = findOrchestrator(cfg)!;
  assert.equal(resolveAgentCwd("/work", orch), "/work");
});

// ---------------------------------------------------------------------------
// tmuxTarget
// ---------------------------------------------------------------------------

test("tmuxTarget: builds 'session:name'", () => {
  assert.equal(tmuxTarget("piws-docs", "kb"), "piws-docs:kb");
});

test("tmuxTarget: rejects colon in session", () => {
  assert.throws(() => tmuxTarget("piws:docs", "kb"), /reserved/);
});

test("tmuxTarget: rejects colon/dot in agent name", () => {
  assert.throws(() => tmuxTarget("piws-docs", "bad:name"), /reserved/);
  assert.throws(() => tmuxTarget("piws-docs", "bad.name"), /reserved/);
});

// ---------------------------------------------------------------------------
// formatAgentList
// ---------------------------------------------------------------------------

test("formatAgentList: empty agents shows placeholder", () => {
  const out = formatAgentList({ name: "x", tmuxSession: "s", agents: [] }, new Set());
  assert.match(out, /no agents/);
});

test("formatAgentList: shows running/stopped state", () => {
  const cfg = parseConfig(JSON.stringify(VALID_CONFIG));
  const out = formatAgentList(cfg, new Set(["kb"]));
  assert.match(out, /orchestrator/);
  assert.match(out, /kb/);
  assert.match(out, /running/);
  assert.match(out, /stopped/);
});