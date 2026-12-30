import { test } from "node:test";
import assert from "node:assert/strict";

import {
	composeInboxMessage,
	summarizeEnvelopes,
	PROVENANCE_HEADER,
} from "./inbox.js";

test("composeInboxMessage prefixes the provenance header", () => {
	const out = composeInboxMessage(["Background job s-1 finished: ok."]);
	assert.ok(out.startsWith(PROVENANCE_HEADER));
	assert.ok(out.includes("Background job s-1 finished: ok."));
});

test("composeInboxMessage joins several envelopes", () => {
	const out = composeInboxMessage(["one", "two"]);
	assert.equal(out, `${PROVENANCE_HEADER}\none\n\ntwo`);
});

test("composeInboxMessage with no bodies is just the header", () => {
	assert.equal(composeInboxMessage([]), PROVENANCE_HEADER);
	assert.equal(composeInboxMessage(["  ", ""]), PROVENANCE_HEADER);
});

test("summarizeEnvelopes shows job id and status for job.finished", () => {
	const out = summarizeEnvelopes([
		{ id: "cb-1", type: "job.finished", text: "", jobId: "s-7k2mf", status: "ok" },
	]);
	assert.equal(out, "job s-7k2mf finished: ok");
});

test("summarizeEnvelopes falls back to type and id", () => {
	const out = summarizeEnvelopes([{ id: "cb-2", type: "focus.ended", text: "" }]);
	assert.equal(out, "focus.ended cb-2");
});

test("summarizeEnvelopes with no envelopes", () => {
	assert.equal(summarizeEnvelopes([]), "no envelopes");
});
