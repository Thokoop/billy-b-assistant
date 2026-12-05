"""Device software: the code of an extension device, delivered as one file.

The built-in device (the fish) needs none. Other hardware runs Billy with its
device software installed in ``<install root>/private/<name>`` (core.devices
loads it from there). Software updates replace the release code, never that
folder.

A package is a ``.tar.gz`` holding exactly one folder, ``<name>/``: a Python
package with an ``__init__.py`` and a ``device.json``::

    {"name": "<name>", "title": "Shown name", "version": "1.2.0",
     "core": "2.8.0"}

``core`` is the oldest Billy version the device software works with. One
device per Billy: a package for a different device than the installed one is
refused. Installing keeps the replaced version in
``<install root>/private/.previous/<name>``.

Signed packages. ``device.json`` may name an Ed25519 public key,
``"signing_key": "<base64 of the 32 raw bytes>"``; the package then holds
``<name>/signature.json``::

    {"files": {"<path in the folder>": "<sha256 hex>", ...},
     "signature": "<base64 Ed25519 signature>"}

``files`` lists every file of the folder except ``signature.json`` itself, and
the signature covers ``{"files": ...}`` as compact JSON with sorted keys
(``signing_payload``). Once installed device software names a key, a
replacement must be signed with that key, so only its maker can update it; a
new version may name another key, signed with the old one. The owner may
still replace it with another intact file after confirming (SignerMismatch),
for example when the maker lost the key; updates over the internet never can. With nothing
installed, or an installed version without a key, the uploaded file is
trusted as it is (a signed one must still be intact). Billy itself ships no
key: the trust starts with the first device software installed.

Signed device software may also name ``"updates": "https://…"``, the address
Billy asks for newer versions (billy_runtime/device_updates.py).

``"support": false`` hides the Support Development section of the web
interface while the device software is installed (``SHOW_SUPPORT`` stays as
it is in ``.env``).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import shutil
import tarfile
import uuid
from pathlib import Path

from .paths import DEVICE_NAME, devices_root, installed_devices


MANIFEST = 'device.json'
SIGNATURE = 'signature.json'
# Updates over the internet only over HTTPS; see device_updates.py.
UPDATE_URL = re.compile(r'https://[A-Za-z0-9.-]+(:\d+)?(/[A-Za-z0-9._~/-]*)?')
MAX_FILES = 5000
MAX_UNPACKED_BYTES = 256 * 1024**2
VERSION = re.compile(r'\d+\.\d+\.\d+[0-9A-Za-z.+-]*')


def _numbers(version):
    """(2, 8, 0) for "2.8.0", "v2.8.0-beta.3"; None when it has no numbers."""
    parts = re.findall(r'\d+', str(version or ''))[:3]
    return (
        tuple(int(part) for part in parts) + (0,) * (3 - len(parts)) if parts else None
    )


def _manifest(data, name=None):
    if not isinstance(data, dict):
        raise ValueError('device.json is not valid')
    found = str(data.get('name') or '')
    version = str(data.get('version') or '')
    if not DEVICE_NAME.fullmatch(found) or found.lower() == 'fish':
        raise ValueError('device.json has no valid device name')
    if name is not None and found != name:
        raise ValueError('device.json does not match the package folder')
    if not VERSION.fullmatch(version):
        raise ValueError('device.json has no valid version')
    core = str(data.get('core') or '')
    if core and _numbers(core) is None:
        raise ValueError('device.json has no valid Billy version')
    manifest = {
        'name': found,
        'title': str(data.get('title') or found.replace('_', ' ').title())[:60],
        'version': version,
        'core': core,
    }
    if data.get('signing_key'):
        if _key_bytes(data['signing_key']) is None:
            raise ValueError('device.json has no valid signing key')
        manifest['signing_key'] = str(data['signing_key'])
    if data.get('updates'):
        updates = str(data['updates'])
        if not UPDATE_URL.fullmatch(updates):
            raise ValueError('device.json has no valid update address')
        if not manifest.get('signing_key'):
            raise ValueError(
                'device.json names an update address without a signing key'
            )
        manifest['updates'] = updates
    if 'support' in data:
        if not isinstance(data['support'], bool):
            raise ValueError('device.json "support" must be true or false')
        if not data['support']:
            manifest['support'] = False
    return manifest


def _key_bytes(text):
    """The 32 raw bytes of a base64 Ed25519 public key, or None."""
    try:
        raw = base64.b64decode(str(text), validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if len(raw) == 32 else None


def signing_payload(files):
    """The bytes a package signature covers, for a {path: sha256} dict."""
    return json.dumps({'files': files}, sort_keys=True, separators=(',', ':')).encode()


def installed(root=None):
    """The installed device software ({name, title, version}), or None."""
    names = installed_devices(root)
    if not names:
        return None
    name = names[0]
    try:
        data = json.loads((devices_root(root) / name / MANIFEST).read_text())
        return _manifest(data, name)
    except (OSError, ValueError):
        # Installed by hand, without a manifest.
        return {'name': name, 'title': name.title(), 'version': '', 'core': ''}


def _members(bundle):
    """The package folder's name and members; rejects anything unsafe."""
    members = bundle.getmembers()
    if not members or len(members) > MAX_FILES:
        raise ValueError('This is not a device software file')
    tops = set()
    total = 0
    for member in members:
        parts = Path(member.name).parts
        if (
            not parts
            or member.name.startswith('/')
            or '..' in parts
            or not (member.isdir() or member.isfile())
        ):
            raise ValueError('The device software file contains unsafe entries')
        tops.add(parts[0])
        total += member.size
    if len(tops) != 1 or total > MAX_UNPACKED_BYTES:
        raise ValueError('This is not a device software file')
    return tops.pop(), members


