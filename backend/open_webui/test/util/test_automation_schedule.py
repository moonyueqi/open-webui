from datetime import datetime, timedelta

import pytest


@pytest.fixture(scope="module")
def schedule(webui_main):
    from open_webui.utils import automations

    return automations


def _dtstart(days_ahead: int = 2) -> str:
    start = (datetime.now() + timedelta(days=days_ahead)).replace(
        hour=9, minute=0, second=0, microsecond=0
    )
    return start.strftime("DTSTART:%Y%m%dT%H%M%S")


def test_interval_of_a_one_shot_schedule_is_none(schedule):
    assert schedule.rrule_interval_seconds(f"{_dtstart()}\nRRULE:FREQ=DAILY;COUNT=1") is None


@pytest.mark.parametrize("count", [10, 12, 100])
def test_interval_is_still_measured_when_count_starts_with_one(schedule, count):
    """COUNT=10 is a repeating schedule; it must not be mistaken for COUNT=1."""
    rule = f"{_dtstart()}\nRRULE:FREQ=HOURLY;COUNT={count}"

    assert schedule.rrule_interval_seconds(rule) == 3600
