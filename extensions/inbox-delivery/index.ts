/**
 * Inbox delivery — the receiving half of the subagent callback channel.
 *
 * A local process that knows this session's id can drop a small JSON
 * envelope into this session's inbox:
 *
 *   ~/.pi/agent/inbox/<session-id>/pending/<cb-id>.json
 *
 * The first writer is the subagent watcher (a background job's
 * `job.finished` envelope).  The channel is generic: any local writer is
 * welcome.
 *
 * This extension is the *only* consumer of its own session's inbox, and
 * it never touches another session's directory.  That is what makes two
 * live sessions safe: one callback has exactly one consumer, so one
 * callback produces exactly one LLM request, never two.
 *
 * Two paths:
 *
 * - **Cold path** (a host that starts a fresh pi process per prompt):
 *   at `session_start` the pending directory is swept once; every
 *   envelope is claimed and queued with `deliverAs: "nextTurn"` (no
 *   `triggerTurn`), so it rides along with the first real prompt.  The
 *   agent never starts work autonomously at startup.
 *
 * - **Live path** (a process that stays alive between turns — TUI,
 *   pi-web): a 15 s poll claims pending envelopes and delivers **one**
 *   combined message per cycle with `triggerTurn: true` (which starts a
 *   turn when the session is idle) and `deliverAs: "followUp"` (which is
 *   pi's native queue when the session is busy).
 *
 * Claiming is an atomic rename from `pending/` to `delivered/`: exactly
 * one consumer ever wins, so a callback is delivered exactly once.
 *
 * Everything the extension receives is wrapped with a provenance header,
 * so the model can never mistake a callback for something the user
 * typed.
 */

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Box, Text } from "@earendil-works/pi-tui";
import { mkdirSync, readdirSync, readFileSync, renameSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

import { composeInboxMessage, summarizeEnvelopes, type EnvelopeSummary } from "./tools/inbox.js";

/** The custom-message type used for delivered inbox envelopes. */
const CUSTOM_TYPE = "agent-inbox";

/** How often the live path looks for new envelopes. */
const POLL_INTERVAL_MS = 15_000;

/** The inbox root — mirrors the Python side (`~/.pi/agent/inbox`). */
function inboxRoot(): string {
	return join(homedir(), ".pi", "agent", "inbox");
}

function sessionInbox(sessionId: string): { pending: string; delivered: string } {
	const base = join(inboxRoot(), sessionId);
	return { pending: join(base, "pending"), delivered: join(base, "delivered") };
}

/**
 * Claim every pending envelope of this session.
 *
 * The claim is the rename `pending/<id>.json` → `delivered/<id>.json`:
 * atomic, so exactly one consumer wins.  Returns the claimed file names.
 */
function claimPending(sessionId: string): string[] {
	const { pending, delivered } = sessionInbox(sessionId);

	let names: string[];
	try {
		names = readdirSync(pending);
	} catch {
		// No inbox yet (no dispatch ever happened) — nothing to do.
		return [];
	}

	const claimed: string[] = [];
	for (const name of names) {
		if (!name.endsWith(".json")) continue;
		try {
			mkdirSync(delivered, { recursive: true, mode: 0o700 });
		} catch {
			// Cannot create the delivered dir — skip this envelope.
			continue;
		}
		try {
			renameSync(join(pending, name), join(delivered, name));
			claimed.push(name);
		} catch {
			// Lost the claim race, or the file vanished: skip it.
		}
	}
	return claimed;
}

/** Read a claimed envelope back off disk. */
function readEnvelope(sessionId: string, name: string): EnvelopeSummary | undefined {
	const { delivered } = sessionInbox(sessionId);
	let raw: string;
	try {
		raw = readFileSync(join(delivered, name), "utf8");
	} catch {
		return undefined;
	}
	try {
		const parsed = JSON.parse(raw) as {
			id?: string;
			type?: string;
			text?: string;
			payload?: Record<string, unknown>;
		};
		const payload = parsed.payload ?? {};
		return {
			id: parsed.id ?? name.replace(/\.json$/, ""),
			type: parsed.type ?? "message",
			text: parsed.text ?? "",
			jobId: typeof payload.job_id === "string" ? payload.job_id : undefined,
			status: typeof payload.status === "string" ? payload.status : undefined,
		};
	} catch {
		return {
			id: name.replace(/\.json$/, ""),
			type: "message",
			text: "(unreadable envelope)",
		};
	}
}

/** Claim, read, and deliver everything pending for this session. */
function deliverPending(
	pi: ExtensionAPI,
	sessionId: string,
	mode: "cold" | "live",
): number {
	const claimed = claimPending(sessionId);
	if (claimed.length === 0) return 0;

	const envelopes: EnvelopeSummary[] = [];
	for (const name of claimed) {
		const envelope = readEnvelope(sessionId, name);
		if (envelope) envelopes.push(envelope);
	}
	if (envelopes.length === 0) return 0;

	const message = {
		customType: CUSTOM_TYPE,
		content: composeInboxMessage(envelopes.map((e) => e.text)),
		display: true,
		details: { envelopes },
	};

	if (mode === "cold") {
		// No triggerTurn: the message rides on the first real prompt.
		pi.sendMessage(message, { deliverAs: "nextTurn" });
	} else {
		// triggerTurn starts a turn when idle; followUp queues it when busy.
		pi.sendMessage(message, { triggerTurn: true, deliverAs: "followUp" });
	}
	return envelopes.length;
}

export default function (pi: ExtensionAPI) {
	let timer: ReturnType<typeof setInterval> | undefined;

	pi.on("session_start", (_event, ctx) => {
		const sessionId = ctx.sessionManager.getSessionId();

		// Cold path first: whatever arrived while the process was down
		// rides on the next prompt.
		deliverPending(pi, sessionId, "cold");

		if (timer) clearInterval(timer);
		timer = setInterval(() => {
			try {
				deliverPending(pi, sessionId, "live");
			} catch {
				// A delivery failure must never take the session down.
			}
		}, POLL_INTERVAL_MS);
		// Do not keep the process alive on our account.
		if (typeof timer.unref === "function") timer.unref();
	});

	pi.on("session_shutdown", () => {
		if (timer) {
			clearInterval(timer);
			timer = undefined;
		}
	});

	// The transcript line for a delivered envelope (a custom *message*
	// entry — custom messages are what reach the model).
	pi.registerMessageRenderer(CUSTOM_TYPE, (message, { expanded, outputPad }, theme) => {
		const envelopes = (message.details as { envelopes?: EnvelopeSummary[] } | undefined)?.envelopes ?? [];
		const summary = summarizeEnvelopes(envelopes);
		const box = new Box(outputPad, 1, (text) => theme.bg("customMessageBg", text));
		box.addChild(new Text(theme.fg("accent", "[inbox] ") + theme.fg("text", summary), 0, 0));
		if (expanded) {
			const body = message.content;
			const text = typeof body === "string" ? body : JSON.stringify(body);
			box.addChild(new Text(theme.fg("dim", text), 0, 0));
		}
		return box;
	});

	// The transcript line for a custom *entry* of the same type.
	pi.registerEntryRenderer(CUSTOM_TYPE, (entry, { expanded }, theme) => {
		const envelopes = (entry.data as { envelopes?: EnvelopeSummary[] } | undefined)?.envelopes ?? [];
		const box = new Box(1, 1, (text) => theme.bg("customMessageBg", text));
		box.addChild(new Text(theme.fg("accent", "[inbox] ") + theme.fg("text", summarizeEnvelopes(envelopes)), 0, 0));
		if (expanded) {
			const text = envelopes.map((e) => e.text).filter(Boolean).join("\n\n");
			box.addChild(new Text(theme.fg("dim", text), 0, 0));
		}
		return box;
	});
}
