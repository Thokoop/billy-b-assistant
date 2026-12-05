"""The Wi-Fi check runs the selected release's script, with a safe fallback."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from billy_runtime import updates, wifi_service


ROOT = Path(__file__).resolve().parents[2]
RELEASE = 'a' * 32


def fake_installation(tmp_path, *, release_script=None, selection=RELEASE):
    root = tmp_path / 'billy'
    (root / 'setup').mkdir(parents=True)
    (root / 'setup/wifi_check.sh').write_text('echo "installation $*"\n')
    if release_script is not None:
        source = root / f'state/software/releases/{RELEASE}/source/setup'
        source.mkdir(parents=True)
        (source / 'wifi_check.sh').write_text(release_script)
    if selection is not None:
        path = root / 'state/software/selection.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'current': {'id': selection}}))
    return root


def launch(tmp_path, root, *args):
    launcher = tmp_path / 'launcher'
    launcher.write_text(wifi_service.LAUNCHER_SCRIPT)
    return subprocess.run(
        ['bash', str(launcher), str(root), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


NEW_SCRIPT = '# accepts --project-root=DIR\necho "release $*"\n'


def test_launcher_runs_the_selected_release_for_the_installation(tmp_path):
    root = fake_installation(tmp_path, release_script=NEW_SCRIPT)
    assert launch(tmp_path, root, '--force-offline') == (
        f'release --project-root={root} --force-offline'
    )


@pytest.mark.parametrize(
    'case',
    [
        'no selection',
        'invalid id',
        'no script',
        'older script',
        'syntax error',
        'bad json',
    ],
)
def test_launcher_falls_back_to_the_installations_script(tmp_path, case):
    script = {
        'older script': 'echo "release $*"\n',
        'syntax error': '# --project-root=\nif then fi (\n',
        'no script': None,
    }.get(case, NEW_SCRIPT)
    selection = {
        'no selection': None,
        'invalid id': '../../../../etc',
    }.get(case, RELEASE)
    root = fake_installation(tmp_path, release_script=script, selection=selection)
    if case == 'bad json':
        (root / 'state/software/selection.json').write_text('{')
    assert launch(tmp_path, root, '--force-offline') == 'installation --force-offline'


def project_root(tmp_path, *args):
    # The top of wifi_check.sh, run from a release folder.
    script = (ROOT / 'setup/wifi_check.sh').read_text()
    head = script[script.index('SCRIPT_DIR=') : script.index('ENV_FILE=')]
    release = tmp_path / 'release/setup'
    release.mkdir(parents=True, exist_ok=True)
    (release / 'head.sh').write_text(head + 'echo "$PROJECT_ROOT"\n')
    return subprocess.run(
        ['bash', str(release / 'head.sh'), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def test_script_uses_the_named_installation(tmp_path):
    installation = tmp_path / 'installation'
    installation.mkdir()
    assert project_root(tmp_path, '--force-offline') == str(
        (tmp_path / 'release').resolve()
    )
    assert project_root(
        tmp_path, f'--project-root={installation}', '--force-offline'
    ) == str(installation.resolve())


def test_script_ignores_a_missing_installation(tmp_path):
    assert project_root(tmp_path, f'--project-root={tmp_path}/missing') == str(
        (tmp_path / 'release').resolve()
    )


def test_released_script_carries_the_marker_and_parses():
    script = ROOT / 'setup/wifi_check.sh'
    assert wifi_service.MARKER in script.read_text()
    subprocess.run(['bash', '-n', str(script)], check=True)


class FakeSudo:
    def __init__(self, *, fail=False):
        self.calls = []
        self.fail = fail

    def __call__(self, args, *, mutate=False, **kwargs):
        assert mutate
        self.calls.append(args[0] if args[0] != 'systemctl' else 'reload')
        if self.fail:
            raise RuntimeError('sudo refused')
        if args[0] == 'install':
            target = Path(args[-1])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(args[-2], target)
        return ''


def systemd_with_unit(tmp_path):
    systemd = tmp_path / 'systemd'
    systemd.mkdir()
    (systemd / wifi_service.SERVICE).write_text('[Service]\n')
    return systemd


def test_install_writes_launcher_then_dropin_once(tmp_path):
    root = fake_installation(tmp_path)
    systemd, launcher = (
        systemd_with_unit(tmp_path),
        tmp_path / 'libexec/billy-wifi-check',
    )
    sudo = FakeSudo()
    assert wifi_service.install(root, sudo, systemd=systemd, launcher=launcher)
    assert sudo.calls == ['install', 'install', 'reload']
    dropin = wifi_service.dropin_path(systemd).read_text()
    assert 'ExecStart=\n' in dropin
    assert dropin.endswith(f'ExecStart={launcher} {root.resolve()}\n')
    assert launcher.read_text() == wifi_service.LAUNCHER_SCRIPT
    # Current: nothing to do, no sudo.
    assert not wifi_service.install(root, sudo, systemd=systemd, launcher=launcher)
    assert len(sudo.calls) == 3


def test_install_needs_the_service_and_a_plain_path(tmp_path):
    sudo = FakeSudo()
    root = fake_installation(tmp_path)
    no_unit = tmp_path / 'empty'
    no_unit.mkdir()
    assert not wifi_service.install(
        root, sudo, systemd=no_unit, launcher=tmp_path / 'l'
    )
    spaced = tmp_path / 'with space'
    (spaced / 'setup').mkdir(parents=True)
    assert not wifi_service.install(
        spaced, sudo, systemd=systemd_with_unit(tmp_path), launcher=tmp_path / 'l'
    )
    assert sudo.calls == []


def test_update_continues_when_the_launcher_cannot_be_installed(
    tmp_path, monkeypatch, capsys
):
    def refuse(root, run):
        raise RuntimeError('sudo refused')

    monkeypatch.setattr(wifi_service, 'install', refuse)
    updates._update_wifi_service(tmp_path)
    assert 'Wi-Fi check launcher not installed: sudo refused' in capsys.readouterr().out


def load_web(monkeypatch):
    # The web worker runs the selected release's code at every start; the
    # updater runs the installation root's older copy and cannot install it.
    import importlib.util
    import sys
    from types import ModuleType, SimpleNamespace
    from unittest.mock import Mock

    name = '_wifi_service_web_test'
    spec = importlib.util.spec_from_file_location(
        name, ROOT / 'application/webconfig/app/__init__.py'
    )
    web = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, web)
    spec.loader.exec_module(web)
    system = ModuleType(f'{name}.routes.system')
    system.repair_hosts_file = Mock()
    monkeypatch.setitem(sys.modules, system.__name__, system)
    logger = SimpleNamespace(info=Mock(), warning=Mock())
    monkeypatch.setitem(sys.modules, 'core.logger', SimpleNamespace(logger=logger))
    return web, system, logger


def test_web_start_installs_the_launcher_for_the_installation(monkeypatch):
    from billy_runtime import paths, system_packages

    web, system, logger = load_web(monkeypatch)
    calls = []
    monkeypatch.setattr(
        wifi_service, 'install', lambda root, run: calls.append((root, run)) or True
    )
    web._repair_system_files()
    system.repair_hosts_file.assert_called_once_with()
    assert calls == [(paths.INSTALL_ROOT, system_packages.run)]
    logger.info.assert_called_once_with('Wi-Fi check now runs the selected release.')


def test_web_start_survives_a_launcher_failure(monkeypatch):
    web, system, logger = load_web(monkeypatch)

    def refuse(root, run):
        raise RuntimeError('sudo refused')

    monkeypatch.setattr(wifi_service, 'install', refuse)
    web._repair_system_files()
    system.repair_hosts_file.assert_called_once_with()
    logger.warning.assert_called_once_with(
        'Wi-Fi check launcher not installed: sudo refused'
    )
