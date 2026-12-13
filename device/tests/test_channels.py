"""Live log channels on the device: the bounded reader, redaction, rate limiting, the runner's refusals, lease and lifecycle."""

import asyncio
import json
import logging
import os
import re
from pathlib import Path

import pytest

from pai_device.channels import KINDS, ChannelRunner
from pai_device.channels import log_tail as lt
from pai_device.channels.log_tail import Batcher, Limits, LogTailReader, LogTailSpec, clean_line, parse_spec
from pai_device.channels.redact import REDACTED, RedactError, Redactor, build_redactor
from pai_device.channels.runner import MAX_CHANNELS, REMOTE_OFF, STREAMING_OFF

CID = "chn_0123456789abcdef"


# ======================================================================= helpers
def allow(path, **extra):
    return {"allowedPaths": [str(path)], "deniedPaths": [], "readOnly": False, **extra}


def reader(
    path, values=None, *, follow=True, backlog=200, redact_extra=(), strip_ansi=True, limits=None, device_patterns=None
):
    spec = LogTailSpec(
        path=str(path), follow=follow, backlog_lines=backlog, redact_extra=list(redact_extra), strip_ansi=strip_ansi
    )
    from pai_device.files_policy import strict_refusal

    vals = values if values is not None else allow(Path(path).parent)
    return LogTailReader(
        spec,
        refusal=lambda p: strict_refusal(p, vals, "files.read", True, what="live log streaming"),
        redactor=build_redactor(device_patterns, redact_extra),
        limits=limits or Limits(),
    )


def write(path, text, mode="w"):
    with open(path, mode) as f:
        f.write(text)


def append(path, text):
    with open(path, "ab") as f:
        f.write(text if isinstance(text, bytes) else text.encode())


# ======================================================================= the reader
def test_backlog_is_the_last_n_complete_lines(tmp_path):
    p = tmp_path / "a.log"
    write(p, "".join(f"line {i}\n" for i in range(1, 101)))
    out = reader(p, backlog=5).backlog()
    assert out.lines == [f"line {i}" for i in range(96, 101)] and out.refused is None


def test_backlog_zero_sends_nothing_but_still_starts_at_the_end(tmp_path):
    p = tmp_path / "a.log"
    write(p, "old 1\nold 2\n")
    r = reader(p, backlog=0)
    assert r.backlog().lines == []
    append(p, "new\n")
    assert r.poll().lines == ["new"]


def test_a_large_file_is_read_only_from_its_tail_and_the_cut_first_line_is_dropped(tmp_path):
    p = tmp_path / "big.log"
    write(p, "".join(f"line {i:07d} " + "x" * 40 + "\n" for i in range(5000)))  # ~ 260 KiB
    out = reader(p, backlog=1000).backlog()
    assert len(out.lines) <= 1000 and out.lines[-1].startswith("line 0004999")
    assert all(re.match(r"line \d{7} x{40}$", ln) for ln in out.lines)  # no half line at the start


def test_a_snapshot_reads_further_back_than_a_live_backlog(tmp_path):
    p = tmp_path / "big.log"
    write(p, "".join(f"line {i:07d} " + "x" * 90 + "\n" for i in range(5000)))  # ~103 bytes a line
    live = reader(p, backlog=1000, follow=True).backlog()
    snap = reader(p, backlog=1000, follow=False).backlog()
    assert len(snap.lines) == 1000  # 256 KiB holds ~2500 of these
    assert 0 < len(live.lines) < 1000  # 64 KiB holds ~630


def test_a_partial_last_line_is_held_in_follow_mode_and_included_in_a_snapshot(tmp_path):
    p = tmp_path / "a.log"
    write(p, "done 1\ndone 2\nhalf wri")
    live = reader(p, follow=True)
    assert live.backlog().lines == ["done 1", "done 2"]
    assert reader(p, follow=False).backlog().lines == ["done 1", "done 2", "half wri"]
    append(p, "tten\n")
    assert live.poll().lines == ["half written"]


