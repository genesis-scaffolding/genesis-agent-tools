import { test } from "node:test";
import assert from "node:assert/strict";
import {
  WORKSPACE_MD_CANDIDATES,
  selectWorkspaceMd,
  formatWorkspaceUserAddition,
} from "./workspace-md.js";

// ---------------------------------------------------------------------------
// Candidates list
// ---------------------------------------------------------------------------

test("WORKSPACE_MD_CANDIDATES lists workspace.md before WORKSPACE.md", () => {
  assert.deepEqual(
    [...WORKSPACE_MD_CANDIDATES],
    ["workspace.md", "WORKSPACE.md"],
  );
});

// ---------------------------------------------------------------------------
// Empty / no candidates
// ---------------------------------------------------------------------------

test("selectWorkspaceMd returns null when no scope has any candidate", () => {
  assert.equal(selectWorkspaceMd(new Set(), new Set(), new Set()), null);
});

test("selectWorkspaceMd returns null when files exist but none are candidates", () => {
  // Unrelated files in any dir are ignored.
  assert.equal(
    selectWorkspaceMd(
      new Set(["notes.md"]),
      new Set(["other.md"]),
      new Set(["foo.md"]),
    ),
    null,
  );
});

// ---------------------------------------------------------------------------
// Single-scope presence
// ---------------------------------------------------------------------------

test("selectWorkspaceMd picks the cwdRoot file when only cwdRoot has one", () => {
  const cwdRoot = new Set(["WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(cwdRoot, new Set(), new Set()), {
    filename: "WORKSPACE.md",
    scope: "cwdRoot",
  });
});

test("selectWorkspaceMd picks the project file when only project has one", () => {
  const project = new Set(["WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(new Set(), project, new Set()), {
    filename: "WORKSPACE.md",
    scope: "project",
  });
});

test("selectWorkspaceMd picks the global file when only global has one", () => {
  const global = new Set(["WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(new Set(), new Set(), global), {
    filename: "WORKSPACE.md",
    scope: "global",
  });
});

// ---------------------------------------------------------------------------
// Precedence — cwdRoot beats everything else
// ---------------------------------------------------------------------------

test("selectWorkspaceMd: cwdRoot beats project (same filename)", () => {
  const cwdRoot = new Set(["WORKSPACE.md"]);
  const project = new Set(["WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(cwdRoot, project, new Set()), {
    filename: "WORKSPACE.md",
    scope: "cwdRoot",
  });
});

test("selectWorkspaceMd: cwdRoot beats global (same filename)", () => {
  const cwdRoot = new Set(["WORKSPACE.md"]);
  const global = new Set(["WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(cwdRoot, new Set(), global), {
    filename: "WORKSPACE.md",
    scope: "cwdRoot",
  });
});

test("selectWorkspaceMd: cwdRoot wins even when project has the higher-priority candidate", () => {
  // cwdRoot has only the uppercase one; project has lowercase. cwdRoot
  // is still project-scoped, so it takes precedence outright.
  const cwdRoot = new Set(["WORKSPACE.md"]);
  const project = new Set(["workspace.md"]);
  assert.deepEqual(selectWorkspaceMd(cwdRoot, project, new Set()), {
    filename: "WORKSPACE.md",
    scope: "cwdRoot",
  });
});

// ---------------------------------------------------------------------------
// Precedence — project beats global
// ---------------------------------------------------------------------------

test("selectWorkspaceMd lets project win over global when both have the same filename", () => {
  const project = new Set(["WORKSPACE.md"]);
  const global = new Set(["WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(new Set(), project, global), {
    filename: "WORKSPACE.md",
    scope: "project",
  });
});

test("selectWorkspaceMd lets project workspace.md win over global WORKSPACE.md", () => {
  // Project's higher-priority candidate still wins (scope > within-scope order).
  const project = new Set(["workspace.md"]);
  const global = new Set(["WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(new Set(), project, global), {
    filename: "workspace.md",
    scope: "project",
  });
});

test("selectWorkspaceMd lets project WORKSPACE.md win over global workspace.md", () => {
  // Project scope wins outright, even when global has the higher-priority candidate.
  const project = new Set(["WORKSPACE.md"]);
  const global = new Set(["workspace.md"]);
  assert.deepEqual(selectWorkspaceMd(new Set(), project, global), {
    filename: "WORKSPACE.md",
    scope: "project",
  });
});

// ---------------------------------------------------------------------------
// Within-scope preference (lowercase before uppercase)
// ---------------------------------------------------------------------------

test("selectWorkspaceMd prefers workspace.md over WORKSPACE.md in cwdRoot", () => {
  const cwdRoot = new Set(["workspace.md", "WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(cwdRoot, new Set(), new Set()), {
    filename: "workspace.md",
    scope: "cwdRoot",
  });
});

test("selectWorkspaceMd prefers workspace.md over WORKSPACE.md in project", () => {
  const project = new Set(["workspace.md", "WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(new Set(), project, new Set()), {
    filename: "workspace.md",
    scope: "project",
  });
});

test("selectWorkspaceMd prefers workspace.md over WORKSPACE.md in global", () => {
  const global = new Set(["workspace.md", "WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(new Set(), new Set(), global), {
    filename: "workspace.md",
    scope: "global",
  });
});

// ---------------------------------------------------------------------------
// Realistic layouts
// ---------------------------------------------------------------------------

test("selectWorkspaceMd: typical layout with both project files → cwdRoot wins", () => {
  // Common case after `agent-workspace init` plus the user moves WORKSPACE.md
  // to the cwd root for visibility.
  const cwdRoot = new Set(["WORKSPACE.md"]);
  const project = new Set(["WORKSPACE.md"]); // left over from init
  const global = new Set(["WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(cwdRoot, project, global), {
    filename: "WORKSPACE.md",
    scope: "cwdRoot",
  });
});

test("selectWorkspaceMd: cwdRoot empty, project has both → project lowercase wins", () => {
  const project = new Set(["workspace.md", "WORKSPACE.md"]);
  assert.deepEqual(selectWorkspaceMd(new Set(), project, new Set()), {
    filename: "workspace.md",
    scope: "project",
  });
});

// ---------------------------------------------------------------------------
// formatWorkspaceUserAddition — the user-authored overlay wrapper
// ---------------------------------------------------------------------------

test("formatWorkspaceUserAddition wraps content in <workspace_user> tags", () => {
  const out = formatWorkspaceUserAddition("hello");
  assert.match(out, /<workspace_user>\n/);
  assert.match(out, /\n<\/workspace_user>\n$/);
});

test("formatWorkspaceUserAddition contains a clarifier line about overlays", () => {
  const out = formatWorkspaceUserAddition("hello");
  assert.match(out, /user-authored instructions/i);
  assert.match(out, /overlays or extensions/i);
  // References the base tag so the LLM knows what's being overlaid on.
  assert.match(out, /<workspace_base>/);
});

test("formatWorkspaceUserAddition embeds content verbatim", () => {
  const out = formatWorkspaceUserAddition("# My customizations\n\n- prefer peer-A for tests\n");
  assert.ok(out.includes("# My customizations"));
  assert.ok(out.includes("- prefer peer-A for tests"));
});

test("formatWorkspaceUserAddition starts with \\n\\n so it concatenates after base", () => {
  assert.ok(formatWorkspaceUserAddition("x").startsWith("\n\n"));
});

test("formatWorkspaceUserAddition is byte-identical across calls", () => {
  const a = formatWorkspaceUserAddition("payload");
  const b = formatWorkspaceUserAddition("payload");
  assert.equal(a, b);
});