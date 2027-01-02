"""Failure classification: what kind of failure is this, and what should happen next?

Pure functions, no I/O and no model. ``TaskManager._handle_failure`` asks ``classify_failure`` for a
``FailureAnalysis`` and uses it for the retry decision, the backoff and the trace; later work (verification, plan
repair) reads the same ``FailureClass`` to choose between retrying, repairing inputs, picking another device,
replanning and asking the user.

Rules, in this order (the first match wins):

1. An explicit signal beats a guess: an executor that said ``retryable=False`` is never retried, whatever the text says.
2. Exception types, then message patterns. Only a failure known to pass by itself is retried: anything unrecognised
   (``UNKNOWN``) is reported at once, because the same call mostly fails the same way after the wait (ISS-0492).
3. A permission failure is a decision by the user or the policy, never a glitch: it is not retried, and no recovery
   may substitute a broader action for it (the action is ``ASK_USER``).

``may_have_run`` is the honest part: a timeout or a dropped connection does not mean the action did not happen.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class FailureClass(StrEnum):
    TRANSIENT = "transient"  # a plain glitch worth another try
    NETWORK = "network"  # connection reset, DNS, unreachable
    RATE_LIMIT = "rate_limit"  # 429 / quota: try again, but later
    EXTERNAL_SERVICE = "external_service"  # 502/503/504 from something we call
    EXECUTOR_UNAVAILABLE = "executor_unavailable"  # busy, restarting
    DEVICE_LOST = "device_lost"  # the device went away mid-task
    TIMEOUT = "timeout"  # no answer in time: the outcome is UNKNOWN
    INVALID_INPUT = "invalid_input"  # the same call can never work
    MISSING_DEPENDENCY = "missing_dependency"  # a file, module or earlier result that is not there
    PERMISSION = "permission"  # denied by policy or the user
    DEVICE_SETTING = "device_setting"  # something is switched off on the device: only a person can switch it on
    RESOURCE_EXHAUSTED = "resource_exhausted"  # out of memory / disk on that machine
    VERIFICATION_FAILED = "verification_failed"  # the action ran, the result is not what was promised
    PLAN_ERROR = "plan_error"  # the plan itself is wrong
    UNKNOWN = "unknown"


class RecoveryAction(StrEnum):
    RETRY = "retry"  # same call again, with backoff
    RESELECT_DEVICE = "reselect_device"  # same call on another capable device
    REPAIR_INPUT = "repair_input"  # change the parameters (planner / user), then run again
    REPLAN = "replan"  # replace this part of the plan
    ASK_USER = "ask_user"  # a person has to decide
    ABANDON = "abandon"  # nothing more to try


@dataclass(frozen=True)
class FailureAnalysis:
    failure_class: FailureClass
    action: RecoveryAction
    retryable: bool  # may the SAME call be sent again by the retry loop?
    reason: str  # one plain line, for traces and the UI
    may_have_run: bool = False  # the outcome is unknown: the action may have taken effect
    backoff_factor: float = 1.0  # multiplies the normal backoff delay (rate limits wait longer)

    def to_dict(self) -> dict[str, Any]:
        return {
            "class": self.failure_class.value,
            "action": self.action.value,
            "retryable": self.retryable,
            "reason": self.reason,
            "may_have_run": self.may_have_run,
        }


#: Only a person can settle these: a correction, another way or a further look would be working around them.
NEEDS_THE_USER = frozenset({FailureClass.PERMISSION, FailureClass.DEVICE_SETTING})

_P = re.compile
# (pattern, class) pairs tried in order against the lower-cased message. Specific before general.
_PATTERNS = (
    # Our own prefix (tasks/manager.py) comes first and is anchored: a manifest's failure MESSAGE (it follows the
    # prefix) can contain any words, e.g. "timed out", and must not change the class.
    (_P(r"^verification failed"), FailureClass.VERIFICATION_FAILED),
    (_P(r"rate.?limit|too many requests|\b429\b|quota exceeded|throttl"), FailureClass.RATE_LIMIT),
    (
        _P(
            r"permission denied|not permitted|not allowed|forbidden|\b403\b|unauthori[sz]ed|\b401\b|access denied|authorization denied"
        ),
        FailureClass.PERMISSION,
    ),
    (_P(r"out of memory|no space left|disk full|resource exhausted|cannot allocate"), FailureClass.RESOURCE_EXHAUSTED),
    (
        _P(r"disconnected|not connected|device .{0,40}offline|device .{0,40}not found|is offline"),
        FailureClass.DEVICE_LOST,
    ),
    (_P(r"\bbusy\b|not running"), FailureClass.EXECUTOR_UNAVAILABLE),
    (_P(r"timed out|timeout|did not respond|no reply"), FailureClass.TIMEOUT),
    (
        _P(
            r"connection (reset|refused|aborted|closed)|network is unreachable|name or service not known|"
            r"temporary failure in name resolution|broken pipe|\bnetwork\b"
        ),
        FailureClass.NETWORK,
    ),
    (_P(r"\b50[234]\b|bad gateway|service unavailable|gateway time-?out"), FailureClass.EXTERNAL_SERVICE),
    (_P(r"verification failed|postcondition"), FailureClass.VERIFICATION_FAILED),
    (
        _P(
            r"no module named|command not found|not installed|no such file|file not found|"
            r"reference_needs_transfer|missing dependency"
        ),
        FailureClass.MISSING_DEPENDENCY,
    ),
    (
        _P(
            r"requires '|missing required|invalid (parameter|argument|input)|must be (a|an|one of)|is not one of|"
            r"unknown (capability|parameter)|no_handler_for_capability|unsupported|is a directory"
        ),
        FailureClass.INVALID_INPUT,
    ),
)

# A plugin's own error code (``{"ok": false, "error": <code>}``) says what went wrong better than its message does. Codes
# that only a person can settle (folder rules, whitelists) are PERMISSION, so a replan never works around them. Codes left
# out on purpose (the user's choice, "it failed") are listed with the reason in tests/plugins/test_registry_error_codes.py.
_PLUGIN_CODES = {
    "file_not_found": FailureClass.MISSING_DEPENDENCY,
    "parent_missing": FailureClass.MISSING_DEPENDENCY,
    "not_found": FailureClass.MISSING_DEPENDENCY,
    "app_not_found": FailureClass.MISSING_DEPENDENCY,
    "command_not_found": FailureClass.MISSING_DEPENDENCY,
    "container_not_found": FailureClass.MISSING_DEPENDENCY,
    "no_app_for_link": FailureClass.MISSING_DEPENDENCY,
    "service_not_found": FailureClass.MISSING_DEPENDENCY,
    "docker_not_available": FailureClass.MISSING_DEPENDENCY,
    "git_not_available": FailureClass.MISSING_DEPENDENCY,
    "docker_not_running": FailureClass.EXECUTOR_UNAVAILABLE,
    "not_a_file": FailureClass.INVALID_INPUT,
    "is_a_directory": FailureClass.INVALID_INPUT,
    "not_a_directory": FailureClass.INVALID_INPUT,
    "binary_file": FailureClass.INVALID_INPUT,
    "file_too_large": FailureClass.INVALID_INPUT,
    "bad_parameter": FailureClass.INVALID_INPUT,
    "invalid_parameter": FailureClass.INVALID_INPUT,
    "missing_required_param": FailureClass.INVALID_INPUT,
    "command_too_long": FailureClass.INVALID_INPUT,
    "command_has_hidden_characters": FailureClass.INVALID_INPUT,
    "app_not_launchable": FailureClass.INVALID_INPUT,
    "bad_command": FailureClass.INVALID_INPUT,
    "content_too_large": FailureClass.INVALID_INPUT,
    "invalid_action": FailureClass.INVALID_INPUT,
    "invalid_app": FailureClass.INVALID_INPUT,
    "invalid_level": FailureClass.INVALID_INPUT,
    "invalid_source": FailureClass.INVALID_INPUT,
    "invalid_timeout_ms": FailureClass.INVALID_INPUT,
    "invalid_urgency": FailureClass.INVALID_INPUT,
    "invalid_url": FailureClass.INVALID_INPUT,
    "not_a_repository": FailureClass.INVALID_INPUT,
    "not_text": FailureClass.INVALID_INPUT,
    "pattern_too_slow": FailureClass.INVALID_INPUT,
    "text_too_long": FailureClass.INVALID_INPUT,
    "too_slow": FailureClass.INVALID_INPUT,  # the file is too big for it; the same again takes as long
    "too_large": FailureClass.INVALID_INPUT,
    "unknown_capability": FailureClass.INVALID_INPUT,
    "gallery_unsupported": FailureClass.INVALID_INPUT,
    "no_text_field": FailureClass.INVALID_INPUT,
    "not_editable": FailureClass.INVALID_INPUT,
    "stale_element": FailureClass.INVALID_INPUT,  # an id of an earlier look at the screen
    "unsupported_key": FailureClass.INVALID_INPUT,
    "terminal_app_unsupported": FailureClass.INVALID_INPUT,
    "unsupported_parameter": FailureClass.INVALID_INPUT,
    "accessibility_not_enabled": FailureClass.PERMISSION,
    "password_field": FailureClass.PERMISSION,
    "path_outside_allowed_roots": FailureClass.PERMISSION,
    "path_denied": FailureClass.PERMISSION,
    "permission_denied": FailureClass.PERMISSION,
    "cwd_outside_allowed_roots": FailureClass.PERMISSION,
    "command_not_whitelisted": FailureClass.PERMISSION,
    "option_not_allowed": FailureClass.PERMISSION,
    "cannot_delete_root": FailureClass.PERMISSION,
    "location_off": FailureClass.DEVICE_SETTING,
    "path_not_allowed": FailureClass.PERMISSION,
    "read_only": FailureClass.PERMISSION,
    "refused": FailureClass.PERMISSION,
    "scheme_not_allowed": FailureClass.PERMISSION,
    "unsafe_archive": FailureClass.PERMISSION,
    "unsafe_repository": FailureClass.PERMISSION,
    "unsafe_repository_config": FailureClass.PERMISSION,
    "url_not_allowed": FailureClass.PERMISSION,
}

_TABLE = {
    #  class                                  action                          retryable  may_have_run  backoff
    FailureClass.TRANSIENT: (RecoveryAction.RETRY, True, False, 1.0),
    FailureClass.NETWORK: (RecoveryAction.RETRY, True, False, 1.0),
    FailureClass.RATE_LIMIT: (RecoveryAction.RETRY, True, False, 4.0),
    FailureClass.EXTERNAL_SERVICE: (RecoveryAction.RETRY, True, False, 2.0),
    FailureClass.EXECUTOR_UNAVAILABLE: (RecoveryAction.RETRY, True, False, 1.0),
    FailureClass.DEVICE_LOST: (RecoveryAction.RESELECT_DEVICE, True, True, 1.0),
    FailureClass.TIMEOUT: (RecoveryAction.RETRY, True, True, 1.0),
    FailureClass.INVALID_INPUT: (RecoveryAction.REPAIR_INPUT, False, False, 1.0),
    FailureClass.MISSING_DEPENDENCY: (RecoveryAction.REPLAN, False, False, 1.0),
    FailureClass.PERMISSION: (RecoveryAction.ASK_USER, False, False, 1.0),
    FailureClass.DEVICE_SETTING: (RecoveryAction.ASK_USER, False, False, 1.0),
    FailureClass.RESOURCE_EXHAUSTED: (RecoveryAction.RESELECT_DEVICE, False, False, 1.0),
    FailureClass.VERIFICATION_FAILED: (RecoveryAction.REPLAN, False, False, 1.0),
    FailureClass.PLAN_ERROR: (RecoveryAction.REPLAN, False, False, 1.0),
    FailureClass.UNKNOWN: (RecoveryAction.ABANDON, False, False, 1.0),
}


def _class_of_exception(exc: BaseException) -> FailureClass | None:
    declared = getattr(exc, "failure", None)
    if isinstance(declared, FailureClass):  # an error that knows what it is needs no guess
        return declared
    name = type(exc).__name__
    if isinstance(exc, PermissionError):
        return FailureClass.PERMISSION
    if name == "DeviceDisconnectedError":
        return FailureClass.DEVICE_LOST
    if isinstance(exc, (TimeoutError,)):  # asyncio.TimeoutError is TimeoutError on 3.11+
        return FailureClass.TIMEOUT
    if isinstance(exc, MemoryError):
        return FailureClass.RESOURCE_EXHAUSTED
    if isinstance(exc, (ModuleNotFoundError, FileNotFoundError)):
        return FailureClass.MISSING_DEPENDENCY
    if isinstance(exc, ConnectionError):
        return FailureClass.NETWORK
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return FailureClass.INVALID_INPUT
    if name == "SchedulerError":
        return FailureClass.EXECUTOR_UNAVAILABLE if getattr(exc, "retryable", False) else FailureClass.PLAN_ERROR
    return None


def plugin_error_code(result: Any) -> str | None:
    """The stable code in a failed plugin answer (``TaskResult.output``), or None when it gave none."""
    output = getattr(result, "output", None)
    code = output.get("error") if isinstance(output, dict) and output.get("ok") is False else None
    return code if isinstance(code, str) else None


def plugin_says_retryable(result: Any) -> bool:
    """True when a failed plugin answer itself says that the same call may work later (``"retryable": true``)."""
    output = getattr(result, "output", None)
    return isinstance(output, dict) and output.get("ok") is False and output.get("retryable") is True


def classify_failure(
    error: str = "",
    *,
    exc: BaseException | None = None,
    timed_out: bool = False,
    executor_retryable: bool | None = None,
    code: str | None = None,
) -> FailureAnalysis:
    """Classify one failed attempt. ``executor_retryable`` is the executor's own flag (None = it did not say).

    ``code`` is the plugin's own error code, when it gave one."""
    text = (error or (str(exc) if exc is not None else "")).lower()

    cls: FailureClass | None = FailureClass.TIMEOUT if timed_out else None
    if cls is None and exc is not None:
        cls = _class_of_exception(exc)
    if cls is None:
        cls = _PLUGIN_CODES.get(code or text)
    if cls is None:
        cls = next((c for pat, c in _PATTERNS if pat.search(text)), None)
    if cls is None:
        cls = FailureClass.UNKNOWN

    action, retryable, may_have_run, factor = _TABLE[cls]
    reason = f"{cls.value}: {(error or (str(exc) if exc is not None else '') or 'no details')[:160]}"

    if executor_retryable is False and retryable:
        # The executor knows its own error better than we do: it said this exact call cannot work.
        return FailureAnalysis(
            cls,
            RecoveryAction.REPAIR_INPUT if cls is FailureClass.UNKNOWN else action,
            False,
            reason,
            may_have_run,
            factor,
        )
    if executor_retryable and cls is FailureClass.UNKNOWN:  # its text says nothing, but it says that it will pass
        action, retryable = RecoveryAction.RETRY, True
    return FailureAnalysis(cls, action, retryable, reason, may_have_run, factor)
