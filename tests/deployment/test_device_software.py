"""Installing device software from a package file."""

import io
import json
import tarfile

import pytest

from billy_runtime import device_software


def package(tmp_path, files=None, *, manifest=None, name='demo'):
    files = dict(files or {})
    if manifest is not False:
        files.setdefault(
            f'{name}/device.json',
            json.dumps(
                manifest
                or {'name': name, 'title': 'Demo', 'version': '1.2.0', 'core': '2.8.0'}
            ),
        )
    files.setdefault(f'{name}/__init__.py', 'DEVICE = None\n')
    path = tmp_path / 'demo.tar.gz'
    with tarfile.open(path, 'w:gz') as bundle:
        for member, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(member)
            info.size = len(data)
            bundle.addfile(info, io.BytesIO(data))
    return path


def test_installs_and_keeps_the_previous_version(tmp_path):
    root = tmp_path / 'root'
    first = package(tmp_path, {'demo/old.py': 'old\n'})
    assert device_software.install(first, root, '2.8.0')['version'] == '1.2.0'
    assert (root / 'private/demo/old.py').read_text() == 'old\n'

    second = package(
        tmp_path,
        {'demo/new.py': 'new\n'},
        manifest={'name': 'demo', 'version': '1.3.0'},
    )
    device_software.install(second, root, '2.8.0')
    assert (root / 'private/demo/new.py').exists()
    assert not (root / 'private/demo/old.py').exists()
    assert (root / 'private/.previous/demo/old.py').exists()
    assert device_software.installed(root) == {
        'name': 'demo',
        'title': 'Demo',
        'version': '1.3.0',
        'core': '',
    }
    # Only the installed device; no staging folders left behind.
    assert sorted(p.name for p in (root / 'private').iterdir()) == [
        '.previous',
        'demo',
    ]


@pytest.mark.parametrize(
    'files',
    [{'demo/../evil.py': 'x'}, {'/abs.py': 'x'}, {'other/x.py': 'x'}],
)
def test_unsafe_or_mixed_packages_are_refused(tmp_path, files):
    with pytest.raises(ValueError):
        device_software.install(package(tmp_path, files), tmp_path / 'root')
    assert not (tmp_path / 'root/private/demo').exists()


def test_links_are_refused(tmp_path):
    path = package(tmp_path)
    with tarfile.open(path, 'r:gz') as src:
        members = [(m, src.extractfile(m).read() if m.isfile() else None) for m in src]
    with tarfile.open(path, 'w:gz') as bundle:
        for member, data in members:
            bundle.addfile(member, io.BytesIO(data) if data is not None else None)
        link = tarfile.TarInfo('demo/link')
        link.type = tarfile.SYMTYPE
        link.linkname = '/etc/passwd'
        bundle.addfile(link)
    with pytest.raises(ValueError, match='unsafe'):
        device_software.install(path, tmp_path / 'root')


@pytest.mark.parametrize(
    'manifest, message',
    [
        (False, 'not a device software file'),
        ({'name': 'other', 'version': '1.0.0'}, 'does not match'),
        ({'name': 'demo', 'version': 'one'}, 'valid version'),
        ({'name': 'fish', 'version': '1.0.0'}, 'device name'),
    ],
)
def test_manifest_is_required_and_checked(tmp_path, manifest, message):
    name = 'fish' if manifest and manifest.get('name') == 'fish' else 'demo'
    path = package(tmp_path, manifest=manifest, name=name)
    with pytest.raises(ValueError, match=message):
        device_software.install(path, tmp_path / 'root')


def test_not_a_package_at_all(tmp_path):
    path = tmp_path / 'song.mp3'
    path.write_bytes(b'ID3 not a tar')
    with pytest.raises(ValueError, match='not a device software file'):
        device_software.read(path)


