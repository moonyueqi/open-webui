import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

TZ = "Asia/Shanghai"
HOUR_NS = 3600 * 1_000_000_000


@pytest.fixture(scope="module")
def calendar(webui_main):
    from open_webui.utils import calendar

    return calendar


def ns(year, month, day, hour=0, minute=0, tz=TZ) -> int:
    local = datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(tz))
    return int(local.timestamp()) * 1_000_000_000


def local(timestamp_ns: int, tz=TZ) -> datetime:
    return datetime.fromtimestamp(timestamp_ns / 1_000_000_000, tz=ZoneInfo(tz)).replace(
        tzinfo=None
    )


def event(start_ns: int, rrule: str, hours: float = 1, **extra) -> dict:
    return {
        "id": "event-1",
        "title": "Stand-up",
        "start_at": start_ns,
        "end_at": start_ns + int(hours * HOUR_NS),
        "rrule": rrule,
        **extra,
    }


def starts(calendar, evt, range_start_ns, range_end_ns, tz=TZ) -> list[datetime]:
    instances = calendar.expand_recurring_event(evt, range_start_ns, range_end_ns, tz=tz)
    return [local(instance["start_at"], tz) for instance in instances]


DECEMBER = (ns(2026, 12, 1), ns(2027, 1, 1))


def test_weekly_event_stays_on_the_weekday_it_started_on(calendar):
    wednesday = ns(2026, 11, 4, 9, 30)

    occurrences = starts(calendar, event(wednesday, "FREQ=WEEKLY"), *DECEMBER)

    assert occurrences == [datetime(2026, 12, day, 9, 30) for day in (2, 9, 16, 23, 30)]


def test_monthly_event_stays_on_its_day_of_the_month(calendar):
    the_15th = ns(2026, 8, 15, 14, 0)

    occurrences = starts(
        calendar, event(the_15th, "FREQ=MONTHLY"), ns(2026, 11, 1), ns(2027, 2, 1)
    )

    assert occurrences == [
        datetime(2026, 11, 15, 14, 0),
        datetime(2026, 12, 15, 14, 0),
        datetime(2027, 1, 15, 14, 0),
    ]


def test_yearly_event_recurs_on_its_date(calendar):
    birthday = ns(2020, 12, 25, 8, 0)

    occurrences = starts(calendar, event(birthday, "FREQ=YEARLY"), *DECEMBER)

    assert occurrences == [datetime(2026, 12, 25, 8, 0)]


def test_weekday_event_skips_weekends(calendar):
    monday = ns(2026, 11, 2, 9, 0)

    occurrences = starts(
        calendar,
        event(monday, "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"),
        ns(2026, 12, 7),
        ns(2026, 12, 14),
    )

    assert occurrences == [datetime(2026, 12, day, 9, 0) for day in (7, 8, 9, 10, 11)]


def test_daily_event_keeps_its_time_and_length(calendar):
    evt = event(ns(2026, 11, 20, 18, 15), "FREQ=DAILY", hours=1.5)

    instances = calendar.expand_recurring_event(evt, ns(2026, 12, 1), ns(2026, 12, 4), tz=TZ)

    assert [local(i["start_at"]) for i in instances] == [
        datetime(2026, 12, day, 18, 15) for day in (1, 2, 3)
    ]
    assert all(i["end_at"] - i["start_at"] == int(1.5 * HOUR_NS) for i in instances)
    assert len({i["instance_id"] for i in instances}) == 3
    assert all(i["id"] == "event-1" for i in instances)


def test_nothing_is_shown_before_the_event_starts(calendar):
    evt = event(ns(2027, 3, 1, 9, 0), "FREQ=DAILY")

    assert starts(calendar, evt, *DECEMBER) == []


def test_occurrence_still_running_at_the_start_of_the_range_is_shown(calendar):
    """A two-day event that began yesterday evening is still on today's calendar."""
    evt = event(ns(2026, 11, 2, 20, 0), "FREQ=WEEKLY", hours=30)

    occurrences = starts(calendar, evt, ns(2026, 12, 1), ns(2026, 12, 2))

    assert occurrences == [datetime(2026, 11, 30, 20, 0)]


