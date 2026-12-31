"""Calendars that are in Home Assistant already.

Uses Billy's own Home Assistant address and token. What is possible differs by
calendar: Home Assistant says whether it can add, change and delete events.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from urllib.parse import quote, urlencode

from .. import ics
from ..store import AgendaError
from . import common


CREATE, DELETE, UPDATE = 1, 2, 4  # CalendarEntityFeature
WAIT_SECONDS = 20


def _settings() -> tuple[str, str]:
    from ... import config

    host = str(getattr(config, 'HA_HOST', '') or '').strip().rstrip('/')
    token = str(getattr(config, 'HA_TOKEN', '') or '').strip()
    return host, token


def available() -> bool:
    return all(_settings())


def _get(path: str):
    host, token = _settings()
    if not (host and token):
        raise AgendaError('Connect Home Assistant first, under Settings.')
    if '://' not in host:
        host = f'http://{host}'
    answer = common.send(
        'GET', host + path, headers={'Authorization': f'Bearer {token}'}
    )
    if answer.status in {401, 403}:
        raise AgendaError('Home Assistant refused the token.')
    if answer.status == 404:
        raise AgendaError('Home Assistant has no such calendar (any more).')
    if answer.status != 200:
        raise AgendaError(f'Home Assistant answered with error {answer.status}.')
    return answer.json()


def _features(entity: str) -> int:
    state = _get(f'/api/states/{quote(entity, safe="")}')
    return int((state.get('attributes') or {}).get('supported_features') or 0)


def calendars(account) -> list[dict]:
    return [
        {
            'ref': item['entity_id'],
            'name': ics.plain(item.get('name'))[:60] or item['entity_id'],
            'writable': bool(_features(item['entity_id']) & CREATE),
        }
        for item in _get('/api/calendars')
    ]


# ----- reading -------------------------------------------------------------


def _when(value: dict) -> date | datetime:
    if value.get('date'):
        return date.fromisoformat(value['date'])
    moment = datetime.fromisoformat(value['dateTime'])
    return moment if moment.tzinfo else moment.astimezone()


def _read(entity: str, start: datetime, end: datetime) -> list[dict]:
    query = urlencode({'start': start.isoformat(), 'end': end.isoformat()})
    data = _get(f'/api/calendars/{quote(entity, safe="")}?{query}')
    return [item for item in data if isinstance(item, dict)]


def _key(item: dict) -> str:
    return common.key(item['uid'], item.get('recurrence_id') or '')


def _own(item: dict, features: int) -> dict | None:
    """What can be done with it is in ``can``.

    Home Assistant gives the days of a repeating event, not the event itself,
    so its start is unknown and it can only be deleted.
    """
    if not item.get('uid'):
        return None
    begin, finish = _when(item['start']), _when(item['end'])
    repeats = bool(item.get('rrule') or item.get('recurrence_id'))
    can = []
    if features & UPDATE and not repeats:
        can.append('edit')
    if features & DELETE:
        can.append('delete')
        if item.get('recurrence_id'):
            can.append('delete-one')
    if not can:
        return None
    own = common.as_own(item.get('summary'), item.get('location'), begin, finish)
    if repeats:
        first = date.fromisoformat(own['date'])
        own['repeat'], own['until'] = 'custom', None
        if item.get('rrule'):
            own['repeat'], own['until'] = common.read_rule(item['rrule'], first)
    return own | {'can': can}


def fetch(account, feed, start: datetime, end: datetime, *, editable=True):
    features = _features(feed['ref']) if editable else 0
    events, resources = [], {}
    for item in _read(feed['ref'], start, end)[: ics.MAX_OCCURRENCES]:
        try:
            event = common.as_item(
                item.get('summary'),
                item.get('location'),
                _when(item['start']),
                _when(item['end']),
            )
            own = _own(item, features)
        except (KeyError, ValueError, TypeError):
            continue
        if own:
            ref = _key(item)
            event['ref'] = ref
            resources[ref] = {
                'uid': item['uid'],
                'recurrence_id': item.get('recurrence_id'),
                'series': common.key(item['uid']),
                'own': own,
            }
        if item.get('uid'):
            event['series'] = common.key(item['uid'])
        events.append(event)
    return events, resources


# ----- writing -------------------------------------------------------------


async def _command(message: dict) -> None:
    import aiohttp

    host, token = _settings()
    if '://' not in host:
        host = f'http://{host}'
    async with (
        asyncio.timeout(WAIT_SECONDS),
        aiohttp.ClientSession() as session,
        # http:// becomes ws:// and https:// wss://
        session.ws_connect(f'ws{host[4:]}/api/websocket') as ws,
    ):
        await ws.receive_json()  # auth_required
        await ws.send_json({'type': 'auth', 'access_token': token})
        if (await ws.receive_json()).get('type') != 'auth_ok':
            raise AgendaError('Home Assistant refused the token.')
        await ws.send_json({'id': 1} | message)
        while True:
            answer = await ws.receive_json()
            if answer.get('id') == 1 and answer.get('type') == 'result':
                break
    if not answer.get('success'):
        code = (answer.get('error') or {}).get('code')
        if code == 'not_supported':
            raise AgendaError('Home Assistant cannot do this with this calendar.')
        raise AgendaError('Home Assistant could not change the calendar.')


def _send(message: dict) -> None:
    """Runs in a worker thread, never on the assistant's own event loop."""
    import aiohttp

    try:
        asyncio.run(_command(message))
    except (aiohttp.ClientError, OSError, TimeoutError, TypeError, ValueError) as exc:
        if isinstance(exc, AgendaError):
            raise
        raise AgendaError('Home Assistant could not be reached.') from None


