"""Device software updates over the internet, against a fake update server."""

import base64
import hashlib
import io
import json
import tarfile
import urllib.error

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from billy_runtime import device_software, device_updates


ADDRESS = 'https://updates.example.test/billy/api.php'
KEY = 'TFT-ABCD-EFGH-JKLM'


def build(key, version, *, updates=ADDRESS, extra=None):
    """A signed package for the device "demo"; returns its bytes."""
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    manifest = {
        'name': 'demo',
        'title': 'Demo',
        'version': version,
        'core': '2.8.0',
        'signing_key': base64.b64encode(public).decode(),
    }
    if updates:
        manifest['updates'] = updates
    files = {
        'device.json': json.dumps(manifest),
        '__init__.py': f'VERSION = {version!r}\n',
        **(extra or {}),
    }
    digests = {
        path: hashlib.sha256(content.encode()).hexdigest()
        for path, content in files.items()
    }
    signature = key.sign(device_software.signing_payload(digests))
    files['signature.json'] = json.dumps({
        'files': digests,
        'signature': base64.b64encode(signature).decode(),
    })
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w:gz') as bundle:
        for path, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(f'demo/{path}')
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
    return output.getvalue()


class Server:
    """Answers like the update server; records what Billy sent."""

    def __init__(self):
        self.packages = {}
        self.requests = []
        self.licenses = {KEY: None}
        self.tamper = None
        self.usage = None

    def publish(self, version, data):
        self.packages[version] = data

    def latest(self):
        if not self.packages:
            return None
        version = max(self.packages, key=lambda v: tuple(map(int, v.split('.'))))
        data = self.packages[version]
        return version, data

    def urlopen(self, request, timeout=None):
        assert request.full_url == ADDRESS
        assert timeout
        payload = json.loads(request.data)
        self.requests.append(payload)
        if payload['key'] not in self.licenses:
            raise self.error(403, 'This license key is not valid')
        bound = self.licenses[payload['key']]
        if bound and bound != payload['id']:
            raise self.error(403, 'This license key is in use on another Billy')
        self.licenses[payload['key']] = payload['id']
        latest = self.latest()
        if payload['action'] == 'check':
            update = None
            if latest:
                version, data = latest
                update = {
                    'version': version,
                    'core': '2.8.0',
                    'size': len(data),
                    'sha256': hashlib.sha256(data).hexdigest(),
                }
            answer = {'update': update}
            if self.usage is not None:
                answer['license'] = self.usage
            return io.BytesIO(json.dumps(answer).encode())
        data = self.packages[payload['version']]
        return io.BytesIO(self.tamper(data) if self.tamper else data)

    @staticmethod
    def error(code, message):
        return urllib.error.HTTPError(
            ADDRESS,
            code,
            message,
            {},
            io.BytesIO(json.dumps({'error': message}).encode()),
        )


@pytest.fixture
def server(monkeypatch):
    fake = Server()
    monkeypatch.setattr(device_updates.urllib.request, 'urlopen', fake.urlopen)
    monkeypatch.setattr(device_updates, '_serial', lambda: '10000000abcdef01')
    return fake


@pytest.fixture
def maker():
    return Ed25519PrivateKey.generate()


@pytest.fixture
def root(tmp_path, maker):
    """A Billy with signed device software 1.0.0 that names the update address."""
    root = tmp_path / 'root'
    package = tmp_path / 'first.tar.gz'
    package.write_bytes(build(maker, '1.0.0'))
    device_software.install(package, root, '2.9.0')
    return root


def test_nothing_happens_without_address_or_key(tmp_path, server, maker):
    root = tmp_path / 'root'
    assert device_updates.status(root)['supported'] is False
    package = tmp_path / 'plain.tar.gz'
    package.write_bytes(build(maker, '1.0.0', updates=None))
    device_software.install(package, root, '2.9.0')
    assert device_updates.status(root)['supported'] is False
    assert device_updates.due(root) is False
    assert device_updates.run_scheduled(root, '2.9.0') is None
    assert server.requests == []


def test_check_and_install_an_update(root, server, maker):
    assert device_updates.status(root)['supported'] is True
    with pytest.raises(device_updates.UpdateError, match='license key'):
        device_updates.check(root, '2.9.0')
    device_updates.set_license(root, ' tft-abcd-efgh-jklm ')
    assert device_updates.status(root)['license'] == 'TFT-ABCD-…-JKLM'

    assert device_updates.check(root, '2.9.0') is None
    server.publish('1.1.0', build(maker, '1.1.0'))
    update = device_updates.check(root, '2.9.0')
    assert update['version'] == '1.1.0'
    sent = server.requests[-1]
    assert sent['device'] == 'demo' and sent['version'] == '1.0.0'
    assert sent['key'] == KEY and sent['core'] == '2.9.0'
    # The serial number itself never leaves the Billy.
    assert '10000000abcdef01' not in json.dumps(sent)
    assert len(sent['id']) == 64

    installed = device_updates.install(root, '2.9.0')
    assert installed['version'] == '1.1.0'
    assert device_software.installed(root)['version'] == '1.1.0'
    assert device_updates.status(root)['update'] is None
    assert not list((root / 'state').glob('device-software-*.tar.gz'))


