# Plan: the `web` CLI and the web-fetch skill

Status: proposed, 4 Nov 2026. Source of the trigger: the Charlton Gunn dossier run, its
post-mortem (/tmp/dossier-charlton-gunn-improvements.md), and two verification agents
(/tmp/web-cli-verification.md, /tmp/web-skill-review.md). Coordinator verified the disputed
facts by running the CLI directly (section 4).

## 1. What we know

The CLI is sound for its documented job. The dossier run failed for four reasons, in cost
order:

1. The search tool was trusted without verification. Empty results (exit 1, "Search failed"),
   junk results (exit 0 with hallucinated coinstats pages), and malformed-item aborts all
   happened; none was treated as a tool failure. The fee page that held the money answer was
   one `--backend bing --region au-en` away.
2. The crawl4ai config is cwd-scoped, and the run's cwd (/tmp) had none. The server was
   healthy the whole time; every read silently used the ddgs extractor, roughly 10x thinner
   (157 vs 1337 bytes on example.com), with no warning in the output.
3. The site was read by nav links, not its sitemap: 25 of 53 pages, missing the fee page and
   four interstate area pages.
4. The skill teaches mechanics, not procedures: no retry ladder, no pre-flight config check,
   no site enumeration, no blocked-page ladder, and its own fallback warning does not print
   in exactly the no-config case.

## 2. CLI defects (verified by the agent, code locations confirmed)

| # | Defect | File | Size |
|---|--------|------|------|
| D1 | `web fetch --output` writes the body to the file AND echoes it to stdout; a 244 KB page lands in the agent's context | web/cli.py (fetch_cmd) | ~5 lines |
| D2 | crawl4ai HTTP 200 with empty markdown is a hard error with no ddgs fallback; also breaks `--format llm` on the local server | web/extract.py (exception list) | ~10 lines |
| D3 | `web fetch` refuses XML and other textual types, so sitemaps are unreachable via the sanctioned path; the error suggests markitdown, wrong advice | web/fetch.py (is_html_content_type) + cli.py error text | ~15 lines |
| D4 | No `web config set --global`; the global slot (~/.config/my-extensions/web.json) is read but unwritable by the CLI. This is the root of the silent-ddgs failure. | web/cli.py + web/config.py | ~15 lines |
| D5 | No stderr notice when the ddgs extractor is used because no config exists | web/cli.py (read_cmd) | ~3 lines |
| D6 | "Search failed: No results found." presents a tooling failure in the same shape as a fact about the subject; the two failure shapes are conflated | web/search.py | ~10 lines |
| D7 | One malformed search item ("result without a URL") aborts the entire result set | web/search.py | ~5 lines |
| D8 | `has_more` is computed as shown == max_results, so a full page always claims has_more=yes | web/search.py | ~3 lines |
| D9 | Default search region us-en for an Adelaide user; either change the default or make it a persisted preference | web/cli.py (search_cmd) or config | 2 lines |

All nine are small; D1+D5+D6+D7 in one pass, D2+D3+D4+D8+D9 in a second.

## 3. Skill changes (source: skills/web-fetch/SKILL.md in this repo; installed copy is
byte-identical, refresh with the normal install path)

Keep the voice. Net ~255 lines, roughly a third of the body procedural instead of
mechanical.

**Add:**
- "Before you start" (replaces Setup): config is cwd-scoped; run `web config show` in the
  working directory; "(no crawl4ai config)" is a blocker for a research run, not a status
  line; what a healthy config prints; the global escape hatch (once D4 lands:
  `web config set --global`).
- "When a search returns nothing" (or returns junk): zero-result exit 0 and exit-1 failures
  are tool states until retried; the ladder is region for the subject's country, then
  bing, yahoo, mojeek, then rephrasing; a query becomes a claim about the subject only after
  two regions x two backends; "result without a URL" means switch backend.
- "Read a site, not a page": fetch sitemap.xml first, read every URL, keep a covered-URL
  list; nav reading systematically misses the SEO pages that carry pricing and scale;
  fallback is robots.txt then site: search.
