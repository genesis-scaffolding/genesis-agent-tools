"""In-memory fake of the GAC backend, for the ``gac`` CLI test suite.

The fake implements the parts of the GAC REST API the CLI touches,
with the same semantics as the real FastAPI app:

- three day-anchored journal types (``memory``, ``memory-synthesis``,
  ``daily-handover``), one entry per type per day;
- ``memory-synthesis`` upserts (the old entry is deleted, the new one
  gets a fresh UID), the other two reject a duplicate create with a
  400;
- ``POST /journals/{uid}/append`` appends after a ``\\n\\n---\\n\\n``
  separator and refuses ``memory-synthesis`` entries;
- the profile store keeps ``profile.md`` / ``protocol.md`` with
  snapshot history and restore;
- the protocol is served on the pinned ``/protocol`` routes (the
  ``/profile/protocol`` fallback is exercised by a separate fixture
  that pretends the pinned router isn't deployed).

It is deliberately a small state machine rather than a full server:
the point is to exercise the CLI's request shapes and its
create/append/upsert flows, not to re-test GAC.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

import httpx


ACCESS_TOKEN = "fake-access-token"
REFRESH_TOKEN = "fake-refresh-token"


class FakeGac:
    """A tiny in-memory GAC server."""

    def __init__(self, *, protocol_routes: bool = True) -> None:
        # When False the pinned ``/protocol`` router is "not deployed"
        # — every /protocol path 404s and the CLI has to fall back to
        # ``/profile/protocol``.
        self.protocol_routes = protocol_routes
        self.entries: dict[str, dict[str, Any]] = {}
        self.documents: dict[str, dict[str, Any]] = {
            "profile": {
                "content": "# Persona\n\nOriginal persona text.\n",
                "path": "/srv/profile.md",
                "versions": [],
            },
            "protocol": {
                "content": "# Protocol\n\nOriginal protocol text.\n",
                "path": "/srv/protocol.md",
                "versions": [],
            },
        }
        self._uid_counter = 0
        self.requests: list[httpx.Request] = []

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _new_uid(self) -> str:
        self._uid_counter += 1
        return f"j-{self._uid_counter:06d}"

    def _now(self) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def _entry_for(self, type_: str, day: str) -> Optional[dict[str, Any]]:
        for entry in self.entries.values():
            if entry["type"] == type_ and entry["reference_date"] == day:
                return entry
        return None

    def _wire(self, entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "uid": entry["uid"],
            "type": entry["type"],
            "date": entry["date"],
            "reference_date": entry["reference_date"],
            "title": entry["title"],
            "content": entry["content"],
            "created": entry["created"],
            "modified": entry["modified"],
        }

    # ------------------------------------------------------------------
    # Request handling
    # ------------------------------------------------------------------

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = urlparse(str(request.url)).path
        query = parse_qs(urlparse(str(request.url)).query)
        method = request.method

        if path == "/auth/login":
            return self._login(request)
        if path == "/auth/refresh":
            return httpx.Response(
                200,
                json={
                    "access_token": ACCESS_TOKEN,
                    "refresh_token": REFRESH_TOKEN,
                    "token_type": "bearer",
                    "expires_in": 3600,
                },
            )
        if path == "/auth/me":
            return httpx.Response(200, json={"username": "gen"})

        if path == "/journals":
            if method == "GET":
                return self._list_journals(query)
            if method == "POST":
                return self._create_journal(request)
        if path == "/journals/resolve":
            return self._resolve(query)
        if path == "/journals/search":
            return self._search(query)

        if path.startswith("/journals/"):
            rest = path[len("/journals/"):]
            if rest.endswith("/append") and method == "POST":
                return self._append(rest[: -len("/append")], request)
            if method == "GET":
                entry = self.entries.get(rest)
                if entry is None:
                    return httpx.Response(
                        404, json={"detail": "Journal entry not found"}
                    )
                return httpx.Response(200, json=self._wire(entry))
            if method == "PATCH":
                return self._update_journal(rest, request)
            if method == "DELETE":
                if rest not in self.entries:
                    return httpx.Response(
                        404, json={"detail": "Journal entry not found"}
                    )
                del self.entries[rest]
                return httpx.Response(204)

        if path == "/profile":
            return httpx.Response(
                200,
                json={
                    "rows": [
                        {
                            "target": target,
                            "path": doc["path"],
                            "exists": True,
                            "bytes": len(doc["content"].encode()),
                        }
                        for target, doc in self.documents.items()
                    ],
                    "profile_root": "/srv",
                },
            )

        if path.startswith("/profile/"):
            return self._profile_routes(method, path[len("/profile/"):], request)

        if path.startswith("/protocol"):
            if not self.protocol_routes:
                return httpx.Response(404, json={"detail": "Not Found"})
            return self._profile_routes(
                method, path[len("/protocol"):], request, default_target="protocol"
            )

        return httpx.Response(404, json={"detail": "Not Found"})

    # ------------------------------------------------------------------
    # Auth
    # ------------------------------------------------------------------

    def _login(self, request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        username = (form.get("username") or [""])[0]
        password = (form.get("password") or [""])[0]
        if username != "gen" or password != "hunter2":
            return httpx.Response(
                401, json={"detail": "Invalid username or password"}
            )
        return httpx.Response(
            200,
            json={
                "access_token": ACCESS_TOKEN,
                "refresh_token": REFRESH_TOKEN,
                "token_type": "bearer",
                "expires_in": 3600,
            },
        )

    # ------------------------------------------------------------------
    # Journals
    # ------------------------------------------------------------------

    def _list_journals(self, query: dict[str, list[str]]) -> httpx.Response:
        items = list(self.entries.values())
        type_ = (query.get("type") or [None])[0]
        if type_:
            items = [e for e in items if e["type"] == type_]
        start = (query.get("date_start") or [None])[0]
        if start:
            items = [e for e in items if e["reference_date"] >= start]
        end = (query.get("date_end") or [None])[0]
        if end:
            items = [e for e in items if e["reference_date"] <= end]
        search = (query.get("search_query") or [None])[0]
        if search:
            needle = search.lower()
            items = [
                e for e in items
                if needle in e["content"].lower()
                or (e["title"] and needle in e["title"].lower())
            ]
        total = len(items)
        offset = int((query.get("offset") or ["0"])[0])
        limit = int((query.get("limit") or ["50"])[0])
        page = items[offset: offset + limit]
        return httpx.Response(
            200,
            json={
                "items": [self._wire(e) for e in page],
                "total": total,
                "offset": offset,
                "limit": limit,
            },
        )

    def _create_journal(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        type_ = body["type"]
        day = body["date"]
        if type_ == "memory-synthesis":
            existing = self._entry_for(type_, day)
            if existing is not None:
                del self.entries[existing["uid"]]
        else:
            existing = self._entry_for(type_, day)
            if existing is not None:
                return httpx.Response(
                    400,
                    json={
                        "detail": (
                            f"A {type_} entry for {day} already exists; "
                            f"edit it instead"
                        )
                    },
                )
        uid = self._new_uid()
        now = self._now()
        entry = {
            "uid": uid,
            "type": type_,
            "date": day,
            "reference_date": day,
            "title": body.get("title"),
            "content": body.get("content") or "",
            "created": now,
            "modified": now,
        }
        self.entries[uid] = entry
        return httpx.Response(201, json=self._wire(entry))

    def _update_journal(
        self, uid: str, request: httpx.Request
    ) -> httpx.Response:
        entry = self.entries.get(uid)
        if entry is None:
            return httpx.Response(404, json={"detail": "Journal entry not found"})
        body = json.loads(request.content.decode())
        if "title" in body:
            entry["title"] = body["title"]
        if "content" in body:
            entry["content"] = body["content"]
        entry["modified"] = self._now()
        return httpx.Response(200, json=self._wire(entry))

    def _append(self, uid: str, request: httpx.Request) -> httpx.Response:
        entry = self.entries.get(uid)
        if entry is None:
            return httpx.Response(404, json={"detail": "Journal entry not found"})
        if entry["type"] == "memory-synthesis":
            return httpx.Response(
                400,
                json={
                    "detail": (
                        "Cannot append to a memory-synthesis entry; "
                        "use create/replace instead"
                    )
                },
            )
        body = json.loads(request.content.decode())
        entry["content"] = entry["content"] + "\n\n---\n\n" + body["content"]
        entry["modified"] = self._now()
        return httpx.Response(200, json=self._wire(entry))

    def _resolve(self, query: dict[str, list[str]]) -> httpx.Response:
        type_ = (query.get("type") or ["memory"])[0]
        day = (query.get("date") or [""])[0]
        if type_ != "memory":
            return httpx.Response(
                400, json={"detail": "Only type=memory is supported in v1"}
            )
        if not day:
            return httpx.Response(
                400, json={"detail": "date is required (YYYY-MM-DD)"}
            )
        entry = self._entry_for("memory-synthesis", day) or self._entry_for(
            "memory", day
        )
        if entry is None:
            return httpx.Response(
                404,
                json={
                    "detail": (
                        f"No memory entry for {day} "
                        "(checked memory-synthesis and memory)"
                    )
                },
            )
        return httpx.Response(200, json=self._wire(entry))

    def _search(self, query: dict[str, list[str]]) -> httpx.Response:
        q = (query.get("q") or [""])[0]
        type_ = (query.get("type") or [None])[0]
        from_date = (query.get("from") or [None])[0]
        to_date = (query.get("to") or [None])[0]
        limit = int((query.get("limit") or ["20"])[0])
        tokens = [t for t in q.split() if len(t) >= 3]
        results = []
        for entry in self.entries.values():
            if type_ and entry["type"] != type_:
                continue
            if from_date and entry["reference_date"] < from_date:
                continue
            if to_date and entry["reference_date"] > to_date:
                continue
            text = entry["content"].lower()
            score = 0
            for token in tokens:
                token = token.lower()
                if token in text:
                    score += 2 if f" {token} " in f" {text} " else 1
            if score <= 0:
                continue
            results.append((score, entry))
        results.sort(key=lambda pair: (-pair[0], pair[1]["reference_date"]))
        results = results[:limit]
        items = [
            {
                "uid": e["uid"],
                "type": e["type"],
                "date": e["date"],
                "title": e["title"],
                "score": score,
                "snippet": e["content"].strip().splitlines()[0][:80]
                if e["content"].strip() else "",
            }
            for score, e in results
        ]
        return httpx.Response(
            200, json={"items": items, "total": len(items), "query": q}
        )

    # ------------------------------------------------------------------
    # Profile store
    # ------------------------------------------------------------------

    def _profile_routes(
        self,
        method: str,
        rest: str,
        request: httpx.Request,
        *,
        default_target: Optional[str] = None,
    ) -> httpx.Response:
        target = rest or (default_target or "")
        suffix = ""
        if rest.endswith("/history"):
            target, suffix = rest[: -len("/history")], "history"
        elif rest.endswith("/restore"):
            target, suffix = rest[: -len("/restore")], "restore"
        if target not in self.documents:
            return httpx.Response(404, json={"detail": f"unknown target: {target}"})
        doc = self.documents[target]

        if suffix == "history":
            query = parse_qs(urlparse(str(request.url)).query)
            limit = int((query.get("limit") or ["0"])[0]) or None
            rows = list(reversed(doc["versions"]))
            total = len(rows)
            if limit:
                rows = rows[:limit]
            return httpx.Response(
                200,
                json={"target": target, "rows": rows, "total": total},
            )

        if suffix == "restore":
            body = json.loads(request.content.decode())
            version = body.get("version")
            match = next(
                (v for v in doc["versions"] if v["filename"].startswith(version)),
                None,
            )
            if match is None:
                return httpx.Response(
                    400, json={"detail": f"unknown snapshot: {version}"}
                )
            doc["content"] = match["content"]
            return httpx.Response(
                200,
                json={
                    "target": target,
                    "applied_filename": match["filename"],
                    "applied_size": len(match["content"].encode()),
                    "pre_restore_snapshot": None,
                },
            )

        if method == "GET":
            if not doc["content"].strip():
                return httpx.Response(
                    404, json={"detail": f"{target}.md does not exist"}
                )
            return httpx.Response(
                200,
                json={
                    "target": target,
                    "path": doc["path"],
                    "content": doc["content"].strip(),
                },
            )

        if method == "PUT":
            body = json.loads(request.content.decode())
            doc["content"] = body.get("content") or ""
            snapshot = self._snapshot(target, doc, body.get("note"))
            return httpx.Response(
                200,
                json={
                    "target": target,
                    "path": doc["path"],
                    "bytes_written": len(doc["content"].encode()),
                    "replacements": 0,
                    "snapshot": snapshot,
                },
            )

        if method == "PATCH":
            body = json.loads(request.content.decode())
            old = body.get("old_text") or ""
            new = body.get("new_text") or ""
            if old == "":
                return httpx.Response(
                    400, json={"detail": "oldText is empty"}
                )
            count = doc["content"].count(old)
            if count == 0:
                return httpx.Response(
                    400, json={"detail": "oldText not found"}
                )
            if count > 1 and not body.get("global_replace"):
                return httpx.Response(
                    400, json={"detail": f"oldText matches {count} places"}
                )
            replacements = count if body.get("global_replace") else 1
            doc["content"] = doc["content"].replace(old, new)
            snapshot = self._snapshot(target, doc, body.get("note"))
            return httpx.Response(
                200,
                json={
                    "target": target,
                    "path": doc["path"],
                    "bytes_written": len(doc["content"].encode()),
                    "replacements": replacements,
                    "snapshot": snapshot,
                },
            )

        return httpx.Response(405, json={"detail": "method not allowed"})

    def _snapshot(
        self, target: str, doc: dict[str, Any], note: Optional[str]
    ) -> str:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H%M%S%f")[:-3] + "Z"
        filename = f"{ts}.md"
        doc["versions"].append(
            {
                "ts": ts,
                "filename": filename,
                "sha": "abcdef0123456789",
                "size": len(doc["content"].encode()),
                "command": "write",
                "note": note,
                "content": doc["content"],
            }
        )
        return filename

    # ------------------------------------------------------------------
    # Test conveniences
    # ------------------------------------------------------------------

    def seed_entry(
        self,
        type_: str,
        day: str,
        content: str,
        *,
        title: Optional[str] = None,
    ) -> dict[str, Any]:
        """Insert an entry directly, bypassing the API."""
        uid = self._new_uid()
        now = self._now()
        entry = {
            "uid": uid,
            "type": type_,
            "date": day,
            "reference_date": day,
            "title": title,
            "content": content,
            "created": now,
            "modified": now,
        }
        self.entries[uid] = entry
        return entry


def today_iso() -> str:
    """Today's local date as ``YYYY-MM-DD``."""
    return date.today().isoformat()


__all__ = ["ACCESS_TOKEN", "FakeGac", "REFRESH_TOKEN", "today_iso"]
