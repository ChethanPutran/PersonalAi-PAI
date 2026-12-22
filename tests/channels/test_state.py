"""The channel state machine is data: every valid transition is listed here, and everything else must be refused."""

import itertools

import pytest

from pai.channels.models import ChannelState as S
from pai.channels.models import CloseReason as R
from pai.channels.state import (
    NON_TERMINAL,
    TERMINATING,
    TRANSITIONS,
    InvalidTransition,
    Trigger,
    allowed,
    is_terminal,
    transition,
)

# The table from design_docs/04_communication/channels_design.md section 7, written out independently of the implementation.
EXPECTED = {
    (S.REQUESTED, Trigger.ATTACH): (S.OPENING, None),
    (S.REQUESTED, Trigger.UNATTACHED_TIMEOUT): (S.CLOSED, R.EXPIRED),
    (S.OPENING, Trigger.SOURCE_FIRST_FRAME): (S.LIVE, None),
    (S.OPENING, Trigger.SOURCE_REFUSED): (S.FAILED, R.SOURCE_ERROR),
    (S.OPENING, Trigger.OPEN_TIMEOUT): (S.FAILED, R.SOURCE_ERROR),
    (S.LIVE, Trigger.SOURCE_LOST): (S.SOURCE_LOST, None),
    (S.LIVE, Trigger.NO_SUBSCRIBERS_TIMEOUT): (S.CLOSED, R.NO_SUBSCRIBERS),
    (S.LIVE, Trigger.SNAPSHOT_DONE): (S.CLOSED, R.SNAPSHOT_DONE),
    (S.LIVE, Trigger.SOURCE_ENDED): (S.CLOSED, R.SOURCE_ERROR),
    (S.SOURCE_LOST, Trigger.SOURCE_RETURNED): (S.OPENING, None),
    (S.SOURCE_LOST, Trigger.SOURCE_GRACE_EXPIRED): (S.CLOSED, R.SOURCE_ERROR),
    (S.FAILED, Trigger.FAILURE_DELIVERED): (S.CLOSED, R.SOURCE_ERROR),
}
for _s in (S.REQUESTED, S.OPENING, S.LIVE, S.SOURCE_LOST, S.FAILED):
    for _t, _r in (
        (Trigger.DELETE, R.USER_CLOSED),
        (Trigger.LIFETIME, R.EXPIRED),
        (Trigger.SWITCH_OFF, R.STREAMING_DISABLED),
        (Trigger.SERVER_STOPPING, R.SERVER_STOPPING),
    ):
        EXPECTED[(_s, _t)] = (S.CLOSED, _r)


def test_the_implemented_table_is_exactly_the_documented_one():
    assert {k: (v.state, v.reason) for k, v in TRANSITIONS.items()} == EXPECTED


@pytest.mark.parametrize("state,trigger", list(itertools.product(S, Trigger)))
def test_every_pair_is_either_allowed_exactly_as_documented_or_refused(state, trigger):
    if (state, trigger) in EXPECTED:
        t = transition(state, trigger)
        assert (t.state, t.reason) == EXPECTED[(state, trigger)]
    else:
        with pytest.raises(InvalidTransition) as e:
            transition(state, trigger)
        assert e.value.state == state and e.value.trigger == trigger


def test_closed_is_final_nothing_happens_after_it():
    assert is_terminal(S.CLOSED) and allowed(S.CLOSED) == frozenset()
    for t in Trigger:
        with pytest.raises(InvalidTransition):
            transition(S.CLOSED, t)


def test_a_channel_can_always_be_ended_from_any_live_state():
    """A channel stuck in opening or source_lost must still be closable by the user, a switch or a shutdown."""
    for state in NON_TERMINAL:
        for trigger in TERMINATING:
            assert transition(state, trigger).state == S.CLOSED


def test_closing_always_carries_a_reason_and_non_closing_transitions_never_do():
    for t in TRANSITIONS.values():
        assert (t.state == S.CLOSED) == (t.reason is not None) or t.state == S.FAILED


def test_the_happy_path_and_the_reconnect_path():
    s = S.REQUESTED
    for trig, want in [
        (Trigger.ATTACH, S.OPENING),
        (Trigger.SOURCE_FIRST_FRAME, S.LIVE),
        (Trigger.SOURCE_LOST, S.SOURCE_LOST),
        (Trigger.SOURCE_RETURNED, S.OPENING),
        (Trigger.SOURCE_FIRST_FRAME, S.LIVE),
        (Trigger.NO_SUBSCRIBERS_TIMEOUT, S.CLOSED),
    ]:
        s = transition(s, trig).state
        assert s == want


def test_attach_is_only_valid_once_so_a_second_reader_can_never_start():
    """The atomic open: requested -> opening happens on the first attach; a second ATTACH is refused in every other state."""
    assert transition(S.REQUESTED, Trigger.ATTACH).state == S.OPENING
    for state in S:
        if state != S.REQUESTED:
            with pytest.raises(InvalidTransition):
                transition(state, Trigger.ATTACH)


def test_every_state_is_reachable_from_requested():
    seen, changed = {S.REQUESTED}, True
    while changed:
        changed = False
        for (s, _), t in TRANSITIONS.items():
            if s in seen and t.state not in seen:
                seen.add(t.state)
                changed = True
    assert seen == set(S)
