import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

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


def _timed(fn, *args, **kwargs):
    started = time.perf_counter()
    result = fn(*args, **kwargs)
    return result, time.perf_counter() - started


@pytest.mark.parametrize(
    "rule",
    [
        "FREQ=MINUTELY",
        "FREQ=MINUTELY;INTERVAL=5",
        "RRULE:FREQ=MINUTELY;INTERVAL=5;BYDAY=MO,TU,WE,TH,FR",
        "FREQ=MINUTELY;INTERVAL=7;BYHOUR=9,10,11,14",
        "FREQ=HOURLY",
        "FREQ=HOURLY;INTERVAL=3;BYDAY=MO,WE,FR",
        "FREQ=HOURLY;BYMINUTE=15,45",
    ],
)
def test_sub_daily_rules_are_validated_without_walking_from_the_epoch(schedule, rule):
    """Used to take seconds per call (6s for "every 5 minutes"), blocking the server."""
    _, validate_seconds = _timed(schedule.validate_rrule, rule)
    interval, interval_seconds = _timed(schedule.rrule_interval_seconds, rule)

    assert validate_seconds < 0.5
    assert interval_seconds < 0.5
    assert interval and interval > 0


@pytest.mark.parametrize(
    "rule",
    [
        "FREQ=MINUTELY;INTERVAL=45",
        "FREQ=MINUTELY;INTERVAL=90;BYDAY=MO,TU,WE,TH,FR",
        "FREQ=MINUTELY;INTERVAL=35;BYHOUR=9,10,11,14",
        "FREQ=HOURLY;INTERVAL=7",
        "FREQ=HOURLY;INTERVAL=3;BYDAY=MO,WE,FR",
        "FREQ=HOURLY;BYMINUTE=15,45",
        "FREQ=HOURLY;INTERVAL=5;UNTIL=20991231T000000",
    ],
)
def test_anchoring_near_now_keeps_the_same_occurrences(schedule, rule):
    """The shortcut must not move a schedule: compare with a walk from the epoch."""
    from dateutil.rrule import rrulestr

    now = datetime(2026, 11, 27, 10, 17, 33)
    reference = rrulestr(rule, dtstart=datetime(2000, 1, 1), ignoretz=True)
    anchored = schedule._parse_rule(rule, now)

    expected, actual = [], []
    after_expected = after_actual = now
    for _ in range(6):
        after_expected = reference.after(after_expected)
        after_actual = anchored.after(after_actual)
        expected.append(after_expected)
        actual.append(after_actual)

    assert actual == expected


def test_rules_with_count_keep_the_epoch_anchor(schedule):
    """COUNT is counted from DTSTART, so those rules are left exactly as they were."""
    with pytest.raises(ValueError, match="no future occurrences"):
        schedule.validate_rrule("FREQ=HOURLY;COUNT=5")


@pytest.mark.parametrize(
    "rule", ["FREQ=MINUTELY;INTERVAL=abc", "FREQ=HOURLY;BYDAY=XX", "nonsense"]
)
def test_malformed_rules_are_still_rejected(schedule, rule):
    with pytest.raises(ValueError, match="Invalid RRULE"):
        schedule.validate_rrule(rule)


def _finishes(fn, *args, **kwargs):
    """Run fn on a daemon thread so an endless loop fails the test instead of hanging it."""
    import threading

    outcome = {}

    def target():
        try:
            outcome["result"] = fn(*args, **kwargs)
        except Exception as e:
            outcome["error"] = e

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(5)
    assert not thread.is_alive(), "evaluating the rule never finished"
    return outcome


@pytest.mark.parametrize(
    "rule",
    [
        "FREQ=HOURLY;INTERVAL=0",
        "FREQ=MINUTELY;INTERVAL=0;BYDAY=MO",
        "FREQ=DAILY;INTERVAL=0",
        "RRULE:FREQ=WEEKLY;INTERVAL=0;BYDAY=MO",
        "DTSTART:20300101T090000\nRRULE:FREQ=DAILY;INTERVAL=0",
    ],
)
def test_zero_interval_is_rejected_instead_of_looping_forever(schedule, rule):
    outcome = _finishes(schedule.validate_rrule, rule)

    assert isinstance(outcome.get("error"), ValueError)
    assert "INTERVAL must be a positive integer" in str(outcome["error"])


def test_calendar_does_not_expand_an_event_with_a_zero_interval(schedule):
    from open_webui.utils.calendar import expand_recurring_event

    day_ns = 86400 * 1_000_000_000
    start_ns = time.time_ns()
    event = {
        "id": "event-1",
        "start_at": start_ns,
        "end_at": start_ns + 3600 * 1_000_000_000,
        "rrule": "FREQ=DAILY;INTERVAL=0",
    }

    outcome = _finishes(expand_recurring_event, event, start_ns, start_ns + 7 * day_ns)

    assert outcome["result"] == [event]


@pytest.mark.parametrize("tz", ["Pacific/Kiritimati", "Pacific/Pago_Pago"])
@pytest.mark.parametrize("rule", ["FREQ=HOURLY", "FREQ=HOURLY;BYMINUTE=0"])
def test_preview_starts_from_now_on_the_users_clock(schedule, tz, rule):
    """Whatever the server's timezone, an hourly schedule next runs within the hour."""
    now_ns = time.time_ns()
    hour_ns = 3600 * 1_000_000_000

    runs = schedule.next_n_runs_ns(rule, n=3, tz=tz)

    assert now_ns < runs[0] <= now_ns + hour_ns
    assert [b - a for a, b in zip(runs, runs[1:])] == [hour_ns, hour_ns]
    assert runs[0] == schedule.next_run_ns(rule, tz=tz)


@pytest.mark.parametrize("tz", ["Pacific/Kiritimati", "Pacific/Pago_Pago"])
def test_one_shot_is_judged_on_the_users_clock(schedule, tz):
    """A one-shot an hour from now for the user is valid wherever the server is."""
    local = datetime.now(ZoneInfo(tz)).replace(tzinfo=None)
    upcoming = (local + timedelta(hours=1)).strftime("DTSTART:%Y%m%dT%H%M%S")
    passed = (local - timedelta(hours=1)).strftime("DTSTART:%Y%m%dT%H%M%S")

    schedule.validate_rrule(f"{upcoming}\nRRULE:FREQ=DAILY;COUNT=1", tz=tz)
    with pytest.raises(ValueError, match="no future occurrences"):
        schedule.validate_rrule(f"{passed}\nRRULE:FREQ=DAILY;COUNT=1", tz=tz)


def test_interval_of_a_one_shot_schedule_is_none(schedule):
    assert schedule.rrule_interval_seconds(f"{_dtstart()}\nRRULE:FREQ=DAILY;COUNT=1") is None


@pytest.mark.parametrize("count", [10, 12, 100])
def test_interval_is_still_measured_when_count_starts_with_one(schedule, count):
    """COUNT=10 is a repeating schedule; it must not be mistaken for COUNT=1."""
    rule = f"{_dtstart()}\nRRULE:FREQ=HOURLY;COUNT={count}"

    assert schedule.rrule_interval_seconds(rule) == 3600