def test_following_delivers_new_lines_and_never_a_partial_one(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    r = reader(p)
    r.backlog()
    append(p, "b\nc")
    assert r.poll().lines == ["b"]
    assert r.poll().lines == []
    append(p, "d\ne\n")
    assert r.poll().lines == ["cd", "e"]


def test_a_line_with_no_newline_that_grows_past_the_cap_is_cut_and_the_rest_discarded(tmp_path):
    p = tmp_path / "a.log"
    write(p, "")
    r = reader(p, limits=Limits(max_line_bytes=200))
    r.backlog()
    append(p, b"y" * (lt.MAX_LINE_READ + 5000))
    out = r.poll()
    assert len(out.lines) == 1 and out.lines[0].endswith(lt.TRUNCATED_MARK) and len(out.lines[0].encode()) <= 200
    append(p, b"y" * 10)  # still the same giant line: discarded
    assert r.poll().lines == []
    append(p, b"\nnext\n")
    assert r.poll().lines == ["next"]


def test_rotation_is_reported_and_the_new_file_is_read_from_its_start(tmp_path):
    p = tmp_path / "a.log"
    write(p, "one\ntwo\n")
    r = reader(p)
    r.backlog()
    append(p, "partial")
    assert r.poll().lines == []  # held: no newline yet
    os.rename(p, tmp_path / "a.log.1")
    write(p, "fresh 1\nfresh 2\n")
    out = r.poll()
    assert ("rotated", "the log was rotated; following the new file") in out.events
    assert out.lines == ["partial", "fresh 1", "fresh 2"]  # the old file's unfinished line is flushed first


def test_truncation_is_reported_and_following_restarts_from_the_start(tmp_path):
    p = tmp_path / "a.log"
    write(p, "x" * 100 + "\n")
    r = reader(p)
    r.backlog()
    write(p, "new\n")  # same inode, smaller
    out = r.poll()
    assert [e[0] for e in out.events] == ["truncated"] and out.lines == ["new"]


def test_a_missing_file_is_reported_once_and_followed_when_it_comes_back(tmp_path):
    p = tmp_path / "later.log"
    r = reader(p)
    first = r.backlog()
    assert r.missing and first.events[0][0] == "file_missing" and first.lines == []
    assert r.poll().events == []  # not repeated every poll
    write(p, "hello\n")
    out = r.poll()
    assert not r.missing and out.lines == ["hello"] and out.events[0][0] == "rotated"


def test_a_file_that_disappears_while_following_is_reported(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    r = reader(p)
    r.backlog()
    p.unlink()
    out = r.poll()
    assert r.missing and out.events == [("file_missing", "the log file disappeared")]


def test_a_fifo_or_a_directory_is_refused_and_never_blocks(tmp_path):
    fifo = tmp_path / "pipe"
    os.mkfifo(fifo)
    out = reader(fifo).backlog()
    assert out.refused and "not a regular file" in out.refused
    d = tmp_path / "dir"
    d.mkdir()
    assert "not a regular file" in (reader(d).backlog().refused or "")


def test_a_symlink_swapped_to_outside_the_allowed_folder_is_refused_on_the_next_poll(tmp_path):
    allowed = tmp_path / "ok"
    allowed.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET\n")
    log = allowed / "a.log"
    write(log, "fine\n")
    r = reader(log, values=allow(allowed))
    assert r.backlog().lines == ["fine"]
    log.unlink()
    log.symlink_to(secret)
    out = r.poll()
    assert out.refused and out.lines == []


def test_a_symlink_to_secrets_is_refused_at_open(tmp_path):
    allowed = tmp_path / "ok"
    allowed.mkdir()
    secret = tmp_path / "s.txt"
    secret.write_text("TOP SECRET\n")
    (allowed / "a.log").symlink_to(secret)
    assert reader(allowed / "a.log", values=allow(allowed)).backlog().refused


def test_binary_garbage_is_decoded_safely_and_control_characters_are_removed(tmp_path):
    p = tmp_path / "a.log"
    p.write_bytes(b"ok\n\xff\xfe\x00\x01garbage\x07\x1b[31mred\x1b[0m\n\x80\x81\n")
    out = reader(p).backlog()
    assert (
        out.lines[0] == "ok" and "garbage" in out.lines[1] and "\x00" not in out.lines[1] and "\x1b" not in out.lines[1]
    )
    assert all(isinstance(ln, str) for ln in out.lines)


def test_ansi_escape_sequences_are_stripped():
    from pai_device.channels.redact import Redactor

    text = clean_line(
        b"\x1b[1;31mERROR\x1b[0m \x1b]0;title\x07done", strip_ansi=True, redactor=Redactor(), max_line_bytes=4096
    )
    assert text == "ERROR done"


def test_a_long_line_is_cut_at_the_byte_limit_on_a_character_boundary():
    text = clean_line(("é" * 3000).encode(), strip_ansi=True, redactor=Redactor(), max_line_bytes=500)
    assert len(text.encode()) <= 500 and text.endswith(lt.TRUNCATED_MARK)
    text.encode("utf-8")  # valid UTF-8 (no split character)


def test_redaction_happens_before_a_line_is_cut(tmp_path):
    secret = "sk-" + "A" * 30
    line = ("x" * 90 + " " + secret).encode()
    text = clean_line(line, strip_ansi=True, redactor=Redactor(), max_line_bytes=4096)
    assert secret not in text and REDACTED in text
    cut = clean_line(
        ("y" * 50 + " password=hunter2hunter2 " + "z" * 5000).encode(),
        strip_ansi=True,
        redactor=Redactor(),
        max_line_bytes=120,
    )
    assert "hunter2" not in cut


def test_backlog_lines_are_redacted_too(tmp_path):
    p = tmp_path / "a.log"
    write(p, "Authorization: Bearer abcdefghijklmnop1234\nstep 1 loss=1.5\n")
    out = reader(p).backlog()
    assert "abcdefghijklmnop1234" not in out.lines[0] and out.lines[1] == "step 1 loss=1.5"


def test_falling_far_behind_jumps_to_the_tail_and_counts_the_skipped_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(lt, "MAX_LAG", 10_000)
    monkeypatch.setattr(lt, "READ_SLICE", 2_000)
    p = tmp_path / "a.log"
    write(p, "")
    r = reader(p)
    r.backlog()
    lines = [f"line {i:05d}\n" for i in range(5000)]  # 11 bytes each = 55 KB >> MAX_LAG
    append(p, "".join(lines))
    out = r.poll()
    assert out.dropped > 4000 and out.lines and out.lines[-1] <= "line 04999"
    assert out.dropped + len(out.lines) <= 5000


def test_the_spec_is_revalidated_on_the_device():
    for bad in (
        {},
        {"path": "relative.log"},
        {"path": "/a/../b.log"},
        {"path": "/a.log", "backlog_lines": 5000},
        {"path": "/a.log", "follow": "yes"},
        {"path": "/a.log", "extra": 1},
        {"path": "/a\x00.log"},
        "nope",
        None,
    ):
        with pytest.raises(ValueError):
            parse_spec(bad)
    assert parse_spec({"path": "~/x.log"}).backlog_lines == 200


def test_limits_outside_the_documented_ranges_are_refused_not_clamped():
    assert Limits.parse(None).max_lines_per_s == 200
    assert Limits.parse({"batch_ms": 100}).batch_ms == 100
    for bad in (
        {"batch_ms": 5},
        {"max_lines_per_s": 0},
        {"max_line_bytes": "big"},
        {"nope": 1},
        {"batch_ms": True},
        [1],
    ):
        with pytest.raises(ValueError):
            Limits.parse(bad)


# ======================================================================= redaction
@pytest.mark.parametrize(
    "line,secret",
    [
        ("Authorization: Bearer abcdefghijklmnop1234", "abcdefghijklmnop1234"),
        ("calling with sk-ABCDEFGHIJKLMNOPQRST now", "sk-ABCDEFGHIJKLMNOPQRST"),
        ("aws key AKIAIOSFODNN7EXAMPLE used", "AKIAIOSFODNN7EXAMPLE"),
        ("token ghp_abcdefghijklmnopqrstuv123", "ghp_abcdefghijklmnopqrstuv123"),
        ("jwt eyJhbGciOiJI.eyJzdWIiOiIx.SflKxwRJSMeKKF2Q", "SflKxwRJSMeKKF2Q"),
        ("password=hunter2hunter2", "hunter2hunter2"),
        ('db_password: "s3cr3t value"', "s3cr3t value"),
        ("API_KEY=abc123def456", "abc123def456"),
        ("client_secret = topsecretvalue", "topsecretvalue"),
    ],
)
def test_built_in_patterns_hide_common_secrets(line, secret):
    out = Redactor().apply(line)
    assert secret not in out and REDACTED in out


@pytest.mark.parametrize(
    "line", ["step 4200 loss=1.83", "max_tokens=512", "tokens_per_sec: 1234.5", "lr=3e-4", "epoch 3/10 acc 0.91"]
)
def test_ordinary_training_output_is_left_alone(line):
    assert Redactor().apply(line) == line


def test_a_private_key_block_is_hidden_across_lines():
    r = Redactor()
    block = ["-----BEGIN RSA PRIVATE KEY-----", "MIIEpAIBAAKCAQEA7", "abcdef", "-----END RSA PRIVATE KEY-----", "after"]
    out = [r.apply(ln) for ln in block]
    assert out[:4] == ["[REDACTED private key]"] * 4 and out[4] == "after"
    assert Redactor().apply("-----BEGIN PRIVATE KEY----- x -----END PRIVATE KEY-----") == "[REDACTED private key]"


def test_device_and_request_patterns_are_added_on_top_of_the_built_in_ones():
    r = build_redactor([r"internal-\d+"], [r"customer=\w+"])
    out = r.apply("internal-4412 customer=acme password=hunter2hunter2")
    assert "internal-4412" not in out and "acme" not in out and "hunter2" not in out


def test_a_request_can_never_remove_the_built_in_protection():
    r = build_redactor(None, [r"harmless"])
    assert "hunter2hunter2" not in r.apply("password=hunter2hunter2")


@pytest.mark.parametrize(
    "device,extra",
    [
        (["(a+)+$"], None),
        (["("], None),
        (None, ["(.*)*x"]),
        (None, ["x" * 201]),
        (None, ["a"] * 11),
        (["a"] * 21, None),
        ("not a list", None),
        (None, "not a list"),
    ],
)
def test_an_unusable_pattern_refuses_the_channel_instead_of_dropping_protection(device, extra):
    with pytest.raises(RedactError):
        build_redactor(device, extra)


def test_up_to_twenty_device_patterns_are_accepted():
    assert build_redactor([f"zq{i:02d}" for i in range(20)], None).apply("zq19") == REDACTED


# ======================================================================= rate limiting
def test_under_budget_everything_passes_in_order():
    b = Batcher(Limits(max_lines_per_s=1000, batch_ms=200))
    b.add(["a", "b", "c"], 1.0)
    items, dropped = b.take()
    assert [i["text"] for i in items] == ["a", "b", "c"] and dropped == 0 and not b.pending()


def test_over_the_line_budget_the_newest_lines_are_kept_and_the_rest_counted():
    b = Batcher(Limits(max_lines_per_s=100, batch_ms=100))  # 10 lines per window
    b.add([f"l{i}" for i in range(50)], 1.0)
    items, dropped = b.take()
    assert [i["text"] for i in items] == [f"l{i}" for i in range(40, 50)] and dropped == 40


def test_over_the_byte_budget_the_newest_fit_and_one_longest_line_always_fits():
    lim = Limits(max_line_bytes=1000, max_bytes_per_s=10_000, batch_ms=100)  # 1000 bytes per window
    b = Batcher(lim)
    b.add(["x" * 400 for _ in range(10)], 1.0)
    items, dropped = b.take()
    assert 1 <= len(items) <= 3 and dropped == 10 - len(items)
    b2 = Batcher(Limits(max_line_bytes=4096, max_bytes_per_s=1024, batch_ms=20))
    b2.add(["y" * 4096], 1.0)
    assert len(b2.take()[0]) == 1


def test_externally_reported_drops_are_added_and_memory_between_flushes_is_bounded():
    b = Batcher(Limits(max_lines_per_s=100, batch_ms=100))
    b.add([], 1.0, dropped=7)
    assert b.pending() and b.take() == ([], 7)
    b.add([f"l{i}" for i in range(10_000)], 1.0)
    assert len(b._items) <= b.max_lines * 4
    _, dropped = b.take()
    assert dropped >= 10_000 - b.max_lines


# ======================================================================= the runner
class Wire:
    def __init__(self):
        self.frames = []
        self.fail = False

    async def send(self, frame):
        if self.fail:
            raise ConnectionError("closed")
        self.frames.append(json.loads(json.dumps(frame)))

    def of(self, type_, cid=CID):
        return [f for f in self.frames if f["type"] == type_ and f["channel_id"] == cid]


def make_runner(
    tmp_path, *, values="default", installed=True, streaming=True, remote_ok=lambda r: True, clock=None, poll_s=0.01
):
    wire = Wire()
    state = {
        "values": allow(tmp_path) if values == "default" else values,
        "installed": installed,
        "streaming": streaming,
    }
    kw = {"clock": clock} if clock else {}
    runner = ChannelRunner(
        wire.send,
        files_values=lambda: state["values"],
        files_installed=lambda: state["installed"],
        streaming_allowed=lambda: state["streaming"],
        remote_invoke_allowed=remote_ok,
        poll_s=poll_s,
        **kw,
    )
    return runner, wire, state


def open_frame(path, cid=CID, **over):
    f = {
        "type": "channel.open",
        "channel_id": cid,
        "kind": "log.tail",
        "version": 1,
        "params": {"path": str(path), "backlog_lines": 200, "follow": True},
        "limits": {"max_line_bytes": 4096, "max_lines_per_s": 200, "max_bytes_per_s": 262144, "batch_ms": 20},
        "lease_s": 45,
        "from_seq": 0,
    }
    f.update(over)
    return f


async def until(pred, timeout=3.0):
    end = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < end:
        if pred():
            return True
        await asyncio.sleep(0.01)
    return pred()


def texts(wire, cid=CID):
    return [i["text"] for f in wire.of("channel.data", cid) for i in f["items"]]


async def test_the_device_advertises_what_it_can_produce(tmp_path):
    runner, *_ = make_runner(tmp_path)
    assert runner.kinds() == KINDS == ["log.tail/1"]


async def test_open_sends_the_backlog_first_then_follows_with_increasing_batch_numbers(tmp_path):
    p = tmp_path / "a.log"
    write(p, "one\ntwo\n")
    runner, wire, _ = make_runner(tmp_path)
    await runner.handle(open_frame(p))
    assert await until(lambda: wire.of("channel.data"))
    first = wire.of("channel.data")[0]
    assert first["batch"] == 1 and [i["text"] for i in first["items"]] == ["one", "two"] and "final" not in first
    append(p, "three\nfour\n")
    assert await until(lambda: "four" in texts(wire))
    batches = [f["batch"] for f in wire.of("channel.data")]
    assert batches == sorted(set(batches)) and batches[0] == 1
    assert runner.active() == [{"channel_id": CID, "path": str(p), "follow": True, "requested_by": None}]
    await runner.stop_all()


async def test_an_empty_log_still_sends_a_first_frame_so_the_backend_knows_the_source_is_up(tmp_path):
    p = tmp_path / "a.log"
    write(p, "")
    runner, wire, _ = make_runner(tmp_path)
    await runner.handle(open_frame(p))
    assert await until(lambda: wire.of("channel.data"))
    assert wire.of("channel.data")[0]["items"] == []
    await runner.stop_all()


async def test_a_snapshot_sends_the_backlog_flags_the_last_batch_and_stops(tmp_path):
    p = tmp_path / "a.log"
    write(p, "".join(f"line {i}\n" for i in range(450)))
    runner, wire, _ = make_runner(tmp_path)
    await runner.handle(open_frame(p, params={"path": str(p), "follow": False, "backlog_lines": 450}))
    assert await until(lambda: any(f.get("final") for f in wire.of("channel.data")))
    frames = wire.of("channel.data")
    assert [len(f["items"]) for f in frames] == [200, 200, 50]  # split into bounded frames
    assert [bool(f.get("final")) for f in frames] == [False, False, True]
    assert await until(lambda: runner.active() == [])
    n = len(wire.frames)
    await asyncio.sleep(0.1)
    assert len(wire.frames) == n  # nothing more is read or sent


async def test_a_snapshot_of_an_empty_file_is_one_final_empty_frame(tmp_path):
    p = tmp_path / "a.log"
    write(p, "")
    runner, wire, _ = make_runner(tmp_path)
    await runner.handle(open_frame(p, params={"path": str(p), "follow": False}))
    assert await until(lambda: wire.of("channel.data"))
    assert wire.of("channel.data")[0]["final"] is True and wire.of("channel.data")[0]["items"] == []


async def test_a_snapshot_of_a_missing_file_ends_with_a_plain_message(tmp_path):
    runner, wire, _ = make_runner(tmp_path)
    await runner.handle(open_frame(tmp_path / "nope.log", params={"path": str(tmp_path / "nope.log"), "follow": False}))
    assert await until(lambda: wire.of("channel.event")[-1:] and wire.of("channel.event")[-1]["kind"] == "source_error")
    assert "does not exist" in wire.of("channel.event")[-1]["detail"] and runner.active() == []


async def test_a_missing_file_in_follow_mode_is_reported_and_followed_when_it_appears(tmp_path):
    p = tmp_path / "later.log"
    runner, wire, _ = make_runner(tmp_path)
    await runner.handle(open_frame(p))
    assert await until(lambda: [e for e in wire.of("channel.event") if e["kind"] == "file_missing"])
    write(p, "arrived\n")
    assert await until(lambda: "arrived" in texts(wire))
    await runner.stop_all()


async def test_rotation_and_truncation_events_reach_the_backend(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    runner, wire, _ = make_runner(tmp_path)
    await runner.handle(open_frame(p))
    assert await until(lambda: wire.of("channel.data"))
    os.rename(p, tmp_path / "a.log.1")
    write(p, "b\n")
    assert await until(lambda: [e for e in wire.of("channel.event") if e["kind"] == "rotated"] and "b" in texts(wire))
    write(p, "")
    assert await until(lambda: [e for e in wire.of("channel.event") if e["kind"] == "truncated"])
    await runner.stop_all()


# ---- refusals: the FIRST frame is a source_error event with plain words, and nothing is read
async def refused(runner, wire, frame, contains):
    await runner.handle(frame)
    assert await until(lambda: wire.frames)
    assert wire.frames[0]["type"] == "channel.event" and wire.frames[0]["kind"] == "source_error"
    assert contains in wire.frames[0]["detail"], wire.frames[0]["detail"]
    assert await until(lambda: runner.active() == [])
    assert not wire.of("channel.data")


async def test_streaming_switched_off_refuses_and_fails_closed(tmp_path):
    p = tmp_path / "a.log"
    write(p, "secret line\n")
    runner, wire, _ = make_runner(tmp_path, streaming=False)
    await refused(runner, wire, open_frame(p), STREAMING_OFF)


async def test_without_the_files_plugin_nothing_is_streamed(tmp_path):
    p = tmp_path / "a.log"
    write(p, "x\n")
    runner, wire, _ = make_runner(tmp_path, installed=False, values=None)
    await refused(runner, wire, open_frame(p), "needs the Files plugin")


async def test_with_the_plugin_but_no_allowed_folder_nothing_is_streamed(tmp_path):
    p = tmp_path / "a.log"
    write(p, "x\n")
    runner, wire, _ = make_runner(tmp_path, values={"allowedPaths": [], "deniedPaths": [], "readOnly": False})
    await refused(runner, wire, open_frame(p), "no folder is allowed")


async def test_a_file_outside_the_allowed_folders_is_refused_with_no_default_fallback(tmp_path):
    ok = tmp_path / "ok"
    ok.mkdir()
    other = tmp_path / "other.log"
    write(other, "x\n")
    runner, wire, _ = make_runner(tmp_path, values=allow(ok))
    await refused(runner, wire, open_frame(other), "")


async def test_secret_and_system_folders_are_never_streamed(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    write(ssh / "id.log", "x\n")
    runner, wire, _ = make_runner(tmp_path)
    await refused(runner, wire, open_frame(ssh / "id.log"), "secrets")
    wire.frames.clear()
    await refused(
        runner, wire, open_frame("/etc/hostname", cid="chn_aaaaaaaaaaaaaaaa", params={"path": "/etc/hostname"}), ""
    )


async def test_a_request_from_outside_needs_remote_use_to_be_on_and_the_requester_is_passed_on(tmp_path):
    p = tmp_path / "a.log"
    write(p, "x\n")
    seen = []

    def remote(requested_by):
        seen.append(requested_by)
        return requested_by == "this-device"

    runner, wire, _ = make_runner(tmp_path, remote_ok=remote)
    await refused(runner, wire, open_frame(p, requested_by_device="phone-1"), REMOTE_OFF)
    wire.frames.clear()
    await runner.handle(open_frame(p, requested_by_device="this-device"))
    assert await until(lambda: wire.of("channel.data"))
    assert seen == ["phone-1", "this-device"]
    await runner.stop_all()


@pytest.mark.parametrize(
    "over,contains",
    [
        ({"kind": "screen.share"}, "cannot produce that kind"),
        ({"version": 2}, "cannot produce that kind"),
        ({"params": {"path": "relative.log"}}, "refused the request"),
        ({"params": {"path": "/a/../b.log"}}, "refused the request"),
        ({"params": {"path": "/a.log", "backlog_lines": 5000}}, "refused the request"),
        ({"params": {"path": "/a.log", "follow": "yes"}}, "refused the request"),
        ({"params": {"path": "/a.log", "extra": 1}}, "refused the request"),
        ({"params": {"path": "/a.log", "redact_extra": ["(a+)+$"]}}, "refused the request"),
        ({"limits": {"batch_ms": 1}}, "refused the request"),
        ({"lease_s": 1}, "refused the request"),
        ({"lease_s": True}, "refused the request"),
        ({"params": "nope"}, "refused the request"),
        ({"requested_by_device": 5}, "malformed"),
    ],
)
async def test_a_malformed_or_unsupported_request_is_refused_with_a_reason(tmp_path, over, contains):
    p = tmp_path / "a.log"
    write(p, "x\n")
    runner, wire, _ = make_runner(tmp_path)
    frame = open_frame(p)
    frame.update(over)
    if "params" in over and isinstance(over["params"], dict) and over["params"].get("path", "").startswith("/a"):
        over["params"]["path"] = over["params"]["path"]
    await refused(runner, wire, frame, contains)


async def test_an_invalid_device_redaction_pattern_refuses_the_channel(tmp_path):
    p = tmp_path / "a.log"
    write(p, "x\n")
    runner, wire, _ = make_runner(tmp_path, values=allow(tmp_path, redactPatterns=["(a+)+$"]))
    await refused(runner, wire, open_frame(p), "refused the request")


async def test_device_redaction_patterns_apply_to_streamed_lines(tmp_path):
    p = tmp_path / "a.log"
    write(p, "customer=acme step 1 password=hunter2hunter2\n")
    runner, wire, _ = make_runner(tmp_path, values=allow(tmp_path, redactPatterns=[r"customer=\w+"]))
    await runner.handle(open_frame(p, params={"path": str(p), "redact_extra": [r"step \d+"]}))
    assert await until(lambda: wire.of("channel.data"))
    line = wire.of("channel.data")[0]["items"][0]["text"]
    assert "acme" not in line and "hunter2" not in line and "step 1" not in line and REDACTED in line
    await runner.stop_all()


async def test_a_bad_channel_id_is_ignored_without_a_reply(tmp_path):
    p = tmp_path / "a.log"
    write(p, "x\n")
    runner, wire, _ = make_runner(tmp_path)
    for bad in ("../etc", "chn_xyz", "", None, 5):
        await runner.handle(open_frame(p, cid=bad))
    assert wire.frames == [] and runner.active() == []


async def test_a_device_refuses_more_channels_than_its_limit(tmp_path):
    p = tmp_path / "a.log"
    write(p, "x\n")
    runner, wire, _ = make_runner(tmp_path)
    for i in range(MAX_CHANNELS):
        await runner.handle(open_frame(p, cid=f"chn_{i:016x}"))
    assert len(runner.active()) == MAX_CHANNELS
    await refused_extra(runner, wire, open_frame(p, cid="chn_ffffffffffffffff"))
    await runner.stop_all()


async def refused_extra(runner, wire, frame):
    await runner.handle(frame)
    ev = [f for f in wire.frames if f["channel_id"] == frame["channel_id"] and f["type"] == "channel.event"]
    assert ev and ev[0]["kind"] == "source_error" and "already streams" in ev[0]["detail"]


# ---- lifecycle
async def test_close_stops_the_reader_and_nothing_more_is_sent(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    runner, wire, _ = make_runner(tmp_path)
    await runner.handle(open_frame(p))
    assert await until(lambda: wire.of("channel.data"))
    await runner.handle({"type": "channel.close", "channel_id": CID, "reason": "user_closed"})
    assert runner.active() == []
    n = len(wire.frames)
    append(p, "after close\n")
    await asyncio.sleep(0.15)
    assert len(wire.frames) == n and "after close" not in texts(wire)


async def test_stop_all_stops_every_reader_when_the_connection_drops(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    runner, wire, _ = make_runner(tmp_path)
    for i in range(3):
        await runner.handle(open_frame(p, cid=f"chn_{i:016x}"))
    await runner.stop_all("the connection to the backend ended")
    assert runner.active() == []
    n = len(wire.frames)
    append(p, "more\n")
    await asyncio.sleep(0.1)
    assert len(wire.frames) == n


async def test_the_lease_expiring_stops_the_reader_when_the_backend_goes_quiet(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    now = [1000.0]
    runner, wire, _ = make_runner(tmp_path, clock=lambda: now[0])
    await runner.handle(open_frame(p, lease_s=10))
    assert await until(lambda: wire.of("channel.data"))
    now[0] += 9
    await asyncio.sleep(0.1)
    assert runner.active()  # still within the lease
    now[0] += 5  # 14 s without a backend frame
    assert await until(lambda: runner.active() == [])
    n = len(wire.frames)
    append(p, "ignored\n")
    await asyncio.sleep(0.1)
    assert len(wire.frames) == n  # the file is no longer read


async def test_a_keepalive_or_any_backend_frame_renews_the_lease(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    now = [1000.0]
    runner, wire, _ = make_runner(tmp_path, clock=lambda: now[0])
    await runner.handle(open_frame(p, lease_s=10))
    assert await until(lambda: wire.of("channel.data"))
    for _ in range(4):
        now[0] += 8
        await runner.handle({"type": "channel.keepalive", "channel_id": CID})
        await asyncio.sleep(0.05)
    assert runner.active()
    now[0] += 8
    await runner.handle({"type": "channel.update", "channel_id": CID, "patch": {"backlog_lines": 10}})  # also renews
    now[0] += 8
    await asyncio.sleep(0.05)
    assert runner.active()
    await runner.stop_all()


async def test_streaming_switched_off_while_following_ends_the_channel(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    runner, wire, state = make_runner(tmp_path)
    await runner.handle(open_frame(p))
    assert await until(lambda: wire.of("channel.data"))
    state["streaming"] = False
    assert await until(lambda: runner.active() == [])
    assert (
        wire.of("channel.event")[-1]["kind"] == "source_error"
        and "turned off" in wire.of("channel.event")[-1]["detail"]
    )
    append(p, "after\n")
    await asyncio.sleep(0.1)
    assert "after" not in texts(wire)


async def test_the_files_policy_changing_while_following_ends_the_channel(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    runner, wire, state = make_runner(tmp_path)
    await runner.handle(open_frame(p))
    assert await until(lambda: wire.of("channel.data"))
    state["values"] = allow(tmp_path / "somewhere_else")
    assert await until(lambda: runner.active() == [])
    assert wire.of("channel.event")[-1]["kind"] == "source_error"


async def test_update_accepts_only_what_the_kind_lists(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    runner, wire, _ = make_runner(tmp_path)
    await runner.handle(open_frame(p))

    def ev():
        return [e["detail"] for e in wire.of("channel.event") if e["kind"] == "updated"]

    await runner.handle({"type": "channel.update", "channel_id": CID, "patch": {"backlog_lines": 50}})
    await runner.handle({"type": "channel.update", "channel_id": CID, "patch": {"path": "/etc/passwd"}})
    await runner.handle({"type": "channel.update", "channel_id": CID, "patch": {"redact_extra": []}})
    await runner.handle({"type": "channel.update", "channel_id": CID, "patch": {"backlog_lines": 99999}})
    await runner.handle({"type": "channel.update", "channel_id": CID, "patch": {}})
    got = ev()
    assert got[0] == "updated" and all(g.startswith("the change was refused") for g in got[1:]) and len(got) == 5
    assert runner.active()  # a refused change never kills the channel
    await runner.stop_all()


async def test_reopening_a_channel_replaces_its_reader(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    runner, _, _ = make_runner(tmp_path)
    await runner.handle(open_frame(p))
    first = next(iter(runner._channels.values())).task
    await runner.handle(open_frame(p))
    assert await until(lambda: first.done()) and len(runner.active()) == 1
    await runner.stop_all()


async def test_a_dead_socket_does_not_crash_the_channel_and_the_lease_ends_it(tmp_path):
    p = tmp_path / "a.log"
    write(p, "a\n")
    now = [1000.0]
    runner, wire, _ = make_runner(tmp_path, clock=lambda: now[0])
    await runner.handle(open_frame(p, lease_s=10))
    assert await until(lambda: wire.of("channel.data"))
    wire.fail = True
    append(p, "while down\n")
    await asyncio.sleep(0.1)
    assert runner.active()
    now[0] += 20
    assert await until(lambda: runner.active() == [])


async def test_a_flood_is_rate_limited_and_the_drops_are_reported_exactly(tmp_path):
    p = tmp_path / "a.log"
    write(p, "")
    runner, wire, _ = make_runner(tmp_path)
    await runner.handle(
        open_frame(
            p, limits={"max_line_bytes": 4096, "max_lines_per_s": 100, "max_bytes_per_s": 262144, "batch_ms": 100}
        )
    )
    assert await until(lambda: wire.of("channel.data"))
    n = 500
    append(p, "".join(f"flood {i}\n" for i in range(n)))
    assert await until(lambda: sum(len(f["items"]) + f["dropped"] for f in wire.of("channel.data")) >= n, timeout=5)
    frames = wire.of("channel.data")[1:]
    assert all(len(f["items"]) <= 10 for f in frames)  # 100 lines/s * 0.1 s
    assert sum(f["dropped"] for f in frames) > 0
    assert sum(len(f["items"]) + f["dropped"] for f in frames) == n  # nothing unaccounted for
    await runner.stop_all()


async def test_no_log_content_ever_reaches_the_device_logs(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "MARKER-UNIQUE-4f9a1c"
    p = tmp_path / "a.log"
    write(p, f"{marker} first\n")
    runner, wire, state = make_runner(tmp_path)
    await runner.handle(open_frame(p))
    assert await until(lambda: wire.of("channel.data"))
    append(p, f"{marker} second\n" + f"{marker} bin \xff\xfe\n")
    wire.fail = True
    await asyncio.sleep(0.1)
    wire.fail = False
    p.write_bytes(b"\x00" * 10)  # truncation
    state["streaming"] = False  # then a policy refusal on the next poll
    assert await until(lambda: runner.active() == [])
    for rec in caplog.records:
        assert marker not in rec.getMessage()
        assert marker not in (rec.exc_text or "")


# ======================================================================= shared protocol
def _shared_schema():
    path = Path(__file__).resolve().parents[2] / "src" / "pai" / "channels" / "schema" / "channels.schema.json"
    if not path.exists():
        pytest.skip("the shared channels schema is not next to this package")
    return json.loads(path.read_text()), path


def _validator(family):
    jsonschema = pytest.importorskip("jsonschema")
    schema, _ = _shared_schema()
    return jsonschema.Draft202012Validator(
        {"$schema": schema["$schema"], "$defs": schema["$defs"], **schema["families"][family]}
    )


async def test_every_frame_the_runner_sends_validates_against_the_shared_schema(tmp_path):
    v = _validator("device")
    p = tmp_path / "a.log"
    write(p, "one\ntwo\n")
    runner, wire, _ = make_runner(tmp_path)
    await runner.handle(open_frame(p))
    await runner.handle(open_frame(p, cid="chn_1111111111111111", params={"path": str(p), "follow": False}))
    await runner.handle(open_frame(p, cid="chn_2222222222222222", kind="nope"))
    assert await until(lambda: wire.of("channel.data", "chn_1111111111111111"))
    os.rename(p, tmp_path / "a.log.1")
    write(p, "x\n")
    assert await until(lambda: [e for e in wire.of("channel.event") if e["kind"] == "rotated"])
    await runner.handle({"type": "channel.update", "channel_id": CID, "patch": {"backlog_lines": 3}})
    await runner.stop_all()
    assert wire.frames
    for f in wire.frames:
        assert not list(v.iter_errors(f)), f


def test_the_open_frames_the_shared_fixtures_call_valid_are_accepted_by_the_device_parsers():
    _, path = _shared_schema()
    fixtures = path.parent / "fixtures"
    seen = 0
    for fx in sorted(fixtures.glob("*open*.json")):
        data = json.loads(fx.read_text())
        if data["family"] != "server_to_device" or not data["valid"]:
            continue
        frame = data["frame"]
        parse_spec(frame.get("params", {"path": "/x.log"}))
        Limits.parse(frame.get("limits"))
        assert 5 <= frame.get("lease_s", 45) <= 600
        seen += 1
    assert seen >= 1
