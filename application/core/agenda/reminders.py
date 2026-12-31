"""Reminders before an event: "at the start", "5 minutes before".

They are kept on this device and not in the calendar, so they also work for
calendars that can only be read, and other phones do not start to ring. At the
moment itself one becomes an ordinary reminder in store.py, which rings, waits
its turn and can be snoozed like any other.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

from billy_runtime.storage import atomic_write, transaction

from . import feeds, store
from .store import AgendaError


MAX_MINUTES = 60 * 24 * 60
MAX_EACH = 5
MAX_EVENTS = 1000
ALL_DAY_HOUR = 9  # an event for the whole day counts from nine that morning
# So a time later that day is after it: until 23:59.
MIN_MINUTES = -(24 - ALL_DAY_HOUR) * 60 + 1
# Not looked at more often than this, and never later than this after it is due.
LOOK_SECONDS = 20
LATE_SECONDS = 15 * 60


def _path(directory: Path | None = None) -> Path:
    return (directory or feeds.DIRECTORY) / 'reminders.json'


def _read(directory: Path | None) -> dict:
    try:
        data = json.loads(_path(directory).read_text(encoding='utf-8'))
    except FileNotFoundError:
        data = {}
    return {'version': 1, 'events': {}, 'done': {}} | data


def load(directory: Path | None = None) -> dict[str, dict]:
    """Per event {'minutes': [...], 'since': when that was chosen}."""
    try:
        return _read(directory)['events']
    except ValueError:
        return {}  # damaged: the calendar itself can still be shown


def clean(value) -> list[int]:
    """Minutes before the start, each once, in order."""
    if value in (None, ''):
        return []
    if not isinstance(value, list):
        value = [value]
    try:
        minutes = sorted({int(v) for v in value if type(v) is not bool})
    except (TypeError, ValueError):
        raise AgendaError('Enter the reminder in minutes before the start.') from None
    if any(not MIN_MINUTES <= m <= MAX_MINUTES for m in minutes):
        raise AgendaError('A reminder comes at most 60 days before.')
    if len(minutes) > MAX_EACH:
        raise AgendaError(f'Choose at most {MAX_EACH} reminders.')
    return minutes


def put(key: str, value, *, others=(), now=None, directory=None) -> list[int]:
    """``others``: the same event in other calendars; it rings only once."""
    minutes = clean(value)
    now = time.time() if now is None else now
    with transaction(_path(directory)):
        data = _read(directory)
        known = data['events'].get(key) or {}
        for name in (key, *others):
            data['events'].pop(name, None)
        if minutes:
            # What was chosen before keeps its moment, also when it is past.
            old = known.get('since') or {}
            since = {str(m): old.get(str(m), now) for m in minutes}
            data['events'][key] = {'minutes': minutes, 'since': since}
        while len(data['events']) > MAX_EVENTS:
            del data['events'][next(iter(data['events']))]
        atomic_write(_path(directory), json.dumps(data, indent=2))
    return minutes


def forget(key: str, directory: Path | None = None) -> None:
    if key in load(directory):
        put(key, [], directory=directory)


def minutes_for(keys, chosen: dict[str, dict]) -> list[int]:
    return sorted({
        m for key in keys for m in (chosen.get(key) or {}).get('minutes', [])
    })


def _start(event: dict) -> datetime:
    begins = event['begins']
    if event['all_day']:
        begins = begins.replace(hour=ALL_DAY_HOUR, tzinfo=None).astimezone()
    return begins


def moment(event: dict, minutes: int) -> float:
    """A day before nine o'clock is nine o'clock, also when the clocks change."""
    start = _start(event).replace(tzinfo=None)
    if event['all_day']:  # a time on some day, such as eight the evening before
        return (start - timedelta(minutes=minutes)).astimezone().timestamp()
    days, rest = divmod(minutes, 24 * 60)
    return (start - timedelta(days=days)).astimezone().timestamp() - rest * 60


def due(now: float, *, directory: Path | None = None) -> list[tuple[float, str, dict]]:
    """(moment, id, event) of what is due and has not been passed on yet."""
    data = _read(directory)
    if not data['events']:
        return []
    chosen = data['events']
    longest = max(max(item['minutes']) for item in chosen.values())
    begin = datetime.fromtimestamp(now).astimezone()
    found = []
    for event in feeds.events_between(
        # An event for the whole day has begun long before its reminder.
        begin - timedelta(days=1),
        begin + timedelta(minutes=longest, days=1),
        directory=directory,
    ):
        for key in event['keys']:
            item = chosen.get(key) or {'minutes': []}
            for minutes in item['minutes']:
                at = moment(event, minutes)
                name = f'{key}|{event["start"]}|{minutes}'
                if (
                    now - LATE_SECONDS < at <= now
                    and at > item['since'].get(str(minutes), 0)
                    and name not in data['done']
                ):
                    found.append((at, name, event))
    return sorted(found, key=lambda item: item[0])


def pass_on(now: float, *, path: Path | None = None) -> int:
    """Turn what is due into reminders that ring; returns how many."""
    directory = path.parent if path else None
    ready = due(now, directory=directory)
    if not ready:
        return 0
    known = {entry.get('event') for entry in store.load(path)}
    for at, name, event in ready:
        if name not in known:
            about = {
                'title': event['title'],
                'location': event['location'],
                'start': event['begins'].isoformat(),
                'all_day': event['all_day'],
            }
            store.add_event_reminder(name, about, at, path=path)
    with transaction(_path(directory)):
        data = _read(directory)
        done = {k: t for k, t in data['done'].items() if t > now - 24 * 3600}
        data['done'] = done | {name: now for _, name, _ in ready}
        atomic_write(_path(directory), json.dumps(data, indent=2))
    return len(ready)