def test_update_signed_by_someone_else_is_refused(root, server):
    device_updates.set_license(root, KEY)
    server.publish('1.1.0', build(Ed25519PrivateKey.generate(), '1.1.0'))
    with pytest.raises(device_updates.UpdateError, match='signed by its maker'):
        device_updates.install(root, '2.9.0')
    assert device_software.installed(root)['version'] == '1.0.0'
    assert 'signed by its maker' in device_updates.status(root)['error']


def test_changed_download_is_refused(root, server, maker):
    device_updates.set_license(root, KEY)
    server.publish('1.1.0', build(maker, '1.1.0'))
    server.tamper = lambda data: data[:-1] + bytes([data[-1] ^ 1])
    with pytest.raises(device_updates.UpdateError, match='incomplete'):
        device_updates.install(root, '2.9.0')
    server.tamper = lambda data: data + b'x'
    with pytest.raises(device_updates.UpdateError, match='larger than announced'):
        device_updates.install(root, '2.9.0')
    assert device_software.installed(root)['version'] == '1.0.0'


def test_server_errors_reach_the_page(root, server, maker):
    device_updates.set_license(root, 'TFT-WRONG-KEY1')
    with pytest.raises(device_updates.UpdateError, match='not valid'):
        device_updates.check(root, '2.9.0')
    assert device_updates.status(root)['error'] == 'This license key is not valid'

    # A key already used by another Billy.
    server.licenses[KEY] = 'f' * 64
    device_updates.set_license(root, KEY)
    assert device_updates.status(root)['error'] is None
    with pytest.raises(device_updates.UpdateError, match='another Billy'):
        device_updates.check(root, '2.9.0')


def test_unreachable_server(root, monkeypatch):
    def down(request, timeout=None):
        raise urllib.error.URLError('no route')

    monkeypatch.setattr(device_updates.urllib.request, 'urlopen', down)
    device_updates.set_license(root, KEY)
    with pytest.raises(device_updates.UpdateError, match='Could not reach'):
        device_updates.check(root, '2.9.0')


@pytest.mark.parametrize('key', ['abc', 'TFT ABCD!', '-ABCDEFGH'])
def test_invalid_license_keys(root, key):
    with pytest.raises(device_updates.UpdateError, match='not a valid license'):
        device_updates.set_license(root, key)


def test_scheduled_checks_once_a_day_and_never_install(root, server, maker):
    device_updates.set_license(root, KEY)
    server.publish('1.1.0', build(maker, '1.1.0'))

    found = device_updates.run_scheduled(root, '2.9.0', now=1000.0)
    assert found['version'] == '1.1.0'
    assert device_updates.status(root)['update']['version'] == '1.1.0'
    checks = len(server.requests)
    # Not due again within a day, also not at night.
    for later in (2000.0, 1000.0 + device_updates.CHECK_INTERVAL_SECONDS - 1):
        assert device_updates.run_scheduled(root, '2.9.0', now=later) is None
    assert len(server.requests) == checks
    # A day later: checked again, and still only offered, never downloaded.
    device_updates.run_scheduled(
        root, '2.9.0', now=1000.0 + device_updates.CHECK_INTERVAL_SECONDS
    )
    assert len(server.requests) == checks + 1
    assert all(request['action'] == 'check' for request in server.requests)
    assert device_software.installed(root)['version'] == '1.0.0'
    assert 'automatic' not in device_updates.status(root)


def test_scheduled_round_keeps_errors_quiet(root, monkeypatch):
    def down(request, timeout=None):
        raise urllib.error.URLError('no route')

    monkeypatch.setattr(device_updates.urllib.request, 'urlopen', down)
    device_updates.set_license(root, KEY)
    assert device_updates.run_scheduled(root, '2.9.0') is None
    assert 'Could not reach' in device_updates.status(root)['error']


def test_update_address_needs_a_signing_key(tmp_path):
    with pytest.raises(ValueError, match='without a signing key'):
        device_software._manifest({
            'name': 'demo',
            'version': '1.0.0',
            'updates': ADDRESS,
        })
    with pytest.raises(ValueError, match='no valid update address'):
        device_software._manifest({
            'name': 'demo',
            'version': '1.0.0',
            'signing_key': base64.b64encode(b'x' * 32).decode(),
            'updates': 'http://insecure.example/api.php',
        })


