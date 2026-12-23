"""A crash is saved redacted, then uploaded after the next start; a failed upload is retried, never lost."""

import json
import time

import pytest

from pai_device import crash


def boom():
    raise RuntimeError("login failed for bob@example.com password=hunter2")


def make_exc():
    try:
        boom()
    except RuntimeError as exc:
        return exc


def test_record_saves_a_redacted_report_and_keeps_only_the_newest(tmp_path):
    for _ in range(8):
        assert crash.record(tmp_path, make_exc()) is not None
    files = crash.pending(tmp_path)
    assert len(files) == crash.KEEP
    report = json.loads(files[-1].read_text())
    assert report["kind"] == "crash" and "RuntimeError" in report["summary"] and "boom" in report["traceback"]
    text = files[-1].read_text()
    assert "hunter2" not in text and "bob@example.com" not in text
    assert oct(files[-1].stat().st_mode & 0o777) == "0o600"


def test_redaction_of_a_long_text_is_quick():
    """The time grew with the square of the length (ISS-0409); this runs while the agent is dying."""
    started = time.perf_counter()
    crash.redact("a" * 50_000)
    assert time.perf_counter() - started < 5


def test_record_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert crash.record(blocker, make_exc()) is None  # the state dir is a file: nothing saved, no exception


class Api:
    def __init__(self, fail_on=None):
        self.sent, self.fail_on = [], fail_on

    async def request_json(self, method, path, json=None, **kw):
        if self.fail_on is not None and len(self.sent) == self.fail_on:
            raise RuntimeError("offline")
        self.sent.append((method, path, json))


@pytest.mark.asyncio
async def test_reports_are_uploaded_once_then_deleted(tmp_path):
    crash.record(tmp_path, make_exc())
    crash.record(tmp_path, make_exc())
    api = Api()
    assert await crash.upload_pending(api, "dev1", tmp_path) == 2
    assert {p for _, p, _ in api.sent} == {"/devices/dev1/crash-report"} and crash.pending(tmp_path) == []
    assert await crash.upload_pending(api, "dev1", tmp_path) == 0


@pytest.mark.asyncio
async def test_a_failed_upload_keeps_the_report_for_the_next_start(tmp_path):
    crash.record(tmp_path, make_exc())
    crash.record(tmp_path, make_exc())
    api = Api(fail_on=1)
    assert await crash.upload_pending(api, "dev1", tmp_path) == 1
    assert len(crash.pending(tmp_path)) == 1  # the second is still there
    assert await crash.upload_pending(Api(), "dev1", tmp_path) == 1 and crash.pending(tmp_path) == []


def test_two_crashes_in_the_same_millisecond_are_both_kept(tmp_path, monkeypatch):
    """ISS-0403: the file name was the millisecond clock only, so the second report overwrote the first."""
    monkeypatch.setattr(crash.time, "time", lambda: 1_766_400_000.123)
    first = crash.record(tmp_path, make_exc())
    second = crash.record(tmp_path, make_exc())
    third = crash.record(tmp_path, make_exc())
    assert len({first, second, third}) == 3 and len(crash.pending(tmp_path)) == 3
    assert crash.pending(tmp_path) == sorted([first, second, third])  # oldest first
    assert crash.pending(tmp_path)[0] == first


def test_an_older_report_name_still_sorts_before_a_new_one_of_the_same_millisecond(tmp_path, monkeypatch):
    monkeypatch.setattr(crash.time, "time", lambda: 1_766_400_000.123)
    old = crash._dir(tmp_path)
    old.mkdir(parents=True)
    legacy = old / "001766400000123.json"  # the name this module wrote before the sequence existed
    legacy.write_text("{}")
    new = crash.record(tmp_path, make_exc())
    assert crash.pending(tmp_path) == [legacy, new]


@pytest.mark.parametrize(
    "line,secret",
    [
        ("PAI_PASSWORD=hunter2", "hunter2"),
        ("OPENAI_API_KEY=sk-abcdefghijklmnopqrstuv", "abcdefghijklmnop"),
        ("connect postgresql://pai:s3cretpw@db:5432/pai failed", "s3cretpw"),
        ("{'password': 'hunter2', 'user': 'x'}", "hunter2"),
        ('{"token": "abc123xyz"}', "abc123xyz"),
        ("key AKIAIOSFODNN7EXAMPLE leaked", "AKIAIOSFODNN7EXAMPLE"),
        ("gh token ghp_" + "a" * 36, "a" * 36),
        ("DATABASE__PASSWORD: topsecretvalue", "topsecretvalue"),
    ],
)
def test_redaction_covers_env_names_url_credentials_quoted_dicts_and_key_shapes(line, secret):
    """ISS-0164: the 20-string audit found these slipping through."""
    out = crash.redact(line)
    assert secret not in out, out
