"""Crash reports: redacted and bounded on the way in, kept per device for a while, shown to the owner only."""

import time

import pytest

from pai.devices.crash_reports import MAX_TRACEBACK_CHARS, CrashReportStore, clean_report, redact
from pai.security.tokens.device_scope import device_path_allowed

TB = (
    'Traceback (most recent call last):\n  File "/home/alice/.pai/agent.py", line 9, in run\n'
    "RuntimeError: login failed for alice@example.com password=hunter2 Authorization: Bearer abcdefghijklmnop\n"
)


def test_redaction_removes_paths_users_tokens_passwords_and_emails():
    out = redact(TB + "token eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.c2lnbmF0dXJl and pai_enr_abc123DEF")
    assert "alice" not in out and "hunter2" not in out and "abcdefghijklmnop" not in out
    assert "eyJhbGci" not in out and "pai_enr_abc" not in out
    assert "~/.pai/agent.py" in out and "RuntimeError" in out and "line 9" in out  # the useful part stays
    assert redact("C:\\Users\\Bob\\x.py /Users/carol/y.py") == "~\\x.py ~/y.py"


@pytest.mark.parametrize(
    "part", ["a", "a.", "eyJ", "token", "token=", "a@", "bearer ", "https://", "password'", "/home/"]
)
def test_redaction_of_a_long_text_is_quick(part):
    """The time grew with the square of the length (ISS-0409): 50 000 characters took minutes."""
    started = time.perf_counter()
    redact(part * (50_000 // len(part)))
    assert time.perf_counter() - started < 5


def test_a_report_keeps_only_known_fields_bounded_and_the_end_of_a_long_traceback():
    clean = clean_report(
        {
            "kind": "crash",
            "summary": "x" * 999,
            "traceback": "a" * 50_000 + "THE END",
            "evil": "drop me",
            "version": {"nested": 1},
        }
    )
    assert set(clean) == {"kind", "summary", "version", "python", "platform", "occurred_at", "traceback"}
    assert len(clean["summary"]) == 300 and clean["version"] == ""
    assert clean["traceback"].endswith("THE END") and len(clean["traceback"]) <= MAX_TRACEBACK_CHARS + 20


def test_the_store_is_per_user_and_device_newest_first_and_private(tmp_path):
    store = CrashReportStore(tmp_path)
    a = store.add("u1", "d1", {"traceback": TB, "summary": "one"})
    store.add("u1", "d1", {"traceback": "two", "summary": "two"})
    store.add("u2", "d1", {"traceback": "theirs"})
    assert "user_id" not in a and "alice" not in a["traceback"]
    assert [r["summary"] for r in store.list("u1", "d1")] == ["two", "one"]
    assert [r["traceback"] for r in store.list("u2", "d1")] == ["theirs"]
    assert store.list("u1", "other") == [] and store.list("nobody", "d1") == []
    f = next((tmp_path).rglob("*.json"))
    assert oct(f.stat().st_mode & 0o777) == "0o600"
    assert store.clear("u1", "d1") == 2 and store.list("u1", "d1") == [] and len(store.list("u2", "d1")) == 1


def test_old_reports_expire_and_a_crash_loop_cannot_fill_the_disk(tmp_path):
    now = [1_000_000.0]
    store = CrashReportStore(tmp_path, ttl_days=1, max_per_device=3, clock=lambda: now[0])
    store.add("u", "d", {"summary": "old"})
    now[0] += 2 * 86400
    store.add("u", "d", {"summary": "new"})
    assert [r["summary"] for r in store.list("u", "d")] == ["new"]
    for i in range(10):
        now[0] += 1
        store.add("u", "d", {"summary": f"n{i}"})
    assert [r["summary"] for r in store.list("u", "d")] == ["n9", "n8", "n7"]


def test_a_damaged_file_is_dropped_not_fatal(tmp_path):
    store = CrashReportStore(tmp_path)
    store.add("u", "d", {"summary": "ok"})
    next(tmp_path.rglob("*.json")).with_name("000-bad.json").write_text("{nope")
    assert [r["summary"] for r in store.list("u", "d")] == ["ok"]


def test_a_device_credential_may_post_its_own_report_but_not_read_or_clear_them():
    assert device_path_allowed("POST", "/api/v1/devices/d1/crash-report", "d1")
    assert not device_path_allowed("POST", "/api/v1/devices/d2/crash-report", "d1")  # another device
    assert not device_path_allowed("GET", "/api/v1/devices/d1/crash-reports", "d1")
    assert not device_path_allowed("DELETE", "/api/v1/devices/d1/crash-reports", "d1")


def test_server_redaction_matches_the_device_for_env_names_url_credentials_and_key_shapes():
    """ISS-0164: the server repeats the device's redaction, so both must cover the same shapes."""
    from pai.devices.crash_reports import redact

    for line, secret in (
        ("PAI_PASSWORD=hunter2", "hunter2"),
        ("postgresql://pai:s3cretpw@db/pai", "s3cretpw"),
        ("{'password': 'hunter2'}", "hunter2"),
        ("AKIAIOSFODNN7EXAMPLE", "AKIAIOSFODNN7EXAMPLE"),
        ("OPENAI_API_KEY=sk-abcdefghijklmnopqrstuv", "abcdefghijklmnop"),
    ):
        assert secret not in redact(line), line
