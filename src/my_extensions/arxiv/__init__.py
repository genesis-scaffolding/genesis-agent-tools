"""arXiv search, fetch, and PDF download subpackage.

Wraps the arXiv API (Atom feed) and arXiv PDF downloads behind a
disjoint-command CLI: ``search`` for free-text queries, ``fetch`` for
metadata by ID, ``download-pdf`` for actual PDFs. The split exists to
prevent the silent ``search_query``-filters-``id_list`` correctness trap
that the arXiv API otherwise allows.
"""
from __future__ import annotations

from .cli import app as cli_app


METADATA: dict = {
    "description": "Search arXiv, fetch metadata by ID, and download PDFs.",
    "skills": ["arxiv"],
    "cli_command": "arxiv",
}


__all__ = ["METADATA", "cli_app"]