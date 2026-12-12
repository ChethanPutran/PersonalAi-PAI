"""Do not run the same invoke twice (ISS-0018).

The backend sends every invoke with an ``idempotency_key`` that stays the same across retries and recovery re-sends
(a new ``request_id`` each time). Without a memory of it here, a resend after a lost ack or a reconnect ran the plugin
a second time: two emails, two issues, two files.

* A key that is RUNNING: the new request joins the run and gets its result.
* A key that SUCCEEDED recently: the new request gets the stored result, nothing runs.
* A key that failed, timed out or was cancelled is forgotten at once: a retry is meant to run again.

Bounded (entries, age, result size), in memory: a restarted agent has no running work to join, and a finished result
older than ``ttl`` is not worth replaying.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

MAX_ENTRIES = 128
TTL_SECONDS = 600.0
MAX_RESULT_BYTES = 256 * 1024


def is_success(payload: Dict[str, Any]) -> bool:
    """A run worth replaying: the call worked AND the plugin did not report its own failure (``{"ok": false}``)."""
    if not payload.get("ok"):
        return False
    data = payload.get("data")
    return not (isinstance(data, dict) and data.get("ok") is False)


@dataclass
class _Entry:
    future: "asyncio.Future[Dict[str, Any]]"
    payload: Optional[Dict[str, Any]] = None
    done_at: float = field(default=0.0)


class InvokeDedup:
    def __init__(self, *, max_entries: int = MAX_ENTRIES, ttl: float = TTL_SECONDS,
                 max_result_bytes: int = MAX_RESULT_BYTES) -> None:
        self.max_entries, self.ttl, self.max_result_bytes = max_entries, ttl, max_result_bytes
        self._entries: "OrderedDict[str, _Entry]" = OrderedDict()

    def lookup(self, key: str) -> Optional[Tuple[str, Any]]:
        """``("done", payload)`` for a recent success, ``("running", future)`` for a run in progress, else None."""
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry.payload is not None:
            if time.monotonic() - entry.done_at > self.ttl:
                del self._entries[key]
                return None
            return "done", entry.payload
        return "running", entry.future

    def start(self, key: str) -> None:
        """Register a run that is starting now. Call :meth:`finish` exactly once (also on cancel / error)."""
        self._prune()
        self._entries[key] = _Entry(future=asyncio.get_running_loop().create_future())

    def finish(self, key: str, payload: Dict[str, Any]) -> None:
        """Hand the outcome to everyone who joined; keep it only when it is a success small enough to replay."""
        entry = self._entries.get(key)
        if entry is None:
            return
        if not entry.future.done():
            entry.future.set_result(payload)
        if is_success(payload) and self._small(payload):
            entry.payload, entry.done_at = payload, time.monotonic()
            self._entries.move_to_end(key)
        else:
            del self._entries[key]

    def _small(self, payload: Dict[str, Any]) -> bool:
        try:
            return len(json.dumps(payload, default=str)) <= self.max_result_bytes
        except (TypeError, ValueError):
            return False

    def _prune(self) -> None:
        """Drop expired results, then the oldest finished ones past the cap. A run in progress is never dropped."""
        now = time.monotonic()
        for k in [k for k, e in self._entries.items() if e.payload is not None and now - e.done_at > self.ttl]:
            del self._entries[k]
        for k in [k for k, e in self._entries.items() if e.payload is not None]:
            if len(self._entries) < self.max_entries:
                break
            del self._entries[k]
