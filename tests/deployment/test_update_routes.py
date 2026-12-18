import json
from unittest.mock import Mock

import pytest
from conftest import definitions
from flask import Blueprint, Flask, jsonify, request

from billy_runtime import updates
from billy_runtime.recovery import Recovery
from billy_runtime.recovery_ui import create_recovery_app
from billy_runtime.release_policy import newest_release, release_version


def normal_app(root):
    app = Flask('test-update-routes')
    bp = Blueprint('software', __name__)
    functions = definitions(
        'application/webconfig/app/routes/system.py',
        [
            '_software_action',
            'software_status',
            'perform_update',
            'simulate_update',
            'software_rollback',
            'repair_system_packages',
        ],
        {
            'bp': bp,
            'jsonify': jsonify,
            'request': request,
            'PROJECT_ROOT': root,
            'Recovery': Recovery,
            'load_versions': lambda: {'version': {'latest': 'v2.0.0'}},
            'get_current_version': lambda: 'v1.0.0',
            'available_version': lambda current, stored: stored,
        },
    )
    app.register_blueprint(bp)
    return app


def test_update_mutations_require_browser_header_and_return_immediately(
    tmp_path, monkeypatch
):
    queue = Mock(return_value={'job': {'id': 'abc', 'state': 'queued'}})
    monkeypatch.setattr(updates, 'queue', queue)
    client = normal_app(tmp_path).test_client()
    for url in (
        '/update',
        '/update-simulate',
        '/software/rollback',
        '/software/packages',
    ):
        assert client.post(url).status_code == 403
    queue.assert_not_called()
    response = client.post('/update', headers={'X-Billy-Update': '1'})
    assert response.status_code == 202
    queue.assert_called_once_with('update', 'v2.0.0', root=tmp_path)
    assert 'Set-Cookie' not in response.headers


def test_fresh_browser_can_use_rescue_after_ui_update_without_access_cookie(
    tmp_path, monkeypatch
):
    (tmp_path / '.env').write_text('FLASK_PORT=8080\n')
    queue = Mock(return_value={'job': {'id': 'abc', 'state': 'queued'}})
    monkeypatch.setattr(updates, 'queue', queue)
    normal = normal_app(tmp_path).test_client()
    response = normal.post('/update-simulate', headers={'X-Billy-Update': '1'})
    assert response.status_code == 202
    rescue = create_recovery_app(Recovery(tmp_path)).test_client()
    response = rescue.get('/settings')
    assert b'Software recovery' in response.data
    assert b'FLASK_PORT=8080' in response.data
    queue.reset_mock()
    assert (
        rescue.post(
            '/settings', data={'action': 'rollback', 'csrf': 'wrong'}
        ).status_code
        == 403
    )
    queue.assert_not_called()
    with rescue.session_transaction() as session:
        csrf = session['csrf']
    response = rescue.post('/settings', data={'action': 'rollback', 'csrf': csrf})
    assert response.status_code == 200
    queue.assert_called_once_with('rollback', root=tmp_path)


def test_legacy_git_reset_is_rejected_before_data_changes():
    app = Flask('reset')
    functions = definitions(
        'application/webconfig/app/routes/system.py',
        ['factory_reset'],
        {'bp': Blueprint('unused', __name__), 'request': request, 'jsonify': jsonify},
    )
    with app.test_request_context(
        json={'confirm': True, 'options': {'git': True, 'env': True}}
    ):
        response, status = functions.factory_reset()
        assert status == 409 and 'Reinstall' in response.json['error']


@pytest.mark.parametrize(
    'before, fixed, kept',
    [
        (
            'WIFI_ONBOARDING_MODE="unified"\nBILLY_DEVICE=phone\n',
            {'MIC_PREFERENCE': "demo's #1 mic", 'WAKE_WORD_ENABLED': 'false'},
            {
                'WIFI_ONBOARDING_MODE': 'unified',
                'BILLY_DEVICE': 'phone',
                'MIC_PREFERENCE': "demo's #1 mic",
            },
        ),
        ('WIFI_ONBOARDING_MODE=unified\n', {}, {'WIFI_ONBOARDING_MODE': 'unified'}),
        ('#WIFI_ONBOARDING_MODE=unified\nBILLY_DEVICE=\n', None, {}),
        (None, {}, {}),
    ],
)
def test_settings_reset_keeps_the_setup_hotspot_and_device(
    tmp_path, before, fixed, kept
):
    from pathlib import Path

    from billy_runtime.configuration import (
        reset_defaults,
        revision,
        save_env,
        validate,
    )
    from billy_runtime.system_packages import onboarding_mode

    env = tmp_path / '.env'
    store = Recovery(tmp_path)
    store.state(mode='restored', reason='Old error', good='old', failures={'x': 1})
    old = b'FLASK_PORT=8080\nOPENAI_API_KEY=not-a-real-key\n'
    digest = revision(old)
    (store.directory / f'good-{digest}.env').write_bytes(old)
    (store.directory / f'good-{digest}.json').write_text(
        json.dumps({'revision': digest, 'validated_at': 1})
    )
    (store.directory / 'corrupt-1-abc.env').write_bytes(old)
    (store.directory / '.good-x.env-tmp').write_bytes(old)
    if before is not None:
        env.write_text(before + 'OPENAI_API_KEY=not-a-real-key\nFLASK_PORT=8080\n')
    app = Flask('reset')
    app.config['DEVICE_FIXED_SETTINGS'] = fixed
    functions = definitions(
        'application/webconfig/app/routes/system.py',
        ['_remove_env_and_versions'],
        {
            'Path': Path,
            'ENV_PATH': str(env),
            'PROJECT_ROOT': str(tmp_path),
            'Recovery': Recovery,
            'persist_env': save_env,
            'reset_defaults': reset_defaults,
        },
    )
    with app.app_context():
        assert functions._remove_env_and_versions()['errors'] == []
    assert validate(env.read_text(), complete=True) == {
        'FLASK_PORT': '80',
        'WAKE_WORD_ENABLED': 'false',
        'BLUETOOTH_AUTO_SWITCH': 'false',
        **kept,
    }
    # The defaults are valid: start normally, not on the recovery page.
    content, allowed = store.prepare()
    assert allowed and content == env.read_bytes()
    assert store.notice()['kind'] == 'startup'
    # No copy of the erased settings is left, and a failing start restores none.
    assert [item['name'] for item in store.environment_files()] == ['.env']
    assert not any(
        b'not-a-real-key' in path.read_bytes()
        for path in tmp_path.rglob('*')
        if path.is_file()
    )
    assert not any(store.failed('core', content) for _ in range(3))
    assert env.read_bytes() == content
    # What wifi_check.sh and the component check read from the file.
    assert onboarding_mode(tmp_path) == kept.get('WIFI_ONBOARDING_MODE', 'legacy')


