/**
 * GAC (Genesis Agent Context) backend access for the assistant extension.
 *
 * The GAC CLI (`gac`, on PATH) is the only supported door to the backend:
 * it owns token refresh, the `/profile` vs `/profile/protocol` document
 * layout, and the JSON shapes. The extension shells out to it exactly the
 * way it shells out to the `genesis` CLI — synchronously, once, at
 * session_start.
 *
 * Three documents / feeds are consumed:
 *   - persona:   `gac persona read --json`   → { target: "profile", path, content }
 *   - protocol:  `gac protocol read --json`  → { target: "protocol", path, content }
 *   - memory:    `gac synthesis read --date <yesterday> --json` with
 *                `gac memory read --date <yesterday> --json` as fallback
 *                → { uid, type, date, content, ... }
 *
 * No reachability probe. The CLIs cache what they fetched under
 * `<cwd>/.pi/{gac,genesis}-cache/` for 24 hours, so a warm read here
 * costs zero network and its output cannot flip because of a blip —
 * which is exactly what used to invalidate the LLM prefix cache. A read
 * that still fails (cold cache, expired TTL, backend genuinely down) is
 * indistinguishable from "document not written yet": both exit 1, both
 * render as missing content. The extension has no opinion about which
 * one it was, and must not grow one.
 *
 * Failure shape: every fetch returns `null` on any failure (missing CLI,
 * non-zero exit, timeout, malformed JSON). The caller decides what that
 * means; stdout parsing is the only signal.
 */

import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

/**
 * A runner for `gac` subcommands. Returns stdout, or null when the
 * command could not be run or failed. Injected into loaders so unit
 * tests can stub the CLI without touching the network.
 */
export type GacRunner = (args: string[]) => string | null;

/**
 * Run a `gac` subcommand synchronously and return stdout. Returns null if
 * the CLI is missing, exits non-zero, or times out.
 *
 * Why execFileSync: session_start runs once at startup; blocking it for
 * ~0.1 s per call is acceptable. It also surfaces non-zero exits as
 * thrown ExecException, so "document missing" and "not authenticated" are
 * handled the same way as "CLI not installed" — exactly like the genesis
 * path. stderr is piped and discarded, so the CLI's Rich traceback (it
 * prints one when the backend is down) never leaks into the session.
 */
export function tryGac(args: string[], cwd: string): string | null {
  try {
    const stdout = execFileSync("gac", args, {
      cwd,
      encoding: "utf-8",
      timeout: 10_000,
      stdio: ["ignore", "pipe", "pipe"],
    });
    return stdout;
  } catch {
    return null;
  }
}

/**
 * Probe whether the `gac` CLI is installed. Cheap and network-free:
 * `command -v gac` in a shell. Returns true iff a path was printed.
 */
export function isGacCliInstalled(): boolean {
  try {
    const out = execFileSync("sh", ["-c", "command -v gac"], {
      encoding: "utf-8",
      timeout: 5_000,
      stdio: ["ignore", "pipe", "ignore"],
    });
    return out.trim().length > 0;
  } catch {
    return false;
  }
}

/**
 * Read the GAC host from the token file, if present. Used as a hint in
 * the system prompt so the user knows which server their persona,
 * protocol, and memory come from. Returns null when the token file is
 * missing, malformed, or carries no usable host. Never throws.
 *
 * ``api_host`` supersedes the legacy ``host`` key, mirroring the gac
 * CLI's own StoredTokens tolerance (the two-host config migration
 * renamed the field; a file written before it has only ``host``).
 */
export function readGacHost(cwd: string): string | null {
  return readHostFromTokens(join(cwd, ".pi", "gac-tokens.json"));
}

/**
 * Shared token-file host reader. Extracted so the gac and genesis
 * readers stay identical in behaviour (api_host first, legacy host
 * second) and the parsing is unit-testable without a real login.
 */
