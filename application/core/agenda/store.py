"""Alarms and reminders: stored entries and the moments they are due.

Times are wall-clock times of the device ("07:00" stays 07:00 when the clocks
change). ``handled_until`` is the moment up to which an entry's own times have
been dealt with, so a restart neither repeats nor forgets one. ``ring_at`` is
an extra moment next to those: a snooze, another attempt or a test.
"""

from __future__ import annotations

import itertools
import json
import re
import time
import uuid
from contextlib import suppress
from datetime import date, datetime, timedelta
from pathlib import Path

from billy_runtime.paths import INSTALL_ROOT
from billy_runtime.storage import atomic_write, transaction


PATH = INSTALL_ROOT / 'state' / 'agenda' / 'agenda.json'
KINDS = ('alarm', 'reminder')
# weekly and biweekly go off on ``days``; the others on the day of ``date``. It
# also starts the repetition, and says which weeks a biweekly entry is on.
# The value is how many days ahead the next moment can be.
REPEATS = {'none': 0, 'weekly': 8, 'biweekly': 15, 'monthly': 63, 'yearly': 8 * 366}
MAX_ENTRIES = 100
MAX_PROMPT = 1000
MAX_LABEL = 80
MAX_MINUTES = 7 * 24 * 60
# A finished one-time entry stays visible this long before it is removed.
KEEP_FINISHED_SECONDS = 7 * 24 * 3600
_TIME = re.compile(r'([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?')


class AgendaError(ValueError):
    """A request that cannot be stored; the message is meant for the user."""


def use_current_zone() -> None:
    # The process keeps the zone it started with; the web UI can change it.
    with suppress(AttributeError):
        time.tzset()


