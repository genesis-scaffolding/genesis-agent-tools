---
name: arxiv
description: >
  Search, fetch, and download PDFs from arXiv. Use when the user wants to
  find papers on a topic, look up metadata for a known arXiv ID, or pull
  PDFs for papers they already have IDs for. Triggers: "find papers on X",
  "search arxiv", "arxiv fetch <id>", "download arxiv PDF", "arxiv
  abstract for <id>", "what's new in <category>". Do NOT use for general
  web search or non-arXiv academic sources.
---

# arXiv

Search and download papers from arXiv via the `arxiv` CLI subpackage (installed through `uv tool install -e .` from the repo root).

## Tool Overview

| Tool | Purpose | Use When |
|------|---------|----------|
| `arxiv search QUERY` | Search by topic, author, category, or date | Finding papers you don't already have IDs for |
| `arxiv fetch IDS` | Get metadata (title, abstract, authors, categories) for known IDs | You already have the arXiv ID(s) |
| `arxiv download-pdf IDS` | Download actual PDF files | You need the PDFs on disk |

All three commands accept `--json` for machine-readable output.

## Setup (one-time)

The arxiv subpackage ships via the my-extensions Python package:

```bash
uv tool install -e .   # from the repo root
```

The repo's `install.sh` runs this automatically. No additional dependencies (no API keys, no browser, no Playwright).

## When to Use Which Command

The three commands have **disjoint parameters by design**. This prevents a silent correctness bug in the arXiv API where passing both `search_query` and `id_list` causes the search query to *filter* the ID list, returning zero results when the user meant to look up specific papers.

```
arxiv search QUERY       # takes ONLY a query
arxiv fetch IDS          # takes ONLY IDs (comma-separated)
arxiv download-pdf IDS   # takes ONLY IDs (comma-separated)
```

**Decision rule:**
- Have arXiv IDs already (from a citation, a URL, prior search)? → `fetch` or `download-pdf`
- Need to find the IDs first? → `search`, then `fetch` or `download-pdf` with the IDs from the search results

## Query Syntax (Lucene-style)

The `search` command accepts a free-text query using arXiv's Lucene-style field syntax:

### Field prefixes

| Prefix | Field | Example |
|--------|-------|---------|
| `au:` | Author name (lastname_f or lastname_firstname) | `au:hinton`, `au:del_maestro` |
| `ti:` | Title | `ti:dropout`, `ti:"sparse networks"` |
| `abs:` | Abstract | `abs:transformer`, `abs:"attention mechanism"` |
| `cat:` | Category | `cat:cs.LG`, `cat:physics.hep-ex` |
| `co:` | Comments field | `co:"to appear in NeurIPS"` |
| `jr:` | Journal reference | `jr:"Nature Machine Intelligence"` |
| `all:` | Any field (default if no prefix) | `all:graphene` |
| `id:` | Specific arXiv ID | `id:2401.01234` |

### Boolean operators

