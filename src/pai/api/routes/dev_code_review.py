"""Code Review: start, watch, stop and read an overnight model review of a codebase. DEVELOPMENT SERVERS ONLY.

Design: design_docs/07_observability/code_review.md (PAI-OBS-008). Every route answers 404 unless ``app.environment ==
"development"`` AND ``admin.dev_tools`` is on (same gate as the Plugin Lab), and needs an admin. Nothing here edits, runs or
imports the reviewed code; reports are written under ``admin.history_dir``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field

from pai.api.dependencies import get_current_admin
from pai.api.routes.dev_plugins import require_dev_tools
from pai.app_context import PAIAppContext, get_app_context
from pai.code_review.models import ReviewError
from pai.code_review.service import ReviewService, RouterLLM, allowed_roots_from_env

router = APIRouter(prefix="/system/dev/code-review", tags=["dev-code-review"])
_GUARDS = [Depends(require_dev_tools), Depends(get_current_admin)]

REPO_ROOT = Path(__file__).resolve().parents[4]  # src/pai/api/routes/dev_code_review.py -> the repository


class StartBody(BaseModel):
    root: str | None = Field(default=None, max_length=500)
    paths: str | None = Field(default=None, max_length=1000)  # comma-separated folders/files under the root
    include: str | None = Field(default=None, max_length=500)
    exclude: str | None = Field(default=None, max_length=500)
    rules: str | None = Field(default=None, max_length=4000)
    verify: str | None = Field(default=None, max_length=10)  # direct | admin | none
    categories: str | None = Field(default=None, max_length=200)
    workers: int | None = Field(default=None, ge=1, le=8)
    max_hours: float | None = Field(default=None, ge=0, le=72)
    max_files: int | None = Field(default=None, ge=1, le=20000)
    min_severity: str | None = Field(default=None, max_length=8)


def service(context: PAIAppContext) -> ReviewService:
    svc = getattr(context, "_code_review", None)
    if svc is None:
        from pai.common.enums.llm import LLMRouteName

        svc = ReviewService(
            Path(context.admin.config.history_dir) / "code_review",
            REPO_ROOT,
            llm=RouterLLM(context.orchestrator.planner.llm, LLMRouteName.ADMIN_CODE_REVIEW),
            admin_ai=getattr(context, "admin_ai", None),
            audit=context.admin.audit,
            allowed_roots=allowed_roots_from_env(REPO_ROOT),
        )
        object.__setattr__(context, "_code_review", svc)
    return svc


def _bad(exc: ReviewError) -> HTTPException:
    return HTTPException(422, str(exc))


@router.get("/defaults", dependencies=_GUARDS)
async def defaults(context: PAIAppContext = Depends(get_app_context)) -> dict[str, Any]:
    svc = service(context)
    return {
        "root": str(svc.default_root),
        "allowed_roots": svc.allowed_roots,
        "can_use_admin_ai": svc.admin_ai is not None,
        "running": svc.running(),
    }


@router.post("/runs", status_code=202, dependencies=_GUARDS)
async def start(
    body: StartBody, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    try:
        return await service(context).start(
            admin_id, {k: v for k, v in body.model_dump().items() if v not in (None, "")}
        )
    except ReviewError as exc:
        raise _bad(exc) from exc


@router.get("/runs", dependencies=_GUARDS)
async def list_runs(context: PAIAppContext = Depends(get_app_context)) -> dict[str, Any]:
    return {"runs": service(context).list()}


@router.get("/runs/{run_id}", dependencies=_GUARDS)
async def get_run(run_id: str, context: PAIAppContext = Depends(get_app_context)) -> dict[str, Any]:
    try:
        return service(context).get(run_id)
    except ReviewError as exc:
        raise HTTPException(404, "Not Found") from exc


@router.get("/runs/{run_id}/findings", dependencies=_GUARDS)
async def findings(
    run_id: str,
    verdict: str = Query("", max_length=10),
    severity: str = Query("", max_length=8),
    path: str = Query("", max_length=200),
    limit: int = Query(200, ge=1, le=500),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    try:
        return {
            "findings": service(context).findings(run_id, verdict=verdict, severity=severity, path=path, limit=limit)
        }
    except ReviewError as exc:
        raise HTTPException(404, "Not Found") from exc


@router.post("/runs/{run_id}/stop", dependencies=_GUARDS)
async def stop(
    run_id: str, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    try:
        return {"stopping": service(context).stop(admin_id, run_id)}
    except ReviewError as exc:
        raise HTTPException(404, "Not Found") from exc


@router.post("/runs/{run_id}/resume", status_code=202, dependencies=_GUARDS)
async def resume(
    run_id: str, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> dict[str, Any]:
    try:
        return await service(context).resume(admin_id, run_id)
    except ReviewError as exc:
        raise _bad(exc) if str(exc) != "unknown run" else HTTPException(404, "Not Found") from exc


@router.get("/runs/{run_id}/report", dependencies=_GUARDS)
async def report(
    run_id: str, format: str = Query("md", max_length=8), context: PAIAppContext = Depends(get_app_context)
) -> Response:
    try:
        r = service(context).report(run_id, format)
    except ReviewError as exc:
        raise HTTPException(
            404 if str(exc) == "unknown run" else 422, str(exc) if str(exc) != "unknown run" else "Not Found"
        ) from exc
    return Response(
        r["text"],
        media_type=r["media"] + "; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{r["name"]}"', "X-Content-Type-Options": "nosniff"},
    )


@router.delete("/runs/{run_id}", status_code=204, response_class=Response, dependencies=_GUARDS)
async def delete(
    run_id: str, admin_id: str = Depends(get_current_admin), context: PAIAppContext = Depends(get_app_context)
) -> Response:
    try:
        service(context).delete(admin_id, run_id)
    except ReviewError as exc:
        raise HTTPException(404, "Not Found") if str(exc) == "unknown run" else _bad(exc) from exc
    return Response(status_code=204)
