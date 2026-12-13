"""calc.eval and time.* are pure: the calculator must never run arbitrary code or hang on huge numbers."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from pai.orchestration.builtins import calc, clock


@pytest.mark.parametrize(
    "expr,want",
    [
        ("2+2", 4),
        ("(12.5*8)/3", 33.333333333333),
        ("2^10", 1024),
        ("10 % 3", 1),
        ("7 // 2", 3),
        ("sqrt(144)", 12),
        ("round(2.567, 1)", 2.6),
        ("max(3, 9, 4)", 9),
        ("-3 * +2", -6),
        ("1,000 * 2", 2000),
        ("pi*2", 6.28318530718),
        ("factorial(5)", 120),
        ("2 ** 0.5", 1.41421356237),
    ],
)
def test_arithmetic(expr, want):
    assert calc.calculate(expr)["result"] == pytest.approx(want)


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('id')",
        "open('/etc/passwd')",
        "().__class__",
        "x + 1",
        "[1,2]",
        "lambda: 1",
        "2 ** 99999999",
        "9 ** 9 ** 9",
        "10**100000",
        "1/0",
        "sqrt(-1)",
        "",
        "a.b",
        "'a' * 3",
        "abs(x=1)",
        "factorial(99999)",
        "1 +",
        "1" * 300,
    ],
)
def test_hostile_or_bad_input_is_refused_not_run(expr):
    with pytest.raises(calc.CalcError):
        calc.calculate(expr)


@pytest.mark.parametrize(
    "expr,want,unit",
    [
        ("5 km to miles", 3.10685596119, "miles"),
        ("1 mile in km", 1.609344, "km"),
        ("72 F to C", 22.2222222222, "C"),
        ("0 c to k", 273.15, "k"),
        ("2 hours to minutes", 120, "minutes"),
        ("1 GiB to MB", 1073.741824, "MB"),
        ("100 kmh to mph", 62.1371192237, "mph"),
        ("5 in to cm", 12.7, "cm"),
    ],
)
def test_unit_conversion(expr, want, unit):
    out = calc.calculate(expr)
    assert out["result"] == pytest.approx(want) and out["unit"] == unit


def test_unit_errors():
    with pytest.raises(calc.CalcError, match="cannot convert"):
        calc.calculate("5 km to kg")
    with pytest.raises(calc.CalcError, match="unit"):
        calc.calculate("5 parsecs to km")


def test_now_in_a_zone_and_default():
    fixed = datetime(2026, 1, 1, 12, 0, tzinfo=ZoneInfo("UTC"))
    assert clock.now("Asia/Tokyo", at=fixed)["display"].endswith("21:00")
    assert clock.now(None, default="Europe/Paris", at=fixed)["display"].endswith("13:00")
    with pytest.raises(ValueError, match="unknown time zone"):
        clock.now("Mars/Base")
    with pytest.raises(ValueError):
        clock.now("../../etc/passwd")


def test_convert_between_zones_and_parsing():
    today = datetime(2026, 1, 1, 9, 0, tzinfo=ZoneInfo("Europe/London"))
    out = clock.convert("15:00", "Europe/London", "Asia/Tokyo", today=today)
    assert out["from"]["display"].endswith("15:00") and out["to"]["display"].endswith("00:00")
    assert clock.convert("3:30 pm", "UTC", "UTC", today=today)["to"]["display"].endswith("15:30")
    for bad in ("25:00", "12:75", "noon", "0:30 pm"):
        with pytest.raises(ValueError):
            clock.convert(bad, "UTC", "UTC", today=today)
