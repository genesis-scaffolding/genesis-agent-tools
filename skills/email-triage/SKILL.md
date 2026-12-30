---
name: email-triage
description: >
  Triage unread Gmail in one pass: classify each message, log it to
  the day's handover entry (via the `gac` CLI), mark everything read, optionally create
  Genesis tasks for bills and appointments, and notify via my-ntfy
  when something needs attention. Use when the user asks to triage
  the inbox, process unread mail, or check Gmail. Triggers: "triage
  my inbox", "process my email", "check unread", "do email triage",
  "triage Gmail", "clear my unread".
---

# Email triage

Read every unread Gmail message, classify it, log it to the day's handover entry (`gac handover append`), mark it read, create a Genesis task when the message is actionable (bill, appointment), and notify the user when something needs attention. Nothing else.

The day's handover is the GAC backend's day-anchored log (`gac handover`), not a file. Pair with the `gac` skill.

## Tools you may call

- `gmail list` / `get` / `mark-read` — read inbox, fetch bodies, batch-mark read. Full command docs in the `gmail` skill.
- `genesis tasks list` / `read` / `create`, `genesis projects list` / `read` — find existing entries or create new ones. **Load the `productivity` skill before touching genesis** — it documents the data model and CLI grammar.
- `my-ntfy publish` — send a notification. Optional; the skill still works without it.
- `gmail attach` + `markitdown convert <path>` — only when you need to confirm details inside a PDF attachment (e.g. an invoice total on a forwarded PDF). Never unzip, never open in a browser, never exec.

## Hard rules

These are non-negotiable.

- **No drafting.** You never write reply text. The user doesn't use it. Classify, log, mark-read, optionally task, optionally notify — that's the whole job.
- **One batch mark-read, at the end.** All classified messages go into a single `gmail mark-read --ids ...` call after classification is done. Never interleave `mark-read` with classification.
- **No pagination.** `gmail list --max-results 500` gets every unread message in one call. Don't paginate. If >500 unread exist (rare), note the truncation in the handover and stop — the rest catches up next turn.
- **Receipts are not bills.** A receipt confirms payment already made; it's `[RECEIPT]` with no Genesis action. An invoice asks for payment; it's `[BILL]` with a task. Don't confuse them.
- **Before creating any Genesis task, search first.** `genesis tasks list --search-query "<key term>"` (and `--scheduled-start-*` for appointments). If a matching task exists, don't duplicate — log the existing UID instead.
- **Attachments are rare.** Only download a PDF if the message body alone can't confirm what you need. Don't unzip, don't open HTML/SVG attachments, don't run anything.
- **No email sending.** You have no send capability and shouldn't look for one.

## Workflow

Run these in order, every time.

1. **Pull all unread.**
   ```
   gmail list --max-results 500
   ```
   Extract the `[id=<message_id>]` value from every row. If the result is empty, stop — nothing to triage, don't append to the handover, don't notify.

2. **Read each message.** For every ID, run `gmail get <id>` and parse the `Date:` header (convert to local time, keep the `HH:MM` for the handover).

3. **Classify each message** into exactly one category:
   - `[FYI]` — informational, no action (status updates, notifications about completed actions, service notices).
   - `[NOISE]` — promotional / marketing (sales, discounts, upsells, product newsletters).
   - `[BILL]` — invoice or payment notice with a clear amount + due date. Genesis action likely.
   - `[RECEIPT]` — confirmation of payment already made. No action.
   - `[APPOINTMENT]` — booking, reservation, scheduled event. Genesis action likely.
   - `[ATTENTION]` — work email, relevant reply needed, anything the user should see. No genesis action; logged for visibility and notified.
   - `[SUSPICIOUS]` — phishing red flags, unexpected attachments, sender-domain mismatch. Logged and flagged.

4. **For `[BILL]` and `[APPOINTMENT]`, dedup then create.**
   - **Bills**: `genesis tasks list --search-query "<payee-or-key-term>"`. If no match, write the description body to a file and create the task from it:
     ```bash
     cat > /tmp/bill.md <<'EOF'
     <amount, due date, payee, payment link / BPAY / account / invoice number>
     EOF
     genesis tasks create --title "Pay <payee> - due <DD Month YYYY>" --description-file /tmp/bill.md --hard-deadline <YYYY-MM-DD>
     ```
     Status defaults to `needs-action`. The title carries no amount and no `$`: there is no `--title-file` counterpart, so the title has to be shell-safe on its own. The amount belongs in the description file, where the shell never touches it.
   - **Appointments**: `genesis tasks list --scheduled-start-start <YYYY-MM-DD> --scheduled-start-end <YYYY-MM-DD>` to check same-day entries. If a match exists, log it as an update to the existing task. Otherwise create with `--scheduled-start` set to the event start.
   - If `genesis` is missing or not configured, skip step 4 entirely. The handover still logs the bill/appointment with the intent noted inline (e.g. `[BILL] ... (would create task, genesis unavailable)`).

5. **Mark read, all in one batch.**
   ```
   gmail mark-read --ids <id1> --ids <id2> ...
   ```
   Even suspicious messages get marked read — they're still in the inbox, just flagged in the handover.

