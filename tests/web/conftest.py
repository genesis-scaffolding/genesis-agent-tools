"""Shared test seams for the web subpackage."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class FakeFs:
    """Tiny recording filesystem for pure path tests."""

    files: dict[str, str] = field(default_factory=dict)
    bytes_files: dict[str, bytes] = field(default_factory=dict)
    mkdirs: list[str] = field(default_factory=list)
    appends: list[tuple[str, str]] = field(default_factory=list)
    writes: list[tuple[str, bytes]] = field(default_factory=list)

    def mkdir(self, path: str, recursive: bool) -> None:
        assert recursive is True
        self.mkdirs.append(path)
        self.files.setdefault(path, "")

    def write(self, path: str, content: str) -> None:
        self.files[path] = content

    def write_bytes(self, path: str, content: bytes) -> None:
        self.bytes_files[path] = content
        self.writes.append((path, content))

    def append(self, path: str, content: str) -> None:
        self.appends.append((path, content))
        self.files[path] = self.files.get(path, "") + content


def response(
    status: int,
    payload: Any = None,
    *,
    url: str = "",
    content: bytes | None = None,
) -> Any:
    """Build a minimal Response-shaped stub without pytest monkey-patching."""
    import httpx

    request = httpx.Request("GET", "https://configured.invalid/") if not url else httpx.Request("GET", url)
    return httpx.Response(status, json=payload, content=content, request=request)
