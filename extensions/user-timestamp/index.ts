/**
 * User Timestamp Extension
 *
 * Bakes a local-timezone timestamp into every user message at submit
 * time, so the model always has a sense of "now" without guessing and
 * without a time-check tool call.
 *
 * Mechanism: the `input` event. Returning `{ action: "transform", text }`
 * replaces the user text BEFORE it is persisted as a session message
 * entry — the timestamp is part of the stored message, not a
 * per-turn transformation. History is append-only: no past message is
 * ever rewritten, so prompt caching is unaffected.
 *
 * Format: a single leading stamp line, the user's text unchanged below it:
 *   [2026-10-13 (Mon) 21:30 ACDT]
 *   <the user's text, unchanged>
 *
 * Unambiguous to the model, and the message text stays visually intact
 * in the TUI/UI.
 *
 * Deliberate exclusions:
 *   - steering inputs (`event.streamingBehavior === "steer"`) are
 *     passed through untouched — a mid-stream correction should be
 *     pure content, and a stamp around it changes nothing useful.
 *   - messages whose first line is already a stamp (e.g. the user
 *     pasting back a quoted timestamped message from the transcript)
 *     are passed through to avoid double-stamping.
 *   - command input (text starting with "/") is passed through — pi
 *     expands skill/template commands AFTER the input handlers, so a
 *     stamp line would break `/skill:...` and `/template` recognition.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

function formatLocalTime(date: Date): string {
  // "2026-10-13 (Mon) 21:30 ACDT" — local date + short weekday, local
  // hour:minute, local timezone abbreviation (Intl gives the short form,
  // e.g. ACDT; some ICU builds render it as GMT+10:30).
  const pad = (n: number) => String(n).padStart(2, "0");
  const weekday = new Intl.DateTimeFormat("en-US", { weekday: "short" }).format(date);
  const tz =
    new Intl.DateTimeFormat("en-US", { timeZoneName: "short" }).formatToParts(date)
      .find((p) => p.type === "timeZoneName")?.value ?? "";
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} (${weekday}) ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())} ${tz}`.trimEnd();
}

function stampLine(stamp: string): string {
  return `[${stamp}]`;
}

// The weekday part is optional so stamps from before the weekday was
// added (e.g. quoted from old transcripts) still count as stamps.
const STAMP_LINE = /^\[\d{4}-\d{2}-\d{2}( \((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\))? \d{2}:\d{2}( .+)?\]$/;

function isAlreadyStamped(text: string): boolean {
  return STAMP_LINE.test(text.split("\n", 1)[0]);
}

export default function (pi: ExtensionAPI) {
  pi.on("input", (event) => {
    if (event.streamingBehavior === "steer") {
      return { action: "continue" };
    }
    if (isAlreadyStamped(event.text)) {
      return { action: "continue" };
    }
    if (event.text.startsWith("/")) {
      return { action: "continue" };
    }
    const stamp = formatLocalTime(new Date());
    return { action: "transform", text: `${stampLine(stamp)}\n${event.text}` };
  });
}
