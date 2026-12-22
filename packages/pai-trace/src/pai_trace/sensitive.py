"""Per-capability redaction for traces.

`redact()` hides secrets by key NAME everywhere (password, token...). Some values are private only for ONE
capability: the text `keyboard.type` types, the `content` `files.write` writes, what `files.read` returns. A
plugin manifest says so, and traces then show a placeholder instead of the value:

    "parameters": {"text": {"type": "string", "sensitive": true}}      # per parameter
    "sensitiveResult": true                                            # the capability's output

The rules are loaded from every manifest at startup (`load_manifest`) and also built in for plugins released before
the keys existed (`set_defaults`: released plugin versions are immutable). Only trace attributes are masked; the task
itself, the device and the audit log still get the real values.

How much of a tool's OUTPUT a trace may hold is one process-wide setting, `tracing.tool_results` (`configure_result_capture`):

    hidden    (default, production) no output content in any trace; only the descriptor (kind, size, sha256, keys)
    declared  output is traced unless the manifest says `sensitiveResult` (the rules above)
    full      everything, even `sensitiveResult` outputs: DEVELOPMENT ONLY (refused when app.environment is production).
              Secrets are still scrubbed by `redact()` on the way into the store.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

MASK = "***hidden (sensitive)***"
HIDDEN_RESULT = "***output not recorded (tracing.tool_results=hidden)***"
RESULT_MODES = ("hidden", "declared", "full")
REF_MASK = "***value from an earlier task***"

# Parameter names whose value came from another task's output (task references): traces show a placeholder, as they
# do for sensitive parameters. A context variable, so it follows the task through every await/create_task below it.
_referenced: ContextVar[frozenset[str]] = ContextVar("pai_referenced_params", default=frozenset())


@contextmanager
def referenced_parameters(names: Iterable[str]) -> Iterator[None]:
    token = _referenced.set(frozenset(names))
    try:
        yield
    finally:
        _referenced.reset(token)


# capability id -> (sensitive parameter names, output is sensitive). Empty here: an application states its own
# built-in rules with `set_defaults` (they survive `reset`), and adds per-capability ones with `register`.
DEFAULTS: dict[str, tuple[set[str], bool]] = {}
_rules: dict[str, tuple[set[str], bool]] = dict(DEFAULTS)

_result_mode: str = "hidden"  # strictest until the server says otherwise (tests that need another set it)


def configure_result_capture(mode: str, *, environment: str = "development") -> str:
    """Set how much tool output traces may hold; returns the mode really in force.

    `full` is refused (falls back to `hidden`) when `environment` is production: that setting writes private data to disk.
    """
    global _result_mode
    if mode not in RESULT_MODES:
        raise ValueError(f"tracing.tool_results must be one of {', '.join(RESULT_MODES)}, not {mode!r}")
    if mode == "full" and str(environment).strip().lower() in ("production", "prod"):
        from loguru import logger

        logger.error("tracing.tool_results=full is refused in the production environment: using 'hidden'")
        mode = "hidden"
    elif mode == "full":
        from loguru import logger

        logger.warning(
            "tracing.tool_results=full: tool OUTPUT (including private files and text) is written to trace "
            "files. Development only."
        )
    _result_mode = mode
    return mode


def set_defaults(rules: dict[str, tuple[set[str], bool]]) -> None:
    """Replace the built-in rules (`capability -> (sensitive parameter names, output is sensitive)`) and apply them.

    Rules already added with `register` are kept; `reset` goes back to exactly these.
    """
    DEFAULTS.clear()
    DEFAULTS.update({cap: (set(params), result) for cap, (params, result) in rules.items()})
    for cap, (params, result) in DEFAULTS.items():
        register(cap, params, result)


def result_capture_mode() -> str:
    return _result_mode


def register(capability: str, params: set[str], result: bool) -> None:
    """Add what a manifest declares to the built-in rules (never removes a built-in one)."""
    old_p, old_r = _rules.get(capability, (set(), False))
    _rules[capability] = (old_p | set(params), old_r or result)


def load_manifest(manifest: Any) -> int:
    """Register the sensitive parameters/outputs declared by every capability of a plugin manifest."""
    n = 0
    for cap in getattr(manifest, "capabilities", None) or []:
        try:
            props = cap.parameters.properties
            names = {
                k
                for k, spec in props.items()
                if getattr(spec, "sensitive", None) is True
                or (getattr(spec, "model_extra", None) or {}).get("sensitive") is True
            }
            result = bool(getattr(cap, "sensitiveResult", False))
        except Exception as exc:  # noqa: BLE001 - a manifest that cannot be read registers nothing
            from loguru import logger

            logger.debug("sensitive: skipping capability {}: {}", getattr(cap, "id", "?"), exc)
            continue
        if names or result:
            register(cap.id, names, result)
            n += 1
    return n


def mask_parameters(capability: str | None, params: Any) -> Any:
    """`params` with the capability's sensitive parameters replaced by a placeholder (a copy; others untouched)."""
    names = _rules.get(capability or "", (set(), False))[0]
    referenced = _referenced.get()
    if not (names or referenced) or not isinstance(params, dict):
        return params
    return {
        k: (MASK if k in names and v not in (None, "") else REF_MASK if k in referenced else v)
        for k, v in params.items()
    }


def result_is_sensitive(capability: str | None) -> bool:
    """True when the capability's output is declared private (so traces must not describe its content either)."""
    return bool(_rules.get(capability or "", (set(), False))[1])


def mask_result(capability: str | None, result: Any) -> Any:
    """The output as `tracing.tool_results` allows: all of it (`full`), the manifest-declared-private ones hidden
    (`declared`), or none of it (`hidden`). Nothing to hide when it is empty."""
    if result in (None, "", {}, []) or _result_mode == "full":
        return result
    if _result_mode == "hidden":
        return HIDDEN_RESULT
    return MASK if _rules.get(capability or "", (set(), False))[1] else result


def reset() -> None:
    """Back to the built-in rules and the `declared` output mode (tests; a server sets the mode from its config)."""
    global _result_mode
    _rules.clear()
    _rules.update(DEFAULTS)
    _result_mode = "declared"