def test_needs_a_new_enough_billy(tmp_path):
    path = package(tmp_path)
    with pytest.raises(ValueError, match='needs Billy 2.8.0 or newer'):
        device_software.install(path, tmp_path / 'root', 'v2.7.4')
    # Pre-releases of that version and development checkouts are fine.
    device_software.install(path, tmp_path / 'root', 'v2.8.0-beta.3')
    device_software.install(path, tmp_path / 'root', 'unknown')


def test_one_device_per_billy(tmp_path):
    root = tmp_path / 'root'
    (root / 'private/other').mkdir(parents=True)
    (root / 'private/other/__init__.py').write_text('')
    with pytest.raises(ValueError, match='already has device software for other'):
        device_software.install(package(tmp_path), root)


def test_nothing_installed_is_the_fish(tmp_path):
    assert device_software.installed(tmp_path) is None
    (tmp_path / 'private/handmade').mkdir(parents=True)
    (tmp_path / 'private/handmade/__init__.py').write_text('')
    assert device_software.installed(tmp_path)['title'] == 'Handmade'


def device_app(root, version='v2.8.0'):
    import uuid
    from pathlib import Path
    from unittest.mock import Mock

    from conftest import definitions
    from flask import Blueprint, Flask, jsonify, request

    app = Flask('test-device-software')
    bp = Blueprint('software', __name__)
    definitions(
        'application/webconfig/app/routes/system.py',
        [
            'device_software_status',
            'install_device_software',
            '_device_update_action',
            'device_software_license',
            'device_software_check',
            'device_software_update',
        ],
        {
            'bp': bp,
            'jsonify': jsonify,
            'request': request,
            'PROJECT_ROOT': root,
            'Path': Path,
            'uuid': uuid,
            'logger': Mock(),
            'get_current_version': lambda: version,
            'DEVICE_SOFTWARE_MAX_BYTES': 64 * 1024**2,
        },
    )
    app.register_blueprint(bp)
    return app.test_client()


def test_upload_route_installs_and_reports(tmp_path):
    root = tmp_path / 'root'
    client = device_app(root)
    status = client.get('/software/device').json
    assert status['installed'] is None
    assert status['updates']['supported'] is False
    with package(tmp_path).open('rb') as file:
        data = {'file': (file, 'demo.tar.gz')}
        # Like every software change: only from Billy's own page.
        assert client.post('/software/device', data=data).status_code == 403
    with package(tmp_path).open('rb') as file:
        response = client.post(
            '/software/device',
            data={'file': (file, 'demo.tar.gz')},
            headers={'X-Billy-Update': '1'},
        )
    assert response.status_code == 200
    assert response.json['installed']['version'] == '1.2.0'
    assert client.get('/software/device').json['installed']['title'] == 'Demo'
    # The upload itself is not kept.
    assert not list((root / 'state').glob('device-software-*'))


def test_upload_route_explains_a_refusal(tmp_path):
    client = device_app(tmp_path / 'root', version='v2.7.0')
    with package(tmp_path).open('rb') as file:
        response = client.post(
            '/software/device',
            data={'file': (file, 'demo.tar.gz')},
            headers={'X-Billy-Update': '1'},
        )
    assert response.status_code == 400
    assert (
        response.json['error']
        == 'Demo 1.2.0 needs Billy 2.8.0 or newer. Update Billy first.'
    )


def signed_package(
    tmp_path, files=None, *, key, signer=None, version='1.2.0', name='demo', tamper=None
):
    """A package naming ``key``'s public key, signed by ``signer`` (or ``key``)."""
    import base64
    import hashlib

    from cryptography.hazmat.primitives import serialization

    raw = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    files = {
        f'{name}/device.json': json.dumps({
            'name': name,
            'title': 'Demo',
            'version': version,
            'core': '2.8.0',
            'signing_key': base64.b64encode(raw).decode(),
        }),
        f'{name}/__init__.py': 'DEVICE = None\n',
        **(files or {}),
    }
    digests = {
        member[len(name) + 1 :]: hashlib.sha256(content.encode()).hexdigest()
        for member, content in files.items()
    }
    signature = (signer or key).sign(device_software.signing_payload(digests))
    files[f'{name}/signature.json'] = json.dumps({
        'files': digests,
        'signature': base64.b64encode(signature).decode(),
    })
    if tamper:
        files.update(tamper)
    return package(tmp_path, files, manifest=False, name=name)


