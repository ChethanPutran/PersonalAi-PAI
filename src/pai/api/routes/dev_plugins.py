"""Plugin Lab: inspect and test plugins from the admin panel. DEVELOPMENT SERVERS ONLY.

Design: design_docs/02_plugin_system/admin_plugin_lab.md (PAI-PLG-014).

Every route answers 404 unless ``app.environment == "development"`` AND ``admin.dev_tools`` is on, and needs an admin.
Nothing here runs a capability by a path of its own: invoke goes through ``orchestrator.execute_action`` (authorization,
remote-access switches, confirmation and audit unchanged), the LLM test through the planner / ``orchestrator.run``.
The tool never approves a confirmation.
"""
from __future__ import annotations

import asyncio
import time
import uuid
from collections import deque
from typing import Any, Deque, Dict, List, Optional

import jsonschema
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.dependencies import get_current_admin, get_db
from pai.app_context import PAIAppContext, get_app_context
from pai.observability.views import plan_view
from pai.storage.models import DevicePluginModel

router = APIRouter(prefix="/system/dev/plugins", tags=["dev-plugin-lab"])

MAX_RUNS = 50
DEFAULT_TIMEOUT_S = 60.0
MAX_TIMEOUT_S = 300.0
INSTANT_MS = 5.0          # a "completed" result this fast with no executor did not run anything


def dev_tools_enabled(context: PAIAppContext) -> bool:
    """True only on a development server whose operator switched the dev tools on (both, fail closed)."""
    admin = getattr(context, "admin", None)
    return bool(admin is not None and admin.dev_tools_enabled)


async def require_dev_tools(context: PAIAppContext = Depends(get_app_context)) -> None:
    if not dev_tools_enabled(context):
        raise HTTPException(404, "Not Found")      # the feature does not exist here


_GUARDS = [Depends(require_dev_tools), Depends(get_current_admin)]


# ----------------------------------------------------------------- helpers

def _runs(context: PAIAppContext) -> Deque[dict]:
    runs = getattr(context, "_dev_plugin_runs", None)
    if runs is None:
        runs = deque(maxlen=MAX_RUNS)
        object.__setattr__(context, "_dev_plugin_runs", runs)
    return runs


def _audit(context: PAIAppContext, admin_id: str, action: str, **detail: Any) -> None:
    if context.admin is not None:
        context.admin.audit(admin_id, action, **detail)


def _plugin_or_404(context: PAIAppContext, plugin_id: str):
    pm = context.orchestrator.plugin_manager
    info = pm.get_plugin(plugin_id) if pm is not None else None
    if info is None:
        raise HTTPException(404, f"Plugin '{plugin_id}' not found")
    return pm, info


def _manifest_dict(pm: Any, info: Any) -> Optional[dict]:
    if getattr(info, "builtin", False):
        return None
    manifest = pm.get_manifest(info.id, info.version)
    if manifest is None:
        return None
    return manifest.model_dump(mode="json", by_alias=True, exclude_none=True)


def _capability_specs(manifest: Optional[dict]) -> Dict[str, dict]:
    return {c["id"]: c for c in (manifest or {}).get("capabilities", []) if isinstance(c, dict) and c.get("id")}


def _sensitive_params(spec: Optional[dict]) -> set:
    props = ((spec or {}).get("parameters") or {}).get("properties") or {}
    return {k for k, v in props.items() if isinstance(v, dict) and v.get("sensitive")}


def _mask(params: dict, sensitive: set) -> dict:
    return {k: ("***" if k in sensitive else v) for k, v in (params or {}).items()}


def _issues(manifest: Optional[dict], info: Any) -> List[str]:
    """Plain problems worth knowing before a test (not a validator: pai-validate-manifests is)."""
    out: List[str] = []
    if manifest is None:
        return out
    ids = [c.get("id") for c in manifest.get("capabilities", [])]
    if len(ids) != len(set(ids)):
        out.append("duplicate capability ids")
    for c in manifest.get("capabilities", []):
        if not (c.get("description") or "").strip():
            out.append(f"{c.get('id')}: empty description (the planner reads it)")
        if c.get("risk") in ("high", "critical") and not c.get("requireConfirmation") and not c.get("confirmationReason"):
            out.append(f"{c.get('id')}: {c.get('risk')} risk without a confirmation reason")
    return out


