"""ISS-0077: alternation under a repeat ((a|aa)+$ ...) used to pass the nested-quantifier check and froze the agent."""

import re
import time

import pytest

from pai.watch.models import check_pattern, regex_danger
from pai_device.watch import checks as device_checks

BAD = [r"(a|aa)+$", r"(a|a)*b", r"(a|a?)+$", r"(a+)+$", r"(.*)*x", r"([a-z]+)*", r"(?:a|aa)+c", r"(a|aa){1,50}$"]
GOOD = [
    r"Traceback \(most recent call last\)",
    r"(?P<step>\d+)/(?P<total>\d+).*loss[= ](?P<loss>[\d.]+)",
    r"epoch (\d+) (done|finished)",
    r"(\d{1,3}\.){3}\d+",
    r"(?:ab)+c",
    r"(a|b){2}",
    r"error|failed",
]


@pytest.mark.parametrize("p", BAD)
def test_dangerous_patterns_are_refused_on_server_and_device(p):
    assert regex_danger(p) and device_checks.regex_danger(p)
    with pytest.raises(ValueError):
        check_pattern(p)
    with pytest.raises(device_checks.SpecError):
        device_checks._patterns([p], "error_patterns")


@pytest.mark.parametrize("p", GOOD)
def test_ordinary_patterns_still_work(p):
    assert check_pattern(p) == p and regex_danger(p) is None and device_checks.regex_danger(p) is None
    device_checks._patterns([p], "x")


def test_refused_patterns_are_the_slow_ones_so_nothing_slow_gets_compiled():
    for p in BAD[:3]:
        assert regex_danger(p)
    for p in GOOD:
        t = time.monotonic()
        re.compile(p).search("a" * 30 + "!")
        assert time.monotonic() - t < 0.5
