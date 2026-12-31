"""Signing in with Google or Microsoft, on a device without a browser.

Microsoft: the user types a short code on Microsoft's page and Billy asks
until that is done. Google does not allow that for calendars: there the user
signs in in their own browser, which ends at an address on their own computer
(where nothing answers), and pastes that address back into Billy.

Both need a client ID, which says which program asks. BUILT_IN is for those of
Billy itself; without them the user enters their own.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from . import accounts
from .services import common
from .store import AgendaError


BUILT_IN = {'google': {}, 'microsoft': {}}  # {'client_id': …, 'client_secret': …}
REDIRECT = 'http://127.0.0.1:8765'
GOOGLE_SIGN_IN = 'https://accounts.google.com/o/oauth2/v2/auth'
MICROSOFT = 'https://login.microsoftonline.com/common/oauth2/v2.0/'
TOKEN_URLS = {
    'google': 'https://oauth2.googleapis.com/token',
    'microsoft': f'{MICROSOFT}token',
}
SCOPES = {
    'google': (
        'https://www.googleapis.com/auth/calendar.events '
        'https://www.googleapis.com/auth/calendar.calendarlist.readonly'
    ),
    'microsoft': 'offline_access Calendars.ReadWrite',
}
_tokens: dict[str, tuple[float, str]] = {}  # account id -> (valid until, token)
_lock = threading.Lock()


def client(service: str, fields: dict) -> dict:
    """The client ID to sign in with: Billy's own, or the one that was entered."""
    if BUILT_IN[service]:
        return dict(BUILT_IN[service])
    found = {'client_id': str(fields.get('client_id') or '').strip()}
    if service == 'google':
        found['client_secret'] = str(fields.get('client_secret') or '').strip()
    if not all(found.values()) or any(len(v) > 300 for v in found.values()):
        raise AgendaError('Enter the client ID of your own app registration.')
    return found


def _post(url: str, data: dict) -> tuple[int, dict]:
    answer = common.send('POST', url, data=data)
    body = answer.json()
    return answer.status, body if isinstance(body, dict) else {}


def _client_fields(account: dict) -> dict:
    return {k: account[k] for k in ('client_id', 'client_secret') if account.get(k)}


# ----- signing in ----------------------------------------------------------


def start_google(account: dict) -> dict:
    """What the page shows; the secrets stay in ``account``."""
    account['verifier'] = secrets.token_urlsafe(64)
    account['state'] = secrets.token_urlsafe(24)
    digest = hashlib.sha256(account['verifier'].encode()).digest()
    query = {
        'client_id': account['client_id'],
        'redirect_uri': REDIRECT,
        'response_type': 'code',
        'scope': SCOPES['google'],
        'code_challenge': base64.urlsafe_b64encode(digest).rstrip(b'=').decode(),
        'code_challenge_method': 'S256',
        'state': account['state'],
        'access_type': 'offline',
        'prompt': 'consent',  # else there is no refresh token the second time
    }
    return {'url': f'{GOOGLE_SIGN_IN}?{urlencode(query)}'}


def finish_google(account: dict, pasted: str) -> bool:
    try:
        answer = parse_qs(urlsplit(str(pasted or '').strip()).query)
    except ValueError:
        answer = {}
    if 'error' in answer:
        raise AgendaError('Google did not give access. Try again.')
    code = answer.get('code', [''])[0]
    state = answer.get('state', [''])[0]
    if not code or not secrets.compare_digest(
        state.encode(), account['state'].encode()
    ):
        raise AgendaError(
            f'Paste the whole address of the last page; it starts with {REDIRECT}.'
        )
    status, body = _post(
        TOKEN_URLS['google'],
        {
            **_client_fields(account),
            'grant_type': 'authorization_code',
            'code': code,
            'code_verifier': account['verifier'],
            'redirect_uri': REDIRECT,
        },
    )
    if status != 200 or not body.get('refresh_token'):
        raise AgendaError('Google did not accept the sign-in. Start again.')
    granted = set(str(body.get('scope') or SCOPES['google']).split())
    if not set(SCOPES['google'].split()) <= granted:
        raise AgendaError('Give access to both calendar items on Google’s page.')
    _signed_in(account, body)
    return True