@pytest.mark.parametrize("tz", ["Pacific/Kiritimati", "Pacific/Pago_Pago", "Asia/Shanghai"])
def test_times_are_on_the_viewers_clock_not_the_servers(calendar, tz):
    evt = event(ns(2026, 11, 4, 9, 0, tz=tz), "FREQ=WEEKLY")

    occurrences = starts(
        calendar, evt, ns(2026, 12, 1, tz=tz), ns(2026, 12, 15, tz=tz), tz=tz
    )

    assert occurrences == [datetime(2026, 12, 2, 9, 0), datetime(2026, 12, 9, 9, 0)]


def test_long_running_series_is_walked_once(calendar):
    """Used to restart from the event's start for every occurrence (quadratic)."""
    evt = event(ns(1996, 1, 1, 7, 0), "FREQ=DAILY")

    started = time.perf_counter()
    occurrences = starts(calendar, evt, ns(2026, 1, 1), ns(2027, 1, 1))
    elapsed = time.perf_counter() - started

    assert len(occurrences) == 365
    assert elapsed < 1.0


def test_scheduled_task_every_half_hour_is_shown_on_the_clock(calendar):
    """Automations are drawn through the same expansion, anchored on their next run."""
    next_run = ns(2026, 12, 1, 10, 30)
    task = event(next_run, "FREQ=MINUTELY;INTERVAL=30", end_at=None)

    occurrences = starts(calendar, task, ns(2026, 12, 1, 10, 10), ns(2026, 12, 1, 12, 0))

    assert occurrences == [
        datetime(2026, 12, 1, 10, 30),
        datetime(2026, 12, 1, 11, 0),
        datetime(2026, 12, 1, 11, 30),
    ]


def test_one_shot_scheduled_task_is_shown_once(calendar):
    next_run = ns(2026, 12, 5, 9, 0)
    task = event(next_run, "DTSTART:20261205T090000\nRRULE:FREQ=DAILY;COUNT=1", end_at=None)

    assert starts(calendar, task, *DECEMBER) == [datetime(2026, 12, 5, 9, 0)]


def test_daily_scheduled_task_is_shown_at_its_time(calendar):
    next_run = ns(2026, 12, 2, 9, 0)
    task = event(next_run, "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", end_at=None)

    occurrences = starts(calendar, task, ns(2026, 12, 1, 12, 0), ns(2026, 12, 5))

    assert occurrences == [datetime(2026, 12, day, 9, 0) for day in (2, 3, 4)]


@pytest.mark.parametrize(
    "rule",
    [
        None,
        "",
        "FREQ=DAILY",
        "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
        "FREQ=WEEKLY",
        "FREQ=MONTHLY",
        "FREQ=YEARLY",
        "FREQ=DAILY;INTERVAL=3",
        "RRULE:FREQ=WEEKLY;BYDAY=TU,TH",
    ],
)
def test_rules_a_calendar_can_show_are_accepted(calendar, rule):
    calendar.validate_event_rrule(rule)


@pytest.mark.parametrize(
    "rule",
    ["FREQ=HOURLY", "FREQ=MINUTELY;INTERVAL=30", "FREQ=SECONDLY", "FREQ=DAILY;BYHOUR=9,15"],
)
def test_rules_repeating_more_than_once_a_day_are_refused(calendar, rule):
    with pytest.raises(ValueError, match="more often than once a day"):
        calendar.validate_event_rrule(rule)


@pytest.mark.parametrize("rule", ["FREQ=DAILY;INTERVAL=0", "FREQ=SOMETIMES", "every day"])
def test_malformed_rules_are_refused(calendar, rule):
    with pytest.raises(ValueError, match="Invalid RRULE"):
        calendar.validate_event_rrule(rule)
