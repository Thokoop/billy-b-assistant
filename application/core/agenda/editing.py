"""Adding, changing and removing events, wherever they are kept.

New events go to the calendar that is asked for, or else to the default one: a
linked calendar or this device (events.py).
"""

from __future__ import annotations

from . import accounts, events, feeds, reminders
from .services import SERVICES, common
from .store import AgendaError


def _remote(event_id: str) -> tuple[dict, dict] | None:
    """(calendar, resource) of an event of a linked calendar."""
    feed_id, dash, ref = str(event_id).partition('-')
    if not dash:
        return None
    feed = _writable(feed_id)
    return feed, feeds.resources(feed)[ref]  # KeyError: it is no longer there


def _writable(feed_id: str) -> dict:
    for feed in feeds.writable():
        if feed['id'] == feed_id:
            return feed
    raise AgendaError('Billy cannot write in that calendar.')


def _changed(feed: dict) -> None:
    """Read the calendar again; that failing does not undo the change."""
    feeds.refresh_one(feed)


def load() -> list[dict]:
    """All events that can be changed."""
    found = events.load()
    for feed in feeds.writable():
        found += [
            resource['own'] | {'id': f'{feed["id"]}-{ref}', 'calendar': feed['name']}
            for ref, resource in feeds.resources(feed).items()
        ]
    return found


def _key(event_id: str) -> str:
    """What reminders.py calls this event: the same for a whole series."""
    remote = _remote(event_id)
    if remote is None:
        return event_id
    feed, resource = remote
    ref = resource.get('series') or event_id.partition('-')[2]
    return f'{feed["id"]}-{ref}'


def _new_key(feed: dict, own: dict, before: list[dict]) -> str | None:
    """The event that was just added, now that the calendar has been read again."""
    begin, finish = common.moments(own)
    wanted = common.as_item(own['title'], '', begin, finish)
    old = {event.get('series') or event.get('ref') for event in before}
    for event in feeds.known_events(feed):
        ref = event.get('series') or event.get('ref')
        same = all(event[name] == wanted[name] for name in ('title', 'start'))
        if ref and ref not in old and same:
            return f'{feed["id"]}-{ref}'
    return None


def create(fields: dict) -> dict:
    """``calendar``: the id of a linked one, "" for this device; else the default.

    ``remind``: minutes before the start. ``reminded`` says if that worked.
    """
    fields = dict(fields)
    chosen = fields.pop('calendar', None)
    minutes = reminders.clean(fields.get('remind'))
    feed = feeds.target() if chosen is None else None
    if chosen:
        feed = _writable(chosen)
    before = feeds.known_events(feed) if feed else []
    own = _create(feed, fields)
    key = own['id'] if feed is None else _new_key(feed, own, before)
    if minutes and key:
        reminders.put(key, minutes)
    return own | {'remind': minutes, 'reminded': bool(key) or not minutes}


def _create(feed: dict | None, fields: dict) -> dict:
    if feed is None:
        return events.create(fields)
    own = events.apply(events.BLANK | {'skip': []}, fields)
    SERVICES[feed['service']].create(accounts.get(feed['account']), feed, own)
    _changed(feed)
    return own | {'id': None, 'calendar': feed['name']}


def update(event_id: str, fields: dict) -> dict:
    minutes = reminders.clean(fields.get('remind'))
    key = _key(event_id)
    changed = _update(event_id, {k: v for k, v in fields.items() if k != 'remind'})
    if 'remind' in fields:
        reminders.put(key, minutes)
        changed |= {'remind': minutes}
    return changed


def _update(event_id: str, fields: dict) -> dict:
    if not fields and (remote := _remote(event_id)):
        return remote[1]['own'] | {'id': event_id, 'calendar': remote[0]['name']}
    remote = _remote(event_id)
    if remote is None:
        return events.update(event_id, fields)
    feed, resource = remote
    new = events.apply(resource['own'], fields)
    service = SERVICES[feed['service']]
    try:
        service.update(accounts.get(feed['account']), feed, resource, fields)
    finally:
        # Also after a refusal: then the page shows what it is now.
        _changed(feed)
    return new | {'id': event_id, 'calendar': feed['name']}


def remove(event_id: str, *, only=None) -> dict:
    key = _key(event_id)
    removed = _remove(event_id, only)
    if not only or removed['repeat'] == 'none':
        reminders.forget(key)
    return removed


def _remove(event_id: str, only) -> dict:
    remote = _remote(event_id)
    if remote is None:
        return events.remove(event_id, only=only)
    feed, resource = remote
    if resource['own']['repeat'] == 'none':
        only = None
    elif only:
        only = events.parse_date(only)
    service = SERVICES[feed['service']]
    try:
        service.remove(accounts.get(feed['account']), feed, resource, only)
    finally:
        _changed(feed)
    return resource['own'] | {'id': event_id, 'calendar': feed['name']}