def test_settings_routes(root, server, maker):
    from test_device_software import device_app

    client = device_app(root, version='v2.9.0')
    status = client.get('/software/device').json['updates']
    assert status['supported'] is True and status['license'] == ''

    # Only from Billy's own page.
    assert client.post('/software/device/license', json={'key': KEY}).status_code == 403
    headers = {'X-Billy-Update': '1'}
    bad = client.post('/software/device/license', json={'key': '!'}, headers=headers)
    assert bad.status_code == 400 and 'not a valid license' in bad.json['error']
    saved = client.post('/software/device/license', json={'key': KEY}, headers=headers)
    assert saved.json['updates']['license'] == 'TFT-ABCD-…-JKLM'
    # The key itself is never sent back to the page.
    assert KEY not in json.dumps(client.get('/software/device').json)

    server.publish('1.1.0', build(maker, '1.1.0'))
    checked = client.post('/software/device/check', headers=headers)
    assert checked.status_code == 200
    assert checked.json['updates']['update']['version'] == '1.1.0'

    updated = client.post('/software/device/update', headers=headers)
    assert updated.status_code == 200
    assert updated.json['installed']['version'] == '1.1.0'
    again = client.post('/software/device/update', headers=headers)
    assert again.status_code == 400 and 'up to date' in again.json['error']


def test_updates_over_the_internet_never_replace_the_signer(root, server):
    device_updates.set_license(root, KEY)
    server.publish('1.1.0', build(Ed25519PrivateKey.generate(), '1.1.0'))
    # Offered, but refused on install: no confirmation path over the internet.
    assert device_updates.run_scheduled(root, '2.9.0')['version'] == '1.1.0'
    with pytest.raises(device_updates.UpdateError, match='signed by its maker'):
        device_updates.install(root, '2.9.0')
    assert device_software.installed(root)['version'] == '1.0.0'


def test_a_license_key_stops_installs_from_a_file(root, maker, tmp_path):
    from test_device_software import device_app

    client = device_app(root, version='v2.9.0')
    headers = {'X-Billy-Update': '1'}
    package = tmp_path / 'next.tar.gz'
    package.write_bytes(build(maker, '1.1.0'))

    def upload():
        with package.open('rb') as file:
            return client.post(
                '/software/device',
                data={'file': (file, 'next.tar.gz')},
                headers=headers,
            )

    assert client.get('/software/device').json['updates']['file_install'] is True
    client.post('/software/device/license', json={'key': KEY}, headers=headers)
    assert device_updates.blocks_file_installs(root)
    assert client.get('/software/device').json['updates']['file_install'] is False
    refused = upload()
    assert refused.status_code == 403
    assert 'Remove the license key' in refused.json['error']
    assert device_software.installed(root)['version'] == '1.0.0'
    # Removing the key (saving it empty) allows a file again.
    client.post('/software/device/license', json={'key': ''}, headers=headers)
    assert upload().json['installed']['version'] == '1.1.0'


def test_a_key_without_online_updates_does_not_stop_files(tmp_path, maker):
    root = tmp_path / 'root'
    package = tmp_path / 'plain.tar.gz'
    package.write_bytes(build(maker, '1.0.0', updates=None))
    device_software.install(package, root, '2.9.0')
    device_updates.save_state(root, license_key=KEY)
    assert not device_updates.blocks_file_installs(root)
    assert device_updates.status(root)['file_install'] is True


def test_license_hint_shows_both_ends_never_the_key():
    assert device_updates.license_hint('TFT-ABCD-EFGH-JKLM-WXYZ') == 'TFT-ABCD-…-WXYZ'
    assert device_updates.license_hint('ABCDEFGHJKLM') == 'ABCD…JKLM'
    assert device_updates.license_hint('ABCDEFGH') == '…EFGH'
    assert device_updates.license_hint('') == ''


def test_devices_using_the_key_come_with_a_check(root, server):
    device_updates.set_license(root, KEY)
    # An older update server sends no usage: nothing shown.
    device_updates.check(root, '2.9.0')
    assert device_updates.status(root)['devices'] is None
    server.usage = {'devices': 1, 'max_devices': 3}
    device_updates.check(root, '2.9.0')
    assert device_updates.status(root)['devices'] == {'devices': 1, 'max_devices': 3}
    # Nonsense is ignored; a new key forgets the old key's usage.
    server.usage = {'devices': 'x', 'max_devices': 0}
    device_updates.check(root, '2.9.0')
    assert device_updates.status(root)['devices'] is None
    server.usage = {'devices': 2, 'max_devices': 2}
    device_updates.check(root, '2.9.0')
    device_updates.set_license(root, KEY)
    assert device_updates.status(root)['devices'] is None
