"""Deep-link path conventions for the GAC UI (genesis-agent-context).

One table, one owner. Every GUI link the ``gac`` CLI hands out is
assembled from a row of :data:`LINKS`, so a UI path change is one edit
in one file.

The module knows **paths only** — no host, no port, no defaults. The
network location comes from the CLI's configured ``ui_host`` (a full
URL), and the link is ``ui_host`` + path + query. There is no port
arithmetic anywhere: the CLI never derives a UI base from the API base.

The table mirrors ``genesis-agent-context/src/agent_context/ui/app.py``
(the ``st.Page(..., url_path=…)`` values) and the query parameter the
pages read with ``st.query_params.get(...)``:

* memory → ``?uid=<entry-uid>``

The GAC UI has **one** journal page: the memory, synthesis and handover
entries all live in the same store and the same page
(``ui/pages/journal.py``), so all three kinds resolve to ``/memory``.
The caveat travels with the link instead of being lost.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class LinkSpec:
    """One deep-link convention.

    Attributes:
        path: the UI page path (always starts with ``/``).
        query_param: the query parameter that carries the entity id, or
            ``None`` when the page has no per-entity anchor.
        uid_prefix: the prefix every entity id of this kind carries
            (the GAC journal uid is ``j-<tail>`` from ``new_uid("j")``).
            The UI resolves ``?uid=`` by exact file lookup, so the link
            must carry the full id — a bare tail 404s. When set, a bare
            tail is prefixed; an already-prefixed id passes through.
        note: a caveat that travels with the link (surfaced in the
            ``--json`` output) — used when the page cannot carry the id
            or hosts several entity types.
    """

    path: str
    query_param: Optional[str] = None
    note: Optional[str] = None
    uid_prefix: Optional[str] = None


#: The caveat shared by the kinds that live on the shared Memory page.
_SHARED_PAGE_NOTE = (
    "The Memory page hosts memory, synthesis and handover entries — the "
    "link opens that page at this entry."
)


#: The single source of truth for GAC deep links: kind → convention.
LINKS: dict[str, LinkSpec] = {
    # Entity kinds — one page, three entry types. Journal uids are
    # ``j-<tail>``; the Memory page does an exact-uid file lookup, so
    # the link carries the full id (a bare tail 404s).
    "memory": LinkSpec(path="/memory", query_param="uid", uid_prefix="j-"),
    "handover": LinkSpec(path="/memory", query_param="uid", note=_SHARED_PAGE_NOTE, uid_prefix="j-"),
    "synthesis": LinkSpec(path="/memory", query_param="uid", note=_SHARED_PAGE_NOTE, uid_prefix="j-"),
    # Page kinds — not entity-addressable.
    "persona": LinkSpec(path="/persona"),
    "protocol": LinkSpec(path="/protocol"),
    "settings": LinkSpec(path="/settings"),
}


def normalize_uid(
    entity_id: Optional[str],
    uid_prefix: Optional[str] = None,
) -> Optional[str]:
    """Return the full uid the link must carry.

    A kind whose ids are typed (``j-<tail>`` etc.) needs the full id in
    the URL because the page resolves ``?uid=`` by exact lookup; a bare
    tail 404s. A bare tail is prefixed; an already-prefixed id passes
    through unchanged; no prefix means the id is used verbatim.
    """
    if entity_id and uid_prefix and not entity_id.startswith(uid_prefix):
        return uid_prefix + entity_id
    return entity_id


def link_for(
    kind: str,
    entity_id: Optional[str] = None,
) -> tuple[str, dict[str, str], Optional[str]]:
    """Return ``(path, query, note)`` for ``kind`` and an optional entity id.

    With an id, the id goes into the kind's query parameter. Without an
    id, the link points at the page itself. An id given for a kind whose
    page has no anchor is **dropped, not silently ignored** — the note
    says so.

    A kind with a ``uid_prefix`` normalises the id: a bare tail is
    prefixed (``71ce`` → ``j-71ce``) so the link carries the full uid
    the page's exact-uid lookup needs; an already-prefixed id passes
    through unchanged.

    Raises:
        KeyError: ``kind`` is not a known kind.
    """
    spec = LINKS.get(kind)
    if spec is None:
        raise KeyError(kind)
    query: dict[str, str] = {}
    note = spec.note
    if entity_id:
        entity_id = normalize_uid(entity_id, spec.uid_prefix)
        if spec.query_param:
            query[spec.query_param] = entity_id
        else:
            dropped = (
                f"The id {entity_id!r} is dropped — this page cannot "
                f"address a single entity."
            )
            note = f"{spec.note} {dropped}" if spec.note else dropped
    return spec.path, query, note


__all__ = ["LINKS", "LinkSpec", "link_for", "normalize_uid"]
