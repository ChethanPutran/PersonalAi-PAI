"""Failure context on the device: opt-in, same folder rules and redaction as a channel, bounded, sent once."""
import asyncio

import pytest

from pai_device.watch import WatchRunner, validate_spec
from pai_device.watch.checks import SpecError
from pai_device.watch.context import capture_failure_context

NOW = 1_700_000_000.0
ALLOW = lambda p: None                                                    # noqa: E731


def test_the_spec_is_off_by_default_and_needs_a_log_and_sane_bounds():
    assert validate_spec({"interval_seconds": 30, "log": {"path": "/a.log"}}).context_lines == 0
    assert validate_spec({"interval_seconds": 30, "log": {"path": "/a.log"}, "context_on_failure": True,
                          "context_lines": 7}).context_lines == 7
    assert validate_spec({"interval_seconds": 30, "log": {"path": "/a.log"}, "context_on_failure": True}).context_lines == 20
    for bad in ({"process": {"pid": 3}, "context_on_failure": True},
                {"log": {"path": "/a.log"}, "context_on_failure": True, "context_lines": 0},
                {"log": {"path": "/a.log"}, "context_on_failure": True, "context_lines": 51},
                {"log": {"path": "/a.log"}, "context_on_failure": True, "context_lines": True},
                {"log": {"path": "/a.log"}, "context_on_failure": True, "context_lines": "9"}):
        with pytest.raises(SpecError):
            validate_spec({"interval_seconds": 30, **bad})
    # "yes" is not "true": only a real boolean turns it on
    assert validate_spec({"interval_seconds": 30, "log": {"path": "/a.log"}, "context_on_failure": "yes"}).context_lines == 0


def test_the_last_lines_are_returned_oldest_first(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("".join(f"line {i}\n" for i in range(100)))
    out = capture_failure_context(str(log), 5, refusal=ALLOW, device_patterns=None)
    assert out == {"lines": [f"line {i}" for i in range(95, 100)]}


def test_secrets_are_redacted_before_the_lines_leave(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("starting\napi_key=sk-abcdefghijklmnopqrstuvwxyz\nAuthorization: Bearer abcdefghijklmnop\n"
                   "my internal id ACME-12345\nTraceback (most recent call last)\n")
    out = capture_failure_context(str(log), 10, refusal=ALLOW, device_patterns=[r"ACME-\d+"])
    text = "\n".join(out["lines"])
    assert "sk-abcdef" not in text and "abcdefghijklmnop" not in text and "ACME-12345" not in text
    assert "Traceback" in text and "[REDACTED]" in text


def test_a_private_key_block_is_redacted_even_when_the_tail_starts_inside_it(tmp_path):
    body = "\n".join("A" * 64 for _ in range(6))
    log = tmp_path / "t.log"
    log.write_text("-----BEGIN PRIVATE KEY-----\n" + body + "\n-----END PRIVATE KEY-----\nTraceback boom\n")
    whole = capture_failure_context(str(log), 50, refusal=ALLOW, device_patterns=None)
    assert "AAAA" not in "\n".join(whole["lines"]) and "Traceback boom" in whole["lines"]
    # a log whose window begins in the middle of the key body (no BEGIN line in view)
    big = tmp_path / "big.log"
    big.write_text("x" * 70_000 + "\n" + body + "\n-----END PRIVATE KEY-----\nTraceback boom\n")
    cut = capture_failure_context(str(big), 50, refusal=ALLOW, device_patterns=None)
    assert "AAAA" not in "\n".join(cut["lines"]) and cut["lines"][-1] == "Traceback boom"


def test_the_folder_rules_apply_and_a_refusal_is_a_note_not_lines(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("secret stuff\n")
    out = capture_failure_context(str(log), 5, refusal=lambda p: "that folder is not allowed", device_patterns=None)
    assert out == {"note": "not saved: that folder is not allowed"}


def test_a_broken_device_pattern_fails_closed(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("hello\n")
    out = capture_failure_context(str(log), 5, refusal=ALLOW, device_patterns=["(a+)+$"])
    assert "lines" not in out and out["note"].startswith("not saved")


def test_missing_file_is_a_note(tmp_path):
    out = capture_failure_context(str(tmp_path / "nope.log"), 5, refusal=ALLOW, device_patterns=None)
    assert "lines" not in out and "cannot read" in out["note"]


def test_size_caps_hold(tmp_path):
    log = tmp_path / "t.log"
    log.write_text("".join(("%02d" % i) + " y" * 4500 + "\n" for i in range(50)))
    out = capture_failure_context(str(log), 50, refusal=ALLOW, device_patterns=None)["lines"]
    assert all(len(l.encode()) <= 4096 for l in out)
    assert sum(len(l.encode()) for l in out) <= 16 * 1024
    assert out[-1].startswith("49")                                       # the newest lines win


async def run_failure(tmp_path, spec_extra, *, refusal=ALLOW, patterns=None, with_rules=True):
    log = tmp_path / "t.log"
    log.write_text("step 1\nstep 2\n")
    sent = []

    async def send(frame):
        sent.append(frame)

    kw = {"device_patterns": lambda: patterns, "context_refusal": refusal} if with_rules else {}
    r = WatchRunner(send, ALLOW, clock=lambda: NOW, **kw)
    spec = {"interval_seconds": 30, "log": {"path": str(log), "error_patterns": ["BOOM"]}, **spec_extra}
    r.set_watches([{"id": "w", "spec": spec}])
    await asyncio.sleep(0.05)                                             # first look: history only
    log.write_text("step 1\nstep 2\nstep 3 token=hunter2hunter2\nBOOM crashed\n")
    await r.check_once("w")
    await r.check_once("w")                                               # repeated final report
    await r.shutdown()
    return sent


@pytest.mark.asyncio
async def test_a_failure_sends_the_context_with_the_final_report_and_repeats_it_unchanged(tmp_path):
    sent = await run_failure(tmp_path, {"context_on_failure": True, "context_lines": 3})
    finals = [f for f in sent if f.get("condition") == "error"]
    assert len(finals) == 2 and finals[0]["context"] == finals[1]["context"]
    lines = finals[0]["context"]["lines"]
    assert lines[-1] == "BOOM crashed" and len(lines) == 3 and "hunter2" not in "\n".join(lines)
    assert all("context" not in f for f in sent if f.get("condition") == "ok")


@pytest.mark.asyncio
async def test_without_the_switch_nothing_beyond_the_matched_line_is_sent(tmp_path):
    sent = await run_failure(tmp_path, {})
    finals = [f for f in sent if f.get("condition") == "error"]
    assert finals and all("context" not in f for f in finals) and finals[0]["matched"] == "BOOM crashed"


@pytest.mark.asyncio
async def test_a_runner_with_no_rules_refuses_instead_of_guessing(tmp_path):
    sent = await run_failure(tmp_path, {"context_on_failure": True}, with_rules=False)
    ctx = [f for f in sent if f.get("condition") == "error"][0]["context"]
    assert "lines" not in ctx and ctx["note"].startswith("not saved")


@pytest.mark.asyncio
async def test_a_refused_folder_sends_a_note(tmp_path):
    sent = await run_failure(tmp_path, {"context_on_failure": True}, refusal=lambda p: "no folder is allowed")
    ctx = [f for f in sent if f.get("condition") == "error"][0]["context"]
    assert ctx == {"note": "not saved: no folder is allowed"}