# ------------------------------------------------------------------ detail

@router.get("/runs", dependencies=_GUARDS)
async def list_runs(context: PAIAppContext = Depends(get_app_context)) -> Dict[str, Any]:
    return {"runs": list(reversed(_runs(context)))}


@router.get("/{plugin_id}", dependencies=_GUARDS)
async def plugin_detail(
    plugin_id: str,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
) -> Dict[str, Any]:
    pm, info = _plugin_or_404(context, plugin_id)
    manifest = _manifest_dict(pm, info)
    rows = (await session.execute(select(DevicePluginModel).where(DevicePluginModel.plugin_id == plugin_id))).scalars().all()
    dm = context.orchestrator.device_manager
    installs = []
    for r in rows:
        device = await dm.get(r.device_id)
        installs.append({
            "device_id": r.device_id,
            "device_name": getattr(device, "name", None),
            "mine": bool(device is not None and getattr(device, "user_id", None) == admin_id),
            "connected": r.device_id in getattr(dm, "_connections", {}),
            "version": r.version,
            "is_installed": r.is_installed,
            "enabled_on_device": r.enabled_on_device,
            "last_error": r.last_error,
            "permissions": r.permissions or {},
        })
    specs = _capability_specs(manifest)
    capabilities = [
        {
            "id": cid,
            "description": (specs.get(cid) or {}).get("description", ""),
            "risk": (specs.get(cid) or {}).get("risk"),
            "requires_confirmation": (specs.get(cid) or {}).get("requireConfirmation"),
            "permissions": (specs.get(cid) or {}).get("permissions", []),
            "parameters": (specs.get(cid) or {}).get("parameters"),
            "output_schema": (specs.get(cid) or {}).get("outputSchema"),
        }
        for cid in (list(specs) or list(info.capabilities or []))
    ]
    return {
        "info": info.model_dump(mode="json", exclude_none=True),
        "builtin": bool(getattr(info, "builtin", False)),
        "manifest": manifest,
        "capabilities": capabilities,
        "installs": installs,
        "issues": _issues(manifest, info),
    }


# ------------------------------------------------------------------ invoke

class InvokeRequest(BaseModel):
    capability: str = Field(min_length=1)
    parameters: Dict[str, Any] = Field(default_factory=dict)
    device_id: Optional[str] = None
    timeout_seconds: float = Field(default=DEFAULT_TIMEOUT_S, gt=0, le=MAX_TIMEOUT_S)


async def _owned_device(context: PAIAppContext, user_id: str, device_id: str) -> None:
    device = await context.orchestrator.device_manager.get(device_id)
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(404, f"Device '{device_id}' not found")


