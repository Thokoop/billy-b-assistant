"""The user's own events, kept on this device.

Days and times are wall-clock ones of the device: ``date``/``time`` for the
start and ``end_date``/``end_time`` for the end. Without a time an event takes
whole days and ``end_date`` is its last day.
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from billy_runtime.paths import INSTALL_ROOT
from billy_runtime.storage import atomic_write, transaction

from . import ics
from .store import AgendaError, parse_date, parse_time


PATH = INSTALL_ROOT / 'state' / 'agenda' / 'events.json'
NAME = 'My events'
MAX_EVENTS = 2000
MAX_TEXT = 200
MAX_SPAN = timedelta(days=366)
REPEATS = {
    'none': '',
    'daily': 'FREQ=DAILY',
    'weekdays': 'FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR',
    'weekly': 'FREQ=WEEKLY',
    'biweekly': 'FREQ=WEEKLY;INTERVAL=2',
    'monthly': 'FREQ=MONTHLY',
    'yearly': 'FREQ=YEARLY',
}
_SCHEDULE = ('date', 'time', 'end_date', 'end_time')
BLANK = {
    'title': '',
    'location': '',
    'date': None,
    'time': None,
    'end_date': None,
    'end_time': None,
    'repeat': 'none',
    'until': None,
    'skip': [],  # start days of single occurrences that were removed
}


def load(path: Path | None = None) -> list[dict]:
    try:
        data = json.loads((path or PATH).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    events = data.get('events') if isinstance(data, dict) else None
    if not isinstance(events, list):
        raise ValueError('The events file is damaged')
    return [BLANK | e for e in events if isinstance(e, dict) and e.get('id')]


def _write(events: list[dict], path: Path) -> None:
    atomic_write(
        path,
        json.dumps({'version': 1, 'events': events}, indent=2, ensure_ascii=False)
        + '\n',
    )


# ----- changes -------------------------------------------------------------


def _day(value) -> date:
    day = date.fromisoformat(parse_date(value))
    if not 2000 <= day.year <= 2100:
        raise AgendaError('Choose a year between 2000 and 2100.')
    return day


def _moment(day: str, clock: str) -> datetime:
    return datetime.fromisoformat(f'{day}T{clock}')


def _schedule(old: dict, changes: dict) -> dict:
    """The new start and end. An end that is not given keeps the length."""
    day = _day(changes.get('date') or old['date'])
    clock = changes['time'] if 'time' in changes else old['time']
    clock = parse_time(clock)[:5] if clock else None
    end_day = _day(changes['end_date']) if changes.get('end_date') else None
    end_clock = parse_time(changes['end_time'])[:5] if changes.get('end_time') else None

    if clock is None:
        if end_day is None:
            same = old['date'] and not old['time']
            end_day = day + (
                date.fromisoformat(old['end_date']) - date.fromisoformat(old['date'])
                if same
                else timedelta(0)
            )
        length, end_text = end_day - day, None
    else:
        begin = _moment(day.isoformat(), clock)
        if end_clock:
            end = _moment((end_day or day).isoformat(), end_clock)
            if end_day is None and end < begin:
                end += timedelta(days=1)  # 23:00 to 01:00
        elif end_day:
            end = _moment(end_day.isoformat(), clock)
        elif old['time']:
            end = begin + (
                _moment(old['end_date'], old['end_time'])
                - _moment(old['date'], old['time'])
            )
        else:
            end = begin + timedelta(hours=1)
        length = end - begin
        end_day, end_text = end.date(), end.strftime('%H:%M')
    if length < timedelta(0):
        raise AgendaError('The end is before the start.')
    if length > MAX_SPAN:
        raise AgendaError('An event lasts at most a year.')
    return {
        'date': day.isoformat(),
        'time': clock,
        'end_date': end_day.isoformat(),
        'end_time': end_text,
    }


def apply(old: dict, changes: dict) -> dict:
    """``old`` (BLANK for a new event) with the changes, or an AgendaError."""
    event = dict(old)
    for key in ('title', 'location'):
        if key in changes:
            text = ' '.join(str(changes[key] or '').split())
            if len(text) > MAX_TEXT:
                raise AgendaError(f'The {key} is too long (at most {MAX_TEXT}).')
            event[key] = text
    if not event['title']:
        raise AgendaError('Give the event a title.')
    if not (changes.get('date') or old['date']):
        raise AgendaError('Enter a date as YYYY-MM-DD.')
    if any(key in changes for key in _SCHEDULE):
        event.update(_schedule(old, changes))
    if 'repeat' in changes:
        event['repeat'] = str(changes['repeat'] or 'none').strip().lower()
        # A linked calendar can repeat in ways this page does not offer.
        if event['repeat'] not in REPEATS and event['repeat'] != old['repeat']:
            raise AgendaError('Unknown repetition.')
    if 'until' in changes:
        event['until'] = (
            _day(changes['until']).isoformat() if changes['until'] else None
        )
    if event['repeat'] == 'none':
        event['until'] = None
    elif event['until'] and event['until'] < event['date']:
        raise AgendaError('The repetition ends before the event starts.')
    if any(event[k] != old[k] for k in ('date', 'repeat')):
        event['skip'] = []  # those days belonged to the old pattern
    return event


def create(fields: dict, *, path: Path | None = None) -> dict:
    path = path or PATH
    event = {'id': uuid.uuid4().hex[:12]} | apply(BLANK | {'skip': []}, fields)
    with transaction(path):
        events = load(path)
        if len(events) >= MAX_EVENTS:
            raise AgendaError('There are too many events; remove some first.')
        _write([*events, event], path)
    return event


def _change(event_id: str, change, path: Path | None) -> dict:
    """``change`` returns the new event, or None to remove it."""
    path = path or PATH
    with transaction(path):
        events = load(path)
        for index, event in enumerate(events):
            if event['id'] == event_id:
                changed = change(event)
                events[index : index + 1] = [changed] if changed else []
                _write(events, path)
                return changed or event
    raise KeyError(event_id)


def update(event_id: str, fields: dict, *, path: Path | None = None) -> dict:
    """Change an event; a repeating one changes as a whole."""
    return _change(event_id, lambda event: apply(event, fields), path)


def remove(event_id: str, *, only=None, path: Path | None = None) -> dict:
    """Remove an event, or ``only`` the occurrence that starts on that day."""

    def change(event):
        if not only or event['repeat'] == 'none':
            return None
        return event | {'skip': sorted({*event['skip'], _day(only).isoformat()})}

    return _change(event_id, change, path)


# ----- reading -------------------------------------------------------------


def _as_ics(event: dict) -> dict:
    """In the form of ics.py, which knows all about repetition."""

    def text(value):
        return [({}, ''.join(f'\\{c}' if c in '\\,;' else c for c in value))]

    def day(value):
        return ({'VALUE': 'DATE'}, value.replace('-', ''))

    result = {'SUMMARY': text(event['title']), 'LOCATION': text(event['location'])}
    if event['time']:
        for name, begin, clock in (
            ('DTSTART', event['date'], event['time']),
            ('DTEND', event['end_date'], event['end_time']),
        ):
            moment = _moment(begin, clock)
            result[name] = [({}, moment.strftime('%Y%m%dT%H%M%S'))]
    else:
        after = date.fromisoformat(event['end_date']) + timedelta(days=1)
        result |= {
            'DTSTART': [day(event['date'])],
            'DTEND': [day(after.isoformat())],
        }
    if rule := REPEATS.get(event['repeat']):
        if event['until']:
            rule += f';UNTIL={event["until"].replace("-", "")}'
        result['RRULE'] = [({}, rule)]
        result['EXDATE'] = [day(skipped) for skipped in event['skip']]
    return result


def between(start: datetime, end: datetime, *, path: Path | None = None) -> list[dict]:
    """Occurrences in [start, end), as ics.parse() gives them, with ``own``."""
    found = []
    for event in load(path):
        for item in ics.expand(_as_ics(event), start, end):
            found.append(item | {'own': event})
    return found


def describe(event: dict) -> dict:
    """An own event as the voice model gets it."""

    def day(value):
        return date.fromisoformat(value).strftime('%A %d %B %Y')

    item = {
        'id': event['id'],
        'title': event['title'],
        'day': day(event['date']),
        'time': event['time'] or 'all day',
    }
    if event['time']:
        item['until'] = event['end_time']
    if event['end_date'] != event['date']:
        item['last_day'] = day(event['end_date'])
    if event.get('remind'):
        item['reminders_minutes_before'] = event['remind']
    if event.get('calendar'):
        item['calendar'] = event['calendar']
    if event['location']:
        item['location'] = event['location']
    if event['repeat'] != 'none':
        item['repeats'] = event['repeat']
        if event['until']:
            item['repeats_until'] = day(event['until'])
    return item