- `AND` — both terms must match (uppercase, required)
- `OR` — either term may match (uppercase, required)
- `ANDNOT` — exclude the right side (no NOT keyword in arXiv's grammar)

```
au:hinton AND ti:dropout
au:del_maestro OR au:werner
abs:transformer ANDNOT cat:cs.CV
```

### Phrases

Wrap multi-word phrases in double quotes:

```
abs:"language model"
ti:"sparse mixture of experts"
```

### Grouping

Parentheses for precedence:

```
(au:hinton OR au:lecun) AND ti:neural
```

### Author name format

arXiv indexes authors as `lastname_f` or `lastname_firstname`, joined with underscores (not spaces). If the user gives you a normal name like "Geoffrey Hinton", convert to `au:hinton_g` or `au:hinton_geoffrey`. For hyphenated names use a single underscore: `au:del_maestro`.

### Date ranges

`submittedDate` for first-submission date (immutable across versions), `lastUpdatedDate` for the most-recent upload:

```
au:hinton AND submittedDate:[202301010600 TO 202401010600]
submittedDate:[20240101 TO 20251231]
```

Format: `YYYYMMDDHHMM` (4-digit year, 2-digit month/day/hour/minute, UTC). Hours are in `HHMM` form (`0600` = 6am UTC). Brackets are inclusive; braces `{}` are exclusive.

### Spaces in queries

The CLI passes the query verbatim into the URL — use `+` for spaces between operators and terms, NOT URL-percent-encoding (`%20`):

```
au:hinton+AND+ti:dropout          # correct
au:hinton%20AND%20ti:dropout       # wrong — treats %20 as literal
```

Inside phrases (double quotes), use literal spaces:

```
abs:"neural network"+AND+cat:cs.LG
```

### Categories

Common categories you'll need:

| Prefix | Meaning |
|--------|---------|
| `cs.LG` | Machine Learning |
| `cs.CL` | Computation and Language (NLP) |
| `cs.CV` | Computer Vision |
| `cs.AI` | Artificial Intelligence |
| `cs.RO` | Robotics |
| `stat.ML` | Statistics — Machine Learning |
| `physics.hep-ex` | High Energy Physics — Experiment |
| `math.OC` | Optimization and Control |

Full taxonomy: https://arxiv.org/category_taxonomy

You can combine multiple categories with `OR`:

```
(cat:cs.LG OR cat:cs.CL) AND abs:transformer
```

## ID Format

arXiv IDs come in two shapes:

- **New style (April 2007+):** `YYMM.NNNNN[vN]` — e.g. `2401.01234`, `2401.01234v2`
- **Old style (pre-2007):** `archive/YYMMNNN[vN]` — e.g. `hep-ex/0307015`, `cond-mat/0207270v1`

The `vN` suffix picks a specific version. Omit it for the latest. Always include the version suffix when reproducibility matters (e.g. when citing).

## Pagination

`search` and `fetch` both take a `--start N` integer offset (0-based). To page through results:

```
arxiv search 'au:hinton+AND+ti:dropout' --max-results 20 --start 0
arxiv search 'au:hinton+AND+ti:dropout' --max-results 20 --start 20
arxiv search 'au:hinton+AND+ti:dropout' --max-results 20 --start 40
```

Hard cap: 2000 results per call. arXiv's own API caps at 30,000 total.

## Sort

- Default: `relevance` (best match first)
- `--sort-by submittedDate --sort-order descending` — most recent first
- `--sort-by lastUpdatedDate` — fresh versions (good for catching v2s of known papers)

`relevance` is almost always what you want for topical search. Use `submittedDate` only when the user explicitly asks for "recent" or "new" papers.

## Downloading PDFs

```
arxiv download-pdf 2401.01234,2402.56789v1 --output-dir ./papers/
```

- Up to 50 IDs per call (split into batches if you have more)
- Files are named `<id_with_underscores>.pdf` (e.g. `hep-ex_0307015v1.pdf`)
- Existing files are skipped by default; pass `--overwrite` to re-download
- Default output dir: `./arxiv-pdfs/` (relative to cwd)

## Politeness

The CLI enforces a 3-second wait between requests to arXiv's servers (their published guideline for polite clients). This throttle is shared across `search`, `fetch`, and `download-pdf` — a `search` immediately followed by a `fetch` for the top hit will wait at least 3 seconds between them.

Do **not** bypass this unless you're testing against a local mirror. The environment variable `ARXIV_NO_POLITE=1` (or `--polite-delay-ms 0`) disables it; in normal use just let the throttle run.

## Common Patterns

### Find recent papers on a topic

```
arxiv search 'abs:"diffusion model"+AND+cat:cs.LG' --max-results 15 --sort-by submittedDate
```

### Papers by author in a date window

```
arxiv search 'au:lecun+AND+submittedDate:[20230101+TO+20251231]' --max-results 30
```

### New submissions in a category

```
arxiv search 'cat:cs.CL' --max-results 25 --sort-by submittedDate --sort-order descending
```

### Get metadata for a known paper

```
arxiv fetch 2401.01234
arxiv fetch hep-ex/0307015
```

For multiple: `arxiv fetch 2401.01234,2402.56789,2403.99999v1` (comma-separated, no spaces).

### Download PDFs for citation collection

```
arxiv download-pdf 2401.01234,2401.01235,2401.01236 --output-dir ~/papers/transformer-survey/
```

### Lookup a paper mentioned in conversation

The user says "the Hinton dropout paper". Convert the natural name:

```
arxiv search 'au:hinton+AND+ti:dropout' --max-results 5
```

Then use the top hit's ID with `fetch` for the full abstract:

```
arxiv fetch <id-from-search>
```

## Failure Modes

- **Zero results from `search`**: Query is too restrictive. Broaden: drop the date range, replace `AND` with `OR`, or search `all:` instead of a specific field.
- **"no valid arXiv IDs in input" from `fetch`/`download-pdf`**: A typo in the ID. arXiv IDs are case-insensitive and use ASCII letters/digits/periods/slashes only — anything else is a typo.
- **HTTP 406 from arXiv** (`search` / `fetch`): arXiv's CDN disguises rate-limiting as 406 instead of the spec-compliant 429. The CLI auto-retries with exponential backoff (5s, 10s, 20s — up to 35s total); the JSON output's `polite_wait_ms` field tells you how long it waited. If you still see 406 after 35s, arXiv's edge is in an unusually aggressive state — wait a minute and try again.
- **HTTP error from arXiv (other 4xx/5xx)**: Surface immediately; the CLI doesn't retry on these. 5xx is genuinely transient (arxiv under load), so retry manually after a few seconds.
- **Client thinks `fetch` returned the wrong paper**: arXiv IDs without a version suffix (`vN`) return the latest version. Add the version if you need a specific one.

## Things the Skill Does Not Cover

- Reading the downloaded PDFs back into context — use `markitdown convert <path>` separately.
- Full-text search across downloaded PDFs — download them first, then use filesystem tools.
- Citation graphs / "papers that cite X" — arXiv's API doesn't expose this. Use Semantic Scholar or OpenAlex for that.

## Limitations

- arXiv's `resultSizeEstimate` is an estimate; the actual count of "matching" papers can change between calls as new submissions arrive.
- New submissions may take 1–2 business days to appear in search results after posting (arXiv moderation queue).
- The API does not expose full-text; you can only search title, abstract, authors, categories, comments, and journal reference.
- Old-style IDs (`archive/YYMMNNN`) predate April 2007; everything newer uses `YYMM.NNNNN`.
