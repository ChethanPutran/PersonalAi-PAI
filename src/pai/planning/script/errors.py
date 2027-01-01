"""What can go wrong with a script, and the exception the interpreter uses inside for it.

Callers never see the exception: ``parse_script``, ``arguments_of`` and ``printed`` turn it into a ``ScriptIssue`` or a
``ScriptFailure``.
"""

from __future__ import annotations

from enum import StrEnum


class ScriptErrorCode(StrEnum):
    """Why a script was refused or stopped."""

    # Found before anything runs; the model gets them as a correction.
    NOT_ALLOWED = "not_allowed"
    SYNTAX = "syntax"
    TOO_LONG = "too_long"
    EMPTY = "empty"
    WRONG_USE = "wrong_use"  # allowed Python, but the tool, its result or the goal does not fit
    # Found while a value is worked out; the step fails.
    VALUE_MISSING = "value_missing"
    UNDECIDED = "undecided"
    SCRIPT_ERROR = "script_error"
    LIMIT = "limit"


class ScriptRunError(Exception):
    """A replay cannot go on. The text names the kind of error and never a value: a value may be somebody else's text."""

    def __init__(self, code: ScriptErrorCode, text: str, *, line: int = 0, hint: str = "") -> None:
        """``line`` 0: not known yet; the interpreter fills in that of the statement."""
        super().__init__(text)
        self.code = code
        self.text = text
        self.line = line
        self.hint = hint


def limit_error(text: str) -> ScriptRunError:
    """A limit of PAI-ORCH-043 section 8 would be passed."""
    return ScriptRunError(ScriptErrorCode.LIMIT, text)


def script_error(text: str) -> ScriptRunError:
    """The script made a mistake real Python would also report."""
    return ScriptRunError(ScriptErrorCode.SCRIPT_ERROR, text)