def test_failed_settings_reset_keeps_the_backups(tmp_path):
    from pathlib import Path

    store = Recovery(tmp_path)
    store.initialize()
    backup = store.directory / 'good-old.env'
    backup.write_text('FLASK_PORT=8080\n')
    functions = definitions(
        'application/webconfig/app/routes/system.py',
        ['_remove_env_and_versions'],
        {
            'Path': Path,
            'ENV_PATH': str(tmp_path / '.env'),
            'PROJECT_ROOT': str(tmp_path),
            'Recovery': Recovery,
            'persist_env': Mock(side_effect=OSError),
            'reset_defaults': Mock(return_value=''),
        },
    )
    with Flask('reset').app_context():
        result = functions._remove_env_and_versions()
    assert result['errors'] == ['Failed to reset .env: OSError']
    assert backup.exists()


def test_profile_settings_keep_using_shared_data_after_release_switch(
    tmp_path, monkeypatch
):
    from pathlib import Path

    from billy_runtime import paths

    monkeypatch.setattr(paths, 'INSTALL_ROOT', tmp_path)
    functions = definitions(
        'application/webconfig/app/routes/profiles.py',
        ['get_profiles_dir', '_get_env_path'],
        {'Path': Path},
    )
    assert functions.get_profiles_dir() == tmp_path / 'profiles'
    assert functions._get_env_path() == tmp_path / '.env'


def test_recovery_package_repair_uses_same_job_and_csrf(tmp_path, monkeypatch):
    (tmp_path / '.env').write_text('FLASK_PORT=8080\n')
    queue = Mock(return_value={'job': {'state': 'queued'}})
    monkeypatch.setattr(updates, 'queue', queue)
    rescue = create_recovery_app(Recovery(tmp_path)).test_client()
    page = rescue.get('/repair/')
    assert (
        b'System components' in page.data and b'Repair system components' in page.data
    )
    assert rescue.post('/repair/', data={'action': 'packages'}).status_code == 403
    queue.assert_not_called()
    with rescue.session_transaction() as session:
        token = session['csrf']
    assert (
        rescue.post('/repair/', data={'action': 'packages', 'csrf': token}).status_code
        == 200
    )
    queue.assert_called_once_with('packages', root=tmp_path)


def test_update_endpoint_refilters_stale_metadata_and_never_queues_downgrade(
    tmp_path, monkeypatch
):
    import threading

    policy = definitions(
        'application/webconfig/app/state.py',
        ['available_version'],
        {
            'VERSION_STATE_LOCK': threading.RLock(),
            'KNOWN_RELEASE_TAGS': None,
            'newest_release': newest_release,
            'release_version': release_version,
        },
    )
    queue = Mock(return_value={'job': {'id': 'abc', 'state': 'queued'}})
    monkeypatch.setattr(updates, 'queue', queue)
    app = Flask('channel-endpoint')
    bp = Blueprint('channel-endpoint', __name__)
    namespace = {
        'bp': bp,
        'jsonify': jsonify,
        'request': request,
        'PROJECT_ROOT': tmp_path,
        'load_versions': lambda: {'version': {'latest': 'v2.8.0-beta.1'}},
        'get_current_version': lambda: 'v2.7.0-RC3',
        'available_version': policy.available_version,
    }
    definitions(
        'application/webconfig/app/routes/system.py',
        ['_software_action', 'perform_update'],
        namespace,
    )
    app.register_blueprint(bp)
    client = app.test_client()
    for channel in ('stable', 'rc'):
        monkeypatch.setenv('UPDATE_CHANNEL', channel)
        assert (
            client.post('/update', headers={'X-Billy-Update': '1'}).json['status']
            == 'up-to-date'
        )
        queue.assert_not_called()
    monkeypatch.setenv('UPDATE_CHANNEL', 'beta')
    assert client.post('/update', headers={'X-Billy-Update': '1'}).status_code == 202
    queue.assert_called_once_with('update', 'v2.8.0-beta.1', root=tmp_path)
    queue.reset_mock()
    # A deleted tag still present in versions.ini cannot be queued after a
    # complete GitHub refresh, even with Beta still selected.
    policy.available_version.__globals__['KNOWN_RELEASE_TAGS'] = ('v2.6.0',)
    assert (
        client.post('/update', headers={'X-Billy-Update': '1'}).json['status']
        == 'up-to-date'
    )
    queue.assert_not_called()
    monkeypatch.setenv('UPDATE_CHANNEL', 'stable')
    namespace['load_versions'] = lambda: {'version': {'latest': 'v2.6.0'}}
    assert (
        client.post('/update', headers={'X-Billy-Update': '1'}).json['status']
        == 'up-to-date'
    )
    queue.assert_not_called()
