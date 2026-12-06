"""Updates of device software over the internet.

Signed device software (device_software.py) may name an update address in its
``device.json`` (``"updates": "https://…"``). Billy then asks that address for
newer versions with the license key entered under Settings → Software, and
installs them through ``device_software.install``, which accepts only packages
signed with the installed key. The server is the device maker's; Billy itself
contacts nobody unless installed device software names an address and a
license key is entered.

Protocol: a POST of JSON to the address.

    {"action": "check", "device": "<name>", "version": "<installed>",
     "core": "<Billy version>", "id": "<device id>", "key": "<license key>"}
    → {"update": {"version", "core", "size", "sha256"}} or {"update": null},
      optionally with "license": {"devices": <in use>, "max_devices": <allowed>}

    the same with "action": "download" and "version": "<wanted version>"
    → the package file

Errors answer with a 4xx/5xx status and ``{"error": "<message for people>"}``.
``id`` is a hash of the Pi's serial number: the server can tie a license to
one Billy without learning the serial itself.

While a license key is saved for device software with an update address,
Settings → Software offers no Install from file and the upload is refused
(``blocks_file_installs``); removing the key (saving it empty) allows it again.

State (license key, last check, the update found) lives in
``<install root>/state/device-software/updates.json``, apart from ``.env`` so a
settings save never touches it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from . import device_software
from .paths import INSTALL_ROOT
from .storage import atomic_write, transaction


STATE = Path('state') / 'device-software' / 'updates.json'
LICENSE = re.compile(r'[A-Z0-9][A-Z0-9-]{6,62}[A-Z0-9]')
TIMEOUT_SECONDS = 20
CHECK_INTERVAL_SECONDS = 24 * 3600  # one small request a day per Billy
MAX_BYTES = 64 * 1024**2
SERIAL_SOURCES = (
    '/proc/device-tree/serial-number',
    '/sys/firmware/devicetree/base/serial-number',
)


class UpdateError(ValueError):
    """An update could not be checked or installed; the message is for people."""


def _state_path(root):
    return Path(root or INSTALL_ROOT) / STATE


def load_state(root=None):
    try:
        data = json.loads(_state_path(root).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(root=None, **changes):
    path = _state_path(root)
    with transaction(path):
        data = load_state(root)
        data.update(changes)
        atomic_write(path, json.dumps(data, indent=2, sort_keys=True) + '\n')
        return data


def _serial():
    for source in SERIAL_SOURCES:
        with contextlib.suppress(OSError):
            text = Path(source).read_bytes().strip(b'\0\n ').decode('ascii', 'ignore')
            if text.strip('0'):
                return text
    with contextlib.suppress(OSError):
        for line in Path('/proc/cpuinfo').read_text().splitlines():
            if line.lower().startswith('serial'):
                text = line.split(':', 1)[-1].strip()
                if text.strip('0'):
                    return text
    with contextlib.suppress(OSError):
        text = Path('/etc/machine-id').read_text().strip()
        if text:
            return 'machine-id:' + text
    return None


def device_id(root=None):
    """A stable id for this Billy that does not reveal its serial number."""
    serial = _serial()
    if serial is None:
        serial = load_state(root).get('fallback_id')
        if not serial:
            serial = uuid.uuid4().hex
            save_state(root, fallback_id=serial)
    return hashlib.sha256(f'billy-device:{serial}'.encode()).hexdigest()


def normalize_license(key):
    """The license key in its stored form; '' removes it. Raises UpdateError."""
    key = re.sub(r'\s+', '', str(key or '')).upper()
    if key and not LICENSE.fullmatch(key):
        raise UpdateError('This is not a valid license key')
    return key


def _source(root):
    """(manifest, update address) of the installed device software, or (manifest, None)."""
    installed = device_software.installed(root)
    if not installed:
        return None, None
    try:
        manifest_path = device_software.devices_root(root) / installed['name']
        data = json.loads((manifest_path / device_software.MANIFEST).read_text())
        manifest = device_software._manifest(data, installed['name'])
    except (OSError, ValueError):
        return installed, None
    return manifest, manifest.get('updates')


def license_hint(key):
    """The key as the page shows it: first and last group (TFT-ABCD-…-WXYZ)."""
    if not key:
        return ''
    parts = key.split('-')
    if len(parts) >= 3:
        return f'{parts[0]}-{parts[1]}-…-{parts[-1]}'
    return f'{key[:4]}…{key[-4:]}' if len(key) > 8 else f'…{key[-4:]}'


def _license_usage(data):
    """{"devices", "max_devices"} from a check answer, or None."""
    usage = data.get('license') if isinstance(data, dict) else None
    if not isinstance(usage, dict):
        return None
    try:
        devices, allowed = int(usage['devices']), int(usage['max_devices'])
    except (KeyError, TypeError, ValueError):
        return None
    if not (0 <= devices <= 1000 and 1 <= allowed <= 1000):
        return None
    return {'devices': devices, 'max_devices': allowed}


def status(root=None):
    """What the settings page shows about updates over the internet."""
    manifest, address = _source(root)
    state = load_state(root)
    key = state.get('license_key') or ''
    return {
        'supported': bool(address),
        'license': license_hint(key),
        'devices': state.get('license_devices') if address and key else None,
        'checked_at': state.get('checked_at'),
        'update': state.get('update') if address else None,
        'error': state.get('error') if address else None,
        'installed_at': state.get('installed_at'),
        'file_install': not (address and key),
    }


def blocks_file_installs(root=None):
    """True while the device software updates online with a saved license key.

    It then comes only from its update server; a file (a copy of someone
    else's, say) is refused until the owner removes the key.
    """
    _, address = _source(root)
    return bool(address and load_state(root).get('license_key'))


def set_license(root, key):
    key = normalize_license(key)
    # A new key invalidates what the old one was told.
    save_state(
        root,
        license_key=key,
        update=None,
        error=None,
        checked_at=None,
        license_devices=None,
    )
    return status(root)


def _request(address, payload, core_version):
    request = urllib.request.Request(
        address,
        data=json.dumps(payload).encode(),
        headers={
            'Content-Type': 'application/json',
            'Accept': 'application/json, application/gzip',
            'User-Agent': f'Billy/{core_version or "dev"}',
        },
        method='POST',
    )
    try:
        return urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS)
    except urllib.error.HTTPError as exc:
        message = None
        with contextlib.suppress(Exception):
            message = json.loads(exc.read(64 * 1024)).get('error')
        raise UpdateError(
            str(message)[:300] if message else f'The update server answered {exc.code}'
        ) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise UpdateError('Could not reach the update server') from exc


def _payload(root, action, manifest, core_version, key, version=None):
    return {
        'action': action,
        'device': manifest['name'],
        'version': version or manifest['version'],
        'installed': manifest['version'],
        'core': core_version or '',
        'id': device_id(root),
        'key': key,
    }


def _context(root):
    manifest, address = _source(root)
    if not address:
        raise UpdateError('The installed device software has no online updates')
    key = load_state(root).get('license_key')
    if not key:
        raise UpdateError('Enter the license key first')
    return manifest, address, key


def _valid_update(data):
    update = data.get('update') if isinstance(data, dict) else None
    if update is None:
        return None
    try:
        version = str(update['version'])
        size = int(update['size'])
        digest = str(update['sha256']).lower()
    except (KeyError, TypeError, ValueError) as exc:
        raise UpdateError('The update server sent an unreadable answer') from exc
    if (
        not device_software.VERSION.fullmatch(version)
        or not 0 < size <= MAX_BYTES
        or not re.fullmatch(r'[0-9a-f]{64}', digest)
    ):
        raise UpdateError('The update server sent an unreadable answer')
    return {
        'version': version,
        'core': str(update.get('core') or ''),
        'size': size,
        'sha256': digest,
        'notes': str(update.get('notes') or '')[:2000],
    }


def check(root=None, core_version=None, *, now=None):
    """Ask the server for a newer version; returns it (a dict) or None.

    The result, or the error, is kept for the settings page.
    """
    now = time.time() if now is None else now
    try:
        manifest, address, key = _context(root)
        with _request(
            address, _payload(root, 'check', manifest, core_version, key), core_version
        ) as response:
            try:
                data = json.loads(response.read(256 * 1024))
            except ValueError as exc:
                raise UpdateError(
                    'The update server sent an unreadable answer'
                ) from exc
        update = _valid_update(data)
        if update and update['version'] == manifest['version']:
            update = None
    except UpdateError as exc:
        save_state(root, checked_at=now, error=str(exc))
        raise
    save_state(
        root,
        checked_at=now,
        update=update,
        error=None,
        license_devices=_license_usage(data),
    )
    return update


def install(root=None, core_version=None, *, now=None):
    """Download and install the newer version; returns its manifest.

    Raises UpdateError when there is none or it cannot be installed. Billy
    must be restarted afterwards, as after an install from a file.
    """
    root = Path(root or INSTALL_ROOT)
    update = check(root, core_version, now=now)
    if not update:
        raise UpdateError('The device software is up to date')
    manifest, address, key = _context(root)
    incoming = root / 'state' / f'device-software-{uuid.uuid4().hex}.tar.gz'
    try:
        incoming.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        payload = _payload(
            root, 'download', manifest, core_version, key, update['version']
        )
        with (
            _request(address, payload, core_version) as response,
            incoming.open('xb') as target,
        ):
            while chunk := response.read(1024 * 1024):
                size += len(chunk)
                if size > update['size']:
                    raise UpdateError('The downloaded file is larger than announced')
                digest.update(chunk)
                target.write(chunk)
        if size != update['size'] or digest.hexdigest() != update['sha256']:
            raise UpdateError('The download was incomplete; try again')
        try:
            installed = device_software.install(incoming, root, core_version)
        except ValueError as exc:
            raise UpdateError(str(exc)) from exc
    except UpdateError as exc:
        save_state(root, error=str(exc))
        raise
    finally:
        incoming.unlink(missing_ok=True)
    save_state(
        root,
        update=None,
        error=None,
        installed_at=time.time() if now is None else now,
    )
    return installed


def due(root=None, *, now=None):
    """True when a background check is due (online updates and a key)."""
    now = time.time() if now is None else now
    _, address = _source(root)
    state = load_state(root)
    if not address or not state.get('license_key'):
        return False
    checked = state.get('checked_at')
    # Never checked, or the clock went back (a Pi without time yet): due.
    return checked is None or not 0 <= now - checked < CHECK_INTERVAL_SECONDS


def run_scheduled(root=None, core_version=None, *, now=None):
    """One background round: check when due, so the page can offer the update.

    Never installs: as with Billy's own updates, the owner clicks Install
    update. Returns the update found by this round, or None. Errors are kept
    in the state, not raised.
    """
    now = time.time() if now is None else now
    if not due(root, now=now):
        return None
    try:
        return check(root, core_version, now=now)
    except UpdateError:
        return None
