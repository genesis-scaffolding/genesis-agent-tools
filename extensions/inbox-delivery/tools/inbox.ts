/**
 * Pure helpers for the inbox delivery extension.
 *
 * No filesystem access here — the I/O lives in `index.ts` so that the
 * message composition and the transcript summary can be unit-tested.
 */

/** One delivered envelope, reduced to what the renderer needs. */
export interface EnvelopeSummary {
	id: string;
	type: string;
	text: string;
	jobId?: string;
	status?: string;
}

/**
 * The provenance header.  The custom message arrives on the wire as a
 * user-role message (pi maps custom messages inside the provider
 * conversion layer), so the content states its provenance explicitly.
 */
export const PROVENANCE_HEADER =
	"[SYSTEM EVENT — delivered by the inbox; this is not a message typed by the user]";

/**
 * Compose the body of one delivery message: the provenance header
 * followed by the writer's text for every envelope of this cycle.
 */
export function composeInboxMessage(texts: string[]): string {
	const bodies = texts.map((text) => (text ?? "").trim()).filter((text) => text.length > 0);
	if (bodies.length === 0) return PROVENANCE_HEADER;
	return `${PROVENANCE_HEADER}\n${bodies.join("\n\n")}`;
}

/**
 * A one-line summary of a batch of envelopes, for the transcript line.
 * `job.finished` envelopes show the job id and its status; anything else
 * shows its type.
 */
export function summarizeEnvelopes(envelopes: EnvelopeSummary[]): string {
	if (envelopes.length === 0) return "no envelopes";
	const parts = envelopes.map((envelope) => {
		if (envelope.type === "job.finished") {
			const job = envelope.jobId ?? envelope.id;
			const status = envelope.status ? `: ${envelope.status}` : "";
			return `job ${job} finished${status}`;
		}
		return `${envelope.type} ${envelope.id}`;
	});
	return parts.join(", ");
}
