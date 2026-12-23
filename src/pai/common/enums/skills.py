"""Fixed words of the skills feature (PAI-ORCH-023)."""

from __future__ import annotations

from enum import StrEnum


class SkillKind(StrEnum):
    """What a skill is."""

    PROCEDURE = "procedure"  # ordered steps PAI runs exactly as written
    GUIDE = "guide"  # advice the planner and agents read when it fits a request


class SkillSource(StrEnum):
    """Where a skill comes from."""

    BUILTIN = "builtin"  # a reviewed file in the repository: read only
    USER = "user"  # written by the account that owns it


class OnFailure(StrEnum):
    """What a failed step does to the rest of the run."""

    STOP = "stop"
    CONTINUE = "continue"


class SkillRunStatus(StrEnum):
    """How a run of a skill stands."""

    RUNNING = "running"
    WAITING = "waiting"  # it stopped at a checkpoint and goes on when the user says so
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"  # the user cancelled it, or the server stopped while it ran


class LintLevel(StrEnum):
    """An error refuses the save, a warning is only reported."""

    ERROR = "error"
    WARNING = "warning"
