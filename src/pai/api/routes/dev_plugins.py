"""Plugin Lab: inspect and test plugins from the admin panel. DEVELOPMENT SERVERS ONLY.

Design: design_docs/02_plugin_system/admin_plugin_lab.md (PAI-PLG-014).

Every route answers 404 unless ``app.environment == "development"`` AND ``admin.dev_tools`` is on, and needs an admin.
Nothing here runs a capability by a path of its own: invoke goes through ``orchestrator.execute_action`` (authorization,
remote-access switches, confirmation and audit unchanged), the LLM test through the planner / ``orchestrator.run``.
The tool never approves a confirmation.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections import deque
from datetime import UTC
from pathlib import Path
from typing import Any

import jsonschema
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pai.api.admin.plugin_lab_cases import CaseError, CaseStore, judge
from pai.api.dependencies import get_current_admin, get_db
from pai.app_context import PAIAppContext, get_app_context
from pai.observability.views import plan_view
from pai.storage.models import DevicePluginModel
from pai.tasks.serialization import serialize_task

router = APIRouter(prefix="/system/dev/plugins", tags=["dev-plugin-lab"])

MAX_RUNS = 50
DEFAULT_TIMEOUT_S = 60.0
MAX_TIMEOUT_S = 300.0
INSTANT_MS = 5.0  # a "completed" result this fast with no executor did not run anything


def dev_tools_enabled(context: PAIAppContext) -> bool:
    """True only on a development server whose operator switched the dev tools on (both, fail closed)."""
    admin = getattr(context, "admin", None)
    return bool(admin is not None and admin.dev_tools_enabled)


async def require_dev_tools(context: PAIAppContext = Depends(get_app_context)) -> None:
    if not dev_tools_enabled(context):
        raise HTTPException(404, "Not Found")  # the feature does not exist here


_GUARDS = [Depends(require_dev_tools), Depends(get_current_admin)]


# ----------------------------------------------------------------- helpers


def _runs(context: PAIAppContext) -> deque[dict[str, Any]]:
    runs = getattr(context, "_dev_plugin_runs", None)
    if runs is None:
        runs = deque(maxlen=MAX_RUNS)
        object.__setattr__(context, "_dev_plugin_runs", runs)
    return runs


def _audit(context: PAIAppContext, admin_id: str, action: str, **detail: Any) -> None:
    if context.admin is not None:
        context.admin.audit(admin_id, action, **detail)


def _plugin_or_404(context: PAIAppContext, plugin_id: str) -> tuple[Any, Any]:
    pm = context.orchestrator.plugin_manager
    info = pm.get_plugin(plugin_id) if pm is not None else None
    if info is None:
        raise HTTPException(404, f"Plugin '{plugin_id}' not found")
    return pm, info


def _manifest_dict(pm: Any, info: Any) -> dict[str, Any] | None:
    if getattr(info, "builtin", False):
        return None
    manifest = pm.get_manifest(info.id, info.version)
    if manifest is None:
        return None
    return manifest.model_dump(mode="json", by_alias=True, exclude_none=True)


def _capability_specs(manifest: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    return {c["id"]: c for c in (manifest or {}).get("capabilities", []) if isinstance(c, dict) and c.get("id")}


def _sensitive_params(spec: dict[str, Any] | None) -> set[str]:
    props = ((spec or {}).get("parameters") or {}).get("properties") or {}
    return {k for k, v in props.items() if isinstance(v, dict) and v.get("sensitive")}


def _mask(params: dict[str, Any], sensitive: set[str]) -> dict[str, Any]:
    return {k: ("***" if k in sensitive else v) for k, v in (params or {}).items()}


def _issues(manifest: dict[str, Any] | None, info: Any) -> list[str]:
    """Plain problems worth knowing before a test (not a validator: pai-validate-manifests is)."""
    out: list[str] = []
    if manifest is None:
        return out
    ids = [c.get("id") for c in manifest.get("capabilities", [])]
    if len(ids) != len(set(ids)):
        out.append("duplicate capability ids")
    for c in manifest.get("capabilities", []):
        if not (c.get("description") or "").strip():
            out.append(f"{c.get('id')}: empty description (the planner reads it)")
        if (
            c.get("risk") in ("high", "critical")
            and not c.get("requireConfirmation")
            and not c.get("confirmationReason")
        ):
            out.append(f"{c.get('id')}: {c.get('risk')} risk without a confirmation reason")
    return out


# ------------------------------------------------------------------ detail


@router.get("/runs", dependencies=_GUARDS)
async def list_runs(context: PAIAppContext = Depends(get_app_context)) -> dict[str, Any]:
    return {"runs": [_public(r) for r in reversed(_runs(context))]}


@router.get("/runs/{run_id}", dependencies=_GUARDS)
async def get_run(run_id: str, context: PAIAppContext = Depends(get_app_context)) -> dict[str, Any]:
    """One run, live: poll this while ``status`` is ``running``."""
    return _public(_run_or_404(context, run_id))


@router.post("/runs/{run_id}/cancel", dependencies=_GUARDS)
async def cancel_run(
    run_id: str,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    """Cancel the task a still-running lab run started (the admin's own task)."""
    run = _run_or_404(context, run_id)
    task_id = (run.get("live") or {}).get("task_id") or run.get("task_id")
    if run["status"] != "running" or not task_id:
        raise HTTPException(409, "This run is not running a task that can be cancelled")
    try:
        await context.orchestrator.task_manager.cancel(task_id, reason="cancelled from the Plugin Lab")
    except Exception as exc:
        raise HTTPException(409, f"Could not cancel: {exc}") from exc
    _audit(context, admin_id, "plugin_lab_cancel", plugin=run["plugin_id"], capability=run["capability"])
    return {"cancelled": True, "task_id": task_id}


@router.get("/{plugin_id}", dependencies=_GUARDS)
async def plugin_detail(
    plugin_id: str,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    pm, info = _plugin_or_404(context, plugin_id)
    manifest = _manifest_dict(pm, info)
    rows = (
        (await session.execute(select(DevicePluginModel).where(DevicePluginModel.plugin_id == plugin_id)))
        .scalars()
        .all()
    )
    dm = context.orchestrator.device_manager
    installs = []
    for r in rows:
        device = await dm.get(r.device_id)
        installs.append(
            {
                "device_id": r.device_id,
                "device_name": getattr(device, "name", None),
                "mine": bool(device is not None and getattr(device, "user_id", None) == admin_id),
                "connected": r.device_id in getattr(dm, "_connections", {}),
                "version": r.version,
                "is_installed": r.is_installed,
                "enabled_on_device": r.enabled_on_device,
                "last_error": r.last_error,
                "permissions": r.permissions or {},
            }
        )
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
    parameters: dict[str, Any] = Field(default_factory=dict)
    device_id: str | None = None
    timeout_seconds: float = Field(default=DEFAULT_TIMEOUT_S, gt=0, le=MAX_TIMEOUT_S)


async def _owned_device(context: PAIAppContext, user_id: str, device_id: str) -> None:
    device = await context.orchestrator.device_manager.get(device_id)
    if device is None or getattr(device, "user_id", None) != user_id:
        raise HTTPException(404, f"Device '{device_id}' not found")


def _run_or_404(context: PAIAppContext, run_id: str) -> dict[str, Any]:
    run = next((r for r in _runs(context) if r["run_id"] == run_id), None)
    if run is None:
        raise HTTPException(404, f"Run '{run_id}' not found")
    return run


def _public(run: dict[str, Any]) -> dict[str, Any]:
    """The run as clients see it: no internals, and no result when the capability marks its result sensitive."""
    out = {k: v for k, v in run.items() if not k.startswith("_")}
    if run.get("result_hidden"):
        out["result"] = None
    return out


def _live_task(task: Any, started: float) -> dict[str, Any]:
    """What the running task is doing right now (status, who waits for whom), from the task store."""
    t = serialize_task(task)
    conf = t.get("confirmation")
    return {
        "task_id": t["id"],
        "task_status": t["status"],
        "device_id": t.get("device_id"),
        "executor_id": t.get("executor_id"),
        "progress": t.get("progress"),
        "waiting_for_approval": bool(conf)
        or bool(t.get("requires_confirmation") and t["status"] in ("pending", "queued", "initialized")),
        "elapsed_s": round(time.time() - started, 1),
    }


async def _watch(context: PAIAppContext, admin_id: str, run: dict[str, Any]) -> None:
    """While the run is going, copy the task's state into ``run["live"]`` twice a second."""
    tm = context.orchestrator.task_manager
    while run["status"] == "running":
        with contextlib.suppress(Exception):  # a progress view must never break the run
            tasks = await tm.list(user_id=admin_id, limit=50)
            mine = [
                t
                for t in tasks
                if getattr(t, "capability", None) == run["capability"]
                and getattr(t, "created_at", None) is not None
                and t.created_at.replace(tzinfo=t.created_at.tzinfo or UTC).timestamp() >= run["_started"] - 1
            ]
            if mine:
                task = max(mine, key=lambda t: t.created_at)
                run["live"] = _live_task(task, run["_started"])
                run["task_id"] = run["live"]["task_id"]
            else:
                run["live"] = {**(run.get("live") or {}), "elapsed_s": round(time.time() - run["_started"], 1)}
        await asyncio.sleep(0.5)


async def _drive(
    context: PAIAppContext, admin_id: str, run: dict[str, Any], body: InvokeRequest, spec: dict[str, Any] | None
) -> None:
    """Run the capability and fill in the outcome on ``run`` (shared by the blocking and the background route)."""
    watcher = asyncio.create_task(_watch(context, admin_id, run))
    t0 = time.perf_counter()
    out: dict[str, Any] = {}
    try:
        out = await asyncio.wait_for(
            context.orchestrator.execute_action(
                user_id=admin_id,
                capability=body.capability,
                params=body.parameters,
                device_id=body.device_id,
                request_id=run["trace_id"],
            ),
            timeout=body.timeout_seconds,
        )
        run["status"], run["result"] = str(out.get("status", "completed")), out.get("result")
    except TimeoutError:
        run["status"] = "waiting"
        run["error"] = (
            "Still running after the time limit. If the capability asks for confirmation, approve it in the app; "
            "the task keeps going and its trace stays available."
        )
    except asyncio.CancelledError:
        run["status"], run["error"] = "cancelled", "Cancelled"
        raise
    except Exception as exc:  # noqa: BLE001 - recorded on the run (authorization / routing refusals)
        run["status"], run["error"] = "failed", f"{type(exc).__name__}: {exc}"
    finally:
        # a status that is still "running" here is a cancel mid-flight: _watch stops on any other value
        if run["status"] == "running":
            run["status"] = "cancelled"
        watcher.cancel()
        run["duration_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        run["executor_id"] = out.get("executor_id") or (run.get("live") or {}).get("executor_id")
        run["device_id"] = out.get("device_id") or (run.get("live") or {}).get("device_id") or run["device_id"]
        run["task_id"] = out.get("task_id") or run.get("task_id")
        if run["status"] == "completed" and run["duration_ms"] < INSTANT_MS and not out.get("executor_id"):
            run["warnings"].append(
                "Completed in a few milliseconds with no executor: this probably did not run anything. Check the trace."
            )
        run["live"] = None
        _audit(
            context,
            admin_id,
            "plugin_lab_invoke",
            plugin=run["plugin_id"],
            capability=body.capability,
            status=run["status"],
            device=run["device_id"] or "-",
        )


async def _prepare_run(context: PAIAppContext, admin_id: str, plugin_id: str, body: InvokeRequest) -> tuple[Any, ...]:
    """Validate the request (plugin, capability, schema, device) and register a run in state ``running``."""
    pm, info = _plugin_or_404(context, plugin_id)
    manifest = _manifest_dict(pm, info)
    specs = _capability_specs(manifest)
    if body.capability not in (list(specs) or list(info.capabilities or [])):
        raise HTTPException(400, f"'{body.capability}' is not a capability of plugin '{plugin_id}'")
    spec = specs.get(body.capability)
    if spec is not None and spec.get("parameters"):
        errors = sorted(
            jsonschema.Draft202012Validator(spec["parameters"]).iter_errors(body.parameters), key=lambda e: list(e.path)
        )
        if errors:
            raise HTTPException(
                422,
                {
                    "message": "Parameters do not match the capability schema",
                    "issues": [f"{'.'.join(str(p) for p in e.path) or '(root)'}: {e.message}" for e in errors[:20]],
                },
            )
    if body.device_id:
        await _owned_device(context, admin_id, body.device_id)
    run = {
        "run_id": f"run-{uuid.uuid4().hex[:10]}",
        "at": time.time(),
        "_started": time.time(),
        "plugin_id": plugin_id,
        "capability": body.capability,
        "parameters": _mask(body.parameters, _sensitive_params(spec)),
        "device_id": body.device_id,
        "status": "running",
        "duration_ms": None,
        "executor_id": None,
        "task_id": None,
        "trace_id": f"devlab-{uuid.uuid4().hex[:12]}",
        "error": None,
        "warnings": [],
        "result": None,
        "live": None,
        "result_hidden": bool((spec or {}).get("sensitiveResult")),
    }
    _runs(context).append(run)
    return run, spec


@router.post("/{plugin_id}/invoke", dependencies=_GUARDS)
async def invoke_capability(
    plugin_id: str,
    body: InvokeRequest,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    """Run one capability and wait for the outcome (use ``/invoke/start`` for live progress)."""
    run, spec = await _prepare_run(context, admin_id, plugin_id, body)
    await _drive(context, admin_id, run, body, spec)
    return _public(run)


@router.post("/{plugin_id}/invoke/start", dependencies=_GUARDS)
async def start_invoke(
    plugin_id: str,
    body: InvokeRequest,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    """Start a run in the background and return at once: poll ``GET /runs/{run_id}`` for live progress."""
    run, spec = await _prepare_run(context, admin_id, plugin_id, body)
    task = asyncio.create_task(_drive(context, admin_id, run, body, spec))
    pending = getattr(context, "_dev_plugin_tasks", None)
    if pending is None:
        pending = set()
        object.__setattr__(context, "_dev_plugin_tasks", pending)
    pending.add(task)  # keep a reference until it finishes
    task.add_done_callback(pending.discard)
    return _public(run)


# --------------------------------------------------------------------- ask


class AskRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    plugin_id: str | None = None
    restrict: bool = True
    plan_only: bool = True
    expected_capability: str | None = None


def _verdict(used: list[str], plugin_caps: list[str], expected: str | None) -> dict[str, Any]:
    outside = [c for c in used if plugin_caps and c not in plugin_caps and not c.startswith("chat.")]
    return {
        "capabilities_used": used,
        "outside_plugin": outside,
        "matched_expected": (expected in used) if expected else None,
    }


def _planning_context(plugin_caps: list[str], restrict: bool, **extra: Any) -> dict[str, Any]:
    """``restrict``: the planner is shown, and validated against, only this plugin's capabilities (a real filter)."""
    ctx: dict[str, Any] = {"dev_plugin_lab": True, **extra}
    if restrict and plugin_caps:
        ctx["only_capabilities"] = list(plugin_caps)
    return ctx


async def _plan(context: PAIAppContext, admin_id: str, prompt: str, plugin_caps: list[str], restrict: bool) -> dict:
    orch = context.orchestrator
    try:
        exec_ctx = await orch.context_manager.create_context(user_id=admin_id, session_id=None, goal=prompt)
        planning_context = exec_ctx.to_dict()
        planning_context.update(_planning_context(plugin_caps, restrict, user_id=admin_id, source_device_id=None))
        plan = await orch.planner.create_plan(prompt, planning_context)
    except Exception as exc:
        raise HTTPException(502, f"Planning failed: {type(exc).__name__}: {exc}") from exc
    return plan_view(plan)


@router.post("/ask", dependencies=_GUARDS)
async def ask_llm(
    body: AskRequest,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    plugin_caps: list[str] = []
    if body.plugin_id:
        _, info = _plugin_or_404(context, body.plugin_id)
        plugin_caps = list(info.capabilities or [])
    prompt = body.prompt.strip()
    started = time.perf_counter()
    _audit(context, admin_id, "plugin_lab_ask", plugin=body.plugin_id or "-", plan_only=body.plan_only)

    if body.plan_only:
        view = await _plan(context, admin_id, prompt, plugin_caps, body.restrict)
        used = [t.get("capability") for t in view.get("tasks", []) if t.get("capability")]
        return {
            "mode": "plan_only",
            "plan": view,
            "reply": None,
            "trace_id": None,
            "restricted": bool(body.restrict and plugin_caps),
            "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            **_verdict(used, plugin_caps, body.expected_capability),
        }

    request_id = f"devlab-{uuid.uuid4().hex[:12]}"
    try:
        result = await context.orchestrator.run(
            user_id=admin_id, goal=prompt, request_id=request_id, context=_planning_context(plugin_caps, body.restrict)
        )
    except Exception as exc:
        raise HTTPException(502, f"Run failed: {type(exc).__name__}: {exc}") from exc
    steps = [r for r in (result.get("results") or []) if isinstance(r, dict)]
    used = [r["capability"] for r in steps if r.get("capability")]
    reply = next((r.get("reply") for r in steps if r.get("reply")), result.get("reply"))
    return {
        "mode": "run",
        "plan": None,
        "status": result.get("status"),
        "reply": reply,
        "trace_id": request_id,
        "restricted": bool(body.restrict and plugin_caps),
        "steps": [
            {
                "capability": r.get("capability"),
                "status": r.get("status"),
                "device_id": r.get("device_id"),
                "executor_id": r.get("executor_id"),
            }
            for r in steps
        ],
        "duration_ms": round((time.perf_counter() - started) * 1000, 1),
        **_verdict(used, plugin_caps, body.expected_capability),
    }


# ------------------------------------------------------------- saved cases

MAX_CASES_PER_RUN = 20


class CaseRequest(BaseModel):
    name: str = Field(default="", max_length=80)
    prompt: str = Field(min_length=1, max_length=2000)
    expected_capability: str | None = None
    restrict: bool = True


class CaseRunRequest(BaseModel):
    case_ids: list[str] | None = None  # None = every case of the plugin


def _cases(context: PAIAppContext) -> CaseStore:
    store = getattr(context, "_dev_plugin_cases", None)
    if store is None:
        store = CaseStore(Path(context.admin.config.history_dir) / "plugin_lab_cases.json")
        object.__setattr__(context, "_dev_plugin_cases", store)
    return store


@router.get("/{plugin_id}/cases", dependencies=_GUARDS)
async def list_cases(plugin_id: str, context: PAIAppContext = Depends(get_app_context)) -> dict[str, Any]:
    _plugin_or_404(context, plugin_id)
    return {"cases": _cases(context).list(plugin_id)}


@router.post("/{plugin_id}/cases", status_code=201, dependencies=_GUARDS)
async def add_case(
    plugin_id: str,
    body: CaseRequest,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    _, info = _plugin_or_404(context, plugin_id)
    if body.expected_capability and body.expected_capability not in (info.capabilities or []):
        raise HTTPException(422, f"'{body.expected_capability}' is not a capability of plugin '{plugin_id}'")
    try:
        case = _cases(context).add(
            plugin_id=plugin_id,
            name=body.name,
            prompt=body.prompt,
            expected_capability=body.expected_capability,
            restrict=body.restrict,
        )
    except CaseError as exc:
        raise HTTPException(422, str(exc)) from exc
    _audit(context, admin_id, "plugin_lab_case_add", plugin=plugin_id)
    return case


@router.delete("/cases/{case_id}", status_code=204, response_class=Response, dependencies=_GUARDS)
async def delete_case(
    case_id: str,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> Response:
    if not _cases(context).delete(case_id):
        raise HTTPException(404, f"Case '{case_id}' not found")
    _audit(context, admin_id, "plugin_lab_case_delete", case="-")
    return Response(status_code=204)


@router.post("/{plugin_id}/cases/run", dependencies=_GUARDS)
async def run_cases(
    plugin_id: str,
    body: CaseRunRequest,
    admin_id: str = Depends(get_current_admin),
    context: PAIAppContext = Depends(get_app_context),
) -> dict[str, Any]:
    """Plan every selected case (plan only, nothing executes) and report pass/fail. Sequential: one model call each."""
    _, info = _plugin_or_404(context, plugin_id)
    plugin_caps = list(info.capabilities or [])
    store = _cases(context)
    cases = [c for c in store.list(plugin_id) if body.case_ids is None or c["id"] in body.case_ids]
    if len(cases) > MAX_CASES_PER_RUN:
        raise HTTPException(422, f"Run at most {MAX_CASES_PER_RUN} cases at once")
    _audit(context, admin_id, "plugin_lab_cases_run", plugin=plugin_id, count=len(cases))
    results = []
    for case in cases:
        t0 = time.perf_counter()
        try:
            view = await _plan(context, admin_id, case["prompt"], plugin_caps, case["restrict"])
            used = [t.get("capability") for t in view.get("tasks", []) if t.get("capability")]
            v = _verdict(used, plugin_caps, case["expected_capability"])
            res = {
                "passed": judge(used, v["outside_plugin"], plugin_caps, case["expected_capability"]),
                "error": None,
                **v,
            }
        except HTTPException as exc:
            res = {
                "passed": False,
                "error": str(exc.detail),
                "capabilities_used": [],
                "outside_plugin": [],
                "matched_expected": None,
            }
        res = {**res, "at": time.time(), "duration_ms": round((time.perf_counter() - t0) * 1000, 1)}
        store.record(case["id"], res)
        results.append({"case_id": case["id"], "name": case["name"], **res})
    return {"results": results, "passed": sum(1 for r in results if r["passed"]), "total": len(results)}
