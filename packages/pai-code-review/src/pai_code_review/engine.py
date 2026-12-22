"""The review loop: discover, chunk, review each chunk with the model, check the findings, verify them, write the report.

Everything it needs comes in through the constructor (config, a store, an ``LLM``, an optional ``Verifier``), so it runs the same
from the admin panel, a terminal or a test with a scripted model. Nothing here imports the PAI runtime.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from .checks import add_deduped, dedupe, quote_in_file
from .chunker import split_file
from .files import discover, read_text
from .llm import LLM
from .models import Chunk, Finding, Progress, ReviewConfig, finding_id, severity_rank
from .parse import extract_json, parse_findings
from .prompts import RETRY_NOTE, REVIEW_SYSTEM, review_user
from .report import render_issue_rows, render_json, render_markdown
from .store import RunStore
from .verify import Verifier

logger = logging.getLogger(__name__)
MAX_FINDINGS = 5000
REVIEW_MAX_TOKENS = 3000
MIN_CHUNKS_FOR_ETA = 3  # chunks that must finish before an ETA is shown
MAX_CACHED_FILES = 16
MIN_PROSE_REPLY_CHARS = 20  # a longer non-JSON reply is prose: ask again once
Meta = tuple[str, str, int, int]  # chunk id, path, start, end


class ReviewEngine:
    def __init__(
        self,
        config: ReviewConfig,
        root: Path,
        store: RunStore,
        llm: LLM,
        verifier: Verifier | None = None,
        *,
        retries: int = 3,
        call_timeout: float = 600.0,
        verify_timeout: float = 300.0,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        on_progress: Callable[[Progress], None] | None = None,
    ) -> None:
        self.config, self.root, self.store, self.llm, self.verifier = config, root, store, llm, verifier
        self.retries, self.call_timeout, self.verify_timeout = max(1, retries), call_timeout, verify_timeout
        self._clock, self._sleep, self._on_progress = clock, sleep, on_progress
        self.progress = Progress()
        self._stop = asyncio.Event()
        self._stop_reason = ""
        self._error = ""
        self._streak = 0
        self._found: list[Finding] = []
        self._files: OrderedDict[str, tuple[str, list[Chunk]]] = OrderedDict()
        self._deadline = 0.0

    # ------------------------------------------------------------------ control
    def request_stop(self, reason: str = "stopped") -> None:
        if not self._stop.is_set():
            self._stop_reason = reason
            self.progress.state = "stopping" if self.progress.state == "running" else self.progress.state
            self._stop.set()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def _fail(self, message: str) -> None:
        self._error = message[:300]
        self.request_stop("failed")

    def _past_deadline(self) -> bool:
        if self._deadline and self._clock() >= self._deadline:
            self.request_stop("deadline reached")
            return True
        return False

    def _publish(self) -> None:
        p = self.progress
        p.updated_at = self._clock()
        p.findings = len(self._found)
        done_now = max(0, p.chunks_done - p.chunks_skipped) + p.chunks_failed
        left = p.chunks_total - p.chunks_done - p.chunks_failed
        elapsed = p.updated_at - p.started_at
        p.eta_s = (
            round(elapsed / done_now * left, 0)
            if done_now >= MIN_CHUNKS_FOR_ETA and left > 0 and p.state == "running"
            else None
        )
        try:
            self.store.save_state(p.to_json())
        except OSError as exc:  # never carry on without saving: a run that cannot be resumed is worthless
            self._fail(f"cannot save progress: {exc}")
        if self._on_progress:
            try:
                self._on_progress(p)
            except Exception as exc:  # noqa: BLE001 - a broken progress listener must not stop the run
                logger.debug("code review: progress callback failed: %s", exc)

    # ------------------------------------------------------------------ chunks (metadata only; the text is re-read when needed)
    def _chunks_of(self, rel: str) -> list[Chunk]:
        if rel not in self._files:
            if len(self._files) >= MAX_CACHED_FILES:
                self._files.popitem(last=False)
            text = read_text(self.root, rel)
            self._files[rel] = (text, split_file(rel, text, self.config.chunk_chars))
        return self._files[rel][1]

    def _text_of(self, rel: str) -> str:
        self._chunks_of(rel)
        return self._files[rel][0]

    def _plan(self, files: list[str]) -> list[Meta]:
        metas: list[Meta] = []
        for rel in files:
            try:
                for c in self._chunks_of(rel):
                    metas.append((c.id, c.path, c.start, c.end))
            except Exception as exc:  # noqa: BLE001 - an unreadable file is skipped, not fatal
                logger.debug("code review: skipping unreadable file %s: %s", rel, exc)
                continue
        self._files.clear()
        return metas

    # ------------------------------------------------------------------ run
    async def run(self) -> Progress:
        p = self.progress
        prior = self.store.load_state()
        p.state, p.started_at = "running", self._clock()
        p.dropped_unquoted = int(prior.get("dropped_unquoted") or 0)
        p.llm_calls = int(prior.get("llm_calls") or 0)
        self._deadline = p.started_at + self.config.max_hours * 3600 if self.config.max_hours else 0.0
        try:
            files, _ = await asyncio.to_thread(discover, self.config, self.root)
            p.files_total = len(files)
            self._publish()
            metas = await asyncio.to_thread(self._plan, files)
            p.chunks_total = len(metas)
            for f in self.store.findings():
                add_deduped(self._found, f)
            done = self.store.done_chunks()
            pending = [m for m in metas if m[0] not in done]
            p.chunks_skipped = len(metas) - len(pending)
            p.chunks_done = p.chunks_skipped
            self._publish()
            await self._review_phase(pending)
            if not self._stop.is_set():
                await self._verify_phase()
            p.state = ("failed" if self._error else "stopped") if self._stop.is_set() else "done"
            p.error = self._error or (
                self._stop_reason if p.state == "stopped" and self._stop_reason != "stopped" else ""
            )
        except asyncio.CancelledError:
            p.state, p.error = "stopped", "interrupted"
            raise
        except Exception as exc:  # noqa: BLE001
            p.state, p.error = "failed", f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            p.current = ""
            self._publish()
            self._write_reports()
        return p

    # ------------------------------------------------------------------ review
    async def _review_phase(self, pending: list[Meta]) -> None:
        queue: asyncio.Queue[Meta] = asyncio.Queue()
        for m in pending:
            queue.put_nowait(m)

        async def worker() -> None:
            while not self._stop.is_set() and not self._past_deadline():
                try:
                    meta = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                await self._review_one(meta)

        await asyncio.gather(*(worker() for _ in range(max(1, self.config.workers))))

    async def _call(self, system: str, user: str, max_tokens: int, timeout: float) -> str:
        self.progress.llm_calls += 1
        return await asyncio.wait_for(self.llm.complete(system, user, max_tokens=max_tokens), timeout=timeout)

    async def _backoff(self, attempt: int) -> None:
        await self._sleep(min(30.0, 2.0**attempt + random.random()))

    async def _review_one(self, meta: Meta) -> None:
        cid, rel, start, end = meta
        p = self.progress
        p.current = f"{rel}:{start}-{end}"
        t0 = self._clock()
        try:
            chunk = next((c for c in self._chunks_of(rel) if c.id == cid), None)
        except Exception as exc:  # noqa: BLE001
            chunk, err = None, str(exc)
        if chunk is None:  # the file changed or went away since the plan: skip, it is not a failure
            p.chunks_total -= 1
            self._publish()
            return
        user = review_user(chunk, self.config)
        reply, err = "", ""
        for attempt in range(self.retries):
            if self._stop.is_set():
                return
            try:
                reply = await self._call(
                    REVIEW_SYSTEM,
                    user + (RETRY_NOTE if attempt and err == "format" else ""),
                    REVIEW_MAX_TOKENS,
                    self.call_timeout,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {str(exc)[:160]}"
                if attempt + 1 < self.retries:
                    await self._backoff(attempt)
                continue
            if extract_json(reply) is None and attempt + 1 < self.retries and len(reply) > MIN_PROSE_REPLY_CHARS:
                err = "format"  # prose instead of JSON: ask again once with a reminder
                continue
            err = ""
            break
        if err:
            p.chunks_failed += 1
            self.store.add_chunk(cid, findings=0, ms=(self._clock() - t0) * 1000, failed=err[:200])
            self._streak += 1
            if self._streak >= self.config.max_consecutive_failures:
                self._fail(f"{self._streak} model calls failed in a row; last: {err}")
            self._publish()
            return
        self._streak = 0
        kept = self._take(reply, chunk)
        self.store.add_chunk(cid, findings=kept, ms=(self._clock() - t0) * 1000)
        p.chunks_done += 1
        self._publish()

    def _take(self, reply: str, chunk: Chunk) -> int:
        """Check the model's findings against the real file, drop invented ones, dedupe, store. Returns how many were kept."""
        text = self._text_of(chunk.path)
        kept = 0
        for raw in parse_findings(reply, chunk, self.config.max_findings_per_chunk):
            if raw["category"] not in self.config.categories or severity_rank(raw["severity"]) > severity_rank(
                self.config.min_severity
            ):
                continue
            if not quote_in_file(text, raw["quote"], raw["line"]):
                self.progress.dropped_unquoted += 1
                continue
            if len(self._found) >= MAX_FINDINGS:
                break
            f = Finding(id=finding_id(raw["path"], raw["line"], raw["claim"]), chunk_id=chunk.id, **raw)
            if add_deduped(self._found, f):
                self.store.add_finding(f)
                kept += 1
        return kept

    # ------------------------------------------------------------------ verify
    async def _verify_phase(self) -> None:
        verifier = self.verifier
        if verifier is None or self.config.verify == "none":
            return
        todo = sorted(
            (f for f in dedupe(self.store.findings()) if f.verdict == "pending"),
            key=lambda f: (severity_rank(f.severity), f.path, f.line),
        )
        self.progress.verify_total = len(todo) + self.progress.verified
        self._streak = 0
        queue: asyncio.Queue[Finding] = asyncio.Queue()
        for f in todo:
            queue.put_nowait(f)

        async def worker() -> None:
            while not self._stop.is_set() and not self._past_deadline():
                try:
                    f = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                self.progress.current = f"checking {f.path}:{f.line}"
                err = ""
                for attempt in range(2):
                    try:
                        self.progress.llm_calls += 1
                        v = await asyncio.wait_for(verifier.verify(f), timeout=self.verify_timeout)
                        self.store.add_verdict(f.id, v.verdict, v.reason, v.failing_input)
                        self.progress.verified += 1
                        self._streak = 0
                        err = ""
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        err = f"{type(exc).__name__}: {str(exc)[:160]}"
                        if attempt == 0:
                            await self._backoff(0)
                if err:  # stays unchecked; counted against the breaker
                    self._streak += 1
                    if self._streak >= self.config.max_consecutive_failures:
                        self._fail(f"{self._streak} checks failed in a row; last: {err}")
                self._publish()

        await asyncio.gather(*(worker() for _ in range(max(1, min(self.config.workers, 4)))))

    # ------------------------------------------------------------------ reports
    def _write_reports(self) -> None:
        try:
            findings = dedupe(self.store.findings())
            prog = self.progress.to_json()
            self.store.write_report("report.md", render_markdown(self.config, findings, prog))
            self.store.write_report("report.json", render_json(self.config, findings, prog))
            self.store.write_report("issues.md", render_issue_rows(findings))
        except Exception as exc:  # noqa: BLE001
            self.progress.error = self.progress.error or f"report not written: {type(exc).__name__}"
