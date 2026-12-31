"""What the calendar services share: requests and the form of an own event."""

from __future__ import annotations

import os
import time
from datetime import UTC, date, datetime, timedelta
from typing import NamedTuple

from .. import events, ics
from ..store import AgendaError


MAX_BYTES = 10 * 1024 * 1024
REQUEST_SECONDS = 40
CHANGED = 'This event was changed in the meantime. Look at it again first.'
GUESTS = 'Change this event in your calendar app.'
IN_THE_APP = (
    'This event repeats in a way Billy cannot move. Change it in your calendar app.'
)


class Answer(NamedTuple):
    status: int
    headers: dict
    body: bytes

    def json(self):
        import json

        try:
            data = json.loads(self.body or b'{}')
        except ValueError:
            data = None
        if not isinstance(data, dict | list):
            raise AgendaError('The calendar service gave an unexpected answer.')
        return data


def send(method: str, url: str, **options) -> Answer:
    """One request, bounded in size and time. Errors never contain the address.

    Redirects are not followed: the sign-in details must not travel along.
    """
    import requests

    deadline = time.monotonic() + REQUEST_SECONDS
    try:
        with requests.request(
            method,
            url,
            stream=True,
            timeout=(10, 25),
            allow_redirects=False,
            **options,
        ) as response:
            body = bytearray()
            for chunk in response.iter_content(65536):
                body += chunk
                if len(body) > MAX_BYTES:
                    raise AgendaError('This calendar is too large.')
                if time.monotonic() > deadline:
                    raise AgendaError('The calendar service is too slow.')
            return Answer(response.status_code, response.headers, bytes(body))
    except requests.Timeout:
        raise AgendaError('The calendar service did not answer in time.') from None
    except (requests.RequestException, UnicodeError):
        raise AgendaError('The calendar service could not be reached.') from None


def key(*parts: str) -> str:
    """A short reference that does not give the service's own id away."""
    import hashlib

    return hashlib.sha256('\n'.join(parts).encode()).hexdigest()[:16]


# ----- time ----------------------------------------------------------------


def zone_name() -> str:
    """The device's time zone, such as Europe/Amsterdam; "" when unknown."""
    link = os.path.realpath('/etc/localtime')
    name = os.environ.get('TZ') or link.partition('/zoneinfo/')[2]
    name = name.lstrip(':')
    return name if name and ics._zone(name, None) else ''


def wall(moment: datetime) -> datetime:
    """The device's clock at that moment."""
    return moment.astimezone().replace(tzinfo=None, second=0, microsecond=0)


def moments(own: dict) -> tuple:
    """Start and end: dates (the end is the day after) or times with a zone."""
    if own['time']:
        return tuple(
            datetime.fromisoformat(f'{own[day]}T{own[clock]}').astimezone()
            for day, clock in (('date', 'time'), ('end_date', 'end_time'))
        )
    return (
        date.fromisoformat(own['date']),
        date.fromisoformat(own['end_date']) + timedelta(days=1),
    )


def day_span(day) -> tuple[datetime, datetime]:
    first = datetime.combine(date.fromisoformat(str(day)), datetime.min.time())
    return first.astimezone(), (first + timedelta(days=1)).astimezone()


def as_item(title, location, begin, finish) -> dict:
    """An occurrence as ics.parse() gives it."""
    return {
        'title': ics.plain(title) or 'Untitled',
        'location': ics.plain(location),
        'start': ics._key(begin),
        'end': ics._key(finish),
        'all_day': not isinstance(begin, datetime),
    }


# ----- own events ----------------------------------------------------------


def as_own(title, location, begin, finish, rule: str | None = None, skip=()) -> dict:
    """An event of a service in the form of events.py."""
    own = events.BLANK | {
        'title': ics.plain(title) or 'Untitled',
        'location': ics.plain(location),
        'skip': sorted(skip),
    }
    if isinstance(begin, datetime):
        begin, finish = wall(begin), wall(finish)
        own |= {
            'time': begin.strftime('%H:%M'),
            'end_time': finish.strftime('%H:%M'),
        }
        first, last = begin.date(), finish.date()
    else:
        first, last = begin, max(begin, finish - timedelta(days=1))
    own |= {'date': first.isoformat(), 'end_date': last.isoformat()}
    if rule:
        own['repeat'], own['until'] = read_rule(rule, first)
    return own


def read_rule(text: str, first: date) -> tuple[str, str | None]:
    """An RRULE as one of events.REPEATS; "custom" for all others."""
    rule = ics._rule(text)
    if rule is None or rule['count'] or rule['positions']:
        return 'custom', None
    until = None
    if rule['until']:
        last = ics._value({}, rule['until'], ics.LOCAL)
        until = (wall(last).date() if isinstance(last, datetime) else last).isoformat()
    days = {day for _, day in rule['weekdays']}
    plain = not any(nth for nth, _ in rule['weekdays'])
    own_day = not days or days == {first.weekday()}
    own_date = rule['monthdays'] in ([], [first.day])
    name = 'custom'
    match rule['freq'], rule['interval']:
        case 'DAILY', 1 if not (days or rule['monthdays'] or rule['months']):
            name = 'daily'
        case 'WEEKLY', 1 | 2 if plain and not (rule['months'] or rule['monthdays']):
            if own_day:
                name = 'weekly' if rule['interval'] == 1 else 'biweekly'
            elif days == set(range(5)) and rule['interval'] == 1:
                name = 'weekdays'
        case 'MONTHLY', 1 if own_date and not (days or rule['months']):
            name = 'monthly'
        case 'YEARLY', 1 if (
            own_date and not days and rule['months'] in ([], [first.month])
        ):
            name = 'yearly'
    return name, until


def write_rule(own: dict) -> str:
    """The RRULE of an own event, or ""."""
    rule = events.REPEATS.get(own['repeat'], '')
    if rule and own['until']:
        if own['time']:
            last = datetime.fromisoformat(f'{own["until"]}T23:59:59').astimezone(UTC)
            rule += f';UNTIL={last:%Y%m%dT%H%M%SZ}'
        else:
            rule += f';UNTIL={own["until"].replace("-", "")}'
    return rule


_SCHEDULE = ('date', 'time', 'end_date', 'end_time')


def changes_between(old: dict, new: dict) -> set[str]:
    """Which of title, location, schedule and repeat differ."""
    changed = {name for name in ('title', 'location') if old[name] != new[name]}
    if any(old[name] != new[name] for name in _SCHEDULE):
        changed.add('schedule')
    if (old['repeat'], old['until']) != (new['repeat'], new['until']):
        changed.add('repeat')
    return changed


def apply(resource: dict, fresh: dict | None, changes: dict, *, exceptions=False):
    """The new event and what differs, checked against how it is right now.

    ``fresh`` is the event as the service has it at this moment: what someone
    changed on another device must not be undone by an older page.
    """
    known = resource['own']
    if fresh is None or changes_between(known, fresh):
        raise AgendaError(CHANGED)
    new = events.apply(fresh, changes)
    changed = changes_between(fresh, new)
    if changed & {'schedule', 'repeat'} and (
        exceptions or (fresh['repeat'] == 'custom' == new['repeat'])
    ):
        raise AgendaError(IN_THE_APP)
    return new, changed