@pytest.fixture
def keys():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    return Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()


def test_signed_package_installs_and_then_needs_the_same_key(tmp_path, keys):
    mine, other = keys
    root = tmp_path / 'root'
    installed = device_software.install(signed_package(tmp_path, key=mine), root)
    assert installed['signing_key']

    # An update signed with the installed key is taken.
    update = signed_package(tmp_path, key=mine, version='1.3.0')
    assert device_software.install(update, root)['version'] == '1.3.0'

    # Someone else's signed or unsigned package is not.
    with pytest.raises(ValueError, match='only takes updates signed by its maker'):
        device_software.install(signed_package(tmp_path, key=other), root)
    with pytest.raises(ValueError, match='not signed'):
        device_software.install(package(tmp_path), root)
    assert device_software.installed(root)['version'] == '1.3.0'


def test_a_new_key_is_taken_when_the_old_one_signed_it(tmp_path, keys):
    old, new = keys
    root = tmp_path / 'root'
    device_software.install(signed_package(tmp_path, key=old), root)
    device_software.install(
        signed_package(tmp_path, key=new, signer=old, version='2.0.0'), root
    )
    # From now on the new key is the one that counts.
    device_software.install(signed_package(tmp_path, key=new, version='2.1.0'), root)
    with pytest.raises(ValueError, match='signed by its maker'):
        device_software.install(signed_package(tmp_path, key=old), root)


@pytest.mark.parametrize(
    'tamper',
    [
        {'demo/__init__.py': 'DEVICE = "evil"\n'},
        {'demo/extra.py': 'x = 1\n'},
    ],
)
def test_changed_signed_package_is_refused(tmp_path, keys, tamper):
    mine, _ = keys
    path = signed_package(tmp_path, key=mine, tamper=tamper)
    with pytest.raises(ValueError, match='changed after it was signed'):
        device_software.install(path, tmp_path / 'root')
    assert device_software.installed(tmp_path / 'root') is None


def test_package_must_be_signed_by_the_key_it_names(tmp_path, keys):
    mine, other = keys
    with pytest.raises(ValueError, match='signature is not valid'):
        device_software.install(
            signed_package(tmp_path, key=mine, signer=other), tmp_path / 'root'
        )


def test_package_naming_a_key_without_signature_is_refused(tmp_path, keys):
    import base64

    from cryptography.hazmat.primitives import serialization

    raw = (
        keys[0]
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )
    path = package(
        tmp_path,
        manifest={
            'name': 'demo',
            'version': '1.0.0',
            'signing_key': base64.b64encode(raw).decode(),
        },
    )
    with pytest.raises(ValueError, match='not signed'):
        device_software.install(path, tmp_path / 'root')


def test_invalid_signing_key_is_refused(tmp_path):
    path = package(
        tmp_path, manifest={'name': 'demo', 'version': '1.0.0', 'signing_key': 'abc'}
    )
    with pytest.raises(ValueError, match='no valid signing key'):
        device_software.install(path, tmp_path / 'root')


def test_unsigned_install_without_key_still_works_both_ways(tmp_path, keys):
    root = tmp_path / 'root'
    device_software.install(package(tmp_path), root)
    # Without an installed key, a signed package may take over.
    device_software.install(signed_package(tmp_path, key=keys[0]), root)
    assert device_software.installed(root)['signing_key']


