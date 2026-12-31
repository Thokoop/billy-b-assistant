"""Outlook and Microsoft 365, through Microsoft Graph."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote, urlencode

from .. import ics
from ..store import AgendaError
from . import common


API = 'https://graph.microsoft.com/v1.0'
MAX_PAGES = 20
BATCH = 20  # Graph's own limit
_FIELDS = (
    'id,subject,location,start,end,isAllDay,isCancelled,type,seriesMasterId,'
    'attendees,isOrganizer'
)
_DAYS = [
    'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'
]  # fmt: skip


def _call(account, method, path, query=None, body=None):
    from .. import oauth

    url = path if path.startswith('https://') else API + path
    if query:
        url += '?' + urlencode(query, safe='$,', quote_via=quote)
    return oauth.call(
        account, method, url, body=body, headers={'Prefer': 'outlook.timezone="UTC"'}
    )


def _pages(account, path, query) -> list[dict]:
    found = []
    for _ in range(MAX_PAGES):
        data = _call(account, 'GET', path, query)
        found += [item for item in data.get('value') or [] if isinstance(item, dict)]
        path, query = str(data.get('@odata.nextLink') or ''), None
        if not path.startswith(f'{API}/'):
            break
    return found


def _event(event_id: str, more='') -> str:
    return f'/me/events/{quote(event_id, safe="")}{more}'


def _calendar(feed, more: str) -> str:
    return f'/me/calendars/{quote(feed["ref"], safe="")}/{more}'


def calendars(account) -> list[dict]:
    items = _pages(
        account, '/me/calendars', {'$top': 100, '$select': 'id,name,canEdit'}
    )
    return [
        {
            'ref': item['id'],
            'name': ics.plain(item.get('name'))[:60] or 'Calendar',
            'writable': bool(item.get('canEdit')),
        }
        for item in items
        if item.get('id')
    ]


def _when(event: dict, name: str) -> date | datetime:
    # Seven decimals, and in UTC because every request asks for that.
    moment = datetime.fromisoformat(event[name]['dateTime'][:19])
    return moment.date() if event.get('isAllDay') else moment.replace(tzinfo=UTC)


def _rule(recurrence: dict | None, first: date) -> tuple[str, str | None]:
    """Graph's pattern as one of events.REPEATS."""
    if not recurrence:
        return 'none', None
    pattern, limits = recurrence['pattern'], recurrence['range']
    kind, every = pattern.get('type'), pattern.get('interval')
    days = {_DAYS.index(day.lower()) for day in pattern.get('daysOfWeek') or []}
    until = limits.get('endDate') if limits.get('type') == 'endDate' else None
    name = 'custom'
    if limits.get('type') == 'numbered':
        pass
    elif kind == 'daily' and every == 1:
        name = 'daily'
    elif kind == 'weekly' and days == {first.weekday()} and every in (1, 2):
        name = 'weekly' if every == 1 else 'biweekly'
    elif kind == 'weekly' and days == set(range(5)) and every == 1:
        name = 'weekdays'
    elif kind == 'absoluteMonthly' and every == 1:
        name = 'monthly' if pattern.get('dayOfMonth') == first.day else 'custom'
    elif kind == 'absoluteYearly' and every == 1:
        same = (pattern.get('month'), pattern.get('dayOfMonth'))
        name = 'yearly' if same == (first.month, first.day) else 'custom'
    return name, until


def _own(event: dict) -> dict | None:
    """None for a meeting with others: Microsoft would send them mail."""
    if (
        event.get('attendees')
        or event.get('isOrganizer') is False
        or event.get('isCancelled')
    ):
        return None
    own = common.as_own(
        event.get('subject'),
        (event.get('location') or {}).get('displayName'),
        _when(event, 'start'),
        _when(event, 'end'),
    )
    own['repeat'], own['until'] = _rule(
        event.get('recurrence'), date.fromisoformat(own['date'])
    )
    return own


def fetch(account, feed, start: datetime, end: datetime, *, editable=True):
    query = {
        'startDateTime': f'{start.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}',
        'endDateTime': f'{end.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}',
        '$select': _FIELDS,
        '$top': 500,
    }
    events, found, series, changed = [], {}, {}, set()
    for item in _pages(account, _calendar(feed, 'calendarView'), query):
        if item.get('isCancelled'):
            continue
        parent = item.get('seriesMasterId')
        ref = common.key(parent or item['id'])
        try:
            events.append(
                common.as_item(
                    item.get('subject'),
                    (item.get('location') or {}).get('displayName'),
                    _when(item, 'start'),
                    _when(item, 'end'),
                )
                | {'ref': ref}
            )
        except (KeyError, ValueError, TypeError):
            continue
        if parent:
            series[ref] = parent
            if item.get('type') == 'exception':
                changed.add(ref)
        else:
            found[ref] = item
    if not editable:
        return events, {}
    found |= _masters(account, series)
    resources = {}
    for ref, item in found.items():
        try:
            own = _own(item)
        except (KeyError, ValueError, TypeError):
            continue
        if own:
            resources[ref] = {
                'event': item['id'],
                'own': own,
                'exceptions': ref in changed,
            }
    return events, resources


