"""CalDAV: iCloud, Nextcloud, Fastmail and a calendar server of your own.

Signs in with a name and an app password. Google only allows its own sign-in
(google.py) and Outlook has no CalDAV (microsoft.py).
"""

from __future__ import annotations

import ipaddress
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit
from xml.sax.saxutils import escape

from .. import ics
from ..store import AgendaError
from . import common, icsfile


ICLOUD = 'https://caldav.icloud.com/'
MAX_REDIRECTS = 5
_D = '{DAV:}'
_C = '{urn:ietf:params:xml:ns:caldav}'
_PROPFIND = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
    '<d:prop>{}</d:prop></d:propfind>'
)


# ----- addresses -----------------------------------------------------------


def _is_local(host: str) -> bool:
    if host == 'localhost' or '.' not in host and ':' not in host:
        return True
    if host.endswith(('.local', '.lan', '.home.arpa', '.localhost')):
        return True
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return False


def clean_server(value) -> str:
    """The server's address; a password only goes over https or the home network."""
    url = str(value or '').strip()
    if url and '://' not in url:
        url = f'https://{url}'
    try:
        parts = urlsplit(url)
        host = (parts.hostname or '').lower()
    except ValueError:
        host = ''
    if not host or len(url) > 1000 or re.search(r'\s', url) or '@' in parts.netloc:
        raise AgendaError('Enter the address of the calendar server.')
    if host.endswith(('google.com', 'googleusercontent.com')):
        raise AgendaError('Google does not allow this. Choose Google instead.')
    if parts.scheme != 'https' and not (parts.scheme == 'http' and _is_local(host)):
        raise AgendaError('Use an address that starts with https://.')
    return url


def _may_follow(old: str, new: str) -> bool:
    """May the password go to ``new``? iCloud moves on to p12-caldav.icloud.com."""
    before, after = urlsplit(old), urlsplit(new)
    if after.scheme != 'https' and after.scheme != before.scheme:
        return False
    a, b = (before.hostname or '').lower(), (after.hostname or '').lower()
    if a == b:
        return True
    parent = a.partition('.')[2]
    if '.' not in parent or re.fullmatch(r'[\d.:]+', a):
        parent = a
    return after.scheme == 'https' and b.endswith(f'.{parent}')


# ----- requests ------------------------------------------------------------


def _request(account, method, url, body=None, headers=None):
    """The answer and the address it came from, after redirects."""
    name, password = account['username'], account['password']
    auth = (name.encode(), password.encode())
    if account.get('digest'):
        from requests.auth import HTTPDigestAuth

        auth = HTTPDigestAuth(name, password)
    headers = {'User-Agent': 'Billy-CalDAV'} | (headers or {})
    if body is not None:
        headers.setdefault('Content-Type', 'application/xml; charset=utf-8')
        body = body.encode()
    for _ in range(MAX_REDIRECTS):
        answer = common.send(method, url, data=body, headers=headers, auth=auth)
        if answer.status in {301, 302, 303, 307, 308}:
            target = urljoin(url, answer.headers.get('Location') or '')
            if not _may_follow(url, target):
                raise AgendaError('The calendar server points to another website.')
            url = target
            continue
        asks = (answer.headers.get('WWW-Authenticate') or '').lower()
        if answer.status == 401 and 'digest' in asks and not account.get('digest'):
            account['digest'] = True
            return _request(account, method, url, body and body.decode(), headers)
        return answer, url
    raise AgendaError('The calendar server keeps pointing to another address.')


def _check(answer, allowed=(200, 201, 204, 207)):
    if answer.status in allowed:
        return answer
    if answer.status == 401:
        raise AgendaError(
            'The calendar server refused the name or password. Use an app password.'
        )
    if answer.status in {403, 405}:
        raise AgendaError('The calendar does not allow this.')
    if answer.status in {404, 410}:
        raise AgendaError('It is not in the calendar (any more).')
    if answer.status == 412:
        raise AgendaError(common.CHANGED)
    raise AgendaError(f'The calendar server answered with error {answer.status}.')


def _responses(answer) -> list[tuple[str, ET.Element]]:
    """(href, properties that were found) of a multistatus answer."""
    try:
        if b'<!DOCTYPE' in answer.body or b'<!ENTITY' in answer.body:
            raise ET.ParseError
        root = ET.fromstring(answer.body)  # noqa: S314 - no entities, see above
    except (ET.ParseError, ValueError, LookupError):
        raise AgendaError('This is not a calendar server (CalDAV).') from None
    found = []
    for response in root.iter(f'{_D}response'):
        props = ET.Element('props')
        for part in response.iter(f'{_D}propstat'):
            if ' 200' in (part.findtext(f'{_D}status') or ' 200'):
                props.extend(part.find(f'{_D}prop') or ())
        found.append(((response.findtext(f'{_D}href') or '').strip(), props))
    return found


def _properties(account, url, names: str, depth=0):
    answer, at = _request(
        account, 'PROPFIND', url, _PROPFIND.format(names), {'Depth': str(depth)}
    )
    return answer, at


# ----- finding calendars ---------------------------------------------------


