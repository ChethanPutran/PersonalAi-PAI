"""One approval, one run: may a failed step be sent again without asking the user a second time?

A one-time approval answers for the call the user saw, once. The automatic retry sent that call again, so the approval
gate asked again, up to three times for one step (ISS-0492). Using the old approval for the new attempt would be worse:
the first attempt may have done part of its work. So such a step is not retried; it fails and the user decides. A
session or permanent approval, or a pre-approval by the server, still covers a retry.
"""

from __future__ import annotations

from typing import Any

from pai.tasks.models import Task

#: ends the error of a step that was not retried for this reason (shown to the user)
APPROVAL_USED_UP_NOTE = "(not retried automatically: it would need your approval again)"


async def approval_is_used_up(task: Task, authorizer: Any, *, must_ask: bool, pre_approved: bool) -> bool:
    """True when sending ``task`` again would show the user the same approval once more.

    ``must_ask``: nothing remembered may answer for this task (untrusted inputs, an admin policy).
    ``pre_approved``: trusted server code approved this run (a schedule under valid consent, the admin tester)."""
    if not task.requires_confirmation:
        return False
    if must_ask:
        return True
    if pre_approved or task.authorization.grant_id is not None:
        return False
    if not hasattr(authorizer, "find_grant_for_task"):
        return True
    return await authorizer.find_grant_for_task(task) is None  # a session approval given for the failed attempt counts
