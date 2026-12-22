"""``run_step`` bounds and records every shutdown step; ``ShutdownReport`` says whether it was clean (ISS-0105)."""

from __future__ import annotations

import asyncio

from pai.server.shutdown import ShutdownReport, run_step


async def test_ok_failing_and_slow_steps_are_recorded_and_never_raise() -> None:
    report = ShutdownReport()

    async def fine() -> None:
        return None

    async def boom() -> None:
        raise RuntimeError("nope")

    async def slow() -> None:
        await asyncio.sleep(5)

    await run_step(report, "fine", fine, timeout=1)
    await run_step(report, "boom", boom, timeout=1)
    await run_step(report, "slow", slow, timeout=0.05)

    by_name = {s.name: s for s in report.steps}
    assert by_name["fine"].ok
    assert not by_name["boom"].ok and by_name["boom"].error == "RuntimeError: nope"
    assert not by_name["slow"].ok and by_name["slow"].error.startswith("timeout")
    assert not report.clean
    assert "boom" in report.summary() and "slow" in report.summary()


async def test_a_report_with_only_good_steps_is_clean() -> None:
    report = ShutdownReport()

    async def fine() -> None:
        return None

    await run_step(report, "fine", fine, timeout=1)
    assert report.clean and "DID NOT" not in report.summary()
