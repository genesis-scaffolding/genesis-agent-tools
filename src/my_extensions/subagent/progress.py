"""Progress analysis for the subagent CLI: the ACTIVE / NO-PROGRESS verdict.

The progress check answers one question: *is the job still producing new
output, or is it repeating itself?*  It is a **report, never an action**:
the verdict never kills a job and never writes to the job record, and
the check never polls in a loop.  The kill decision stays with the
coordinator, consistent with the CLI's no-daemon / lazy-enforcement
design.  (The check shares ``peek``'s pre-existing lazy exit patch,
which can enforce a background job's ``--timeout`` — that kill comes
from the shared path, never from the verdict.)

The rule (the canonical statement lives in
``docs/plans/subagent-progress-check.md``):

* The job's event stream is cut into **windows**.  A window opens at every
  ``turn_start`` and at every assistant ``message_end``; with pi's real
  ordering that yields one empty window per turn (``turn_start`` →
  assistant message) and one window holding that turn's tool results and
  text (assistant message → next ``turn_start``).  A stream with no
  ``turn_start`` at all still windows correctly.
* A window is **comparable** when it holds at least one tool result with
  non-empty output (empty output is not evidence of anything).
* The last ``M`` comparable windows are **compared** (``M`` = ``--windows``,
  default 3).  Only the last ``K`` tool results of a window take part
  (``K`` = ``--results``, default 5).
* A tool result is identified by ``sha256(tool_name + "\\0" + normalised
  text)``.  The tool name is part of the digest: the same text from two
  different tools is not a repeat.
* **NO-PROGRESS** iff the ``M`` comparable windows exist, some digest
  occurs in *every* one of them, and none of them carries new turn content.
  Otherwise **ACTIVE**.

Fewer than ``M`` comparable windows ⇒ **ACTIVE** ("insufficient windows"):
the check never accuses a job of looping without evidence.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Optional

from .jobs import events_path as _events_path

# Defaults and bounds.  The bounds keep one call cheap: at most
# ``MAX_WINDOWS * MAX_RESULTS`` results are ever compared.
DEFAULT_WINDOWS = 3
DEFAULT_RESULTS = 5
MAX_WINDOWS = 20
MAX_RESULTS = 20

# The two verdicts.  They are the contract the coordinator reads.
VERDICT_ACTIVE = "ACTIVE"
VERDICT_NO_PROGRESS = "NO-PROGRESS"

# How much of a tool result is shown as evidence.
PREVIEW_CHARS = 120

# How much of a tool call's arguments is shown as evidence.
CALL_PREVIEW_CHARS = 80

_WHITESPACE_RUN = re.compile(r"\s+")

# Cheap pre-filter: only lines mentioning one of these event names are
# worth parsing.  The stream is ~94% ``message_update`` delta noise, and
# skipping those lines keeps a multi-megabyte file at ~50 ms.
_INTERESTING_TOKENS = (
    "message_end",
    "turn_start",
    "tool_execution_start",
    "tool_execution_end",
)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ToolResult:
    """One tool result, reduced to what the verdict needs."""

    tool: str
    digest: str
    preview: str
    timestamp_ms: Optional[int] = None


@dataclass
class Window:
    """One window of the event stream (a turn's worth of activity)."""

    index: int
    results: list[ToolResult] = field(default_factory=list)
    has_text: bool = False
    text_preview: str = ""
    start_ms: Optional[int] = None
    end_ms: Optional[int] = None

    @property
    def comparable(self) -> bool:
        """True when the window holds at least one usable tool result."""
        return bool(self.results)


@dataclass
class ProgressReport:
    """The verdict plus the evidence trail that produced it."""

    verdict: str
    reason: str
    windows: list[Window] = field(default_factory=list)
    repeated: Optional[ToolResult] = None
    repeated_windows: int = 0
    new_turn_content: bool = False
    insufficient_windows: bool = False
    last_turn_ms: Optional[int] = None
    total_results: int = 0
    call_hint: Optional[str] = None

    @property
    def active(self) -> bool:
        """True for the ACTIVE verdict (the job is still producing output)."""
        return self.verdict == VERDICT_ACTIVE


@dataclass(frozen=True)
class _Call:
    """A tool call, kept for the (advisory) repeated-call evidence line."""

    tool: str
    signature: str
    preview: str


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------

def normalize_text(text: str) -> str:
    """Collapse whitespace runs to single spaces and strip the ends."""
    return _WHITESPACE_RUN.sub(" ", text).strip()


def result_digest(tool: str, text: str) -> str:
    """Digest of a tool result.

    The tool name is part of the digest: the same output from two different
    tools is not a repeat.
    """
    payload = f"{tool}\x00{normalize_text(text)}".encode("utf-8", errors="replace")
    return hashlib.sha256(payload).hexdigest()[:16]


def _content_text(content) -> str:
    """Join the ``text`` blocks of a pi content list."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def _format_args(args) -> str:
    """Render a tool call's arguments as a short one-line preview."""
    if isinstance(args, str):
        return args
    if isinstance(args, dict):
        if not args:
            return ""
        if len(args) == 1:
            (value,) = args.values()
            if isinstance(value, str):
                return value
    try:
        return json.dumps(args, separators=(",", ":"), sort_keys=True, default=str)
    except (TypeError, ValueError):
        return str(args)


def _call_signature(tool: str, args) -> str:
    """Identity of a tool call: the tool plus its arguments."""
    return f"{tool}\x00{_format_args(args)}"


def _as_timestamp_ms(value) -> Optional[int]:
    """Coerce a pi timestamp (Unix ms) to ``int``, or ``None``."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    return None


# ---------------------------------------------------------------------------
# Stream scanning
# ---------------------------------------------------------------------------

class _StreamScanner:
    """Incremental scanner over a pi ``--mode json`` event stream.

    The scanner keeps only the last ``max_windows`` *comparable* windows,
    so memory stays bounded no matter how large the stream is.
    """

    def __init__(self, *, max_results: int, max_windows: int) -> None:
        self._max_results = max_results
        self._max_windows = max_windows
        self._next_index = 0
        self._current: Optional[Window] = None
        self.retained: list[Window] = []
        self.last_turn_ms: Optional[int] = None
        # call id → (window, result, resolved): lets the toolResult *message*
        # upgrade the ``tool_execution_end`` fallback (it carries the
        # timestamp).  ``window is None`` means "this call already has a
        # result, but its window is older than the compared ones".
        self._result_locations: dict[str, tuple[Optional[Window], Optional[ToolResult], bool]] = {}
        # window index → the calls started in that window (advisory evidence).
        self._calls: dict[int, list[_Call]] = {}

    # -- window bookkeeping ------------------------------------------------

    def _open_window(self) -> Window:
        self._finalize(self._current)
        window = Window(index=self._next_index)
        self._next_index += 1
        self._current = window
        return window

    def _finalize(self, window: Optional[Window]) -> None:
        """Close a window: keep it only when it is comparable."""
        if window is None or not window.results:
            return
        self.retained.append(window)
        while len(self.retained) > self._max_windows:
            dropped = self.retained.pop(0)
            self._calls.pop(dropped.index, None)
            for call_id, (w, _r, _done) in list(self._result_locations.items()):
                if w is dropped:
                    # The window is gone, but the call still has a result:
                    # keep the marker so the message does not count twice.
                    self._result_locations[call_id] = (None, None, True)

    def _window_for_result(self) -> Window:
        """The window a result belongs to (opening one if the stream began
        mid-turn, e.g. a truncated file)."""
        if self._current is None:
            return self._open_window()
        return self._current

    # -- feeding -----------------------------------------------------------

    def feed(self, event: dict) -> None:
        """Consume one event."""
        event_type = event.get("type")
        if event_type == "turn_start":
            self._open_window()
        elif event_type == "message_end":
            self._feed_message_end(event)
        elif event_type == "tool_execution_start":
            self._feed_tool_start(event)
        elif event_type == "tool_execution_end":
            self._feed_tool_end(event)

    def _feed_message_end(self, event: dict) -> None:
        message = event.get("message")
        if not isinstance(message, dict):
            return
        role = message.get("role")

        if role == "assistant":
            # An assistant message opens a window: its text belongs to the
            # window that holds the tool results it goes on to request.
            window = self._open_window()
            text = _content_text(message.get("content"))
            if text.strip():
                window.has_text = True
                window.text_preview = normalize_text(text)[:PREVIEW_CHARS]
            timestamp = _as_timestamp_ms(message.get("timestamp"))
            if timestamp is not None:
                self.last_turn_ms = timestamp
            return

        if role == "toolResult":
            self._feed_tool_result(message)

    def _feed_tool_result(self, message: dict) -> None:
        """A toolResult message: the primary source of a result."""
        call_id = message.get("toolCallId")
        tool = message.get("toolName") or ""
        text = _content_text(message.get("content"))
        timestamp = _as_timestamp_ms(message.get("timestamp"))

        existing = self._result_locations.get(call_id) if call_id else None
        if existing is not None:
            window, old, resolved = existing
            if window is None or old is None:
                # The fallback's window is older than the compared ones:
                # the call already has a result, so do not count it twice.
                return
            if resolved:
                # A second result for a call that already has one (a retry):
                # it is a result of its own, in the current window.
                if not text.strip():
                    return
                self._add_result(
                    self._window_for_result(), tool, text, timestamp, call_id
                )
                return
            if not text.strip():
                # The message says "no output" — drop the fallback result:
                # empty output is not evidence of anything.
                self._remove_result(window, old)
                self._result_locations.pop(call_id, None)
                return
            # The message is the primary source: recompute the digest from
            # its text and pick up its timestamp, keeping the position the
            # result already had in the window.
            upgraded = ToolResult(
                tool=tool or old.tool,
                digest=result_digest(tool or old.tool, text),
                preview=normalize_text(text)[:PREVIEW_CHARS],
                timestamp_ms=timestamp if timestamp is not None else old.timestamp_ms,
            )
            self._replace_result(window, old, upgraded)
            self._result_locations[call_id] = (window, upgraded, True)
            self._update_span(window, upgraded.timestamp_ms)
            return

        if not text.strip():
            return
        window = self._window_for_result()
        self._add_result(window, tool, text, timestamp, call_id)

    def _feed_tool_start(self, event: dict) -> None:
        call_id = event.get("toolCallId")
        if not call_id:
            return
        tool = event.get("toolName") or ""
        args = event.get("args")
        window = self._window_for_result()
        self._calls.setdefault(window.index, []).append(
            _Call(
                tool=tool,
                signature=_call_signature(tool, args),
                preview=_format_args(args)[:CALL_PREVIEW_CHARS],
            )
        )

    def _feed_tool_end(self, event: dict) -> None:
        """A tool execution result: the fallback source (no timestamp)."""
        call_id = event.get("toolCallId")
        if call_id and call_id in self._result_locations:
            # The toolResult message is the primary source — skip.
            return
        result = event.get("result")
        text = _content_text(result.get("content")) if isinstance(result, dict) else ""
        if not text.strip():
            return
        tool = event.get("toolName") or ""
        window = self._window_for_result()
        self._add_result(window, tool, text, None, call_id)

    # -- result bookkeeping ------------------------------------------------

    def _add_result(
        self,
        window: Window,
        tool: str,
        text: str,
        timestamp_ms: Optional[int],
        call_id: Optional[str],
    ) -> None:
        result = ToolResult(
            tool=tool,
            digest=result_digest(tool, text),
            preview=normalize_text(text)[:PREVIEW_CHARS],
            timestamp_ms=timestamp_ms,
        )
        window.results.append(result)
        while len(window.results) > self._max_results:
            window.results.pop(0)
        if call_id:
            self._result_locations[call_id] = (window, result, False)
        self._update_span(window, timestamp_ms)

    @staticmethod
    def _replace_result(window: Window, old: ToolResult, new: ToolResult) -> None:
        for index, result in enumerate(window.results):
            if result is old:
                window.results[index] = new
                return

    @staticmethod
    def _remove_result(window: Window, old: ToolResult) -> None:
        for index, result in enumerate(window.results):
            if result is old:
                del window.results[index]
                return

    @staticmethod
    def _update_span(window: Window, timestamp_ms: Optional[int]) -> None:
        if timestamp_ms is None:
            return
        if window.start_ms is None or timestamp_ms < window.start_ms:
            window.start_ms = timestamp_ms
        if window.end_ms is None or timestamp_ms > window.end_ms:
            window.end_ms = timestamp_ms

    # -- verdict ------------------------------------------------------------

    def report(self) -> ProgressReport:
        """Build the verdict from everything scanned so far."""
        self._finalize(self._current)
        self._current = None

        compared = self.retained[-self._max_windows:]
        total_results = sum(len(w.results) for w in compared)
        new_turn_content = any(w.has_text for w in compared)

        digest_sets = [{r.digest for r in w.results} for w in compared]
        common: set[str] = set()
        if digest_sets:
            common = set(digest_sets[0])
            for digests in digest_sets[1:]:
                common &= digests

        repeated: Optional[ToolResult] = None
        repeated_windows = 0
        if common and compared:
            for result in reversed(compared[-1].results):
                if result.digest in common:
                    repeated = result
                    break
            if repeated is not None:
                repeated_windows = sum(
                    1 for digests in digest_sets if repeated.digest in digests
                )

        if len(compared) < self._max_windows:
            verdict = VERDICT_ACTIVE
            insufficient = True
            reason = (
                f"insufficient windows ({len(compared)} comparable, "
                f"{self._max_windows} required)"
            )
        elif repeated is not None and not new_turn_content:
            verdict = VERDICT_NO_PROGRESS
            insufficient = False
            reason = (
                f"same tool result in {len(compared)}/{len(compared)} windows; "
                f"no new turn content"
            )
        elif repeated is not None:
            verdict = VERDICT_ACTIVE
            insufficient = False
            reason = (
                f"same tool result in {len(compared)}/{len(compared)} windows, "
                f"but new turn content appeared"
            )
        else:
            verdict = VERDICT_ACTIVE
            insufficient = False
            reason = f"no tool result repeated across all {len(compared)} windows"

        return ProgressReport(
            verdict=verdict,
            reason=reason,
            windows=compared,
            repeated=repeated,
            repeated_windows=repeated_windows,
            new_turn_content=new_turn_content,
            insufficient_windows=insufficient,
            last_turn_ms=self.last_turn_ms,
            total_results=total_results,
            call_hint=self._call_hint(compared),
        )

    def _call_hint(self, compared: list[Window]) -> Optional[str]:
        """The same tool call repeated across every compared window.

        Advisory only: the verdict never depends on it.  It catches the
        loop whose *output* carries a changing element (a timestamp), where
        the result digests never match.
        """
        if len(compared) < 2:
            return None
        signature_sets = [
            {call.signature for call in self._calls.get(w.index, [])}
            for w in compared
        ]
        common_calls: set[str] = set()
        if signature_sets:
            common_calls = set(signature_sets[0])
            for signatures in signature_sets[1:]:
                common_calls &= signatures
        if not common_calls:
            return None
        for window in reversed(compared):
            for call in reversed(self._calls.get(window.index, [])):
                if call.signature in common_calls:
                    if call.preview:
                        return f"{call.tool} ({call.preview})"
                    return call.tool
        return None


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------

def analyze_stream(
    events: Iterable[dict],
    *,
    windows: int = DEFAULT_WINDOWS,
    results: int = DEFAULT_RESULTS,
) -> ProgressReport:
    """Analyse a parsed event stream (pure: no I/O).

    ``events`` is an iterable of decoded event objects in stream order.
    """
    scanner = _StreamScanner(max_results=results, max_windows=windows)
    for event in events:
        if isinstance(event, dict):
            scanner.feed(event)
    return scanner.report()


def iter_events(path: Path) -> Iterator[dict]:
    """Yield the interesting events of a pi event file, in order.

    Only the boundary events the analysis needs are parsed; the bulk
    ``message_update`` deltas are skipped by a cheap substring test.
    """
    try:
        handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return
    with handle:
        for raw in handle:
            if not any(token in raw for token in _INTERESTING_TOKENS):
                continue
            line = raw.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(event, dict):
                yield event


def analyze_job(
    job_id: str,
    *,
    windows: int = DEFAULT_WINDOWS,
    results: int = DEFAULT_RESULTS,
) -> ProgressReport:
    """Analyse the event stream of a stored job.

    Reads ``~/.pi/agent/subagent-jobs/<id>/events.jsonl`` — the same file
    ``peek`` reads, so a live job (stream written live) and a finished job
    (truncated file) are both covered.  The file is never modified.
    """
    return analyze_stream(
        iter_events(_events_path(job_id)),
        windows=windows,
        results=results,
    )


__all__ = [
    "DEFAULT_RESULTS",
    "DEFAULT_WINDOWS",
    "MAX_RESULTS",
    "MAX_WINDOWS",
    "PREVIEW_CHARS",
    "VERDICT_ACTIVE",
    "VERDICT_NO_PROGRESS",
    "ProgressReport",
    "ToolResult",
    "Window",
    "analyze_job",
    "analyze_stream",
    "iter_events",
    "normalize_text",
    "result_digest",
]
