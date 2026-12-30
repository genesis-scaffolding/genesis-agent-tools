"""Pure arXiv Atom-feed parsing, ID validation, and small helpers.

The arXiv API returns an Atom XML document. We parse it with the stdlib
``xml.etree.ElementTree`` (the original TS code used ``fast-xml-parser``;
we get the same outcome without adding a dependency).

Module surface:

    parse_atom_feed(xml: str) -> ArxivFeed
        Parses a feed document. Returns None-ish (empty feed) on failure.

    is_plausible_arxiv_id(id: str) -> bool
        True for new-style ("2401.01234[v1]") and old-style
        ("cond-mat/0207270[v1]") IDs.

    parse_id_list(raw: str) -> tuple[list[str], list[RejectedId]]
        Comma-separated IDs → valid + rejected (with reasons). Dedupes
        while preserving order.

    filename_for_id(id: str) -> str
        Port-safe filename for a PDF (replaces "/" with "_").

    format_bytes(n: int) -> str
        Human-readable byte count (B / KB / MB).

    format_date(iso: str) -> str
        arXiv ISO timestamp → YYYY-MM-DD. Returns the input unchanged
        on parse failure.

    strip_abs_prefix(url: str) -> str
        "http://arxiv.org/abs/<id>" → "<id>".

These functions are pure — no I/O, no globals. The TS-compatible parsing and
return shapes are preserved, with one intentional display improvement:
``formatDate`` projects the source timestamp into the local calendar date
before rendering.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import Optional

from ..utils.dates import resolve_local_timezone

# arXiv Atom feed namespaces. Atom is the default; arxiv:* and
# opensearch:* are extensions. ElementTree exposes them as Clark
# notation ``{namespace}localname``.
_ATOM_NS = "http://www.w3.org/2005/Atom"
_ARXIV_NS = "http://arxiv.org/schemas/atom"
_OPENSEARCH_NS = "http://a9.com/-/spec/opensearch/1.1/"


# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------


@dataclass
class ArxivEntry:
    """One entry from an arXiv Atom feed."""

    id: str  # bare id, e.g. "2401.01234" or "hep-ex/0307015"
    url: str  # http://arxiv.org/abs/<id>
    title: str
    summary: str
    published: str
    updated: str
    authors: list[str] = field(default_factory=list)
    affiliations: Optional[list[str]] = None
    categories: list[str] = field(default_factory=list)
    primary_category: Optional[str] = None
    pdf_url: Optional[str] = None
    doi_url: Optional[str] = None
    doi: Optional[str] = None
    comment: Optional[str] = None
    journal_ref: Optional[str] = None
    version: Optional[int] = None


@dataclass
class ArxivFeed:
    """A parsed arXiv Atom feed."""

    title: str = ""
    query_string: str = ""
    total_results: int = 0
    start_index: int = 0
    items_per_page: int = 0
    entries: list[ArxivEntry] = field(default_factory=list)


@dataclass
class RejectedId:
    """An entry from ``parse_id_list`` that didn't pass validation."""

    raw: str
    reason: str


@dataclass
class DownloadStatus:
    """Outcome of a single PDF download attempt.

    Fields:
        ok: True when the download succeeded (either written or skipped).
        id: The arXiv id this attempt was for.
        filepath: Local filesystem path. None when ``ok`` is False.
        bytes: Bytes written or skipped (existing file size).
        skipped: True when the file already existed and ``overwrite`` was
            False.
        error: Error message when ``ok`` is False.
    """

    ok: bool
    id: str
    filepath: Optional[str] = None
    bytes: int = 0
    skipped: bool = False
    error: Optional[str] = None


# ---------------------------------------------------------------------------
# ID validation + filename
# ---------------------------------------------------------------------------


