import os
import time
from datetime import datetime

import pytest
from pydantic import ValidationError

from pai.config.models.app import AppConfig
from pai.utils import timezone as tzmod
from pai.utils.helpers import get_date


@pytest.fixture(autouse=True)
def _restore_tz():
    before = os.environ.get("TZ")
    yield
    if before is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = before
    time.tzset()
    tzmod.configure_timezone("Asia/Kolkata")


def test_any_iana_zone_is_accepted_and_unknown_is_rejected():
    assert AppConfig(timezone="Europe/London").timezone == "Europe/London"
    with pytest.raises(ValidationError, match="unknown timezone"):
        AppConfig(timezone="Mars/Olympus")


def test_configure_timezone_moves_log_style_local_time():
    tzmod.configure_timezone("Asia/Kolkata")
    assert datetime.now().astimezone().utcoffset().total_seconds() == 5.5 * 3600
    tzmod.configure_timezone("America/New_York")
    assert datetime.now().astimezone().tzname() in ("EST", "EDT")


def test_get_date_follows_the_configured_zone():
    tzmod.configure_timezone("Asia/Tokyo")
    assert get_date().utcoffset().total_seconds() == 9 * 3600