export function readHostFromTokens(tokensPath: string): string | null {
  if (!existsSync(tokensPath)) return null;
  try {
    const raw = readFileSync(tokensPath, "utf-8");
    const parsed = JSON.parse(raw) as { api_host?: unknown; host?: unknown };
    const apiHost =
      typeof parsed.api_host === "string" && parsed.api_host.length > 0
        ? parsed.api_host
        : null;
    if (apiHost) return apiHost;
    const legacy =
      typeof parsed.host === "string" && parsed.host.length > 0
        ? parsed.host
        : null;
    return legacy;
  } catch {
    return null;
  }
}

/**
 * Extract the `content` field from a `gac <group> read --json` stdout.
 *
 * The GAC document shape is `{ target, path, content }`. The target
 * string is pinned per group: `gac persona read` returns "profile",
 * `gac protocol read` returns "protocol".
 *
 * Returns null on malformed JSON, on a target mismatch, or when the
 * content field is not a string. A missing document on the server is
 * surfaced by the CLI as a non-zero exit (so the caller sees a null
 * stdout), never as a JSON payload.
 */
export function parseGacReadOutput(stdout: string | null, target: string): string | null {
  if (stdout === null) return null;
  try {
    const parsed = JSON.parse(stdout) as { target?: unknown; content?: unknown };
    if (parsed.target === target && typeof parsed.content === "string") {
      const content = parsed.content.trim();
      return content.length > 0 ? content : null;
    }
    return null;
  } catch {
    return null;
  }
}

/**
 * Extract the `content` field from a `gac memory|synthesis read --json`
 * stdout. The journal-entry shape is `{ uid, type, date, content, ... }`.
 *
 * Returns null on malformed JSON, on a missing/blank content field, or
 * when the CLI failed (missing day entry → exit 1 → null stdout).
 */
export function parseGacEntry(stdout: string | null): string | null {
  if (stdout === null) return null;
  try {
    const parsed = JSON.parse(stdout) as { content?: unknown };
    if (typeof parsed.content === "string") {
      const content = parsed.content.trim();
      return content.length > 0 ? content : null;
    }
    return null;
  } catch {
    return null;
  }
}

/** Build a runner bound to a working directory (the token file is per-cwd). */
export function makeGacRunner(cwd: string): GacRunner {
  return (args: string[]) => tryGac(args, cwd);
}

/**
 * Two states for the GAC-backed blocks (persona, protocol, memory):
 *  - "unavailable": the `gac` CLI is not installed. The persona block
 *    renders the NO_GAC_SYSTEM message and the protocol block is omitted.
 *  - "available": the CLI is on PATH.
 *    - personaContent: the persona document, or null when it could not
 *      be read (not written yet, or the backend is down — the extension
 *      no longer tells those apart).
 *    - protocolContent: the protocol document, or null when missing.
 */
export interface GacAvailable {
  state: "available";
  host: string;
  personaContent: string | null;
  protocolContent: string | null;
}

export interface GacUnavailable {
  state: "unavailable";
}

export type GacState = GacAvailable | GacUnavailable;

/** Injection seam for tests — see `makeGacRunner`. */
export interface ProbeGacOptions {
  /** CLI invocation seam. Defaults to a real `gac` in `cwd`. */
  run?: GacRunner;
  /** Whether the `gac` binary is on PATH. Defaults to probing for it. */
  cliInstalled?: boolean;
  /** Backend host for the hint line. Defaults to reading the token file. */
  host?: string;
}

/**
 * Load the persona and protocol documents through the `gac` CLI.
 *
 * Two reads, no probe in front of them. The CLI caches what it fetched,
 * so this is normally two cache hits; when the cache is cold and the
 * backend is down, both reads exit 1 and the caller sees null content —
 * the same shape as "the document doesn't exist yet".
 */
export function probeGac(cwd: string, opts: ProbeGacOptions = {}): GacState {
  const installed = opts.cliInstalled ?? isGacCliInstalled();
  if (!installed) return { state: "unavailable" };

  const run = opts.run ?? makeGacRunner(cwd);
  const host = opts.host ?? readGacHost(cwd) ?? "(unknown gac host)";

  return {
    state: "available",
    host,
    personaContent: parseGacReadOutput(run(["persona", "read", "--json"]), "profile"),
    protocolContent: parseGacReadOutput(run(["protocol", "read", "--json"]), "protocol"),
  };
}