def _body(own: dict, description='') -> dict:
    begin, finish = common.moments(own)
    body = {
        'summary': own['title'],
        'dtstart': begin.isoformat(),
        'dtend': finish.isoformat(),
    }
    if own['location']:
        body['location'] = own['location']
    if description:
        body['description'] = description
    if rule := common.write_rule(own):
        body['rrule'] = rule
    return body


def create(account, feed, own: dict) -> None:
    _send({
        'type': 'calendar/event/create',
        'entity_id': feed['ref'],
        'event': _body(own),
    })


def _fresh(feed, resource) -> tuple[dict | None, dict]:
    own = resource['own']
    begin, _ = common.day_span(own['date'])
    _, end = common.day_span(own['end_date'])
    for item in _read(feed['ref'], begin, end):
        if item.get('uid') == resource['uid'] and (
            (item.get('recurrence_id') or None) == (resource['recurrence_id'] or None)
        ):
            return _own(item, DELETE | UPDATE), item
    return None, {}


def update(account, feed, resource, changes: dict) -> None:
    if 'edit' not in resource['own']['can']:
        raise AgendaError(
            'Home Assistant cannot change this event. Change it in the calendar itself.'
        )
    fresh, item = _fresh(feed, resource)
    new, changed = common.apply(resource, fresh, changes)
    if changed:
        # Home Assistant replaces the whole event: keep the description.
        _send({
            'type': 'calendar/event/update',
            'entity_id': feed['ref'],
            'uid': resource['uid'],
            'event': _body(new, item.get('description') or ''),
        })


def remove(account, feed, resource, only: str | None = None) -> None:
    own = resource['own']
    if ('delete-one' if only else 'delete') not in own['can']:
        raise AgendaError('Home Assistant cannot delete this event.')
    if only and only != own['date']:
        raise AgendaError('This event is not on that day.')
    fresh, _ = _fresh(feed, resource)
    if fresh is None or common.changes_between(own, fresh):
        raise AgendaError(common.CHANGED)
    message = {
        'type': 'calendar/event/delete',
        'entity_id': feed['ref'],
        'uid': resource['uid'],
    }
    if only:
        message['recurrence_id'] = resource['recurrence_id']
    _send(message)
