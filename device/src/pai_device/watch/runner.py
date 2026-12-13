"""Runs the watches the backend gave this device: one small task per watch."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .checks import Compiled, ProcessLister, SpecError, WatchState, evaluate, validate_spec

logger = logging.getLogger(__name__)

Send = Callable[[dict[str, Any]], Awaitable[None]]


class _One:
    def __init__(self, spec_raw: dict[str, Any], compiled: Compiled) -> None:
        self.spec_raw = spec_raw
        self.compiled = compiled
        self.state = WatchState()
        self.task: asyncio.Task | None = None


class WatchRunner:
    def __init__(
        self,
        send: Send,
        path_refusal: Callable[[str], str | None],
        *,
        device_patterns: Callable[[], Any | None] | None = None,
        context_refusal: Callable[[str], str | None] | None = None,
        procs: ProcessLister | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._send = send
        self._background: set[asyncio.Task[None]] = set()  # fire-and-forget reports, kept so they are not collected
        self._refusal = path_refusal
        self._patterns = device_patterns or (lambda: None)
        # Failure context follows the channel rules (Files plugin installed, folder allowed). Without a rule: refused.
        self._context_refusal = context_refusal or (lambda _p: "this device is not set up to save log lines")
        self._procs = procs or ProcessLister()
        self._clock = clock
        self._sleep = sleep
        self._watches: dict[str, _One] = {}

    def ids(self) -> list[str]:
        return sorted(self._watches)

    def set_watches(self, watches: list[dict[str, Any]]) -> None:
        """The backend's full list: start new ones, restart changed ones, stop the ones that are gone."""
        wanted: dict[str, dict[str, Any]] = {}
        for w in watches or []:
            if isinstance(w, dict) and isinstance(w.get("id"), str) and isinstance(w.get("spec"), dict):
                wanted[w["id"]] = w["spec"]
        for wid in [i for i in self._watches if i not in wanted or self._watches[i].spec_raw != wanted[i]]:
            self._stop(wid)
        for wid, spec in wanted.items():
            if wid in self._watches:
                continue
            try:
                compiled = validate_spec(spec)
            except SpecError as exc:  # tell the user why instead of silently doing nothing
                logger.warning("watch %s refused: %s", wid, exc)
                report = asyncio.ensure_future(
                    self._report(wid, {"condition": "error", "detail": f"this device refused the watch: {exc}"})
                )
                self._background.add(report)
                report.add_done_callback(self._background.discard)
                continue
            one = _One(spec, compiled)
            one.task = asyncio.create_task(self._loop(wid, one), name=f"watch:{wid}")
            self._watches[wid] = one

    def _stop(self, wid: str) -> None:
        one = self._watches.pop(wid, None)
        if one and one.task:
            one.task.cancel()

    async def shutdown(self) -> None:
        tasks = [o.task for o in self._watches.values() if o.task]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._watches.clear()

    async def _report(self, wid: str, body: dict[str, Any]) -> None:
        try:
            await self._send({"type": "event", "event": "watch.report", "watch_id": wid, **body})
        except Exception as exc:  # noqa: BLE001 - offline: a terminal report is repeated next interval
            logger.debug("watch %s: report not sent: %s", wid, exc)

    async def check_once(self, wid: str) -> dict[str, Any] | None:
        one = self._watches.get(wid)
        if one is None:
            return None
        body = await asyncio.to_thread(
            evaluate, one.compiled, one.state, now=self._clock(), procs=self._procs, path_refusal=self._refusal
        )
        if (
            body.get("condition") in ("finished", "error")
            and one.compiled.context_lines
            and one.compiled.log_path
            and "context" not in body
        ):
            # Imported here: context -> channels.redact -> files_policy -> watch.policy would be a cycle at import time.
            from .context import capture_failure_context

            # Once, with the final report (``body`` is the stored final report, so a repeat carries it too).
            body["context"] = await asyncio.to_thread(
                capture_failure_context,
                one.compiled.log_path,
                one.compiled.context_lines,
                refusal=self._context_refusal,
                device_patterns=self._patterns(),
            )
        await self._report(wid, body)
        return body

    async def _loop(self, wid: str, one: _One) -> None:
        while True:
            try:
                await self.check_once(wid)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # one bad check must not end the watch
                logger.exception("watch %s check failed", wid)
                await self._report(wid, {"condition": "ok", "detail": f"the last check failed: {type(exc).__name__}"})
            await self._sleep(one.compiled.interval)