def start_microsoft(account: dict) -> dict:
    status, body = _post(
        f'{MICROSOFT}devicecode',
        {'client_id': account['client_id'], 'scope': SCOPES['microsoft']},
    )
    url = str(body.get('verification_uri') or '')
    if status != 200 or not body.get('device_code') or not url.startswith('https://'):
        raise AgendaError('Microsoft does not know this client ID.')
    account['device_code'] = body['device_code']
    return {
        'url': url,
        'code': str(body.get('user_code') or ''),
        'interval': max(5, int(body.get('interval') or 5)),
    }


def finish_microsoft(account: dict) -> bool:
    """Has the user signed in? Asked again and again until it is True."""
    status, body = _post(
        TOKEN_URLS['microsoft'],
        {
            'grant_type': 'urn:ietf:params:oauth:grant-type:device_code',
            'client_id': account['client_id'],
            'device_code': account['device_code'],
        },
    )
    if status == 200 and body.get('refresh_token'):
        _signed_in(account, body)
        return True
    if body.get('error') in {'authorization_pending', 'slow_down'}:
        return False
    if body.get('error') == 'authorization_declined':
        raise AgendaError('Microsoft did not give access. Try again.')
    if body.get('error') == 'expired_token':
        raise AgendaError('The code is no longer valid. Start again.')
    raise AgendaError('Microsoft did not accept the sign-in. Start again.')


def _signed_in(account: dict, body: dict) -> None:
    for name in ('verifier', 'state', 'device_code'):
        account.pop(name, None)
    _keep(account, body)


# ----- tokens --------------------------------------------------------------


def _keep(account: dict, body: dict) -> str:
    seconds = float(body.get('expires_in') or 3600)
    token = str(body.get('access_token') or '')
    _tokens[account['id']] = (time.time() + seconds - 120, token)
    renewed = body.get('refresh_token')
    if renewed and renewed != account.get('refresh_token'):
        account['refresh_token'] = renewed
        accounts.remember(account)
    return token


def token(account: dict, *, renew=False) -> str:
    with _lock:
        until, known = _tokens.get(account['id'], (0, ''))
        if known and time.time() < until and not renew:
            return known
        status, body = _post(
            TOKEN_URLS[account['service']],
            {
                **_client_fields(account),
                'grant_type': 'refresh_token',
                'refresh_token': account['refresh_token'],
            },
        )
        if status == 200 and body.get('access_token'):
            return _keep(account, body)
    if status in {400, 401}:
        raise AgendaError('The sign-in is no longer valid. Link this calendar again.')
    raise AgendaError(f'Signing in failed with error {status}.')


def call(account: dict, method: str, url: str, *, body=None, headers=None):
    """A request to the calendar service: its JSON answer, {} when empty."""
    for renew in (False, True):
        answer = common.send(
            method,
            url,
            json=body,
            headers={'Authorization': f'Bearer {token(account, renew=renew)}'}
            | (headers or {}),
        )
        if answer.status != 401:
            break
    if answer.status in {200, 201, 202, 204}:
        return answer.json() if answer.body else {}
    if answer.status == 401:
        raise AgendaError('The sign-in is no longer valid. Link this calendar again.')
    if answer.status == 403:
        raise AgendaError(
            'The calendar service refused this. Is the calendar API on for this app?'
        )
    if answer.status in {404, 410}:
        raise AgendaError('It is not in the calendar (any more).')
    if answer.status == 412:
        raise AgendaError(common.CHANGED)
    raise AgendaError(f'The calendar service answered with error {answer.status}.')
