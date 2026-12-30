"""Shared fixtures for personalize subpackage tests.

Mirrors the memory subpackage's ``conftest.py``: a hand-rolled
``FakeFs`` implementation that satisfies the ``FsOps`` Protocol so
storage + version tests run without touching the real filesystem.

The fake tracks every read/write/mkdir call so tests can assert on
both the final state and the call sequence.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class FakeFs:
    """In-memory filesystem that satisfies ``FsOps``."""

    files: dict[str, str] = field(default_factory=dict)
    mkdirs: list[tuple[str, bool]] = field(default_factory=list)
    write_calls: list[tuple[str, str]] = field(default_factory=list)
    read_calls: list[str] = field(default_factory=list)

    def exists(self, path: str) -> bool:
        if path in self.files:
            return True
        prefix = path if path.endswith("/") else path + "/"
        return any(k.startswith(prefix) for k in self.files)

    def read(self, path: str) -> str:
        self.read_calls.append(path)
        if path not in self.files:
            raise FileNotFoundError(f"ENOENT: {path}")
        return self.files[path]

    def write(self, path: str, content: str) -> None:
        self.write_calls.append((path, content))
        self.files[path] = content

    def mkdir(self, path: str, recursive: bool) -> None:
        self.mkdirs.append((path, recursive))

    def list_dir(self, path: str) -> list[str]:
        prefix = path if path.endswith("/") else path + "/"
        children: set[str] = set()
        for key in self.files:
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix):]
            if "/" in rest:
                children.add(rest.split("/", 1)[0])
            else:
                children.add(rest)
        return sorted(children)

    def stat_size(self, path: str) -> int:
        if path not in self.files:
            raise FileNotFoundError(f"ENOENT: {path}")
        return len(self.files[path].encode("utf-8"))

    # Convenience helpers used by some tests.
    def seed(self, path: str, content: str = "") -> None:
        """Pre-populate a file (does not count toward write_calls)."""
        self.files[path] = content


@dataclass
class Clock:
    """Wall-clock stand-in for deterministic timestamps.

    Each call to :meth:`advance` pushes the clock forward; tests can
    ``set`` to jump to an absolute instant.
    """

    now_unix_micros: int = 0
    set_points: list[int] = field(default_factory=list)

    def set(self, unix_micros: int) -> None:
        self.now_unix_micros = unix_micros
        self.set_points.append(unix_micros)

    def advance(self, delta_micros: int) -> None:
        self.now_unix_micros += delta_micros
        self.set_points.append(self.now_unix_micros)
