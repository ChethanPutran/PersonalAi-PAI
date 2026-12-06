"""The channel state machine as data (design section 7). Pure: no I/O, no clock, no locks.

The service serialises transitions with one lock per channel and asks this module what is allowed; anything not in
``TRANSITIONS`` is rejected, so a bug or a hostile device frame can never put a channel in an impossible state.
"""
from __future__ import annotations

from enum import StrEnum
from typing import Dict, FrozenSet, NamedTuple, Optional, Tuple

from .models import ChannelState as S
from .models import CloseReason as R


class Trigger(StrEnum):
    ATTACH = "attach"                          # the first subscriber attaches
    UNATTACHED_TIMEOUT = "unattached_timeout"  # nobody attached within the unattached expiry
    SOURCE_FIRST_FRAME = "source_first_frame"  # the device's first frame or event
    SOURCE_REFUSED = "source_refused"          # the device refused to open
    OPEN_TIMEOUT = "open_timeout"              # no answer from the device in time
    SOURCE_LOST = "source_lost"                # the device disconnected, or its lease cannot be renewed
    SOURCE_RETURNED = "source_returned"        # the device came back within the source grace
    SOURCE_GRACE_EXPIRED = "source_grace_expired"
    NO_SUBSCRIBERS_TIMEOUT = "no_subscribers_timeout"   # the subscriber grace ran out
    SNAPSHOT_DONE = "snapshot_done"            # a snapshot sent its backlog
    SOURCE_ENDED = "source_ended"              # the device ended a live channel itself (its policy changed, the file is gone for good)
    FAILURE_DELIVERED = "failure_delivered"    # the user was told why it failed
    # "terminating" triggers: valid from every non-terminal state
    DELETE = "delete"
    LIFETIME = "lifetime"
    SWITCH_OFF = "switch_off"                  # allow_log_streaming turned off on the device
    SERVER_STOPPING = "server_stopping"


class Transition(NamedTuple):
    state: S
    reason: Optional[R]


TRANSITIONS: Dict[Tuple[S, Trigger], Transition] = {
    (S.REQUESTED, Trigger.ATTACH): Transition(S.OPENING, None),
    (S.REQUESTED, Trigger.UNATTACHED_TIMEOUT): Transition(S.CLOSED, R.EXPIRED),
    (S.OPENING, Trigger.SOURCE_FIRST_FRAME): Transition(S.LIVE, None),
    (S.OPENING, Trigger.SOURCE_REFUSED): Transition(S.FAILED, R.SOURCE_ERROR),
    (S.OPENING, Trigger.OPEN_TIMEOUT): Transition(S.FAILED, R.SOURCE_ERROR),
    (S.LIVE, Trigger.SOURCE_LOST): Transition(S.SOURCE_LOST, None),
    (S.LIVE, Trigger.NO_SUBSCRIBERS_TIMEOUT): Transition(S.CLOSED, R.NO_SUBSCRIBERS),
    (S.LIVE, Trigger.SNAPSHOT_DONE): Transition(S.CLOSED, R.SNAPSHOT_DONE),
    (S.LIVE, Trigger.SOURCE_ENDED): Transition(S.CLOSED, R.SOURCE_ERROR),
    (S.SOURCE_LOST, Trigger.SOURCE_RETURNED): Transition(S.OPENING, None),
    (S.SOURCE_LOST, Trigger.SOURCE_GRACE_EXPIRED): Transition(S.CLOSED, R.SOURCE_ERROR),
    (S.FAILED, Trigger.FAILURE_DELIVERED): Transition(S.CLOSED, R.SOURCE_ERROR),
}

TERMINATING: Dict[Trigger, R] = {
    Trigger.DELETE: R.USER_CLOSED,
    Trigger.LIFETIME: R.EXPIRED,
    Trigger.SWITCH_OFF: R.STREAMING_DISABLED,
    Trigger.SERVER_STOPPING: R.SERVER_STOPPING,
}

NON_TERMINAL: FrozenSet[S] = frozenset({S.REQUESTED, S.OPENING, S.LIVE, S.SOURCE_LOST, S.FAILED})

for _state in NON_TERMINAL:
    for _trigger, _reason in TERMINATING.items():
        TRANSITIONS[(_state, _trigger)] = Transition(S.CLOSED, _reason)


class InvalidTransition(Exception):
    """The trigger is not allowed in this state. Carries both so the caller can log an id-only message."""

    def __init__(self, state: S, trigger: Trigger) -> None:
        super().__init__(f"channel in state {state.value!r} cannot handle {trigger.value!r}")
        self.state = state
        self.trigger = trigger


def transition(state: S, trigger: Trigger) -> Transition:
    try:
        return TRANSITIONS[(state, trigger)]
    except KeyError:
        raise InvalidTransition(state, trigger) from None


def allowed(state: S) -> FrozenSet[Trigger]:
    return frozenset(t for (s, t) in TRANSITIONS if s == state)


def is_terminal(state: S) -> bool:
    return state not in NON_TERMINAL
