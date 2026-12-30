/**
 * Memory journal loading for the assistant extension.
 *
 * Reads YESTERDAY's entry (at most one day) from the GAC backend and
 * returns a ready-to-render block. Today is intentionally never loaded —
 * the agent reads today's notes on demand via the `gac` CLI (bash tool).
 * Older history is reachable the same way (`gac memory read` /
 * `gac memory search`).
 *
 * Precedence is unchanged from the old markdown-file loader: the
 * synthesis entry wins over the raw entry. The markdown files under
 * `.pi/memory/` are no longer read by the extension (they stay on disk
 * for the standalone `memory` CLI and the compaction schedule).
 *
 * The CLI runner is injected (`opts.run`) so the loader is unit-testable
 * without a live backend — see CLAUDE.md, "Mock via dependency
 * injection".
 *
 * This extension is INJECTION ONLY — no tools. All memory actions live
 * in the `gac` CLI.
 */

import { makeGacRunner, parseGacEntry, readGacHost, type GacRunner } from "./gac.js";

export interface MemoryDay {
  date: string;   // YYYY-MM-DD
  kind: "synthesis" | "raw";
  content: string; // trimmed content, never empty
}

export interface MemoryBlock {
  dir: string;    // the GAC host this block was read from
  scope: "project" | "global";  // vestigial: GAC has one store per user
  day: MemoryDay | null; // yesterday's entry; null when there is none
  unavailable?: boolean;  // true when the GAC system could not be reached
}

/** Local-time YYYY-MM-DD for a Date (no UTC conversion — local calendar day is the unit). */
export function localDateStr(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

/** Subtract whole days from a local YYYY-MM-DD string. */
export function subtractDays(dateStr: string, days: number): string {
  // Parse as local (not UTC): split manually so "2026-07-02" is a local date.
  const [y, m, d] = dateStr.split("-").map(Number);
  const dt = new Date(y, m - 1, d - days);
  return localDateStr(dt);
}

/**
 * Load yesterday's memory entry for the system-prompt block.
 *
 * Synthesis wins over raw, exactly like the old `.summary.md` beat `.md`
 * rule. A missing day (the CLI exits 1) yields `day: null` so the
 * renderer can surface a "no memory from yesterday" mention. Never throws.
 */
export function loadMemoryBlock(
  cwd: string,
  opts: { today?: string; run?: GacRunner; host?: string } = {},
): MemoryBlock {
  const run = opts.run ?? makeGacRunner(cwd);
  const today = opts.today ?? localDateStr(new Date());
  const yesterday = subtractDays(today, 1);
  const host = opts.host ?? readGacHost(cwd) ?? "(unknown gac host)";

  const synthesis = parseGacEntry(run(["synthesis", "read", "--date", yesterday, "--json"]));
  if (synthesis !== null) {
    return {
      dir: host,
      scope: "project",
      day: { date: yesterday, kind: "synthesis", content: synthesis },
    };
  }

  const raw = parseGacEntry(run(["memory", "read", "--date", yesterday, "--json"]));
  if (raw !== null) {
    return {
      dir: host,
      scope: "project",
      day: { date: yesterday, kind: "raw", content: raw },
    };
  }

  return { dir: host, scope: "project", day: null };
}
