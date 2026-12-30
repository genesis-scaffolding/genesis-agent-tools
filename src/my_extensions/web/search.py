"""ddgs text-search adapter for the web CLI."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Callable

from ddgs import DDGS
from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException

from .errors import WebSearchError
from .sanitize import sanitize_markdown


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    body: str
    engine: str = "unknown"


@dataclass(frozen=True)
class SearchPage:
    results: tuple[SearchResult, ...]
    query: str
    engines: str
    region: str
    page: int
    max_results: int


DDGSFactory = Callable[..., Any]


def search_text(
    query: str,
    *,
    region: str = "us-en",
    safesearch: str = "moderate",
    timelimit: str | None = None,
    max_results: int = 10,
    page: int = 1,
    backend: str = "auto",
    ddgs_factory: DDGSFactory | None = None,
    ddgs: Any | None = None,
) -> SearchPage:
    """Run a bounded DDGS text search and normalize its result shape."""
    if not query.strip():
        raise WebSearchError("Search query cannot be empty.")
    if safesearch not in {"on", "moderate", "off"}:
        raise WebSearchError("safesearch must be 'on', 'moderate', or 'off'.")
    if max_results < 1:
        raise WebSearchError("max-results must be at least 1.")
    if page < 1:
        raise WebSearchError("page must be at least 1.")

    factory = ddgs or ddgs_factory or (lambda: DDGS())
    try:
        entered = factory()
        if hasattr(entered, "__enter__"):
            with entered as client:
                raw_results = client.text(
                    query,
                    region=region,
                    safesearch=safesearch,
                    timelimit=timelimit,
                    max_results=max_results,
                    page=page,
                    backend=backend,
                )
        else:
            raw_results = entered.text(
                query,
                region=region,
                safesearch=safesearch,
                timelimit=timelimit,
                max_results=max_results,
                page=page,
                backend=backend,
            )
    except (DDGSException, RatelimitException, TimeoutException) as exc:
        raise WebSearchError(f"Search failed: {exc}") from exc
    except (ConnectionError, TimeoutError) as exc:
        raise WebSearchError(f"Search failed: {exc}") from exc

    if not isinstance(raw_results, list):
        raise WebSearchError("Search backend returned an invalid result list.")
    normalized: list[SearchResult] = []
    for item in raw_results:
        if not isinstance(item, dict):
            raise WebSearchError("Search backend returned a non-object result.")
        url = item.get("url", item.get("href", ""))
        title = item.get("title", "")
        body = item.get("body", "")
        if not isinstance(url, str) or not url:
            raise WebSearchError("Search backend returned a result without a URL.")
        normalized.append(
            SearchResult(
                title=sanitize_markdown(title if isinstance(title, str) else str(title)),
                url=url,
                body=sanitize_markdown(body if isinstance(body, str) else str(body)),
                engine=item.get("engine", "unknown") if isinstance(item.get("engine", "unknown"), str) else "unknown",
            )
        )
    return SearchPage(
        results=tuple(normalized),
        query=query,
        engines=backend,
        region=region,
        page=page,
        max_results=max_results,
    )


def search_result_dict(result: SearchResult) -> dict[str, str]:
    """Return the stable JSON/public shape of one result."""
    return asdict(result)


def search(*args, **kwargs) -> list[SearchResult]:
    """Return the normalized result list for callers that do not need page metadata."""
    return list(search_text(*args, **kwargs).results)


search_page = search_text

__all__ = [
    "DDGSFactory",
    "SearchPage",
    "SearchResult",
    "search",
    "search_page",
    "search_text",
]