# New-style: YYMM.NNNNN[vN]   (e.g. 2401.01234, 2401.01234v2)
_NEW_ID_RE = re.compile(r"^\d{4}\.\d{4,5}(v\d+)?$")
# Old-style: archive/YYMMNNN[vN] (e.g. cond-mat/0207270, hep-ex/0307015v1).
# Archive names can contain hyphens; some old categories also include
# an optional ".XX" sub-classification before the slash (rare, but seen
# historically — e.g. "math.GT/0309136").
_OLD_ID_RE = re.compile(r"^[a-z][a-z\-_]*(\.[A-Z]{2})?/\d{7}(v\d+)?$", re.IGNORECASE)


def is_plausible_arxiv_id(id_: str) -> bool:
    """True if ``id_`` looks like a well-formed new- or old-style arXiv id."""
    if not id_:
        return False
    return bool(_NEW_ID_RE.match(id_) or _OLD_ID_RE.match(id_))


def parse_id_list(raw: str) -> tuple[list[str], list[RejectedId]]:
    """Split a comma-separated id list into (valid, rejected).

    Dedupes while preserving order. Empty pieces are dropped silently
    (they don't appear in either list — they're considered harmless
    artefacts of trailing commas or extra spaces, not malformed input).
    """
    valid: list[str] = []
    rejected: list[RejectedId] = []
    if not raw:
        return valid, rejected
    seen: set[str] = set()
    for part in raw.split(","):
        id_ = part.strip()
        if not id_:
            continue
        if not is_plausible_arxiv_id(id_):
            rejected.append(RejectedId(raw=id_, reason="doesn't match arXiv ID pattern"))
            continue
        if id_ in seen:
            rejected.append(RejectedId(raw=id_, reason="duplicate"))
            continue
        seen.add(id_)
        valid.append(id_)
    return valid, rejected


def filename_for_id(id_: str) -> str:
    """Port-safe filename for a PDF.

    Replaces "/" in old-style ids with "_" so the filename is portable
    across filesystems. Example: ``hep-ex/0307015v1`` →
    ``hep-ex_0307015v1.pdf``.
    """
    return f"{id_.replace('/', '_')}.pdf"


# ---------------------------------------------------------------------------
# Display helpers
# ---------------------------------------------------------------------------


def format_bytes(n: int) -> str:
    """Human-readable byte count: B / KB / MB."""
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024 / 1024:.2f} MB"


def format_date(iso: str, tz: tzinfo | None = None) -> str:
    """Render an arXiv timestamp as a local calendar date.

    The wire timestamp can carry an explicit offset; human-facing markdown
    uses the local date so a result published near midnight is not shifted
    without context.  Returns ``iso`` unchanged if it isn't a valid date.
    """
    if not iso:
        return iso
    # arXiv dates look like "2007-10-08T00:00:00-04:00". datetime.fromisoformat
    # handles offsets since Python 3.11.
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return iso
    target_tz = tz if tz is not None else resolve_local_timezone()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=target_tz)
    return dt.astimezone(target_tz).date().isoformat()


def strip_abs_prefix(url: str) -> str:
    """``http://arxiv.org/abs/<id>`` → ``<id>`` (other URLs unchanged)."""
    return re.sub(r"^https?://arxiv\.org/abs/", "", url)


def collapse_whitespace(s: str) -> str:
    """Collapse all runs of whitespace into single spaces, trim edges."""
    return re.sub(r"\s+", " ", s).strip()


# ---------------------------------------------------------------------------
# Atom parsing
# ---------------------------------------------------------------------------


def _local(tag: str) -> str:
    """Strip the ``{namespace}`` prefix from an ElementTree tag."""
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _text_of(elem: Optional[ET.Element]) -> str:
    """Element text (None-safe), trimmed. Empty string if missing."""
    if elem is None or elem.text is None:
        return ""
    return elem.text.strip()


def _int_of(elem: Optional[ET.Element], default: int = 0) -> int:
    """Element text parsed as int (None-safe). Returns ``default`` on failure."""
    if elem is None or elem.text is None:
        return default
    try:
        return int(elem.text.strip())
    except (TypeError, ValueError):
        return default


