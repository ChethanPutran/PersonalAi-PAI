"""What a failed step means to the user and to the trace (PAI-ORCH-037 step 4). Plain functions over the results."""

from __future__ import annotations

from typing import Any

from loguru import logger

from pai.tasks.user_errors import explain_error


def explain_failures(results: list[dict[str, Any]]) -> None:
    """Add ``user_message`` / ``hint`` / ``error_kind`` to every result that did not succeed.

    These are what the chat reply is told to report, and what clients show: a failed or
    skipped step is never summarised as "done", and the user always learns why.
    """
    for r in results:
        if not isinstance(r, dict) or r.get("user_message"):
            continue
        failed = r.get("success") is False or r.get("status") in ("failed", "skipped", "cancelled")
        if not failed:
            continue
        if r.get("status") == "skipped":
            r["user_message"] = "Skipped because an earlier step it depends on did not succeed."
            r["error_kind"] = "failed"
            continue
        info = explain_error(r.get("error"), r.get("capability"))
        r["user_message"], r["hint"], r["error_kind"] = info.message, info.hint, info.kind


def add_undo_hints(results: list[dict[str, Any]], plugin_manager: Any) -> list[dict[str, Any]]:
    """When a step failed, tell the user how to undo the steps of the same request that already ran and whose
    manifest declares an ``undoHint``. The hint is the manifest author's text, shown as is and never run. Returns
    the list (also appended to the first failed step's ``hint``); empty when nothing failed or nothing declares one."""
    dicts = [r for r in results if isinstance(r, dict)]
    failed = [r for r in dicts if r.get("success") is False or r.get("status") in ("failed", "cancelled")]
    if not failed or plugin_manager is None or not hasattr(plugin_manager, "get_plugin_for_capability"):
        return []
    out: list[dict[str, Any]] = []
    for r in dicts:
        cap = r.get("capability")
        if not cap or r in failed or (r.get("success") is not True and r.get("status") not in ("completed", "success")):
            continue
        try:
            info = plugin_manager.get_plugin_for_capability(cap)
            manifest = plugin_manager.get_manifest(info.id) if info is not None else None
            spec = manifest.get_capability(cap) if manifest is not None else None
        except Exception as exc:  # noqa: BLE001 - a lookup must not fail a reply
            logger.debug("undo hint lookup for {} failed: {}", cap, exc)
            continue
        hint = getattr(spec, "undoHint", None)
        if isinstance(hint, str) and hint.strip():
            out.append({"task_id": r.get("task_id"), "capability": cap, "undo": hint.strip()})
    if out:
        text = "Steps that already ran were not undone: " + " ".join(f"{u['capability']}: {u['undo']}" for u in out)
        first = failed[0]
        first["hint"] = f"{first['hint']} {text}" if first.get("hint") else text
    return out


def outcome_for_trace(result: dict[str, Any]) -> dict[str, Any]:
    """Why a request ended failed, for the root `trace.end`: the failed steps (capability + raw error, cut) and how many
    were skipped behind them. Empty for a request that completed."""
    if result.get("status") == "completed":
        return {}
    steps = [r for r in result.get("results") or [] if isinstance(r, dict)]
    failed = [
        {
            "task_id": r.get("task_id"),
            "capability": r.get("capability"),
            "error": str(r.get("error") or r.get("user_message") or "failed")[:200],
        }
        for r in steps
        if r.get("status") == "failed" or r.get("success") is False
    ]
    skipped = sum(1 for r in steps if r.get("status") == "skipped")
    first = failed[0] if failed else None
    return {
        "error": f"{first['capability']}: {first['error']}" if first else "the request did not complete",
        "failed_steps": failed[:10],
        "skipped_count": skipped,
    }
