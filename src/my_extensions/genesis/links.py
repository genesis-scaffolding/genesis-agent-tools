"""Deep-link path conventions for the genesis UI (genesis-productivity).

One table, one owner. Every GUI link the ``genesis`` CLI hands out is
assembled from a row of :data:`LINKS`, so a UI path change is one edit
in one file.

The module knows **paths only** — no host, no port, no defaults. The
network location comes from the CLI's configured ``ui_host`` (a full
URL), and the link is ``ui_host`` + path. There is no port arithmetic
anywhere: the CLI never derives a UI base from the API base.

The table mirrors the SPA's route table
(``genesis-productivity/webui/src/router.tsx``). The four entity kinds
address one entity with a **path segment** — the id is part of the
route, not a query parameter:

* journal  → ``/journal/<uid>``
* tasks    → ``/tasks/<uid>``
* projects → ``/projects/<uid>``
* contacts → ``/contacts/<uid>``

The eight page kinds have no entity anchor: their route is the page
itself. The dashboard is the SPA's index route (``/``).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional
from urllib.parse import quote


@dataclass(frozen=True)
class LinkSpec:
    """One deep-link convention.

    Attributes:
        path: the UI route for the page (always starts with ``/``).
        id_in_path: ``True`` when the entity id is a **path segment**
            of the route (``/tasks/<uid>``); ``False`` for the pages
            that cannot address a single entity.
        note: a caveat that travels with the link (surfaced in the
            ``--json`` output) — used when the page cannot carry the id
            or hosts several entity types.
        uid_prefix: the prefix every entity id of this kind carries
            (``j-`` journal from ``new_uid("j")``, ``t-`` task, ``p-``
            project, ``c-`` contact). The SPA resolves the path
            segment by exact-uid lookup, so the link must carry the
            full id — a bare tail 404s.
    """

    path: str
    id_in_path: bool = False
    note: Optional[str] = None
    uid_prefix: Optional[str] = None


#: The single source of truth for genesis deep links: kind → convention.
LINKS: dict[str, LinkSpec] = {
    # Entity kinds — the pages that can address one entity. All four do
    # an exact-uid lookup, and the uids are typed (``j-`` journal from
    # ``new_uid("j")``, ``t-`` task, ``p-`` project, ``c-`` contact), so
    # the link carries the full id (a bare tail 404s).
    "journal": LinkSpec(path="/journal", id_in_path=True, uid_prefix="j-"),
    "task": LinkSpec(path="/tasks", id_in_path=True, uid_prefix="t-"),
    "project": LinkSpec(path="/projects", id_in_path=True, uid_prefix="p-"),
    "contact": LinkSpec(path="/contacts", id_in_path=True, uid_prefix="c-"),
    # Page kinds — the pages that are not entity-addressable.
    "profile": LinkSpec(path="/profile"),
    "life_story": LinkSpec(path="/life-story"),
    "character": LinkSpec(path="/character"),
    "dashboard": LinkSpec(path="/"),
    "focus": LinkSpec(path="/focus"),
    "calendar": LinkSpec(path="/calendar"),
    "statistics": LinkSpec(path="/statistics"),
    "settings": LinkSpec(path="/settings"),
}


def normalize_uid(
    entity_id: Optional[str],
    uid_prefix: Optional[str] = None,
) -> Optional[str]:
    """Return the full uid the link must carry.

    A kind whose ids are typed (``j-<tail>`` journal, ``p-`` project,
    ``c-`` contact) needs the full id in the URL because the page
    resolves the path segment by exact lookup; a bare tail 404s. A bare
    tail is prefixed; an already-prefixed id passes through unchanged;
    no prefix means the id is used verbatim.
    """
    if entity_id and uid_prefix and not entity_id.startswith(uid_prefix):
        return uid_prefix + entity_id
    return entity_id


def link_for(
    kind: str,
    entity_id: Optional[str] = None,
) -> tuple[str, Optional[str]]:
    """Return ``(path, note)`` for ``kind`` and an optional entity id.

    With an id, the id becomes the last segment of the path (the SPA's
    convention: ``/tasks/t-7js6hw``). Without an id, the link points at
    the page itself. An id given for a kind whose page has no anchor is
    **dropped, not silently ignored** — the note says so.

    A kind with a ``uid_prefix`` normalises the id: a bare tail is
    prefixed (``4b7g9g`` → ``j-4b7g9g``) so the link carries the full
    uid the page's exact-uid lookup needs; an already-prefixed id
    passes through unchanged.

    Raises:
        KeyError: ``kind`` is not a known kind.
    """
    spec = LINKS.get(kind)
    if spec is None:
        raise KeyError(kind)
    note = spec.note
    path = spec.path
    if entity_id:
        entity_id = normalize_uid(entity_id, spec.uid_prefix)
        if spec.id_in_path:
            # The id is a path segment now, so it is percent-encoded:
            # the query form was escaped by the url builder, and a
            # path segment is not. Real uids are typed (``j-``, ``t-``,
            # ``p-``, ``c-``) and never need it, but a link is a link.
            quoted = quote(entity_id, safe="")
            path = f"{spec.path.rstrip('/')}/{quoted}"
        else:
            dropped = (
                f"The id {entity_id!r} is dropped — this page cannot "
                f"address a single entity."
            )
            note = f"{spec.note} {dropped}" if spec.note else dropped
    return path, note


__all__ = ["LINKS", "LinkSpec", "link_for", "normalize_uid"]
