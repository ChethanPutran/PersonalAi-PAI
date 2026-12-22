"""One run on disk: append-only JSONL (a torn last line is ignored), atomic state file, reports written beside it."""

from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .models import SCHEMA_VERSION, Finding, ReviewConfig, ReviewError

RUN_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")


def new_run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(3)


def valid_run_id(run_id: str) -> bool:
    return bool(RUN_ID.match(str(run_id or "")))


class RunStore:
    """Files of one run. Thread-safe appends (the engine writes from one event loop but reports may be read concurrently)."""

    def __init__(self, folder: Path) -> None:
        self.dir = Path(folder)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ low level
    def _path(self, name: str) -> Path:
        return self.dir / name

    def _append(self, name: str, obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False, default=str) + "\n"
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self._path(name), "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())

    def _read(self, name: str) -> Iterator[dict[str, Any]]:
        try:
            fh = open(self._path(name), encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return
        with fh:
            for raw in fh:
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue  # a torn or corrupt line: ignore it, keep the rest
                if isinstance(obj, dict):
                    yield obj

    def _write_atomic(self, name: str, text: str) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=f".{name}-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self._path(name))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # ------------------------------------------------------------------ config and state
    def init(self, config: ReviewConfig, *, owner: str = "") -> None:
        self._write_atomic(
            "config.json",
            json.dumps(
                {"schema": SCHEMA_VERSION, "created": time.time(), "owner": owner, "config": config.to_json()}, indent=1
            ),
        )

    def load_config(self) -> ReviewConfig:
        try:
            data = json.loads(self._path("config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ReviewError("this run has no readable config") from exc
        if int(data.get("schema") or 0) > SCHEMA_VERSION:
            raise ReviewError("this run was written by a newer version")
        return ReviewConfig.from_json(data.get("config") or {})

    def meta(self) -> dict[str, Any]:
        try:
            d = json.loads(self._path("config.json").read_text(encoding="utf-8"))
            return {"created": d.get("created"), "owner": d.get("owner", "")}
        except (OSError, ValueError):
            return {}

    def save_state(self, state: dict[str, Any]) -> None:
        self._write_atomic("state.json", json.dumps(state, indent=1, default=str))

    def load_state(self) -> dict[str, Any]:
        try:
            d = json.loads(self._path("state.json").read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    # ------------------------------------------------------------------ results
    def add_chunk(self, chunk_id: str, *, findings: int, ms: float, failed: str = "") -> None:
        self._append(
            "chunks.jsonl",
            {"id": chunk_id, "findings": findings, "ms": round(ms, 1), **({"failed": failed} if failed else {})},
        )

    def done_chunks(self) -> set[str]:
        """Chunks reviewed successfully. A chunk recorded as failed is NOT done: resume tries it again."""
        return {c["id"] for c in self._read("chunks.jsonl") if c.get("id") and not c.get("failed")}

    def add_finding(self, f: Finding) -> None:
        self._append("findings.jsonl", f.to_json())

    def add_verdict(self, finding_id: str, verdict: str, reason: str, failing_input: str) -> None:
        self._append(
            "verdicts.jsonl", {"id": finding_id, "verdict": verdict, "reason": reason, "failing_input": failing_input}
        )

    def findings(self) -> list[Finding]:
        """Findings with their latest verdict applied, in the order found."""
        by_id: dict[str, Finding] = {}
        for raw in self._read("findings.jsonl"):
            try:
                f = Finding.from_json(raw)
            except TypeError:
                continue
            by_id[f.id] = f
        for v in self._read("verdicts.jsonl"):
            match = by_id.get(str(v.get("id")))
            if match is not None and v.get("verdict") in ("yes", "no", "unsure", "skipped"):
                match.verdict, match.verdict_reason, match.failing_input = (
                    v["verdict"],
                    str(v.get("reason") or ""),
                    str(v.get("failing_input") or ""),
                )
        return list(by_id.values())

    # ------------------------------------------------------------------ reports
    def write_report(self, name: str, text: str) -> None:
        self._write_atomic(name, text)

    def read_report(self, name: str) -> str | None:
        try:
            return self._path(name).read_text(encoding="utf-8")
        except OSError:
            return None


def list_runs(base: Path) -> list[dict[str, Any]]:
    """Summaries of the runs under ``base``, newest first."""
    out = []
    try:
        entries = sorted((p for p in Path(base).iterdir() if p.is_dir() and valid_run_id(p.name)), reverse=True)
    except OSError:
        return []
    for p in entries:
        st = RunStore(p)
        out.append({"id": p.name, **st.meta(), "progress": st.load_state()})
    return out
