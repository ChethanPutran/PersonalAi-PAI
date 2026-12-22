"""PAI wiring for the code review: one active run at a time, run folders under the admin history folder, the model chosen by
``llm_routes.admin_code_review``, usage attributed to the admin who started it. The engine itself knows none of this."""

from __future__ import annotations

import asyncio
import builtins
import os
import shutil
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from loguru import logger

from pai_code_review.engine import ReviewEngine
from pai_code_review.files import discover, resolve_root
from pai_code_review.models import Finding, ReviewConfig, ReviewError, parse_config, severity_rank
from pai_code_review.store import RunStore, list_runs, new_run_id, valid_run_id
from pai_code_review.verify import AdminAIVerifier, DirectVerifier, RepoView, Verifier

MAX_LISTED_FINDINGS = 500


class RouterLLM:
    """The engine's ``LLM`` on top of PAI's ``LLMRouter`` (the same model the admin AI uses)."""

    def __init__(self, router: Any, route: str, temperature: float = 0.1) -> None:
        self.router, self.route, self.temperature = router, route, temperature

    async def complete(self, system: str, user: str, *, max_tokens: int) -> str:
        from pai.llm.models import LLMMessage, LLMRequest

        resp = await self.router.generate_request(
            LLMRequest(
                messages=[LLMMessage("system", system), LLMMessage("user", user)],
                temperature=self.temperature,
                max_tokens=max_tokens,
            ),
            route=self.route,
        )
        return resp.content or ""


class _Active:
    def __init__(self, run_id: str, engine: ReviewEngine, task: asyncio.Task[Any], admin_id: str) -> None:
        self.run_id, self.engine, self.task, self.admin_id = run_id, engine, task, admin_id