def read(path):
    """The manifest of a package file; raises ValueError if it is not one."""
    try:
        with tarfile.open(path, 'r:gz') as bundle:
            name, members = _members(bundle)
            names = {member.name.rstrip('/') for member in members}
            if f'{name}/__init__.py' not in names or f'{name}/{MANIFEST}' not in names:
                raise ValueError('This is not a device software file')
            with bundle.extractfile(f'{name}/{MANIFEST}') as source:
                data = json.loads(source.read(64 * 1024))
    except (tarfile.TarError, OSError, EOFError, UnicodeError) as exc:
        raise ValueError('This is not a device software file') from exc
    except json.JSONDecodeError as exc:
        raise ValueError('device.json is not valid') from exc
    return _manifest(data, name)


def check(manifest, root=None, core_version=None):
    """Raise ValueError when this Billy cannot take the package."""
    other = [name for name in installed_devices(root) if name != manifest['name']]
    if other:
        raise ValueError(
            f'This Billy already has device software for {other[0]}; '
            'it can have one device at a time'
        )
    needed, running = _numbers(manifest['core']), _numbers(core_version)
    # A development checkout has no version: nothing to compare.
    if needed and running and running < needed:
        raise ValueError(
            f"{manifest['title']} {manifest['version']} needs Billy "
            f"{manifest['core']} or newer. Update Billy first"
        )


def _installed_key(name, root=None):
    """The signing key named by the installed device software, or None."""
    try:
        data = json.loads((devices_root(root) / name / MANIFEST).read_text())
        return _manifest(data, name).get('signing_key')
    except (OSError, ValueError):
        return None


def _signature(path, name):
    """(files, signature bytes) from the package's signature.json, or None.

    Raises ValueError when the package's files do not match the list.
    """
    digests = {}
    signed = None
    prefix = f'{name}/'
    with tarfile.open(path, 'r:gz') as bundle:
        _, members = _members(bundle)
        for member in members:
            if not member.isfile():
                continue
            relative = member.name[len(prefix) :]
            with bundle.extractfile(member) as source:
                if relative == SIGNATURE:
                    signed = source.read(16 * 1024**2)
                    continue
                digest = hashlib.sha256()
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
            digests[relative] = digest.hexdigest()
    if signed is None:
        return None
    try:
        data = json.loads(signed)
        files = data['files']
        signature = base64.b64decode(str(data['signature']), validate=True)
    except (ValueError, KeyError, TypeError, binascii.Error) as exc:
        raise ValueError('The device software signature is not valid') from exc
    if not isinstance(files, dict) or files != digests:
        raise ValueError('The device software file was changed after it was signed')
    return files, signature


