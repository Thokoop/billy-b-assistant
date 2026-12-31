"""Linking the calendars of a service, in the steps of the web page.

1. begin(): the sign-in details, or the start of signing in at Google/Microsoft.
2. finish(): only for those two, until the user is signed in.
3. choose(): the calendars to show, and the one Billy may write in.

Until the last step the details are only in memory, so a page that is closed
half-way leaves nothing behind.
"""

from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path

from . import accounts, feeds, oauth
from .services import SERVICES, caldav
from .store import AgendaError


KEEP_SECONDS = 20 * 60
_waiting: dict[str, dict] = {}  # id -> {account, calendars, since}
_lock = threading.Lock()


def _take(link_id: str) -> dict:
    with _lock:
        for key, link in list(_waiting.items()):
            if time.monotonic() - link['since'] > KEEP_SECONDS:
                del _waiting[key]
        link = _waiting.get(str(link_id))
    if link is None:
        raise AgendaError('This took too long. Start again.')
    return link


def _account(fields: dict) -> dict:
    service = str(fields.get('service') or '')
    account = {'id': uuid.uuid4().hex[:12], 'service': service}
    if service in {'icloud', 'caldav'}:
        username = str(fields.get('username') or '').strip()
        password = str(fields.get('password') or '')
        if not username or not password or len(username + password) > 500:
            raise AgendaError('Enter the name and the app password.')
        server = caldav.ICLOUD if service == 'icloud' else fields.get('server')
        return account | {
            'service': 'caldav',
            'server': caldav.clean_server(server),
            'username': username,
            'password': password,
        }
    if service in oauth.BUILT_IN:
        return account | oauth.client(service, fields)
    if service == 'homeassistant':
        return account
    raise AgendaError('Choose a calendar service.')


def begin(fields: dict) -> dict:
    account = _account(fields)
    link = {'account': account, 'calendars': None, 'since': time.monotonic()}
    if account['service'] == 'google':
        result = oauth.start_google(account)
    elif account['service'] == 'microsoft':
        result = oauth.start_microsoft(account)
    else:
        result = _found(link)
    with _lock:
        _waiting[account['id']] = link
    return {'link': account['id'], **result}


def _found(link: dict) -> dict:
    account = link['account']
    link['calendars'] = SERVICES[account['service']].calendars(account)
    if not link['calendars']:
        raise AgendaError('No calendars were found in this account.')
    return {
        'calendars': [
            {'name': c['name'], 'writable': c['writable']} for c in link['calendars']
        ]
    }


def finish(link_id: str, fields: dict) -> dict:
    """The calendars to choose from, or that the user is still signing in."""
    link = _take(link_id)
    account = link['account']
    if link['calendars'] is None and not account.get('refresh_token'):
        done = (
            oauth.finish_google(account, fields.get('answer'))
            if account['service'] == 'google'
            else oauth.finish_microsoft(account)
        )
        if not done:
            return {'waiting': True}
    return _found(link)


def choose(link_id: str, fields: dict, *, directory: Path | None = None) -> int:
    """Link the chosen calendars, given by their place in the list."""
    link = _take(link_id)
    found = link['calendars'] or []
    picked = fields.get('calendars')
    if not isinstance(picked, list) or not picked:
        raise AgendaError('Choose at least one calendar.')
    if any(type(n) is not int or not 0 <= n < len(found) for n in picked):
        raise AgendaError('Choose at least one calendar.')
    write = fields.get('write')
    if write is not None and (write not in picked or not found[write]['writable']):
        raise AgendaError('Billy cannot write in that calendar.')
    account = link['account']
    accounts.add(account, directory)
    try:
        for number in sorted(set(picked)):
            feeds.add_service(
                account, found[number], target=number == write, directory=directory
            )
    finally:
        accounts.forget_unused(directory)
    with _lock:
        _waiting.pop(str(link_id), None)
    return len(set(picked))