def _masters(account, series: dict[str, str]) -> dict[str, dict]:
    """The repeating events themselves; the view only has their days."""
    found, refs = {}, list(series)
    for begin in range(0, len(refs), BATCH):
        requests = [
            {
                'id': ref,
                'method': 'GET',
                'url': f'{_event(series[ref])}?$select={_FIELDS},recurrence',
                'headers': {'Prefer': 'outlook.timezone="UTC"'},
            }
            for ref in refs[begin : begin + BATCH]
        ]
        data = _call(account, 'POST', '/$batch', body={'requests': requests})
        for answer in data.get('responses') or []:
            if answer.get('status') == 200 and answer.get('id') in series:
                found[answer['id']] = answer['body']
    return found


# ----- writing -------------------------------------------------------------


def _zone_name() -> str:
    """The device's zone as Windows calls it.

    Graph does not know every other name, Europe/Amsterdam for one, but does
    know a zone with the same clock.
    """
    name = common.zone_name()
    zone = ics._zone(name, None) if name else None
    if zone is None:
        return 'UTC'
    begin = datetime.now(UTC).replace(day=1, hour=12)
    moments = [begin + timedelta(days=7 * week) for week in range(52 * 5)]
    clock = [moment.astimezone(zone).utcoffset() for moment in moments]
    exact = [w for w, other in ics.WINDOWS_ZONES.items() if other == name]
    preferred = ['W. Europe Standard Time', 'Romance Standard Time']
    for windows in [*exact, *preferred, *ics.WINDOWS_ZONES]:
        other = ics._zone(windows, None)
        if other and clock == [m.astimezone(other).utcoffset() for m in moments]:
            return windows
    return name


def _times(own: dict) -> dict:
    begin, finish = common.moments(own)
    zone = 'UTC'
    if not isinstance(begin, datetime):
        texts = [f'{day.isoformat()}T00:00:00' for day in (begin, finish)]
    elif own['repeat'] == 'none':
        texts = [
            f'{moment.astimezone(UTC):%Y-%m-%dT%H:%M:%S}' for moment in (begin, finish)
        ]
    else:
        zone = _zone_name()
        texts = [f'{common.wall(moment).isoformat()}' for moment in (begin, finish)]
        if zone == 'UTC':
            texts = [
                f'{moment.astimezone(UTC):%Y-%m-%dT%H:%M:%S}'
                for moment in (begin, finish)
            ]
    return {
        'isAllDay': not own['time'],
        'start': {'dateTime': texts[0], 'timeZone': zone},
        'end': {'dateTime': texts[1], 'timeZone': zone},
    }


def _recurrence(own: dict) -> dict | None:
    first = date.fromisoformat(own['date'])
    week = {'type': 'weekly', 'interval': 1, 'firstDayOfWeek': 'monday'}
    pattern = {
        'daily': {'type': 'daily', 'interval': 1},
        'weekdays': week | {'daysOfWeek': _DAYS[:5]},
        'weekly': week | {'daysOfWeek': [_DAYS[first.weekday()]]},
        'biweekly': week | {'interval': 2, 'daysOfWeek': [_DAYS[first.weekday()]]},
        'monthly': {'type': 'absoluteMonthly', 'interval': 1, 'dayOfMonth': first.day},
        'yearly': {
            'type': 'absoluteYearly',
            'interval': 1,
            'dayOfMonth': first.day,
            'month': first.month,
        },
    }.get(own['repeat'])
    if pattern is None:
        return None
    limits = {'type': 'noEnd', 'startDate': own['date']}
    if own['until']:
        limits |= {'type': 'endDate', 'endDate': own['until']}
    return {'pattern': pattern, 'range': limits}


def create(account, feed, own: dict) -> None:
    body = {'subject': own['title'], 'location': {'displayName': own['location']}}
    body |= _times(own)
    if recurrence := _recurrence(own):
        body['recurrence'] = recurrence
    _call(account, 'POST', _calendar(feed, 'events'), body=body)


def _fresh(account, resource) -> dict | None:
    query = {'$select': f'{_FIELDS},recurrence'}
    try:
        return _own(_call(account, 'GET', _event(resource['event']), query))
    except (KeyError, ValueError, TypeError):
        return None


def update(account, feed, resource, changes: dict) -> None:
    fresh = _fresh(account, resource)
    new, changed = common.apply(
        resource, fresh, changes, exceptions=resource.get('exceptions')
    )
    body = {}
    if 'title' in changed:
        body['subject'] = new['title']
    if 'location' in changed:
        body['location'] = {'displayName': new['location']}
    if changed & {'schedule', 'repeat'}:
        body |= _times(new)
        if fresh['repeat'] != 'none' or new['repeat'] != 'none':
            body['recurrence'] = _recurrence(new)
    if body:
        _call(account, 'PATCH', _event(resource['event']), body=body)


def remove(account, feed, resource, only: str | None = None) -> None:
    fresh = _fresh(account, resource)
    if fresh is None or common.changes_between(resource['own'], fresh):
        raise AgendaError(common.CHANGED)
    event_id = resource['event']
    if only:
        event_id = _instance(account, event_id, only)
    _call(account, 'DELETE', _event(event_id))


def _instance(account, event_id, day: str) -> str:
    start, end = common.day_span(day)
    query = {
        'startDateTime': f'{start.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}',
        'endDateTime': f'{end.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}',
        '$select': _FIELDS,
    }
    for item in _pages(account, _event(event_id, '/instances'), query):
        begin = _when(item, 'start')
        if isinstance(begin, datetime):
            begin = common.wall(begin).date()
        if begin.isoformat() == day and not item.get('attendees'):
            return item['id']
    raise AgendaError('This event is not on that day.')