def parse_atom_feed(xml: str) -> ArxivFeed:
    """Parse an arXiv Atom XML document into an :class:`ArxivFeed`.

    Returns an empty :class:`ArxivFeed` on any parse failure. The
    original TS returned ``null``; we return an empty feed so the
    caller's branching is simpler (always has a value, just sometimes
    with ``entries == []``).
    """
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return ArxivFeed()

    if _local(root.tag) != "feed":
        return ArxivFeed()

    feed = ArxivFeed(
        title=_text_of(root.find(f"{{{_ATOM_NS}}}title")),
        query_string=_extract_canonical_query(_text_of(root.find(f"{{{_ATOM_NS}}}title"))),
        total_results=_int_of(root.find(f"{{{_OPENSEARCH_NS}}}totalResults")),
        start_index=_int_of(root.find(f"{{{_OPENSEARCH_NS}}}startIndex")),
        items_per_page=_int_of(root.find(f"{{{_OPENSEARCH_NS}}}itemsPerPage")),
    )

    for raw_entry in root.findall(f"{{{_ATOM_NS}}}entry"):
        entry = _normalize_entry(raw_entry)
        feed.entries.append(entry)

    return feed


def _normalize_entry(raw: ET.Element) -> ArxivEntry:
    """Extract a single ``<entry>`` element into an :class:`ArxivEntry`."""
    id_url = _text_of(raw.find(f"{{{_ATOM_NS}}}id"))
    id_ = strip_abs_prefix(id_url)

    authors: list[str] = []
    affiliations: list[str] = []
    for author in raw.findall(f"{{{_ATOM_NS}}}author"):
        name = _text_of(author.find(f"{{{_ATOM_NS}}}name"))
        if name:
            authors.append(name)
        aff = author.find(f"{{{_ARXIV_NS}}}affiliation")
        if aff is not None and aff.text:
            affiliations.append(aff.text.strip())

    categories: list[str] = []
    for cat in raw.findall(f"{{{_ATOM_NS}}}category"):
        term = cat.get("term")
        if term:
            categories.append(term)

    primary_cat_elem = raw.find(f"{{{_ARXIV_NS}}}primary_category")
    primary_category = primary_cat_elem.get("term") if primary_cat_elem is not None else None

    pdf_url: Optional[str] = None
    doi_url: Optional[str] = None
    for link in raw.findall(f"{{{_ATOM_NS}}}link"):
        href = link.get("href")
        if not href:
            continue
        rel = link.get("rel")
        title = link.get("title")
        if rel == "related" and title == "pdf":
            pdf_url = href
        elif rel == "related" and title == "doi":
            doi_url = href

    version_match = re.search(r"v(\d+)$", id_)
    version = int(version_match.group(1)) if version_match else None

    doi = _text_of(raw.find(f"{{{_ARXIV_NS}}}doi")) or None
    comment = _text_of(raw.find(f"{{{_ARXIV_NS}}}comment")) or None
    journal_ref = _text_of(raw.find(f"{{{_ARXIV_NS}}}journal_ref")) or None

    return ArxivEntry(
        id=id_,
        url=id_url,
        title=collapse_whitespace(_text_of(raw.find(f"{{{_ATOM_NS}}}title")) or "(untitled)"),
        summary=collapse_whitespace(_text_of(raw.find(f"{{{_ATOM_NS}}}summary"))),
        published=_text_of(raw.find(f"{{{_ATOM_NS}}}published")),
        updated=_text_of(raw.find(f"{{{_ATOM_NS}}}updated")),
        authors=authors,
        affiliations=affiliations or None,
        categories=categories,
        primary_category=primary_category,
        pdf_url=pdf_url,
        doi_url=doi_url,
        doi=doi,
        comment=comment,
        journal_ref=journal_ref,
        version=version,
    )


def _extract_canonical_query(feed_title: str) -> str:
    """The feed <title> echoes the query. Strip the "ArXiv Query:" prefix."""
    idx = feed_title.find("Query:")
    if idx < 0:
        return feed_title
    return feed_title[idx + len("Query:"):].strip()