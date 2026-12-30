"""HTTP layer for the arXiv subpackage.

This is the thin shell that:

- Builds the arXiv API URL (search and id-list modes).
- Builds the PDF download URL.
- Honours the 3-second polite throttle (configurable via
  ``ARXIV_NO_POLITE=1``).
- Streams PDFs to disk with the throttle applied per-file.

The module owns no state besides the per-process throttle that lives in
``utils.http``. All I/O surfaces accept an injected ``fetch_impl`` for
tests; PDFs use ``httpx.stream`` via the same injection mechanism
(``stream_impl``).

The TS design called out a load-bearing safety property: the API
accepts BOTH ``search_query`` and ``id_list`` in a single call, and when
both are present, ``search_query`` filters ``id_list``. That's a silent
correctness trap. To eliminate it, the CLI exposes three disjoint
commands (``arxiv search``, ``arxiv fetch``, ``arxiv download-pdf``) and
this module enforces that property at the build-URL layer:
``build_query_url`` is called from the search command with
``search_query`` only, from the fetch command with ``id_list`` only —
never both.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Union
from urllib.parse import quote, urlencode


def _encode_search_query(s: str) -> str:
    """Encode an arXiv ``search_query`` for the URL.

    The arXiv API expects spaces as ``+`` (URL form encoding) and
    treats a literal ``+`` in the value as a space separator. So the
    encoder must:

    - convert spaces to ``+``
    - pass ``+`` through unchanged
    - percent-encode everything else (colons, quotes, brackets, ...)

    ``urllib.parse.quote_plus`` does most of this but it also
    percent-encodes existing ``+`` characters to ``%2B``, which arXiv
    then decodes back to a literal ``+`` — and arXiv's search parser
    doesn't know what to do with a literal ``+`` inside a field name
    like ``au:hinton+AND+abs:capsule``, so it returns zero results.
    That's a real-world failure we hit during skill development: a
    query like ``au:hinton AND abs:capsule`` (typed with literal
    spaces) silently matches nothing because the user's intent was
    ``au:hinton AND abs:capsule`` with ``AND`` as the boolean, and
    arXiv's parser expects ``+`` (or ``%20``) as the word separator.

    Workaround: encode spaces to ``+`` by hand, then percent-encode
    the rest of the string, leaving any existing ``+`` untouched.
    """
    # Replace spaces with + first (so they survive as space-separator
    # in arXiv's parser). Then percent-encode everything except the
    # ``+`` characters we just inserted (and any pre-existing ones).
    out: list[str] = []
    for ch in s:
        if ch == " ":
            out.append("+")
        elif ch == "+":
            # Literal + — arXiv treats this as a space separator, the
            # same way it treats ``%20``. Pass through unchanged.
            out.append("+")
        else:
            # ``safe="+"`` keeps the ``+`` we just appended (and any
            # pre-existing ones) unencoded. Everything else (colons,
            # quotes, brackets, parens, slashes, etc.) gets encoded.
            out.append(quote(ch, safe="+"))
    return "".join(out)

import httpx

from .atom import (
    ArxivFeed,
    DownloadStatus,
    RejectedId,
    is_plausible_arxiv_id,
    parse_atom_feed,
    parse_id_list,
)
from .render import (
    render_download_markdown,
    render_query_markdown,
)
from my_extensions.utils.http import (
    DEFAULT_USER_AGENT,
    enforce_throttle,
    polite_fetch_json,
)


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ARXIV_API = "https://export.arxiv.org/api/query"
ARXIV_PDF_BASE = "https://arxiv.org/pdf/"
ARXIV_REQUEST_TIMEOUT = 30.0
PDF_REQUEST_TIMEOUT = 120.0  # PDFs can be 10+ MB

MAX_RESULTS_CAP = 2000
DEFAULT_MAX_RESULTS = 10
MAX_IDS_PER_CALL = 50
DEFAULT_OUTPUT_DIR = "./arxiv-pdfs"

# arXiv's CDN (Google Frontend → Varnish) returns HTTP 406 — not the
# spec-compliant 429 — when it thinks we've called the API too fast.
# The documented 3-second polite throttle is honoured, but arXiv's
# edge has an additional, stricter per-IP cooldown that can trigger
# even within the polite window. When we see 406, we back off and
# retry; if it persists, we surface the error to the caller.
#
# Backoff schedule (seconds): 5, 10, 20 — total 35s worst case before
# the user sees the failure. Long enough to outlast the edge's cool-
# down window in practice, short enough to not strand an interactive
# caller for too long.
ARXIV_406_MAX_RETRIES = 3
ARXIV_406_BACKOFF_BASE_S = 5.0

# arXiv asks polite clients to identify themselves. We use the shared
# package UA from utils/http unless the caller overrides it.
DEFAULT_USER_AGENT_HEADER = DEFAULT_USER_AGENT


# ---------------------------------------------------------------------------
# Result dataclasses (returned to the CLI layer)
# ---------------------------------------------------------------------------


@dataclass
class QueryResult:
    """Output of :func:`arxiv_request`."""

    markdown: str
    feed: Optional[ArxivFeed]
    error: Optional[str]
    polite_wait_ms: int
    is_error_feed: bool


@dataclass
class DownloadResult:
    """Output of :func:`download_pdfs`."""

    markdown: str
    results: list[DownloadStatus]
    rejected: list[RejectedId]
    total_wait_ms: int
    bytes_downloaded: int
    capped: bool  # True when MAX_IDS_PER_CALL was exceeded (no downloads attempted)


# ---------------------------------------------------------------------------
# URL builders
# ---------------------------------------------------------------------------


def build_query_url(
    *,
    search_query: Optional[str] = None,
    id_list: Optional[str] = None,
    start: int = 0,
    max_results: int = DEFAULT_MAX_RESULTS,
    sort_by: Optional[str] = None,
    sort_order: Optional[str] = None,
) -> str:
    """Build the arXiv API query URL.

    Exactly one of ``search_query`` / ``id_list`` is expected. The CLI
    layer enforces that contract; this helper doesn't validate it
    because the validation lives one level up.

    ``max_results`` is clamped to ``[1, MAX_RESULTS_CAP]``.
    """
    if search_query and id_list:
        # The CLI's whole reason for existing is to prevent this
        # combination from reaching the API. Treat it as a programming
        # error.
        raise ValueError(
            "build_query_url called with both search_query and id_list — "
            "the CLI is supposed to keep these disjoint"
        )
    if not search_query and not id_list:
        raise ValueError("build_query_url requires search_query or id_list")

    params: list[tuple[str, str]] = []
    if search_query:
        # Use our custom encoder so a user-typed ``+`` (representing
        # the URL-form space, which arXiv treats as a word separator)
        # survives the round-trip instead of being mangled to ``%2B``.
        params.append(("search_query", _encode_search_query(search_query)))
    if id_list:
        params.append(("id_list", id_list))
    params.append(("start", str(max(0, start))))
    params.append(("max_results", str(_clamp_max_results(max_results))))
    if sort_by:
        params.append(("sortBy", sort_by))
    if sort_order:
        params.append(("sortOrder", sort_order))

    return _build_url_with_preserved_query(params)


def _build_url_with_preserved_query(
    params: list[tuple[str, str]],
) -> str:
    """Build the final URL, but let ``search_query`` keep its raw encoding.

    ``urlencode`` would re-encode the ``+`` chars in our already-encoded
    ``search_query`` value into ``%2B`` (since it treats them as
    URL-significant), defeating the whole point of
    :func:`_encode_search_query`. Build the URL by hand instead:

    - percent-encode every value *except* ``search_query`` (which is
      already in the right shape from our custom encoder).
    - join with ``&`` and prefix with the ``?``.
    """
    parts: list[str] = []
    for k, v in params:
        if k == "search_query":
            # Already encoded by _encode_search_query; do not re-encode.
            parts.append(f"search_query={v}")
        else:
            parts.append(urlencode([(k, v)]))
    return f"{ARXIV_API}?{'&'.join(parts)}"


def _clamp_max_results(n: int) -> int:
    if not isinstance(n, int) or n < 1:
        return DEFAULT_MAX_RESULTS
    if n > MAX_RESULTS_CAP:
        return MAX_RESULTS_CAP
    return n


def pdf_url_for_id(id_: str) -> str:
    """URL of the PDF for a single arXiv id."""
    if not is_plausible_arxiv_id(id_):
        raise ValueError(f"not a plausible arXiv id: {id_!r}")
    return f"{ARXIV_PDF_BASE}{id_}"


# ---------------------------------------------------------------------------
# Atom fetch (search + fetch-by-id share the same endpoint)
# ---------------------------------------------------------------------------


def arxiv_request(
    *,
    search_query: Optional[str] = None,
    id_list: Optional[str] = None,
    start: int = 0,
    max_results: int = DEFAULT_MAX_RESULTS,
    sort_by: Optional[str] = None,
    sort_order: Optional[str] = None,
    fetch_impl: Optional[Callable[..., httpx.Response]] = None,
    polite_delay_ms_override: Optional[int] = None,
) -> QueryResult:
    """Call the arXiv API and parse the Atom response.

    Honours the 3-second polite throttle unless ``ARXIV_NO_POLITE=1``
    is set (or ``polite_delay_ms_override=0`` is passed, which tests use).

    Returns a :class:`QueryResult` containing markdown, the parsed
    feed (or None on parse failure), an error string if the request
    failed, and the wait time in milliseconds.
    """
    url = build_query_url(
        search_query=search_query,
        id_list=id_list,
        start=start,
        max_results=max_results,
        sort_by=sort_by,
        sort_order=sort_order,
    )

    wait_ms = enforce_throttle(polite_delay_ms_override or polite_delay_ms())

    # arXiv's CDN returns 406 (instead of 429) when it considers us
    # rate-limited. ``polite_fetch_json`` doesn't retry on 406 — it's
    # not a retryable status in the general HTTP sense — so we wrap
    # the call here with arxiv-specific backoff. Non-406 errors
    # surface immediately; network/timeout errors don't retry at this
    # layer (polite_fetch already retried them on its own schedule).
    result = None
    extra_wait_ms = 0
    for attempt in range(ARXIV_406_MAX_RETRIES + 1):
        try:
            result = polite_fetch_json(
                url,
                fetch_impl=fetch_impl,
                headers={"Accept": "application/atom+xml"},
                timeout=ARXIV_REQUEST_TIMEOUT,
                min_interval_ms=0,  # we already enforced the throttle above
            )
            break
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status != 406 or attempt == ARXIV_406_MAX_RETRIES:
                # Not a transient 406, or we've exhausted retries.
                return QueryResult(
                    markdown=f"# arXiv results\n\n**Error:** arXiv API HTTP {status} {exc.response.reason_phrase}\n",
                    feed=None,
                    error=str(exc),
                    polite_wait_ms=wait_ms + extra_wait_ms,
                    is_error_feed=False,
                )
            backoff_s = ARXIV_406_BACKOFF_BASE_S * (2 ** attempt)
            time.sleep(backoff_s)
            extra_wait_ms += int(backoff_s * 1000)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            return QueryResult(
                markdown=f"# arXiv results\n\n**Error:** {exc}\n",
                feed=None,
                error=str(exc),
                polite_wait_ms=wait_ms + extra_wait_ms,
                is_error_feed=False,
            )

    if result is None:
        # Defensive: the loop should always either return or break on
        # success. If we land here, something went wrong.
        return QueryResult(
            markdown="# arXiv results\n\n**Error:** arXiv request exited retry loop without a result\n",
            feed=None,
            error="retry loop exited without result",
            polite_wait_ms=wait_ms + extra_wait_ms,
            is_error_feed=False,
        )

    xml = result.raw.text
    feed = parse_atom_feed(xml)

    # arXiv reports request errors as a feed with one <entry> titled "Error".
    is_error_feed = (
        len(feed.entries) == 1 and feed.entries[0].title.strip().lower() == "error"
    )
    error_message = feed.entries[0].summary if is_error_feed else None

    query_opts: dict[str, Any] = {
        "search_query": search_query,
        "id_list": id_list,
        "start": start,
        "max_results": max_results,
        "sort_by": sort_by,
        "sort_order": sort_order,
    }
    markdown = render_query_markdown(
        feed=feed,
        query=query_opts,
        is_error=is_error_feed,
        error_message=error_message,
        polite_wait_ms=wait_ms + extra_wait_ms,
    )

    return QueryResult(
        markdown=markdown,
        feed=feed,
        error=error_message,
        polite_wait_ms=wait_ms + extra_wait_ms,
        is_error_feed=is_error_feed,
    )


# ---------------------------------------------------------------------------
# PDF download
# ---------------------------------------------------------------------------


StreamCallable = Callable[..., Any]
"""Type alias for the streaming impl. Signature must match
``httpx.stream`` (method, url, ...) and return a context manager whose
``__enter__`` returns an object with ``status_code``, ``headers``, and
``iter_bytes()``/``read()``.