6. **Write the handover** with `gac handover append`. One append call per hour-group, each call carrying the whole block verbatim:

   ```bash
   gac handover append "03:00
   [FYI] From: Base44 — Turn your next idea into something playable (Game Jam) (1a0ee2505e2ba312) Promo. No action.
   [NOISE] From: Headphones.com — Grab Huge Savings on Aune Audio (1a0edf2f5340719e) Sales promo, no action needed." --date <today>
   ```

   The day's entry is created automatically if it doesn't exist yet, so there's nothing to mkdir or check first. Multiple agent turns in the same day all append to the same entry. Format each entry as a single line:
   ```
   [CATEGORY] From: <sender> — <subject> (<gmail_id>) <one-line note>
   ```
   For `[BILL]` and `[APPOINTMENT]` append ` (task #<uid> created)` or ` (task #<uid> already exists)` / ` (update to task #<uid>)` so the lineage is visible in one place.

7. **Notify, only if needed.**
   - Send `my-ntfy publish` when at least one message is `[BILL]` (new), `[APPOINTMENT]` (new or update with concrete info), `[ATTENTION]`, or `[SUSPICIOUS]`.
   - Skip for days that contain only `[FYI]` / `[NOISE]` / `[RECEIPT]`.
   - Title: `Inbox triage — <YYYY-MM-DD> <HH:MM>`.
   - Tags: `email,inbox`. Priority `high` if any `[ATTENTION]` or `[SUSPICIOUS]`, else default.
   - Body: a single dense line — counts by category + pointer to the handover. Example: `2 bills (task #142, #143 created), 1 appointment update (task #201), 1 work reply needed. See today's handover (gac handover read).`.
   - If `my-ntfy` is missing or not configured, skip this step silently. The handover already has everything; the user reads it on their next session.

## Idempotency

The day's handover entry is the record of what was processed. Before triaging:

- Read it: `gac handover read --date <today>`. If the day has no entry yet, that's fine — nothing has been triaged today. Any Gmail IDs already logged there have been processed in a previous turn today — skip them in step 2 (don't re-fetch, don't re-classify, don't re-create genesis tasks, don't re-add to the handover).
- It's fine to let `mark-read` mark them read again — the operation is idempotent.

## Handover entry format

Example shape of one appended block:

```
03:00
[FYI] From: Base44 — Turn your next idea into something playable (Game Jam, Sep 28–Oct 8) (1a0ee2505e2ba312) Promo for Gaming Week: office hours, a Live Build Thu Oct 1, then the Game Jam (top 10 win credits, 1st = 500). Open Drop-In Wed Sep 30. No action; invite-only.

[NOISE] From: Headphones.com — Grab Huge Savings on Aune Audio, CrinEar, Audeze and more (1a0edf2f5340719e) Open-box deal newsletter. Sales promo, no reply or action needed.

09:00
[NOISE] From: OXFORD — The White Shirt Edit | Style It Your Way (1a0ef818611a870a) Mens shirts promotional email showcasing white shirt looks and products. Sales promo, no reply or action needed.
10:00
[NOISE] From: BUPA — want more out of your dental Extras? (1a0efb87c629f3ad) Dental extras marketing email. No invoice, payment notice, or action. Sales promo.
[NOISE] From: IFTTT (Chelsea) — 10 automations for people who track everything (1a0efb7f2a5ac90a) Product newsletter / promotional applets. No reply or action needed.
```

- Group entries under the local received hour. One `HH:MM` line per hour, with that hour's entries directly below (no blank line, no per-entry time stamp).
- Each entry is one line, `[CATEGORY]` first, then `From:`, subject, `(gmail_id)`, then a one-line human note.
- For bills/appointments, append ` (task #<uid> created)` or ` (task #<uid> already exists)` / ` (update to task #<uid>)` at the end of the line.
- No header doc, no date stamp at the top, no section dividers — just the entries.
- Multiple agent turns in the same day all append to the same entry. The HH:MM grouping makes the timeline readable.

## When tools aren't available

- `gmail` not configured / refresh token dead: the workflow can't run. Stop and tell the user to run `gmail auth --cwd <workspace>` (paste the exact command, including `--cwd`). If the failure recurs within seven days, say that the OAuth app is still in **Testing** publishing status and must be published; re-authorising alone will not fix the recurrence.
- `genesis` missing / not configured: triage still runs. Bills and appointments are logged with their intent (e.g. `[BILL] ... (would create task, genesis unavailable)`). No task creation.
- `gac` missing / not authenticated: the handover cannot be written. Still mark messages read and report the counts in your reply, but tell the user `gac auth login --host <url>` is needed — the triage record is lost otherwise.
- `my-ntfy` missing / not configured: triage still runs. No notification. The handover is the source of truth.

## Out of scope

This skill is only email triage. It does NOT:
- Draft or send replies.
- Download attachments other than PDFs needed for invoice confirmation.
- Open attachments in a browser or execute them.
- Write memory entries (`gac memory append`) — that's the `gac` skill's job.
- Run morning housekeeping, daily briefing, profile sync, or backlog processing (all separate standing tasks).
- Send email (no capability exists).