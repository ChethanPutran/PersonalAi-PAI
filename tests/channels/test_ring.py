import random

import pytest

from pai.channels.models import DataOut, Gap
from pai.channels.ring import (DEFAULT_MAX_BYTES, DEFAULT_MAX_ITEMS, FutureSequence, ItemTooLarge, RingBuffer,
                               item_size, replay_frames)


def line(n, pad=0):
    return {"text": f"line {n}" + "x" * pad, "ts": float(n)}


def fixed(n, pad=0):
    """Always the same size whatever n is (byte-bound tests need that)."""
    return {"text": f"{n:06d}" + "x" * pad, "ts": 1.0}


def fill(ring, count, start=1, pad=0):
    return ring.append([line(i, pad) for i in range(start, start + count)])


def seqs(result):
    return [e.seq for e in result.entries]


# ---------------------------------------------------------------- numbering
def test_sequences_are_per_item_start_at_one_and_never_skip():
    r = RingBuffer()
    a = r.append([line(1), line(2), line(3)])
    b = r.append([line(4)])
    assert (a.first_seq, a.last_seq, b.first_seq, b.last_seq) == (1, 3, 4, 4)
    assert (r.oldest_seq, r.latest_seq, len(r)) == (1, 4, 4)


def test_an_empty_batch_assigns_nothing():
    r = RingBuffer()
    a = r.append([])
    assert (a.first_seq, a.last_seq, a.evicted) == (None, None, 0) and r.latest_seq == 0


def test_an_empty_buffer_reports_zero_bounds():
    r = RingBuffer()
    assert (r.oldest_seq, r.latest_seq, len(r), r.size_bytes) == (0, 0, 0, 0)


def test_the_default_bounds_are_the_ones_in_the_design():
    assert (DEFAULT_MAX_ITEMS, DEFAULT_MAX_BYTES) == (1000, 512 * 1024)
    r = RingBuffer()
    assert (r.max_items, r.max_bytes) == (1000, 512 * 1024)


def test_stored_items_are_copies_of_the_appended_dicts():
    r = RingBuffer()
    src = line(1)
    r.append([src])
    src["text"] = "changed afterwards"
    assert r.read_from(0).entries[0].item["text"] == "line 1"


# ---------------------------------------------------------------- bounds
def test_the_item_bound_evicts_the_oldest_and_sequences_keep_counting():
    r = RingBuffer(max_items=5)
    out = fill(r, 8)
    assert (len(r), r.oldest_seq, r.latest_seq, out.evicted, r.evicted_total) == (5, 4, 8, 3, 3)
    assert seqs(r.read_from(0)) == [4, 5, 6, 7, 8]


def test_the_byte_bound_evicts_until_it_fits():
    size = item_size(fixed(1, pad=90))
    r = RingBuffer(max_items=1000, max_bytes=size * 3)
    r.append([fixed(i, pad=90) for i in range(1, 11)])
    assert len(r) == 3 and r.size_bytes <= size * 3 and r.latest_seq == 10 and r.oldest_seq == 8


def test_whichever_bound_is_reached_first_wins():
    size = item_size(fixed(1))
    by_bytes = RingBuffer(max_items=100, max_bytes=size * 2 + 1)
    by_items = RingBuffer(max_items=2, max_bytes=10 * size)
    for ring in (by_bytes, by_items):
        ring.append([fixed(i) for i in range(1, 21)])
    assert len(by_bytes) == 2 and len(by_items) == 2


def test_an_item_that_exactly_fills_the_buffer_is_kept_alone():
    it = line(1, pad=50)
    r = RingBuffer(max_items=10, max_bytes=item_size(it))
    r.append([it])
    r.append([line(2, pad=50)])                              # same size: pushes the first out
    assert len(r) == 1 and r.oldest_seq == 2


def test_an_item_larger_than_the_buffer_is_refused_and_nothing_changes():
    r = RingBuffer(max_items=10, max_bytes=100)
    r.append([line(1)])
    before = (len(r), r.latest_seq, r.size_bytes)
    with pytest.raises(ItemTooLarge):
        r.append([line(2), line(3, pad=500), line(4)])       # the middle one is too big: all-or-nothing
    assert (len(r), r.latest_seq, r.size_bytes) == before