Tests pass a stub that returns canned bytes (no real network).
"""


def download_pdfs(
    *,
    id_list: str,
    output_dir: Union[str, Path, None] = None,
    overwrite: bool = False,
    cwd: Optional[Path] = None,
    stream_impl: Optional[StreamCallable] = None,
    polite_delay_ms_override: Optional[int] = None,
) -> DownloadResult:
    """Download PDFs for one or more arXiv ids.

    Returns a :class:`DownloadResult` containing the per-id status,
    a list of rejected (malformed) inputs, and the total bytes written.
    """
    valid, rejected = parse_id_list(id_list)
    if not valid:
        markdown = render_download_markdown(
            output_dir=output_dir or DEFAULT_OUTPUT_DIR,
            overwrite=overwrite,
            valid_ids=[],
            rejected=rejected,
            results=[],
            total_wait_ms=0,
            bytes_downloaded=0,
            error_message=(
                f"no valid arXiv IDs in input. Rejected: "
                + ", ".join(f"`{r.raw}` ({r.reason})" for r in rejected)
                if rejected
                else "id_list is empty."
            ),
        )
        return DownloadResult(
            markdown=markdown,
            results=[],
            rejected=rejected,
            total_wait_ms=0,
            bytes_downloaded=0,
            capped=False,
        )

    if len(valid) > MAX_IDS_PER_CALL:
        markdown = render_download_markdown(
            output_dir=output_dir or DEFAULT_OUTPUT_DIR,
            overwrite=overwrite,
            valid_ids=valid,
            rejected=rejected,
            results=[],
            total_wait_ms=0,
            bytes_downloaded=0,
            error_message=(
                f"{len(valid)} IDs requested, but the per-call cap is "
                f"{MAX_IDS_PER_CALL}. Split into batches."
            ),
        )
        return DownloadResult(
            markdown=markdown,
            results=[],
            rejected=rejected,
            total_wait_ms=0,
            bytes_downloaded=0,
            capped=True,
        )

    base_dir = cwd or Path.cwd()
    resolved_output_dir = Path(base_dir) / (output_dir or DEFAULT_OUTPUT_DIR)
    resolved_output_dir.mkdir(parents=True, exist_ok=True)

    delay_ms = polite_delay_ms_override or polite_delay_ms()
    results: list[DownloadStatus] = []
    total_wait_ms = 0
    bytes_downloaded = 0

    for id_ in valid:
        wait_ms = enforce_throttle(delay_ms)
        total_wait_ms += wait_ms

        filepath = resolved_output_dir / _filename_for_id(id_)
        if not overwrite and filepath.exists() and filepath.is_file():
            results.append(
                DownloadStatus(
                    ok=True,
                    id=id_,
                    filepath=str(filepath),
                    bytes=filepath.stat().st_size,
                    skipped=True,
                )
            )
            continue

        try:
            bytes_written, http_status = _download_one(
                id_, filepath, stream_impl=stream_impl
            )
        except _DownloadError as exc:
            results.append(DownloadStatus(ok=False, id=id_, error=str(exc)))
            continue
        except Exception as exc:  # noqa: BLE001 — surface any unexpected failure
            results.append(DownloadStatus(ok=False, id=id_, error=str(exc)))
            continue

        if http_status and http_status >= 400:
            # Clean up the half-written file so the next attempt isn't
            # treated as "skipped".
            try:
                filepath.unlink(missing_ok=True)
            except OSError:
                pass
            results.append(
                DownloadStatus(
                    ok=False,
                    id=id_,
                    error=f"HTTP {http_status}",
                )
            )
            continue

        bytes_downloaded += bytes_written
        results.append(
            DownloadStatus(
                ok=True,
                id=id_,
                filepath=str(filepath),
                bytes=bytes_written,
                skipped=False,
            )
        )

    markdown = render_download_markdown(
        output_dir=str(resolved_output_dir),
        overwrite=overwrite,
        valid_ids=valid,
        rejected=rejected,
        results=results,
        total_wait_ms=total_wait_ms,
        bytes_downloaded=bytes_downloaded,
        error_message=None,
    )
    return DownloadResult(
        markdown=markdown,
        results=results,
        rejected=rejected,
        total_wait_ms=total_wait_ms,
        bytes_downloaded=bytes_downloaded,
        capped=False,
    )


class _DownloadError(Exception):
    """Raised when a single PDF download fails for a known reason."""


def _download_one(
    id_: str,
    filepath: Path,
    *,
    stream_impl: Optional[StreamCallable] = None,
) -> tuple[int, Optional[int]]:
    """Download a single PDF. Returns ``(bytes_written, http_status)``.

    ``http_status`` is None when the stream itself never produced a
    response (network error before headers came back).
    """
    url = pdf_url_for_id(id_)
    impl = stream_impl or httpx.stream

    filepath.parent.mkdir(parents=True, exist_ok=True)

    try:
        with impl(
            "GET",
            url,
            headers={"User-Agent": DEFAULT_USER_AGENT_HEADER, "Accept": "application/pdf"},
            timeout=PDF_REQUEST_TIMEOUT,
            follow_redirects=True,
        ) as response:
            status = response.status_code
            if status >= 400:
                return 0, status

            # httpx response has either ``read()`` (sync) or
            # ``iter_bytes()`` (stream chunks). ``read()`` is the simpler
            # test seam.
            if hasattr(response, "read"):
                data = response.read()
                if isinstance(data, str):
                    data = data.encode()
                filepath.write_bytes(data)
                return len(data), status

            # Stream to disk in chunks so multi-MB PDFs don't pin memory.
            bytes_written = 0
            with filepath.open("wb") as fh:
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    fh.write(chunk)
                    bytes_written += len(chunk)
            return bytes_written, status
    except httpx.HTTPStatusError as exc:
        raise _DownloadError(f"HTTP {exc.response.status_code}") from exc
    except httpx.TimeoutException as exc:
        raise _DownloadError("request timed out") from exc
    except httpx.NetworkError as exc:
        raise _DownloadError(f"network error: {exc}") from exc
    except OSError as exc:
        raise _DownloadError(f"filesystem error: {exc}") from exc


def _filename_for_id(id_: str) -> str:
    """Local helper so we don't need to import atom.filename_for_id
    into the public module surface (the helper is implementation detail)."""
    # Re-import to keep this module's dependency graph explicit.
    from .atom import filename_for_id as _ffi
    return _ffi(id_)


# ---------------------------------------------------------------------------
# Throttle helper
# ---------------------------------------------------------------------------


def polite_delay_ms() -> int:
    """Return the configured throttle delay in milliseconds.

    Honours ``ARXIV_NO_POLITE=1`` (for self-hosted mirrors or tests).
    """
    if os.environ.get("ARXIV_NO_POLITE") == "1":
        return 0
    return 3000