class ReviewService:
    def __init__(
        self,
        base: Path,
        default_root: Path,
        *,
        llm: Any,
        admin_ai: Any = None,
        audit: Callable[..., None] | None = None,
        allowed_roots: Sequence[str] | None = None,
        admin_ai_root: Path | None = None,
    ) -> None:
        self.base = Path(base)
        self.default_root = Path(default_root).resolve()
        self.llm, self.admin_ai, self._audit = llm, admin_ai, audit
        self.allowed_roots = list(allowed_roots) if allowed_roots else [str(self.default_root)]
        self.admin_ai_root = Path(admin_ai_root).resolve() if admin_ai_root else self.default_root
        self._active: _Active | None = None

    # ------------------------------------------------------------------ helpers
    def audit(self, admin_id: str, action: str, **detail: Any) -> None:
        if self._audit:
            try:
                self._audit(admin_id, action, **detail)
            except Exception:  # noqa: BLE001
                logger.warning("code review: audit failed for {}", action)

    def _folder(self, run_id: str) -> Path:
        if not valid_run_id(run_id):
            raise ReviewError("unknown run")
        p = self.base / run_id
        if not p.is_dir():
            raise ReviewError("unknown run")
        return p

    def running(self) -> bool:
        return self._active is not None and not self._active.task.done()

    # ------------------------------------------------------------------ start / resume / stop
    async def _launch(self, run_id: str, store: RunStore, config: ReviewConfig, admin_id: str) -> None:
        root = resolve_root(config.root, self.allowed_roots)
        verifier: Verifier | None = None
        if config.verify == "direct":
            files, _ = await asyncio.to_thread(discover, config, root)
            verifier = DirectVerifier(self.llm, RepoView(root, files))
        elif config.verify == "admin":
            if self.admin_ai is None or root != self.admin_ai_root:
                raise ReviewError("the Admin AI check can only read PAI's own source; use 'direct' for another folder")
            ai = self.admin_ai
            verifier = AdminAIVerifier(lambda q: ai.ask(user_id=admin_id, question=q))
        engine = ReviewEngine(config, root, store, self.llm, verifier)
        from pai.llm.cost import current_user

        current_user.set(admin_id)  # the model calls count as this admin's own usage
        task = asyncio.create_task(engine.run(), name=f"code_review:{run_id}")
        self._active = _Active(run_id, engine, task, admin_id)

    async def start(self, admin_id: str, data: dict[str, Any]) -> dict[str, Any]:
        if self.running():
            raise ReviewError(f"a review is already running ({self._active.run_id}); stop it first")
        config = parse_config(data or {}, default_root=str(self.default_root))
        root = resolve_root(config.root, self.allowed_roots)
        config = replace(config, root=str(root))
        files, _ = await asyncio.to_thread(discover, config, root)
        if not files:
            raise ReviewError("nothing to review: no file matches the folders and patterns")
        run_id = new_run_id()
        store = RunStore(self.base / run_id)
        store.init(config, owner=admin_id)
        await self._launch(run_id, store, config, admin_id)
        self.audit(
            admin_id, "code_review.start", run_id=run_id, root=config.root, files=len(files), verify=config.verify
        )
        return {"id": run_id, "files": len(files)}

    async def resume(self, admin_id: str, run_id: str) -> dict[str, Any]:
        if self.running():
            raise ReviewError(f"a review is already running ({self._active.run_id}); stop it first")
        store = RunStore(self._folder(run_id))
        await self._launch(run_id, store, store.load_config(), admin_id)
        self.audit(admin_id, "code_review.resume", run_id=run_id)
        return {"id": run_id}

    def stop(self, admin_id: str, run_id: str) -> bool:
        self._folder(run_id)
        if self._active and self._active.run_id == run_id and not self._active.task.done():
            self._active.engine.request_stop("stopped by admin")
            self.audit(admin_id, "code_review.stop", run_id=run_id)
            return True
        return False

    async def shutdown(self) -> None:
        if self._active and not self._active.task.done():
            self._active.engine.request_stop("server stopping")
            try:
                await asyncio.wait_for(asyncio.shield(self._active.task), timeout=5)
            except (TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                self._active.task.cancel()

    # ------------------------------------------------------------------ reading
    def list(self) -> builtins.list[dict[str, Any]]:
        runs = list_runs(self.base)
        for r in runs:
            if self._active and self._active.run_id == r["id"] and not self._active.task.done():
                r["progress"] = self._active.engine.progress.to_json()
            r["running"] = bool(self._active and self._active.run_id == r["id"] and not self._active.task.done())
        return runs

    def get(self, run_id: str) -> dict[str, Any]:
        store = RunStore(self._folder(run_id))
        live = self._active is not None and self._active.run_id == run_id and not self._active.task.done()
        progress = self._active.engine.progress.to_json() if live else store.load_state()
        if not live and progress.get("state") in ("running", "stopping"):
            progress = {
                **progress,
                "state": "stopped",
                "error": progress.get("error") or "interrupted (the server restarted)",
            }
        cfg = store.load_config()
        return {
            "id": run_id,
            "running": live,
            "progress": progress,
            "config": {**cfg.to_json(), "rules": bool(cfg.rules)},
            **store.meta(),
        }

    def findings(
        self, run_id: str, *, verdict: str = "", severity: str = "", path: str = "", limit: int = MAX_LISTED_FINDINGS
    ) -> builtins.list[dict[str, Any]]:
        from pai_code_review.checks import dedupe

        out: list[Finding] = dedupe(RunStore(self._folder(run_id)).findings())
        if verdict:
            out = [f for f in out if f.verdict == verdict]
        if severity:
            out = [f for f in out if f.severity == severity]
        if path:
            out = [f for f in out if path.lower() in f.path.lower()]
        out.sort(
            key=lambda f: (
                {"yes": 0, "unsure": 1, "pending": 2, "skipped": 3, "no": 4}.get(f.verdict, 5),
                severity_rank(f.severity),
                f.path,
                f.line,
            )
        )
        return [f.to_json() for f in out[: max(1, min(MAX_LISTED_FINDINGS, limit))]]

    def report(self, run_id: str, fmt: str) -> dict[str, str]:
        name, media = {
            "md": ("report.md", "text/markdown"),
            "json": ("report.json", "application/json"),
            "issues": ("issues.md", "text/markdown"),
        }.get(fmt, (None, None))
        if name is None:
            raise ReviewError("format must be md, json or issues")
        text = RunStore(self._folder(run_id)).read_report(name)
        if text is None:
            raise ReviewError("this run has no report yet")
        return {"text": text, "media": media, "name": f"code-review-{run_id}-{name}"}

    def delete(self, admin_id: str, run_id: str) -> None:
        folder = self._folder(run_id)
        if self._active and self._active.run_id == run_id and not self._active.task.done():
            raise ReviewError("this run is still going; stop it first")
        shutil.rmtree(folder, ignore_errors=True)
        self.audit(admin_id, "code_review.delete", run_id=run_id)


def allowed_roots_from_env(default: Path) -> list[str]:
    """The repository PAI runs from, plus any folders in ``PAI_CODE_REVIEW_ROOTS`` (path-separated): the only places a review may read."""
    extra = [p for p in os.environ.get("PAI_CODE_REVIEW_ROOTS", "").split(os.pathsep) if p.strip()]
    return [str(default), *extra]