def test_an_invalid_buffer_size_is_refused():
    for kw in ({"max_items": 0}, {"max_bytes": 0}, {"max_items": -1}):
        with pytest.raises(ValueError):
            RingBuffer(**kw)


def test_the_bounds_hold_under_a_random_workload_and_the_accounting_never_drifts():
    rng = random.Random(1234)
    r = RingBuffer(max_items=50, max_bytes=4000)
    for _ in range(2000):
        n = rng.randint(0, 12)
        batch = [line(rng.randint(0, 10**6), rng.randint(0, 120)) for _ in range(n)]
        r.append(batch, dropped=rng.choice([0, 0, 0, 3]))
        entries = r.read_from(0).entries
        assert len(r) <= 50 and r.size_bytes <= 4000
        assert r.size_bytes == sum(e.size for e in entries)
        assert [e.seq for e in entries] == list(range(r.oldest_seq, r.latest_seq + 1)) if entries else True


# ---------------------------------------------------------------- reading: from_seq = 0 (backlog, then live)
def test_zero_means_the_whole_backlog_with_no_gap():
    r = RingBuffer(max_items=5)
    fill(r, 8)
    res = r.read_from(0)
    assert res.gap is None and seqs(res) == [4, 5, 6, 7, 8]


def test_zero_with_a_backlog_returns_the_last_n_items():
    r = RingBuffer()
    fill(r, 10)
    assert seqs(r.read_from(0, backlog=3)) == [8, 9, 10]
    assert seqs(r.read_from(0, backlog=0)) == []             # live only
    assert seqs(r.read_from(0, backlog=99)) == list(range(1, 11))


def test_a_negative_backlog_or_sequence_is_refused():
    r = RingBuffer()
    with pytest.raises(ValueError):
        r.read_from(0, backlog=-1)
    with pytest.raises(ValueError):
        r.read_from(-1)


# ---------------------------------------------------------------- reading: from_seq >= 1 (inclusive)
def test_from_seq_is_inclusive():
    r = RingBuffer()
    fill(r, 6)
    assert seqs(r.read_from(4)) == [4, 5, 6]
    assert seqs(r.read_from(1)) == [1, 2, 3, 4, 5, 6]
    assert seqs(r.read_from(6)) == [6]


def test_a_reader_that_saw_up_to_n_gets_exactly_what_it_missed():
    r = RingBuffer()
    fill(r, 5)
    last_seen = 5
    fill(r, 3, start=6)
    res = r.read_from(last_seen + 1)
    assert res.gap is None and seqs(res) == [6, 7, 8]


def test_asking_for_latest_plus_one_is_live_and_returns_nothing():
    r = RingBuffer()
    fill(r, 4)
    res = r.read_from(5)
    assert res.entries == [] and res.gap is None


def test_asking_beyond_latest_plus_one_is_an_error():
    r = RingBuffer()
    fill(r, 4)
    with pytest.raises(FutureSequence):
        r.read_from(6)
    with pytest.raises(FutureSequence):
        RingBuffer().read_from(2)                            # nothing was ever appended


def test_on_an_empty_buffer_one_is_live():
    res = RingBuffer().read_from(1)
    assert res.entries == [] and res.gap is None and (res.oldest_seq, res.latest_seq) == (0, 0)


def test_an_old_from_seq_yields_an_exact_inclusive_gap_then_everything_held():
    r = RingBuffer(max_items=5)
    fill(r, 20)                                              # holds 16..20
    res = r.read_from(3)
    assert res.gap == (3, 15) and seqs(res) == [16, 17, 18, 19, 20]
    res1 = r.read_from(1)
    assert res1.gap == (1, 15)
    res_edge = r.read_from(16)
    assert res_edge.gap is None and seqs(res_edge) == [16, 17, 18, 19, 20]
    res_just = r.read_from(15)
    assert res_just.gap == (15, 15) and seqs(res_just) == [16, 17, 18, 19, 20]


def test_reported_bounds_describe_what_is_held():
    r = RingBuffer(max_items=5)
    fill(r, 20)
    res = r.read_from(0)
    assert (res.oldest_seq, res.latest_seq) == (16, 20)


