"""One-time tickets and the bounded subscriber queue."""
import asyncio
import threading

import pytest

from pai.channels.models import Closed, CloseReason, DataOut, EventOut, Gap, StateOut
from pai.channels.tickets import MAX_OUTSTANDING_PER_USER, TicketStore
from pai.channels.transport import Subscriber

CID = "chn_0123456789abcdef"
OTHER = "chn_fedcba9876543210"


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


# ============================================================ tickets
def test_a_ticket_works_once_for_its_channel_and_returns_the_owner():
    s = TicketStore()
    t = s.issue("alice", CID)
    assert len(t) >= 43                                       # 256 random bits, url-safe
    assert s.redeem(t, CID) == "alice"
    assert s.redeem(t, CID) is None                           # used up


def test_a_ticket_expires_after_its_lifetime():
    c = Clock()
    s = TicketStore(ttl_s=60, clock=c)
    t = s.issue("alice", CID)
    c.t = 59
    assert s.redeem(t, CID) == "alice"
    t2 = s.issue("alice", CID)
    c.t = 59 + 61
    assert s.redeem(t2, CID) is None


def test_a_ticket_is_bound_to_its_channel_and_burnt_by_a_wrong_use():
    s = TicketStore()
    t = s.issue("alice", CID)
    assert s.redeem(t, OTHER) is None
    assert s.redeem(t, CID) is None                           # presenting it elsewhere burns it


def test_garbage_tickets_are_rejected():
    s = TicketStore()
    s.issue("alice", CID)
    for bad in ("", "x", "x" * 500, None, 5, "' OR 1=1"):
        assert s.redeem(bad, CID) is None


def test_tickets_are_stored_only_as_hashes():
    s = TicketStore()
    t = s.issue("alice", CID)
    assert all(t not in k and t not in repr(v) for k, v in s._by_hash.items())
    assert t not in repr(s.__dict__)


def test_two_threads_racing_with_one_ticket_exactly_one_wins():
    for _ in range(30):
        s = TicketStore()
        t = s.issue("alice", CID)
        out, gate = [], threading.Barrier(8)

        def go():
            gate.wait()
            out.append(s.redeem(t, CID))

        ths = [threading.Thread(target=go) for _ in range(8)]
        [th.start() for th in ths]
        [th.join() for th in ths]
        assert out.count("alice") == 1 and out.count(None) == 7


async def test_two_concurrent_connections_with_one_ticket_exactly_one_wins():
    s = TicketStore()
    t = s.issue("alice", CID)
    res = await asyncio.gather(*[asyncio.to_thread(s.redeem, t, CID) for _ in range(6)])
    assert res.count("alice") == 1


def test_the_store_cannot_be_grown_without_bound_and_expired_entries_are_purged():
    c = Clock()
    s = TicketStore(ttl_s=60, clock=c)
    for _ in range(MAX_OUTSTANDING_PER_USER * 5):
        s.issue("alice", CID)
    assert len(s) == MAX_OUTSTANDING_PER_USER
    s.issue("bob", CID)
    c.t = 1000
    s.issue("bob", CID)
    assert len(s) == 1


def test_revoking_a_channel_removes_its_tickets():
    s = TicketStore()
    a, b = s.issue("alice", CID), s.issue("alice", OTHER)
    s.revoke_channel(CID)
    assert s.redeem(a, CID) is None and s.redeem(b, OTHER) == "alice"


# ============================================================ subscriber queue
def d(first, n=1):
    return DataOut(first_seq=first, items=[{"text": f"l{first + i}", "ts": 1.0} for i in range(n)])


def test_frames_come_out_in_order():
    s = Subscriber("u", capacity=16)
    for i in range(1, 6):
        s.push(d(i))
    assert [f.first_seq for f in s.drain()] == [1, 2, 3, 4, 5]


async def test_next_waits_for_a_frame():
    s = Subscriber("u")
    task = asyncio.create_task(s.next())
    await asyncio.sleep(0.02)
    assert not task.done()
    s.push(d(1))
    assert (await asyncio.wait_for(task, 1)).first_seq == 1


def test_the_queue_never_grows_past_its_capacity_and_a_gap_names_exactly_what_was_skipped():
    s = Subscriber("u", capacity=8, overflow_limit=100)
    for i in range(1, 101):
        s.push(d(i))
        assert len(s) <= 8
    out = s.drain()
    skipped = set()
    kept = set()
    for f in out:
        if isinstance(f, Gap):
            skipped |= set(range(f.from_seq, f.to_seq + 1))
        else:
            kept |= {f.first_seq + k for k in range(len(f.items))}
    assert skipped.isdisjoint(kept) and skipped | kept == set(range(1, 101))        # nothing lost silently, nothing both
    assert [f for f in out if isinstance(f, Gap)] and out[-1].first_seq == 100          # the newest data survives


def test_state_event_and_closed_frames_are_never_dropped_by_overflow():
    s = Subscriber("u", capacity=8, overflow_limit=100)
    s.push(StateOut(state="live"))
    s.push(EventOut(kind="rotated", detail="r"))
    for i in range(1, 60):
        s.push(d(i))
    s.push(Closed(reason=CloseReason.USER_CLOSED, message="bye"))
    out = s.drain()
    assert isinstance(out[0], StateOut) and isinstance(out[1], EventOut) and isinstance(out[-1], Closed)


def test_nothing_is_accepted_after_closed():
    s = Subscriber("u")
    s.push(Closed(reason=CloseReason.USER_CLOSED, message="bye"))
    s.push(d(1))
    s.close(CloseReason.TOO_SLOW, "x")
    assert len(s.drain()) == 1


def test_repeated_overflow_closes_the_subscriber_as_too_slow():
    c = Clock()
    s = Subscriber("u", capacity=8, overflow_limit=5, window_s=30, clock=c)
    i = 0
    while not s.too_slow and i < 10_000:
        i += 1
        s.push(d(i))
        c.t += 0.01
    out = s.drain()
    assert s.too_slow and isinstance(out[-1], Closed) and out[-1].reason == CloseReason.TOO_SLOW and len(s) == 0


def test_occasional_overflow_outside_the_window_does_not_close_it():
    c = Clock()
    s = Subscriber("u", capacity=8, overflow_limit=3, window_s=30, clock=c)
    n = 0
    for burst in range(10):
        for _ in range(8):
            n += 1
            s.push(d(n))
        n += 1
        s.push(d(n))                                      # one overflow
        c.t += 31                                         # long quiet time, then it drains
        s.drain()
    assert not s.too_slow


def test_a_gap_already_waiting_is_merged_not_stacked():
    s = Subscriber("u", capacity=8, overflow_limit=1000)
    for i in range(1, 200):
        s.push(d(i))
    assert sum(isinstance(f, Gap) for f in s.drain()) <= 2
