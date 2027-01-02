"""Planning errors that are told to the user as they are."""

from __future__ import annotations


class CannotPlanError(ValueError):
    """A request that cannot be planned, for a reason the user can do something about. The message is written for them.

    A ValueError like every other rejected plan, so callers that treat those as fatal are unchanged."""

    #: Kept with the failed chat message, so that it can be told apart from others.
    code = "cannot_plan"


class NoScriptError(CannotPlanError):
    """The model wrote no usable script, and plans as JSON are switched off (``orchestration.plan_language_fallback``)."""

    code = "no_script"

    def __init__(self) -> None:
        """Nothing has run yet, which is the most important thing to know."""
        super().__init__(
            "I could not work out the steps for this, so nothing was done. Please say it in other words, or ask for one "
            "part at a time."
        )