def _read(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    entries = data.get('entries') if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError('The agenda file is damaged')
    return [
        # Entries from before there was more than weekly have no ``repeat``.
        {'repeat': 'weekly' if e.get('days') else 'none'} | e
        for e in entries
        if isinstance(e, dict) and e.get('id')
    ]


def load(path: Path | None = None) -> list[dict]:
    return _read(path or PATH)


def _write(entries: list[dict], path: Path) -> None:
    atomic_write(
        path,
        json.dumps({'version': 1, 'entries': entries}, indent=2, ensure_ascii=False)
        + '\n',
    )


# ----- times ---------------------------------------------------------------


def parse_time(value) -> str:
    match = _TIME.fullmatch(str(value or '').strip())
    if not match:
        raise AgendaError('Enter a time as HH:MM.')
    hour, minute, second = match.groups()
    text = f'{int(hour):02d}:{minute}'
    return f'{text}:{second}' if second and second != '00' else text


def parse_date(value) -> str:
    try:
        return date.fromisoformat(str(value).strip()).isoformat()
    except ValueError:
        raise AgendaError('Enter a date as YYYY-MM-DD.') from None


def _parse_days(value) -> list[int]:
    if not value:
        return []
    if not isinstance(value, (list, tuple)):
        raise AgendaError('Days must be a list of weekdays.')
    names = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday')
    names += ('saturday', 'sunday')
    days = set()
    for item in value:
        text = str(item).strip().lower()
        if text in names:
            days.add(names.index(text))
        elif text in {'0', '1', '2', '3', '4', '5', '6'}:
            days.add(int(text))
        else:
            raise AgendaError('Unknown weekday.')
    return sorted(days)


def _moment(day: date, clock: str) -> float:
    """The local wall-clock moment; a time the clocks skip falls just after."""
    parsed = datetime.strptime(clock, '%H:%M:%S' if clock.count(':') == 2 else '%H:%M')
    return datetime.combine(day, parsed.time()).timestamp()


def _first_date(clock: str, now: float) -> str:
    today = datetime.fromtimestamp(now).date()
    if _moment(today, clock) <= now:
        today += timedelta(days=1)
    return today.isoformat()


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _falls_on(entry: dict, day: date) -> bool:
    """Does a repeating entry go off on this day? The 31st skips short months."""
    repeat = entry['repeat']
    if repeat == 'weekly':
        return day.weekday() in entry['days']
    first = date.fromisoformat(entry['date'])
    if day < first:
        return False
    if repeat == 'biweekly':
        weeks = (_monday(day) - _monday(first)).days // 7
        return weeks % 2 == 0 and day.weekday() in entry['days']
    return day.day == first.day and (repeat == 'monthly' or day.month == first.month)


def _own_times(entry: dict, start: float, end: float):
    """The entry's own moments in (start, end], oldest first."""
    clock = entry['time']
    if entry['repeat'] != 'none':
        day = datetime.fromtimestamp(start).date()
        last = datetime.fromtimestamp(end).date()
        while day <= last:
            if _falls_on(entry, day):
                moment = _moment(day, clock)
                if start < moment <= end:
                    yield moment
            day += timedelta(days=1)
    elif entry.get('date'):
        moment = _moment(date.fromisoformat(entry['date']), clock)
        if start < moment <= end:
            yield moment


def due(entry: dict, now: float) -> tuple[float | None, bool]:
    """(the latest moment that has come and is not handled, is it extra?)"""
    if not entry.get('enabled'):
        return None, False
    ring_at = entry.get('ring_at')
    if ring_at and ring_at <= now:
        return ring_at, True
    # A clock that was ahead and got corrected must not mute the entry. A week
    # back is enough: anything older is long past being useful.
    start = min(float(entry.get('handled_until') or 0), now)
    moments = list(_own_times(entry, max(start, now - 8 * 86400), now))
    return (moments[-1] if moments else None), False


def occurrences(entry: dict, start: float, end: float) -> list[float]:
    """Every moment in [start, end) at which this entry goes off."""
    if not entry.get('enabled'):
        return []
    moments = {m for m in _own_times(entry, start - 1, end) if start <= m < end}
    ring_at = entry.get('ring_at')
    if ring_at and start <= ring_at < end:
        moments.add(ring_at)
    return sorted(moments)


def next_time(entry: dict, now: float | None = None) -> float | None:
    """The next moment this entry goes off, or None."""
    now = time.time() if now is None else now
    if not entry.get('enabled'):
        return None
    horizon = now + REPEATS[entry['repeat']] * 86400
    upcoming = list(itertools.islice(_own_times(entry, now, horizon), 1))
    if entry['repeat'] == 'none' and entry.get('date'):
        moment = _moment(date.fromisoformat(entry['date']), entry['time'])
        upcoming = [moment] if moment > now else []
    ring_at = entry.get('ring_at')
    if ring_at and ring_at > now:
        upcoming.append(ring_at)
    return min(upcoming) if upcoming else None


# ----- changes -------------------------------------------------------------


def _apply_repeat(result: dict, changes: dict, now: float) -> None:
    """Make repeat, days and date agree with each other."""
    if changes.get('in_minutes') is not None:
        result['repeat'] = 'none'
    elif changes.get('repeat'):
        repeat = str(changes['repeat']).strip().lower()
        if repeat not in REPEATS:
            raise AgendaError('Unknown repetition.')
        result['repeat'] = repeat
    elif 'days' in changes:  # only weekdays given: every week
        if not result['days']:
            if result['repeat'] in {'weekly', 'biweekly'}:
                result['repeat'] = 'none'
        elif result['repeat'] != 'biweekly':
            result['repeat'] = 'weekly'

    repeat = result['repeat']
    if repeat not in {'weekly', 'biweekly'}:
        result['days'] = []
        if repeat != 'none' and not result.get('date'):
            result['date'] = _first_date(result['time'], now)
        return
    first = date.fromisoformat(result.get('date') or _first_date(result['time'], now))
    if not result['days']:
        result['days'] = [first.weekday()]
    if repeat == 'weekly':
        result['date'] = None
    elif not result.get('date'):
        while first.weekday() not in result['days']:
            first += timedelta(days=1)
        result['date'] = first.isoformat()


def _apply(entry: dict, changes: dict, now: float) -> dict:
    """Validated copy of ``entry`` with the user's ``changes``."""
    result = dict(entry)
    if 'kind' in changes:
        kind = str(changes['kind'] or 'alarm').strip().lower()
        if kind not in KINDS:
            raise AgendaError('Choose alarm or reminder.')
        result['kind'] = kind
    for key, limit in (('label', MAX_LABEL), ('prompt', MAX_PROMPT), ('persona', 80)):
        if key in changes:
            text = str(changes[key] or '').strip()
            if len(text) > limit:
                raise AgendaError(f'The {key} is too long (at most {limit}).')
            result[key] = text
    if 'days' in changes:
        result['days'] = _parse_days(changes['days'])
    if changes.get('in_minutes') is not None:
        try:
            minutes = float(changes['in_minutes'])
        except (TypeError, ValueError):
            raise AgendaError('Enter the minutes as a number.') from None
        if not 0 < minutes <= MAX_MINUTES:
            raise AgendaError('Choose between a minute and a week from now.')
        moment = datetime.fromtimestamp(now + minutes * 60)
        result.update(
            date=moment.date().isoformat(),
            time=parse_time(moment.strftime('%H:%M:%S')),
            days=[],
        )
    else:
        if 'time' in changes:
            result['time'] = parse_time(changes['time'])
        if 'date' in changes:
            result['date'] = parse_date(changes['date']) if changes['date'] else None
    if 'enabled' in changes:
        result['enabled'] = bool(changes['enabled'])
    if not result.get('time'):
        raise AgendaError('Enter a time as HH:MM.')

    _apply_repeat(result, changes, now)
    if result['repeat'] == 'none' and result['enabled']:
        chosen = changes.get('date') or changes.get('in_minutes') is not None
        moment = (
            _moment(date.fromisoformat(result['date']), result['time'])
            if result.get('date')
            else None
        )
        if moment is None or moment <= now:
            if chosen:
                raise AgendaError('That moment has already passed.')
            # No date, or an old one switched on again: the next such time.
            result['date'] = _first_date(result['time'], now)

    schedule = ('time', 'date', 'days', 'repeat', 'enabled')
    if any(result.get(k) != entry.get(k) for k in schedule):
        # Never ring for a time that passed before this change was made.
        result.update(handled_until=now, ring_at=None, attempts=0, finished=None)
        result['last_result'] = None
    return result


def _change(entry_id: str, change, path: Path | None = None) -> dict:
    path = path or PATH
    with transaction(path):
        entries = _read(path)
        for index, entry in enumerate(entries):
            if entry['id'] == entry_id:
                entries[index] = change(dict(entry))
                _write(entries, path)
                return entries[index]
    raise KeyError(entry_id)


def _blank(now: float) -> dict:
    return {
        'id': uuid.uuid4().hex[:12],
        'kind': 'alarm',
        'label': '',
        'prompt': '',
        'persona': '',
        'time': '',
        'date': None,
        'days': [],
        'repeat': 'none',
        'enabled': True,
        'handled_until': now,
        'ring_at': None,
        'attempts': 0,
        'finished': None,
        'last_result': None,
    }


def add_event_reminder(name: str, about: dict, moment: float, *, path=None) -> None:
    """A reminder of a calendar event that is due now; see reminders.py."""
    path = path or PATH
    at = datetime.fromtimestamp(moment)
    entry = _blank(moment) | {
        'kind': 'reminder',
        'label': about['title'][:MAX_LABEL],
        'date': at.date().isoformat(),
        'time': at.strftime('%H:%M'),
        'ring_at': moment,
        'event': name,
        'about': about,
    }
    # Kept for an hour after it rang, to snooze it.
    old = time.time() - 3600
    with transaction(path):
        entries = [
            e
            for e in _read(path)
            if not (e.get('event') and (e.get('finished') or old) < old)
        ]
        _write([*entries, entry], path)


def create(fields: dict, *, now: float | None = None, path=None) -> dict:
    now = time.time() if now is None else now
    path = path or PATH
    use_current_zone()
    entry = _apply(_blank(now), fields, now)
    with transaction(path):
        entries = _read(path)
        if sum(not e.get('event') for e in entries) >= MAX_ENTRIES:
            raise AgendaError('The agenda is full; remove something first.')
        _write([*entries, entry], path)
    return entry


def update(entry_id: str, fields: dict, *, now=None, path=None) -> dict:
    now = time.time() if now is None else now
    use_current_zone()
    return _change(entry_id, lambda entry: _apply(entry, fields, now), path)


def remove(entry_id: str, *, path=None) -> dict:
    path = path or PATH
    with transaction(path):
        entries = _read(path)
        entry = next((e for e in entries if e['id'] == entry_id), None)
        if entry is None:
            raise KeyError(entry_id)
        _write([e for e in entries if e is not entry], path)
        return entry


def ring_at(
    entry_id: str, moment: float, *, attempts=0, handled=0.0, path=None
) -> dict:
    """Ring once more at ``moment`` (snooze, another attempt or a test).

    ``handled``: the entry's own times up to there are replaced by this one.
    """

    def change(entry):
        entry['handled_until'] = max(float(entry.get('handled_until') or 0), handled)
        entry.update(enabled=True, ring_at=moment, attempts=attempts, finished=None)
        return entry

    return _change(entry_id, change, path)


def settle(entry_id: str, moment: float, result: str, *, now=None, path=None) -> dict:
    """Everything up to ``moment`` is dealt with; a one-time entry is done."""
    now = time.time() if now is None else now

    def change(entry):
        entry['handled_until'] = max(float(entry.get('handled_until') or 0), moment)
        entry.update(ring_at=None, attempts=0, last_result=result)
        if next_time(entry, now) is None:
            entry.update(enabled=False, finished=now)
        return entry

    return _change(entry_id, change, path)


def forget_finished(now: float | None = None, *, path=None) -> None:
    """Drop one-time entries that went off more than a week ago."""
    now = time.time() if now is None else now
    path = path or PATH

    def old(entry):
        finished = entry.get('finished')
        return bool(finished) and finished < now - KEEP_FINISHED_SECONDS

    if any(old(entry) for entry in _read(path)):
        with transaction(path):
            _write([e for e in _read(path) if not old(e)], path)


def describe(entry: dict, now: float | None = None) -> dict:
    """What the voice model needs to talk about an entry."""
    moment = next_time(entry, now)
    names = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday')
    names += ('Saturday', 'Sunday')
    return {
        'id': entry['id'],
        'kind': entry['kind'],
        'label': entry.get('label') or '',
        'request': entry.get('prompt') or '',
        'time': entry['time'],
        'repeats': entry['repeat'],
        'repeats_on': [names[d] for d in entry.get('days') or []],
        'next': (
            datetime.fromtimestamp(moment).strftime('%A %d %B %Y, %H:%M')
            if moment
            else None
        ),
        'on': bool(entry.get('enabled')),
    }
