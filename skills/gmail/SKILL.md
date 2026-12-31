---
name: gmail
description: >
  Read and manage Gmail messages via OAuth, including downloading
  attachments (PDFs, images, calendar invites) to disk. Use when the
  user wants to check their inbox, list recent emails, read a specific
  message, fetch an attachment without printing it into the chat, or
  mark messages as read. Triggers: "check my email", "what's in my
  inbox", "show me unread emails", "read email from X", "download
  the invoice attached to that email", "mark as read", "Gmail", "my
  mail".
---

# Gmail

Read, list, and mark-as-read Gmail messages and download attachments to disk via the `gmail` CLI. The user must complete `gmail auth` once before any other command works.

All operations use the `gmail.modify` scope. The CLI does **not** support sending, drafts, archive, delete, or label manipulation beyond UNREAD removal.

## Commands

### `gmail auth`
Run the OAuth flow, persist tokens + config. First run needs `--client-id` / `--client-secret` (or `GMAIL_CLIENT_ID` / `GMAIL_CLIENT_SECRET` env vars). Subsequent runs reuse persisted config and take no flags. Call again if any command returns a "re-authorize" error.

After success, the CLI prints a seven-day warning. Google expires refresh tokens issued to an OAuth app in **Testing** publishing status after seven days. If the warning says the token will expire soon, publish the app once (Console path below); re-authorising alone only resets the clock.

`--manual` (headless / remote hosts): the browser can't reach `127.0.0.1` on the machine running the CLI. With `--manual`, the CLI prints the auth URL and waits on stdin. Open the URL in a browser **anywhere**, log in, click Allow — the browser then shows a "can't reach this page" error for the `127.0.0.1` redirect (expected). Copy the **full URL from the address bar** and paste it back at the prompt. The CLI validates it (state + exact redirect match) and finishes the flow.

### `gmail list`
List recent messages. Default filter is `is:unread`; pass `--all` (or an explicit `--query ""`) to list every message regardless of read state.

- `--query <q>` / `-q <q>` — Gmail search syntax (`from:alice subject:invoice newer_than:7d`, `has:attachment`, etc.).
- `--max-results <n>` / `-n <n>` — default 10, max 500.
- `--label-id <id>` — repeatable (`INBOX`, `STARRED`, `UNREAD`).
- `--page-token <tok>` — opaque continuation from a previous page's footer.

Each result line ends with `[id=<message_id>]`. Pass that ID directly to `gmail get`, `gmail attach`, or `gmail mark-read` — **not** the row number.

**Pagination rule.** Stop when a page returns fewer rows than `--max-results`, returns zero rows, or has no `_next page:` footer. The `≈M` count in the footer is Gmail's `resultSizeEstimate` — an estimate that can spike far above the true count, not a goal to paginate to.

### `gmail get <id>`
Fetch one full message — headers, plain-text body, and an `Attachments:` section listing each attachment's filename, mime type, size, and a ready-to-paste `gmail attach` command. HTML-only messages render as best-effort stripped plaintext.

### `gmail attach <id>`
Download attachments from a message to disk. **Bytes are written to `--outdir` (default `<cwd>/.attachments/`) and listed in a manifest; they are never printed into the chat.** Treat the files on disk as authoritative.

- `--outdir <dir>` — default `<cwd>/.attachments/`.
- `--only <substring>` — repeatable, case-insensitive filename match; OR semantics.
- `--max-bytes <N>` — default 25 MB. Attachments larger than this are **skipped, not failed**; the manifest names them so you can decide whether to retry with a larger cap.

Files colliding with an existing name get suffixed ` (1)`, ` (2)`, etc. — never silent overwrite.

For mime types that can execute script (`text/html`, `application/xhtml+xml`, `image/svg+xml`), the manifest appends `⚠ do not open in browser`. Use `markitdown convert <path>` instead — it strips active content.

### `gmail mark-read`
Remove the UNREAD label from one or many messages. Idempotent — messages without UNREAD are silently skipped.