def test_owner_may_replace_the_signer_after_confirming(tmp_path, keys):
    lost, new = keys
    root = tmp_path / 'root'
    device_software.install(signed_package(tmp_path, key=lost), root)

    # The maker lost the key and sends a package signed with a new one.
    with pytest.raises(device_software.SignerMismatch):
        device_software.install(signed_package(tmp_path, key=new), root)
    replaced = device_software.install(
        signed_package(tmp_path, key=new, version='2.0.0'), root, replace_signer=True
    )
    assert replaced['version'] == '2.0.0'
    # From then on the new key is the one that counts.
    device_software.install(signed_package(tmp_path, key=new, version='2.1.0'), root)
    with pytest.raises(device_software.SignerMismatch):
        device_software.install(signed_package(tmp_path, key=lost), root)


def test_unsigned_package_may_replace_after_confirming(tmp_path, keys):
    root = tmp_path / 'root'
    device_software.install(signed_package(tmp_path, key=keys[0]), root)
    with pytest.raises(device_software.SignerMismatch, match='not signed'):
        device_software.install(package(tmp_path), root)
    device_software.install(package(tmp_path), root, replace_signer=True)
    assert 'signing_key' not in device_software.installed(root)


@pytest.mark.parametrize('same_signer', [True, False])
def test_changed_file_is_never_offered_for_replacement(tmp_path, keys, same_signer):
    mine, other = keys
    root = tmp_path / 'root'
    device_software.install(signed_package(tmp_path, key=mine), root)
    changed = signed_package(
        tmp_path,
        key=mine if same_signer else other,
        tamper={'demo/__init__.py': 'DEVICE = "evil"\n'},
    )
    with pytest.raises(ValueError, match='changed after it was signed') as refused:
        device_software.install(changed, root, replace_signer=True)
    assert not isinstance(refused.value, device_software.SignerMismatch)
    assert device_software.installed(root)['version'] == '1.2.0'


def test_upload_route_asks_before_replacing_the_signer(tmp_path, keys):
    lost, new = keys
    root = tmp_path / 'root'
    client = device_app(root)
    device_software.install(signed_package(tmp_path, key=lost), root)

    def upload(**form):
        path = signed_package(tmp_path, key=new, version='2.0.0')
        with path.open('rb') as file:
            return client.post(
                '/software/device',
                data={'file': (file, 'demo.tar.gz'), **form},
                headers={'X-Billy-Update': '1'},
            )

    asked = upload()
    assert asked.status_code == 409
    assert asked.json['confirm'] == 'replace_signer'
    assert 'signed by its maker' in asked.json['error']
    assert device_software.installed(root)['version'] == '1.2.0'

    confirmed = upload(replace='1')
    assert confirmed.status_code == 200
    assert confirmed.json['installed']['version'] == '2.0.0'
    assert not list((root / 'state').glob('device-software-*'))


def support_config(root):
    from types import SimpleNamespace

    from conftest import definitions

    namespace = definitions(
        'application/webconfig/app/routes/system.py',
        ['_device_software_hides_support', '_config_value_for_ui'],
        {'PROJECT_ROOT': root},
    )
    settings = SimpleNamespace(SHOW_SUPPORT=True)
    return lambda: namespace._config_value_for_ui('SHOW_SUPPORT', settings)


@pytest.mark.parametrize(
    'support, shown', [(None, 'true'), (True, 'true'), (False, 'false')]
)
def test_device_software_may_hide_the_support_section(tmp_path, support, shown):
    root = tmp_path / 'root'
    show_support = support_config(root)
    assert show_support() == 'true'  # nothing installed: .env decides
    manifest = {'name': 'demo', 'version': '1.2.0'}
    if support is not None:
        manifest['support'] = support
    device_software.install(package(tmp_path, manifest=manifest), root)
    assert device_software.installed(root).get('support', True) is (
        support is not False
    )
    assert show_support() == shown


def test_support_field_must_be_true_or_false(tmp_path):
    path = package(
        tmp_path, manifest={'name': 'demo', 'version': '1.2.0', 'support': 'no'}
    )
    with pytest.raises(ValueError, match='"support" must be true or false'):
        device_software.install(path, tmp_path / 'root')