- "Blocked, paywalled, or stubbed pages": the ladder is confirm extractor, screenshot
  (then READ THE PNG), `web fetch --output` and mine og:description / meta description /
  JSON-LD articleBody, the subject's own posts, snippets marked unverified. Paywalls and
  rate limits stay closed; say so, don't guess.
- The backend list in the search section (auto, all, bing, brave, duckduckgo, google,
  mojeek, yahoo, yandex, wikipedia, comma-separated) and the region note.
- Screenshot trigger: "extraction empty or a stub, page clearly has content: screenshot and
  read the image."

**Cut (~90 lines):** the size-limit/spill mechanics down to three facts (the notice goes to
stderr, the path is in it, grep the file instead of re-extracting); the sanitizer
enumeration down to one sentence.

**Fix:** the fallback sentence is wrong as written (401/403/422 and empty-markdown 200 are
hard errors, not fallbacks); the `--output` claim needs the stdout echo (until D1 lands);
the setup command uses an env var that is not set in a fresh shell; the audit log
(.pi/web.log) is where the extractor for every read is already recorded.

## 4. Coordinator's own verification (disputed facts settled)

- Empty search: `web search "<nonsense>"` on the default backend returns **exit 0 with ten
  junk results** (a coinstats page literally generated for the nonsense token). A real query
  on a thin backend (brave, us-en) returns **exit 1, "Search failed: No results found."**
  Both agents' accounts were each half right; the third shape (junk on success) is new and
  the worst one.
- The fee query reproduces exactly as the post-mortem claims: default auto/us-en finds the
  site and /partners; bing/au-en puts /airbnb-management first.
- crawl4ai server: up, healthy, v0.9.2, port 11235, token stable since 9 Sep. Config exists
  at /home/gentran/Documents/.pi/web-config.json and resolves "server reachable" from that
  cwd; /tmp has none. The linkage is correct; the scoping is the bug.
- `web read` on the AFR page with config yields the lede only (paywall, as expected);
  `web fetch --output` recovers og:description and the body echoes 244 KB to stdout (D1
  confirmed by measurement).
- `web screenshot` on the Airbnb listing renders the full page as a readable PNG (26 KB).

## 5. What we do NOT do

- R13 (authenticated crawl4ai for LinkedIn profiles): not feasible with this CLI (no cookie
  jar, no login flow, fixed User-Agent), requires a standing ToS-risky setup, and search
  snippets plus post permalinks (verified readable) already carry most of the value. Skip.
- R14 (News Corp/AFR subscription): ~AUD 30-50/month for re-confirmation of what metadata
  mining and the subject's own posts already recover. Skip; revisit if the business lane
  makes AU press a regular input.
- R11 (CBS SA licence register): needs form submission, outside this CLI's surface. Note it
  in the research procedure as "manual or a browser tool", don't build it.
- R12 (Airbnb listing enumeration): only if property count becomes decision-load-bearing;
  screenshot + visual count is the cheapest path, no build.

## 6. Sequencing

1. **Config now, no code:** `web config set --server http://localhost:11235 --api-key <token>`
   in the workspaces that run research (or export WEB_CRAWL_SERVER + WEB_CRAWL_API_KEY in the
   shell profile, verified working). This alone would have prevented the worst of the run.
2. **CLI pass one (D1, D5, D6, D7, D8):** ~35 lines, one PR, standard QA.
3. **CLI pass two (D2, D3, D4, D9):** ~40 lines, one PR; D4 unblocks the skill's global
   setup text.
4. **Skill rewrite:** one pass, per section 3, after pass two so the documented behaviour
   matches the shipped one. Refresh the installed copy.
5. **Dossier correction (separate, small):** the fee page and the four interstate partner
   pages change the lead assessment (bigger scale, five-city playbook). Resume the dossier
   agent or read the two pages directly and amend the dossier and the contact note.

Items 2-4 are SE-pipeline candidates (this repo is an SE project) if Gen wants them tracked
that way; they are also small enough for a direct session.

## 7. Success test

Re-run the dossier query set after the changes: the fee query finds /airbnb-management on the
first attempt from a clean cwd; `web read` from /tmp uses crawl4ai (global config); an
intentional empty search produces a stderr line that says the tool failed, not that the
subject is unfindable; the skill's pre-flight and ladder sections name every command an agent
needs without reading the CLI source.