- `--id <id>` — single message; reports prior UNREAD state.
- `--ids <id1> --ids <id2> ...` — up to 1000 IDs in one batch (uses Gmail's `batchModify`; far cheaper than many parallel single calls).

Only the UNREAD label is removed. Messages stay in INBOX.

### `gmail status`
Show token state: `logged in` / `not configured` / `expired`. Use when the user asks whether their auth is working. The offline output also shows the refresh-token issue date, the OAuth client id, and (from day six onward) the seven-day Testing-status warning.

Use `gmail status --probe` to contact Google once and verify that the refresh token is still valid. This is the way to check auth health without spending a Gmail API call. Without `--probe`, status is offline and does not write tokens.

## When auth fails

A dead refresh grant is reported as:

```text
Gmail refresh token is no longer valid (invalid_grant: Token has been expired or revoked.).
Re-authorise now: gmail auth --cwd <workspace>
```

Run the exact command shown by the CLI, including `--cwd`:

```bash
gmail auth --cwd <workspace>
```

On a headless or remote host, use the paste-back variant instead:

```bash
gmail auth --manual --cwd <workspace>
```

Classify the failure before choosing a remedy:

- **`invalid_grant` — re-authorise now.** Run `gmail auth --cwd <workspace>` (or `gmail auth` from any directory — storage walks up to the nearest ancestor holding a config/token file, then to the pi home). If the failure recurs within about seven days of the last authorisation, the OAuth app is still in **Testing** publishing status. Re-authorising alone will not fix the recurrence: publish the app once at **Google Cloud Console → APIs & Services → OAuth consent screen → PUBLISH APP**.
- **`invalid_client` — fix the client, do not just re-authorise.** Re-authorising will not help when the stored client id/secret are wrong or the client was deleted/rotated. Check the OAuth client in the Cloud Console, then run `gmail auth --client-id <id> --client-secret <secret> --cwd <workspace>` (omit `--cwd` to use the implicit walk-up / pi-home resolution).
- **Transient failure / timeout — retry.** The message says the refresh failed after two attempts and looks transient. Just retry the command; re-authorising is neither needed nor helpful.
- **Not configured / no token file — configure it.** Run `gmail auth --cwd <workspace>` (or `gmail auth` from anywhere — it writes to the pi home when no ancestor holds a config/token file) to create the config and tokens.

To check without triggering a Gmail call, run `gmail status --probe --cwd <workspace>` (omit `--cwd` to resolve by walk-up / pi home). A valid grant prints `Refresh token valid`; an invalid one prints the same classified error as a normal command.

## Workflows

### Triage the inbox
1. `gmail list` — see what's unread. Bump `--max-results` if the inbox is long.
2. For each interesting message, `gmail get <id>` on the `[id=...]` value.
3. `gmail mark-read --id <id>` for each handled message.

### Find a specific message
1. `gmail list --query "from:alice subject:contract newer_than:30d"` to locate it.
2. Extract the `[id=...]` and `gmail get <id>`.

### Read an email with attachments
1. `gmail list` → grab the `[id=...]`.
2. `gmail get <id>` — see the `Attachments:` section and the copy-pasteable `gmail attach` command for each file.
3. `gmail attach <id>` (or `gmail attach <id> --only <substring>` for one specific file).
4. PDFs / DOCX / images: `markitdown convert <path>` for structured markdown.
5. Inline text attachments (`.ics` invites, `.txt` notes): read directly from `<cwd>/.attachments/`.

### Clear out the inbox
**Preferred (one batch call):**
1. `gmail list --max-results 100` — collect every `[id=...]` from the page.
2. `gmail mark-read --ids <id1> --ids <id2> --ids <id3> ...`.

**Fallback:** loop `gmail mark-read --id <id>` per message.

## Pitfalls

- **Never paste attachment bytes into chat.** If you find yourself about to print binary content, you've gone off-script; the bytes belong on disk in `<cwd>/.attachments/`.
- **Don't paginate `gmail list` until `≈M`** — see the pagination rule above.
- **`gmail get` returning garbled body** means an HTML-only message; the stripped plaintext is rough. Use the Gmail web UI for those.
- **`gmail attach` returning 0 files** means either no attachments or `--only` excluded everything; re-run without `--only` to see what's available.
- **Any tool returns "Not configured" or a refresh failure** → follow **When auth fails** above; the remedy depends on the OAuth error class, and the exact command includes `--cwd`.
- **For `text/html`, `application/xhtml+xml`, `image/svg+xml` attachments** → `⚠ do not open in browser`; use `markitdown convert`.