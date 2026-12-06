"""Run the selected release's Wi-Fi check, not the installation's old copy.

``billy-wifi-check.service`` starts ``<install root>/setup/wifi_check.sh``.
Software updates never change the installation root (it is the fallback), so
an installation made before a release keeps that release's script: a Billy
installed with 2.7.0 kept the hotspot name "Billy_Bassistant" after updating,
although newer scripts take it from the device's theme.

A small root-owned launcher plus a drop-in for the service fix that without
touching the unit or the installation root:

    /usr/local/libexec/billy-wifi-check <install root>
    /etc/systemd/system/billy-wifi-check.service.d/billy-release.conf

The launcher reads ``state/software/selection.json`` and runs that release's
``setup/wifi_check.sh`` with ``--project-root=<install root>``. When anything
is missing or wrong (no selection, an invalid id, no script, a script from
before ``--project-root`` such as after a rollback, a syntax error) it runs
the installation's own script, exactly as the unit did before.

Installed at every web start by the selected release
(``webconfig.app._repair_system_files``), as the Billy user with ``sudo -n``
for the two files, and by the system-component step of updates. The web start
is what reaches older installations: their updater is the installation
root's own copy, which does not have this module. A failure is logged and
changes nothing, since the old script keeps working.
"""

import re
import tempfile
from pathlib import Path


SERVICE = 'billy-wifi-check.service'
SYSTEMD = Path('/etc/systemd/system')
LAUNCHER = Path('/usr/local/libexec/billy-wifi-check')
DROPIN_NAME = 'billy-release.conf'
# Release scripts that understand the installation argument contain it.
MARKER = '--project-root='
# systemd would expand $, % and spaces in ExecStart; plain paths only.
_ROOT = re.compile(r'/[A-Za-z0-9._/-]+')

LAUNCHER_SCRIPT = r'''#!/bin/bash
# Installed by Billy (billy_runtime/wifi_service.py). Runs the Wi-Fi check of
# the selected software release; falls back to the installation's own script.
root="$1"
shift
fallback="$root/setup/wifi_check.sh"
release="$(python3 -I -c '
import json, re, sys
try:
    value = json.load(open(sys.argv[1]))["current"]["id"]
except Exception:
    value = ""
print(value if re.fullmatch(r"[0-9a-f]{32}", str(value)) else "")
' "$root/state/software/selection.json" 2>/dev/null)"
if [ -n "$release" ]; then
  script="$root/state/software/releases/$release/source/setup/wifi_check.sh"
  if [ -f "$script" ] && grep -q -- '--project-root=' "$script" \
      && bash -n "$script" 2>/dev/null; then
    exec /bin/bash "$script" --project-root="$root" "$@"
  fi
fi
exec /bin/bash "$fallback" "$@"
'''


def dropin_text(root, launcher=LAUNCHER):
    return (
        '# Installed by Billy (billy_runtime/wifi_service.py): run the selected\n'
        "# release's Wi-Fi check. Remove this file to use setup/wifi_check.sh.\n"
        '[Service]\n'
        'ExecStart=\n'
        f'ExecStart={launcher} {root}\n'
    )


def dropin_path(systemd=SYSTEMD):
    return Path(systemd) / f'{SERVICE}.d' / DROPIN_NAME


def _matches(path, text):
    try:
        return Path(path).read_text(encoding='utf-8') == text
    except (OSError, UnicodeError):
        return False


def ready(root, *, systemd=SYSTEMD, launcher=LAUNCHER):
    """True when the launcher and drop-in are current (or not applicable)."""
    root = str(Path(root).resolve())
    if not (Path(systemd) / SERVICE).is_file() or not _ROOT.fullmatch(root):
        return True
    return _matches(launcher, LAUNCHER_SCRIPT) and _matches(
        dropin_path(systemd), dropin_text(root, launcher)
    )


def install(root, run, *, systemd=SYSTEMD, launcher=LAUNCHER):
    """Install or refresh the launcher and drop-in; returns True when changed.

    ``run`` is system_packages.run (``mutate=True`` uses ``sudo -n``). Nothing
    happens without the service unit (no Wi-Fi onboarding installed) or for a
    root path systemd could misread.
    """
    root = str(Path(root).resolve())
    if ready(root, systemd=systemd, launcher=launcher):
        return False
    state = Path(root) / 'state'
    state.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=state) as folder:
        staged_launcher = Path(folder) / 'launcher'
        staged_launcher.write_text(LAUNCHER_SCRIPT, encoding='utf-8')
        staged_dropin = Path(folder) / 'dropin'
        staged_dropin.write_text(dropin_text(root, launcher), encoding='utf-8')
        # The launcher first: a drop-in naming a missing launcher would stop
        # the Wi-Fi check from starting at all.
        run(
            [
                'install',
                '-D',
                '-o',
                'root',
                '-g',
                'root',
                '-m',
                '0755',
                str(staged_launcher),
                str(launcher),
            ],
            mutate=True,
        )
        run(
            [
                'install',
                '-D',
                '-o',
                'root',
                '-g',
                'root',
                '-m',
                '0644',
                str(staged_dropin),
                str(dropin_path(systemd)),
            ],
            mutate=True,
        )
    run(['systemctl', 'daemon-reload'], mutate=True)
    return True
