"""
Calendar utilities.

RRULE expansion reusing the automation infra, plus the reminder worker
that polls upcoming events and emits `calendar:reminder` over WebSocket.
"""

import asyncio
import logging
import os
import random
import time
from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

from dateutil.rrule import DAILY, rruleset, rrulestr

from open_webui.utils.automations import require_positive_interval

log = logging.getLogger(__name__)

CALENDAR_ALERT_POLL_INTERVAL = int(os.getenv('CALENDAR_ALERT_POLL_INTERVAL', '30'))
CALENDAR_ALERT_DEFAULT_MINUTES = int(os.getenv('CALENDAR_ALERT_DEFAULT_MINUTES', '10'))


def expand_recurring_event(
    event_dict: dict,
    range_start_ns: int,
    range_end_ns: int,
    tz: Optional[str] = None,
    max_instances: int = 5000,
) -> list[dict]:
    """Expand a recurring event into individual instances within a date range.

    Takes an event dict (from CalendarEventModel.model_dump()) and produces
    one dict per occurrence, with adjusted start_at / end_at.
    """
    rrule_str = event_dict.get('rrule')
    if not rrule_str:
        return [event_dict]

    # The rule is evaluated on the viewer's wall clock: "every Monday at 9:00"
    # means 9:00 where they are, whatever timezone the server runs in.
    zone = _zone(tz)

    def to_local(timestamp_ns: int) -> datetime:
        return datetime.fromtimestamp(timestamp_ns / 1_000_000_000, tz=zone).replace(tzinfo=None)

    def to_ns(local: datetime) -> int:
        return int((local.replace(tzinfo=zone) if zone else local).timestamp() * 1_000_000_000)

    original_start_ns = event_dict['start_at']

    try:
        # Anchored on the event's own start: that is what fixes which weekday
        # a weekly event falls on, or which day of the month a monthly one does.
        rule = require_positive_interval(rrulestr(rrule_str, dtstart=to_local(original_start_ns), ignoretz=True))
    except Exception:
        log.warning(f'Failed to parse RRULE for event {event_dict.get("id")}: {rrule_str}')
        return [event_dict]

    original_end_ns = event_dict.get('end_at')
    duration_ns = (original_end_ns - original_start_ns) if original_end_ns else None

    range_end = to_local(range_end_ns)
    # Look back by the event's length so an occurrence that began before the
    # range but is still running at its start is included.
    event_length = timedelta(microseconds=max(duration_ns or 0, 0) // 1000)
    scan_start = to_local(range_start_ns) - timedelta(days=1) - event_length

    instances = []
    # One pass over the rule. Asking for "the next after X" again and again
    # restarts from the event's start every time.
    for occurrence in rule.xafter(scan_start, inc=True):
        if occurrence >= range_end:
            break

        instance_start_ns = to_ns(occurrence)
        instance_end_ns = (instance_start_ns + duration_ns) if duration_ns else None

        if instance_start_ns >= range_start_ns or (instance_end_ns and instance_end_ns > range_start_ns):
            instances.append(
                {
                    **event_dict,
                    'start_at': instance_start_ns,
                    'end_at': instance_end_ns,
                    'instance_id': f'{event_dict["id"]}_{instance_start_ns}',
                }
            )
            if len(instances) >= max_instances:
                break

    return instances


def _zone(tz: Optional[str]) -> Optional[ZoneInfo]:
    """The user's timezone, or None (server-local time) if it is unset or unknown."""
    if not tz:
        return None
    try:
        return ZoneInfo(tz)
    except Exception:
        log.warning(f'Unknown timezone {tz!r}, falling back to server time')
        return None


def validate_event_rrule(rrule_str: Optional[str]) -> None:
    """Raise ValueError unless the rule can be shown on a calendar.

    Calendar events may repeat at most once a day. Anything more frequent
    turns a month view into thousands of entries (and belongs in an
    automation, not on a calendar).
    """
    if not rrule_str:
        return

    # Any fixed anchor does: only the shape of the rule is being checked.
    anchor = datetime(2024, 1, 1, 9, 0, 0)
    try:
        rule = require_positive_interval(rrulestr(rrule_str, dtstart=anchor, ignoretz=True))
    except Exception as e:
        raise ValueError(f'Invalid RRULE: {e}')

    too_frequent = ValueError('Calendar events cannot repeat more often than once a day')

    rules = rule._rrule if isinstance(rule, rruleset) else [rule]
    if any(r._freq > DAILY for r in rules):
        raise too_frequent

    first = rule.after(anchor - timedelta(seconds=1))
    second = rule.after(first) if first else None
    if first and second and second - first < timedelta(days=1):
        raise too_frequent


def ns_from_date(year: int, month: int, day: int, tz: Optional[str] = None) -> int:
    """Create epoch nanoseconds from a date."""
    if tz:
        dt = datetime(year, month, day, tzinfo=ZoneInfo(tz))
    else:
        dt = datetime(year, month, day)
    return int(dt.timestamp() * 1_000_000_000)


############################
# Reminder Worker
############################


async def _emit_reminder(event, attendee_user_ids: list[str]) -> None:
    """Emit `calendar:reminder` to the owner and every attendee.

    Recipients are deduplicated. Frontend listens in (app)/+layout.svelte
    and pops a toast / browser Notification.
    """
    from open_webui.socket.main import sio

    payload = {
        'event_id': event.id,
        'calendar_id': event.calendar_id,
        'title': event.title,
        'description': event.description,
        'location': event.location,
        'start_at': event.start_at,
        'end_at': event.end_at,
        'all_day': event.all_day,
        'color': event.color,
    }

    recipients = {event.user_id, *(uid for uid in attendee_user_ids if uid)}
    for user_id in recipients:
        try:
            await sio.emit('calendar:reminder', payload, room=f'user:{user_id}')
        except Exception:
            log.exception(f'Failed to emit calendar:reminder to user {user_id}')


async def calendar_alert_worker_loop(app) -> None:
    """Poll for upcoming events and emit reminders.

    MVP scope:
    - Non-recurring events only (rrule events are skipped — `get_upcoming_events`
      filters by `start_at` which never advances for stored RRULE rows).
    - No offline catch-up: if the user is not connected at fire time, the
      socket emit is silently dropped. Reminders are NEVER re-sent for an
      event once `meta.last_alerted_at` is stamped.
    - Per-event lookahead comes from `meta.alert_minutes`
      (CALENDAR_ALERT_DEFAULT_MINUTES applied when missing; negative means
      "no alert"; see `get_upcoming_events`).
    """
    from open_webui.models.calendar import CalendarEvents

    default_lookahead_ns = CALENDAR_ALERT_DEFAULT_MINUTES * 60 * 1_000_000_000
    log.info(
        f'Calendar alert worker started '
        f'(poll={CALENDAR_ALERT_POLL_INTERVAL}s, '
        f'default_alert={CALENDAR_ALERT_DEFAULT_MINUTES}m)'
    )

    while True:
        try:
            now_ns = int(time.time_ns())
            upcoming = await CalendarEvents.get_upcoming_events(
                now_ns=now_ns,
                default_lookahead_ns=default_lookahead_ns,
            )
            if upcoming:
                log.debug(f'Calendar alert: {len(upcoming)} event(s) inside alert window')
            for event, _tz in upcoming:
                if event.rrule:
                    log.debug(f'Calendar alert: skipping rrule event {event.id}')
                    continue
                if event.meta and event.meta.get('last_alerted_at'):
                    continue

                claimed = await CalendarEvents.mark_alerted(event.id, now_ns)
                if not claimed:
                    continue

                attendee_ids = [a.user_id for a in (event.attendees or [])]
                log.info(
                    f'Calendar alert firing: event={event.id} '
                    f'title={event.title!r} owner={event.user_id} '
                    f'attendees={len(attendee_ids)}'
                )
                await _emit_reminder(event, attendee_ids)
        except Exception:
            log.exception('Calendar alert worker error')

        await asyncio.sleep(CALENDAR_ALERT_POLL_INTERVAL + random.uniform(0, 2))
