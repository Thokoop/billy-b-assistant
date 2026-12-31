"""Google Calendar, through its own API (v3)."""

from __future__ import annotations

from datetime import date, datetime
from urllib.parse import quote, urlencode

from .. import ics
from ..store import AgendaError
from . import common


API = 'https://www.googleapis.com/calendar/v3'
MAX_PAGES = 8
_FIELDS = (
    'id,etag,status,summary,location,start,end,recurrence,recurringEventId,'
    'attendees(email),attendeesOmitted,eventType'
)


def _call(account, method, path, query=None, body=None, headers=None):
    from .. import oauth

    url = API + path + (f'?{urlencode(query)}' if query else '')
    return oauth.call(account, method, url, body=body, headers=headers)


def _pages(account, path, query, name='items') -> list[dict]:
    found, page = [], None
    for _ in range(MAX_PAGES):
        data = _call(
            account, 'GET', path, query | ({'pageToken': page} if page else {})
        )
        found += [item for item in data.get(name) or [] if isinstance(item, dict)]
        page = data.get('nextPageToken')
        if not page:
            break
    return found


def _events(feed, event_id='', more='') -> str:
    path = f'/calendars/{quote(feed["ref"], safe="")}/events'
    return path + (f'/{quote(event_id, safe="")}' if event_id else '') + more


def calendars(account) -> list[dict]:
    items = _pages(account, '/users/me/calendarList', {'maxResults': 250})
    return [
        {
            'ref': item['id'],
            'name': ics.plain(item.get('summaryOverride') or item.get('summary'))[:60]
            or 'Calendar',
            'writable': item.get('accessRole') in {'owner', 'writer'},
        }
        for item in items
        if item.get('id') and item.get('accessRole') != 'freeBusyReader'
    ]


def _when(value: dict) -> date | datetime:
    if value.get('date'):
        return date.fromisoformat(value['date'])
    moment = datetime.fromisoformat(value['dateTime'])
    return moment if moment.tzinfo else moment.astimezone()


def _own(event: dict) -> dict | None:
    """None for what must be left alone: with guests, a birthday, from Gmail."""
    if (
        event.get('attendees')
        or event.get('attendeesOmitted')
        or event.get('eventType', 'default') != 'default'
        or event.get('status') == 'cancelled'
    ):
        return None
    lines = event.get('recurrence') or []
    rules = [line[6:] for line in lines if line.upper().startswith('RRULE:')]
    own = common.as_own(
        event.get('summary'),
        event.get('location'),
        _when(event['start']),
        _when(event['end']),
        rules[0] if rules else None,
    )
    if len(rules) > 1 or len(lines) > len(rules):
        own |= {'repeat': 'custom', 'until': None}  # with extra or skipped dates
    return own


def fetch(account, feed, start: datetime, end: datetime, *, editable=True):
    query = {
        'timeMin': start.isoformat(),
        'timeMax': end.isoformat(),
        'maxResults': 2500,
        'fields': f'nextPageToken,items({_FIELDS})',
    }
    events, singles, series, changed = [], {}, {}, set()
    for item in _pages(account, _events(feed), query | {'singleEvents': 'true'}):
        if item.get('status') == 'cancelled' or not item.get('start'):
            continue
        parent = item.get('recurringEventId')
        ref = common.key(parent or item['id'])
        try:
            events.append(
                common.as_item(
                    item.get('summary'),
                    item.get('location'),
                    _when(item['start']),
                    _when(item['end']),
                )
                | {'ref': ref}
            )
        except (KeyError, ValueError, TypeError):
            continue
        if not parent:
            singles[ref] = item
    if editable:
        for item in _pages(account, _events(feed), query):
            if item.get('recurringEventId'):
                if item.get('status') != 'cancelled':
                    changed.add(common.key(item['recurringEventId']))
            elif item.get('recurrence'):
                series[common.key(item['id'])] = item
    resources = {}
    for ref, item in (singles | series).items() if editable else ():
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


def _times(own: dict, *, patch=False) -> dict:
    begin, finish = common.moments(own)
    if not isinstance(begin, datetime):
        # A change from hours to whole days has to clear the hours, and back.
        rest = {'dateTime': None, 'timeZone': None} if patch else {}
        return {
            'start': {'date': begin.isoformat()} | rest,
            'end': {'date': finish.isoformat()} | rest,
        }
    zone = common.zone_name() or 'UTC'
    rest = {'timeZone': zone} | ({'date': None} if patch else {})
    return {
        'start': {'dateTime': begin.isoformat()} | rest,
        'end': {'dateTime': finish.isoformat()} | rest,
    }


def _recurrence(own: dict) -> list[str]:
    rule = common.write_rule(own)
    return [f'RRULE:{rule}'] if rule else []


def create(account, feed, own: dict) -> None:
    body = {'summary': own['title'], 'location': own['location']} | _times(own)
    if rule := _recurrence(own):
        body['recurrence'] = rule
    _call(account, 'POST', _events(feed), {'sendUpdates': 'none'}, body)


def _fresh(account, feed, resource) -> tuple[dict | None, dict]:
    event = _call(account, 'GET', _events(feed, resource['event']), {'fields': _FIELDS})
    try:
        own = _own(event)
    except (KeyError, ValueError, TypeError):
        own = None
    return own, {'If-Match': event['etag']} if event.get('etag') else {}


def update(account, feed, resource, changes: dict) -> None:
    fresh, condition = _fresh(account, feed, resource)
    new, changed = common.apply(
        resource, fresh, changes, exceptions=resource.get('exceptions')
    )
    body = {}
    if 'title' in changed:
        body['summary'] = new['title']
    if 'location' in changed:
        body['location'] = new['location']
    if 'schedule' in changed:
        body |= _times(new, patch=True)
    if changed & {'schedule', 'repeat'} and (
        fresh['repeat'] != 'none' or new['repeat'] != 'none'
    ):
        body['recurrence'] = _recurrence(new)
        body |= _times(new, patch=True)
    if body:
        path = _events(feed, resource['event'])
        _call(account, 'PATCH', path, {'sendUpdates': 'none'}, body, condition)


def remove(account, feed, resource, only: str | None = None) -> None:
    fresh, condition = _fresh(account, feed, resource)
    if fresh is None or common.changes_between(resource['own'], fresh):
        raise AgendaError(common.CHANGED)
    event_id = resource['event']
    if only:
        event_id, condition = _instance(account, feed, event_id, only), {}
    path = _events(feed, event_id)
    _call(account, 'DELETE', path, {'sendUpdates': 'none'}, headers=condition)


def _instance(account, feed, event_id, day: str) -> str:
    start, end = common.day_span(day)
    query = {'timeMin': start.isoformat(), 'timeMax': end.isoformat()}
    for item in _pages(account, _events(feed, event_id, '/instances'), query):
        begin = _when(item['start']) if item.get('start') else None
        if isinstance(begin, datetime):
            begin = common.wall(begin).date()
        if begin and begin.isoformat() == day and not item.get('attendees'):
            return item['id']
    raise AgendaError('This event is not on that day.')