@router.post("/{plugin_id}/invoke", dependencies=_GUARDS)
async def invoke_capability(
    plugin_id: str,
    body: InvokeRequest,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> Dict[str, Any]:
    pm, info = _plugin_or_404(context, plugin_id)
    manifest = _manifest_dict(pm, info)
    specs = _capability_specs(manifest)
    if body.capability not in (list(specs) or list(info.capabilities or [])):
        raise HTTPException(400, f"'{body.capability}' is not a capability of plugin '{plugin_id}'")

    spec = specs.get(body.capability)
    if spec is not None and spec.get("parameters"):
        errors = sorted(jsonschema.Draft202012Validator(spec["parameters"]).iter_errors(body.parameters),
                        key=lambda e: list(e.path))
        if errors:
            raise HTTPException(422, {"message": "Parameters do not match the capability schema",
                                      "issues": [f"{'.'.join(str(p) for p in e.path) or '(root)'}: {e.message}" for e in errors[:20]]})
    if body.device_id:
        await _owned_device(context, admin_id, body.device_id)

    request_id = f"devlab-{uuid.uuid4().hex[:12]}"
    sensitive = _sensitive_params(spec)
    t0 = time.perf_counter()
    status, result, error = "failed", None, None
    out: Dict[str, Any] = {}
    try:
        out = await asyncio.wait_for(
            context.orchestrator.execute_action(
                user_id=admin_id, capability=body.capability, params=body.parameters,
                device_id=body.device_id, request_id=request_id),
            timeout=body.timeout_seconds)
        status, result = str(out.get("status", "completed")), out.get("result")
    except asyncio.TimeoutError:
        status = "waiting"
        error = ("Still running after the time limit. If the capability asks for confirmation, approve it in the app; "
                 "the task keeps going and its trace stays available.")
    except Exception as exc:                                  # the authorization / routing refusals are the interesting part
        error = f"{type(exc).__name__}: {exc}"
    duration_ms = round((time.perf_counter() - t0) * 1000, 1)

    warnings: List[str] = []
    if status == "completed" and duration_ms < INSTANT_MS and not out.get("executor_id"):
        warnings.append("Completed in a few milliseconds with no executor: this probably did not run anything. Check the trace.")
    run = {
        "at": time.time(), "plugin_id": plugin_id, "capability": body.capability,
        "parameters": _mask(body.parameters, sensitive), "device_id": out.get("device_id") or body.device_id,
        "status": status, "duration_ms": duration_ms, "executor_id": out.get("executor_id"),
        "task_id": out.get("task_id"), "trace_id": request_id, "error": error, "warnings": warnings,
        "result": None if (spec or {}).get("sensitiveResult") else result,
        "result_hidden": bool((spec or {}).get("sensitiveResult")),
    }
    _runs(context).append(run)
    _audit(context, admin_id, "plugin_lab_invoke", plugin=plugin_id, capability=body.capability, status=status,
           device=run["device_id"] or "-")
    return {**run, "result": result}      # the caller sees the result once; history keeps it unless sensitive


# --------------------------------------------------------------------- ask

class AskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    plugin_id: Optional[str] = None
    restrict: bool = True
    plan_only: bool = True
    expected_capability: Optional[str] = None


def _verdict(used: List[str], plugin_caps: List[str], expected: Optional[str]) -> Dict[str, Any]:
    outside = [c for c in used if plugin_caps and c not in plugin_caps and not c.startswith("chat.")]
    return {
        "capabilities_used": used,
        "outside_plugin": outside,
        "matched_expected": (expected in used) if expected else None,
    }


@router.post("/ask", dependencies=_GUARDS)
async def ask_llm(
    body: AskRequest,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> Dict[str, Any]:
    plugin_caps: List[str] = []
    goal = body.prompt.strip()
    if body.plugin_id:
        _, info = _plugin_or_404(context, body.plugin_id)
        plugin_caps = list(info.capabilities or [])
        if body.restrict and plugin_caps:
            goal += ("\n\n(Developer test: use only these capabilities of the '%s' plugin: %s.)"
                     % (body.plugin_id, ", ".join(plugin_caps)))
    orch = context.orchestrator
    started = time.perf_counter()
    _audit(context, admin_id, "plugin_lab_ask", plugin=body.plugin_id or "-", plan_only=body.plan_only)

    if body.plan_only:
        try:
            exec_ctx = await orch.context_manager.create_context(user_id=admin_id, session_id=None, goal=goal)
            planning_context = exec_ctx.to_dict()
            planning_context["user_id"] = admin_id
            planning_context["source_device_id"] = None
            plan = await orch.planner.create_plan(goal, planning_context)
        except Exception as exc:
            raise HTTPException(502, f"Planning failed: {type(exc).__name__}: {exc}")
        view = plan_view(plan)
        used = [t.get("capability") for t in view.get("tasks", []) if t.get("capability")]
        return {"mode": "plan_only", "plan": view, "reply": None, "trace_id": None,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                **_verdict(used, plugin_caps, body.expected_capability)}

    request_id = f"devlab-{uuid.uuid4().hex[:12]}"
    try:
        result = await orch.run(user_id=admin_id, goal=goal, request_id=request_id, context={"dev_plugin_lab": True})
    except Exception as exc:
        raise HTTPException(502, f"Run failed: {type(exc).__name__}: {exc}")
    steps = [r for r in (result.get("results") or []) if isinstance(r, dict)]
    used = [r["capability"] for r in steps if r.get("capability")]
    reply = next((r.get("reply") for r in steps if r.get("reply")), result.get("reply"))
    return {"mode": "run", "plan": None, "status": result.get("status"), "reply": reply, "trace_id": request_id,
            "steps": [{"capability": r.get("capability"), "status": r.get("status"), "device_id": r.get("device_id"),
                       "executor_id": r.get("executor_id")} for r in steps],
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            **_verdict(used, plugin_caps, body.expected_capability)}
