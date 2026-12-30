// ============================================================================
// my-extensions bootstrap extension for pi
// ============================================================================
//
// Thin extension that captures a snapshot of every available subpackage
// at session_start and injects it into the agent's system prompt as a
// `<my_extensions>` block. The snapshot is token-lean: subpackage name,
// description, paired-skill hint, and top-level group names only. The
// agent discovers subcommands via the paired skills and `<sub> --help`;
// `my-extensions info --full` prints the complete command tree for
// human discovery.
//
// All real utility lives in the Python package at the repo root
// (src/my_extensions/). This extension's only jobs are:
//   1. Call `my-extensions info` once at session_start to capture the
//      version + subpackage snapshot (summary mode, no per-subcommand
//      detail).
//   2. Inject the snapshot as a `<my_extensions>` block on every
//      agent turn, with an explicit framing paragraph that tells the
//      agent *how* to use the bridge (bash, not tools) and how to honor
//      paired skills.
//
// No tool registration. The agent invokes CLIs via `bash` directly.

import { execFile } from "node:child_process";
import { promisify } from "node:util";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const execFileAsync = promisify(execFile);

// Architectural framing for the `<my_extensions>` block.
//
// The agent invokes subpackage CLIs directly via the `bash` tool
// (for example, `genesis tasks list`). The umbrella binary is for
// human discovery only and is not advertised to the agent.
//
// If a subpackage is annotated with a paired skill, the agent must
// load that skill before invoking the CLI. The skill carries the
// subpackage's data model, command grammar, and one-time setup
// notes that the snapshot cannot hold.
const FRAMING =
  "The my-extensions Python package provides utility CLIs for this " +
  "session. Each subpackage installs its own binary on PATH (for " +
  "example, `genesis`, `memory`, `web`). These are NOT registered as " +
  "agent tools — invoke them via the `bash` tool.\n" +
  "\n" +
  "Use the direct subpackage form: " +
  "`<subpackage> <command> <subcommand> …`. Examples:\n" +
  "  genesis tasks list\n" +
  "  memory search \"phrase\"\n" +
  "  web read https://example.com\n" +
  "\n" +
  "Run any command with `--help` to see its flags and options.\n" +
  "\n" +
  "When a subpackage's snapshot shows `Pair with skill(s): <name>`, " +
  "stop and load that skill before invoking the CLI. The skill " +
  "documents the subpackage's data model, command grammar, and any " +
  "one-time setup that the snapshot alone cannot carry.";

export default function (pi: ExtensionAPI) {
  // Captured once at session_start, replayed byte-identical every
  // turn so provider prompt caches hit.
  let snapshot = "";

  pi.on("session_start", async () => {
    try {
      const { stdout } = await execFileAsync("my-extensions", ["info"], {
        timeout: 5_000,
      });
      snapshot = stdout.trim();
    } catch {
      snapshot =
        "my-extensions: NOT INSTALLED — run `bash install.sh` from the repo " +
        "to install. No subpackage commands will work until then.";
    }
  });

  pi.on("before_agent_start", (event) => {
    // Inject as a NAMED SECTION (not a forced systemPrompt). Returning
    // { systemPrompt } makes the prompt opaque for the whole request
    // and discards every other extension's sections (the assistant
    // block vanished on hosts where both extensions run — 14 Oct).
    // Sections are diffed by pi: unchanged content persists no patch
    // and never invalidates the prompt cache.
    // pi wraps non-preamble sections in <name> tags, so no manual wrap.
    if (!snapshot) return;
    event.systemPromptOptions.sections["my_extensions"] =
      FRAMING + "\n\n" + snapshot;
  });
}