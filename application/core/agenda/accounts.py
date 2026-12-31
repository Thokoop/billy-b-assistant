"""Sign-in details of calendar services, in a private file.

They are never logged and never go back to the web page.
"""

from __future__ import annotations

import json
from pathlib import Path

from billy_runtime.storage import atomic_write, transaction

from . import feeds
from .store import AgendaError


def _path(directory: Path | None = None) -> Path:
    return (directory or feeds.DIRECTORY) / 'accounts.json'


def load(directory: Path | None = None) -> dict[str, dict]:
    try:
        data = json.loads(_path(directory).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    accounts = data.get('accounts') if isinstance(data, dict) else None
    return accounts if isinstance(accounts, dict) else {}


def get(account_id: str, directory: Path | None = None) -> dict:
    try:
        return load(directory)[account_id]
    except KeyError:
        raise AgendaError('Link this calendar again.') from None


def _save(accounts: dict, directory: Path | None) -> None:
    atomic_write(
        _path(directory), json.dumps({'version': 1, 'accounts': accounts}, indent=2)
    )


def add(account: dict, directory: Path | None = None) -> None:
    with transaction(_path(directory)):
        _save(load(directory) | {account['id']: account}, directory)


def remember(account: dict, directory: Path | None = None) -> None:
    """Keep a renewed token, unless the account was removed (or not linked yet)."""
    with transaction(_path(directory)):
        accounts = load(directory)
        if account['id'] in accounts:
            accounts[account['id']] = account
            _save(accounts, directory)


def forget_unused(directory: Path | None = None) -> None:
    """Remove the details of accounts without any linked calendar."""
    with transaction(_path(directory)):
        accounts = load(directory)
        used = {feed.get('account') for feed in feeds.load(directory)}
        if accounts.keys() - used:
            _save({k: v for k, v in accounts.items() if k in used}, directory)