def _verify(path, manifest, key):
    """Raise ValueError unless the package is signed intact with ``key``."""
    found = _signature(path, manifest['name'])
    if found is None:
        raise ValueError('This device software file is not signed')
    files, signature = found
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey,
        )
    except ImportError as exc:
        raise ValueError('Billy cannot check signatures without cryptography') from exc
    try:
        Ed25519PublicKey.from_public_bytes(_key_bytes(key)).verify(
            signature, signing_payload(files)
        )
    except (InvalidSignature, TypeError, ValueError) as exc:
        raise ValueError('The device software signature is not valid') from exc


class SignerMismatch(ValueError):
    """The package is intact, but not signed by the installed software's maker.

    Only the person at Billy's settings page may still install it, after
    confirming (``install(..., replace_signer=True)``); updates over the
    internet never do.
    """


def _check_own(path, manifest):
    """A package that names a key must be signed with it, and intact."""
    own = manifest.get('signing_key')
    if own:
        _verify(path, manifest, own)
    elif _signature(path, manifest['name']) is not None:
        raise ValueError('This device software file is signed but names no key')


def verify(path, manifest, root=None, *, replace_signer=False):
    """Raise ValueError when this Billy must not trust the package file.

    Installed device software with a signing key accepts only packages signed
    with that key; any other intact package raises SignerMismatch, unless
    ``replace_signer`` (the owner confirmed it, for example after the maker
    lost the key). Without an installed key, a package that names a key must
    be signed with it, and an unsigned one without a key is accepted as before.
    """
    trusted = _installed_key(manifest['name'], root)
    if trusted:
        try:
            _verify(path, manifest, trusted)
            return
        except ValueError as exc:
            mismatch = exc
        # A changed or broken file is refused outright, confirmed or not.
        _check_own(path, manifest)
        if not replace_signer:
            raise SignerMismatch(
                f"{mismatch}. Installed {manifest['title']} only takes updates "
                'signed by its maker'
            ) from mismatch
        return
    _check_own(path, manifest)


def _extract(path, destination):
    with tarfile.open(path, 'r:gz') as bundle:
        _, members = _members(bundle)
        for member in members:
            target = destination / member.name
            if not target.resolve().is_relative_to(destination.resolve()):
                raise ValueError('The device software file contains unsafe entries')
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.extractfile(member) as source, target.open('xb') as copy:
                shutil.copyfileobj(source, copy)
            target.chmod(0o755 if member.mode & 0o111 else 0o644)


def install(path, root=None, core_version=None, *, replace_signer=False):
    """Install the package file at ``path``; returns its manifest.

    The new folder is unpacked next to the old one and swapped in with
    renames, so the installed device software is never half replaced.
    ``replace_signer``: see verify(); only for a confirmed manual install.
    """
    manifest = read(path)
    check(manifest, root, core_version)
    verify(path, manifest, root, replace_signer=replace_signer)
    base = devices_root(root)
    base.mkdir(parents=True, exist_ok=True)
    staging = base / f'.incoming-{uuid.uuid4().hex}'
    staging.mkdir()
    try:
        _extract(path, staging)
        target = base / manifest['name']
        previous = base / '.previous' / manifest['name']
        if target.exists():
            previous.parent.mkdir(exist_ok=True)
            if previous.exists():
                shutil.rmtree(previous)
            target.rename(previous)
        try:
            (staging / manifest['name']).rename(target)
        except OSError:
            if previous.exists() and not target.exists():
                previous.rename(target)
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return manifest
