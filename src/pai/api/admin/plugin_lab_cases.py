"""Saved LLM test cases for the admin Plugin Lab (PAI-PLG-014): a prompt plus the capability it should lead to.

Re-running them after editing a plugin's manifest descriptions is a regression check on how well the planner picks the
plugin. One small JSON file (dev tool, a few dozen cases at most), written atomically; never holds credentials or results
beyond the last verdict.
"""

from __future__ import annotations

import builtins
import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

MAX_CASES = 200
MAX_PROMPT = 2000


class CaseError(ValueError):
    """A case that cannot be saved (bad input or the store is full)."""


def judge(used: list[str], outside: list[str], plugin_caps: list[str], expected: str | None) -> bool:
    """A case passes when the planner chose the expected capability (or, with none expected, any capability of the plugin)
    and nothing outside the plugin besides chat."""
    chose = (expected in used) if expected else any(c in plugin_caps for c in used)
    return bool(chose and not outside)


class CaseStore:
    def __init__(self, path: str | os.PathLike) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ io
    def _load(self) -> builtins.list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return []
        return (
            [c for c in data.get("cases", []) if isinstance(c, dict) and c.get("id")] if isinstance(data, dict) else []
        )

    def _save(self, cases: builtins.list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".cases-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"cases": cases}, fh, indent=2)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    # ----------------------------------------------------------------- api
    def list(self, plugin_id: str | None = None) -> builtins.list[dict[str, Any]]:
        with self._lock:
            cases = self._load()
        return [c for c in cases if plugin_id is None or c["plugin_id"] == plugin_id]

    def get(self, case_id: str) -> dict[str, Any] | None:
        return next((c for c in self.list() if c["id"] == case_id), None)

    def add(
        self, *, plugin_id: str, name: str, prompt: str, expected_capability: str | None, restrict: bool
    ) -> dict[str, Any]:
        prompt = (prompt or "").strip()
        if not prompt:
            raise CaseError("A case needs a prompt")
        if len(prompt) > MAX_PROMPT:
            raise CaseError(f"The prompt is longer than {MAX_PROMPT} characters")
        with self._lock:
            cases = self._load()
            if len(cases) >= MAX_CASES:
                raise CaseError(f"At most {MAX_CASES} cases are kept: delete some first")
            case = {
                "id": f"case-{uuid.uuid4().hex[:10]}",
                "plugin_id": plugin_id,
                "name": (name or prompt)[:80].strip(),
                "prompt": prompt,
                "expected_capability": expected_capability or None,
                "restrict": bool(restrict),
                "created_at": time.time(),
                "last_result": None,
            }
            cases.append(case)
            self._save(cases)
        return case

    def delete(self, case_id: str) -> bool:
        with self._lock:
            cases = self._load()
            kept = [c for c in cases if c["id"] != case_id]
            if len(kept) == len(cases):
                return False
            self._save(kept)
        return True

    def record(self, case_id: str, result: dict[str, Any]) -> None:
        """Keep the last verdict on the case (small: no plan, no reply)."""
        with self._lock:
            cases = self._load()
            for c in cases:
                if c["id"] == case_id:
                    c["last_result"] = result
            self._save(cases)