_CALENDAR = (
    '<d:resourcetype/><d:displayname/><d:current-user-privilege-set/>'
    '<c:supported-calendar-component-set/>'
)


def _link(props, name, base) -> str | None:
    href = props.findtext(f'{name}/{_D}href')
    if not href:
        return None
    url = urljoin(base, href.strip())
    if not _may_follow(base, url):
        raise AgendaError('The calendar server points to another website.')
    return url


def _home(account) -> str:
    """Where the calendars of this account are (RFC 6764 and 4791)."""
    server = account['server']
    tried = [server, urljoin(server, '/.well-known/caldav')]
    refused = None
    names = '<d:current-user-principal/><c:calendar-home-set/>'
    for start in tried:
        answer, url = _properties(account, start, names)
        if answer.status == 401:
            _check(answer)
        if answer.status != 207:
            refused = refused or answer
            continue
        for _, props in _responses(answer):
            if home := _link(props, f'{_C}calendar-home-set', url):
                return home
            principal = _link(props, f'{_D}current-user-principal', url)
            if principal:
                answer, at = _properties(account, principal, '<c:calendar-home-set/>')
                for _, inner in _responses(_check(answer)):
                    if home := _link(inner, f'{_C}calendar-home-set', at):
                        return home
    if refused and refused.status not in {404, 405}:
        _check(refused)
    return server  # perhaps the address of the calendars themselves


def calendars(account) -> list[dict]:
    answer, url = _properties(account, _home(account), _CALENDAR, depth=1)
    found = []
    for href, props in _responses(_check(answer)):
        if props.find(f'{_D}resourcetype/{_C}calendar') is None:
            continue
        kinds = props.find(f'{_C}supported-calendar-component-set')
        names = {kind.get('name', '').upper() for kind in kinds or ()}
        if names and 'VEVENT' not in names:
            continue  # a task list
        rights = props.find(f'{_D}current-user-privilege-set')
        writable = rights is None or any(
            right.tag in {f'{_D}all', f'{_D}write', f'{_D}write-content', f'{_D}bind'}
            for right in rights.iter()
        )
        ref = urljoin(url, href)
        if _may_follow(url, ref):
            name = ics.plain(props.findtext(f'{_D}displayname'))[:60]
            found.append({'ref': ref, 'name': name or 'Calendar', 'writable': writable})
    if not found:
        raise AgendaError('No calendars were found at this address.')
    return found


# ----- events --------------------------------------------------------------


def fetch(account, feed, start: datetime, end: datetime, *, editable=True):
    span = f'start="{start.astimezone(UTC):%Y%m%dT%H%M%SZ}" '
    span += f'end="{end.astimezone(UTC):%Y%m%dT%H%M%SZ}"'
    body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        '<d:prop><d:getetag/><c:calendar-data/></d:prop>'
        '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
        f'<c:time-range {span}/>'
        '</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>'
    )
    answer, url = _request(account, 'REPORT', feed['ref'], body, {'Depth': '1'})
    events, resources = [], {}
    for href, props in _responses(_check(answer)):
        text = props.findtext(f'{_C}calendar-data')
        if not text or not _may_follow(url, urljoin(url, href)):
            continue
        ref = common.key(href)
        try:
            found = ics.parse(text, start, end, ics.LOCAL)
            own = icsfile.read(text) if editable else None
        except (ics.CalendarError, ValueError, KeyError, OverflowError):
            continue  # one odd event must not hide the rest
        events += [item | {'ref': ref} for item in found]
        if own:
            resources[ref] = {'url': urljoin(url, href), 'own': own}
        if len(events) >= ics.MAX_OCCURRENCES:
            break
    return events, resources


def create(account, feed, own: dict) -> None:
    uid = str(uuid.uuid4())
    url = urljoin(feed['ref'].rstrip('/') + '/', f'{escape(uid)}.ics')
    _put(account, url, icsfile.build(own, uid), {'If-None-Match': '*'})


def _put(account, url, text, condition: dict) -> None:
    headers = {'Content-Type': 'text/calendar; charset=utf-8'} | condition
    _check(_request(account, 'PUT', url, text, headers)[0])


def _get(account, resource) -> tuple[str, dict]:
    answer = _check(_request(account, 'GET', resource['url'])[0])
    tag = answer.headers.get('ETag')
    # A weak tag cannot be used to compare; a change right now is a small risk.
    condition = {'If-Match': tag} if tag and not tag.startswith('W/') else {}
    return answer.body.decode('utf-8', errors='replace'), condition


def update(account, feed, resource, changes: dict) -> None:
    text, condition = _get(account, resource)
    changed = icsfile.change(text, resource, changes)
    if changed is not None:
        _put(account, resource['url'], changed, condition)


def remove(account, feed, resource, only: str | None = None) -> None:
    text, condition = _get(account, resource)
    fresh = icsfile.read(text)
    if fresh is None or common.changes_between(resource['own'], fresh):
        raise AgendaError(common.CHANGED)
    if only:
        _put(account, resource['url'], icsfile.exclude(text, only), condition)
        return
    _check(_request(account, 'DELETE', resource['url'], headers=condition)[0])