def test_a_reconnect_after_eviction_loses_exactly_the_reported_range():
    r = RingBuffer(max_items=10)
    fill(r, 5)
    last_seen = 5
    fill(r, 30, start=6)                                     # 35 total, holds 26..35
    res = r.read_from(last_seen + 1)
    assert res.gap == (6, 25)
    got = set(range(1, last_seen + 1)) | set(range(res.gap[0], res.gap[1] + 1)) | set(seqs(res))
    assert got == set(range(1, 36))                          # seen + reported gap + replay = everything, no hole


# ---------------------------------------------------------------- dropped counters
def test_dropped_counts_travel_with_the_next_item():
    r = RingBuffer()
    r.append([line(1)], dropped=0)
    r.append([line(2), line(3)], dropped=4)
    r.append([line(4)], dropped=1)
    assert [e.dropped for e in r.read_from(0).entries] == [0, 4, 0, 1]


def test_dropped_from_an_empty_batch_is_carried_to_the_next_item():
    r = RingBuffer()
    r.append([], dropped=7)
    r.append([], dropped=2)
    r.append([line(1)])
    assert r.read_from(0).entries[0].dropped == 9


def test_negative_dropped_is_refused():
    with pytest.raises(ValueError):
        RingBuffer().append([line(1)], dropped=-1)


# ---------------------------------------------------------------- replay as frames
def test_a_replay_is_an_optional_gap_then_data_frames():
    r = RingBuffer(max_items=5)
    fill(r, 20)
    frames = replay_frames(r.read_from(3))
    assert isinstance(frames[0], Gap) and (frames[0].from_seq, frames[0].to_seq) == (3, 15)
    assert isinstance(frames[1], DataOut) and frames[1].first_seq == 16 and len(frames[1].items) == 5
    assert len(frames) == 2


def test_no_gap_frame_when_nothing_was_missed():
    r = RingBuffer()
    fill(r, 3)
    frames = replay_frames(r.read_from(1))
    assert len(frames) == 1 and isinstance(frames[0], DataOut)


def test_an_empty_replay_has_no_frames():
    assert replay_frames(RingBuffer().read_from(0)) == []
    r = RingBuffer()
    fill(r, 3)
    assert replay_frames(r.read_from(4)) == []


def test_frames_are_cut_by_item_count_and_keep_sequence_arithmetic():
    r = RingBuffer()
    fill(r, 10)
    frames = replay_frames(r.read_from(1), max_items=4)
    assert [len(f.items) for f in frames] == [4, 4, 2]
    assert [f.first_seq for f in frames] == [1, 5, 9]
    for f in frames:
        for i, item in enumerate(f.items):
            assert item["ts"] == float(f.first_seq + i)      # item i of a frame has sequence first_seq + i


def test_frames_are_cut_by_bytes_and_an_oversized_item_gets_its_own_frame():
    r = RingBuffer(max_bytes=10_000)
    r.append([line(1, 10), line(2, 10), line(3, 400), line(4, 10)])
    size_small = item_size(line(1, 10))
    frames = replay_frames(r.read_from(1), max_bytes=size_small * 2)
    assert [len(f.items) for f in frames] == [2, 1, 1]       # two small ones, the big one alone, then the last
    assert [f.first_seq for f in frames] == [1, 3, 4]


def test_replayed_dropped_counts_match_what_a_live_subscriber_saw():
    r = RingBuffer()
    r.append([line(1)])
    r.append([line(2), line(3)], dropped=5)
    frames = replay_frames(r.read_from(1))
    assert len(frames) == 1 and frames[0].dropped == 5
    frames = replay_frames(r.read_from(1), max_items=1)
    assert [f.dropped for f in frames] == [0, 5, 0]


def test_frame_limits_must_be_positive():
    res = RingBuffer().read_from(0)
    for kw in ({"max_items": 0}, {"max_bytes": 0}):
        with pytest.raises(ValueError):
            replay_frames(res, **kw)


def test_replayed_frames_cover_the_ring_exactly_with_no_duplicates_or_holes():
    rng = random.Random(7)
    r = RingBuffer(max_items=200, max_bytes=20_000)
    for _ in range(300):
        r.append([line(rng.randint(0, 99), rng.randint(0, 60)) for _ in range(rng.randint(1, 5))])
    res = r.read_from(0)
    frames = replay_frames(res, max_items=17, max_bytes=900)
    covered = []
    for f in frames:
        covered.extend(range(f.first_seq, f.first_seq + len(f.items)))
    assert covered == [e.seq for e in res.entries]
