import contextlib
import os
import re
import shutil
import subprocess

# Import logger
import threading
import time
import uuid
from base64 import b64decode
from datetime import datetime
from glob import glob
from pathlib import Path

from core.env_utils import set_env_key
from core.logger import logger
from core.news_manager import load_news_sources, save_news_sources
from core.vision import describe_scene, detect_rpi_camera_available
from core.wifi_setup import setup_follows_client, wifi_mac_address
from dotenv import dotenv_values
from flask import Blueprint, abort, jsonify, redirect, render_template, request
from packaging.version import parse as parse_version
from werkzeug.utils import secure_filename

from billy_runtime.configuration import (
    ConfigError,
    ConflictError,
    load_environment,
    patch_env,
    reset_defaults,
)
from billy_runtime.configuration import save_env as persist_env
from billy_runtime.profiles import profile_lock
from billy_runtime.recovery import Recovery
from billy_runtime.release_policy import update_channel

from ..core_imports import core_config, voice_provider_registry
from ..state import (
    PROJECT_ROOT,
    RELEASE_NOTE,
    available_version,
    bootstrap_versions_and_release_note,
    get_current_version,
    load_versions,
    save_versions,
)
from ..theme import device_name


bp = Blueprint("system", __name__)

# Timezone names never change while the service runs.
_TIMEZONE_CACHE: list[str] | None = None

ENV_PATH = str(Path(PROJECT_ROOT) / ".env")
CONFIG_KEYS = [
    "OPENAI_API_KEY",
    "XAI_API_KEY",
    "OPENAI_MODEL",
    "OPENAI_LIVE_MODEL",
    "OPENAI_LIVE_BACKEND_MODEL",
    "LIVE_REASONING_EFFORT",
    "OPENAI_LIVE_CUSTOM_VOICES",
    "XAI_MODEL",
    "REALTIME_AI_PROVIDER",
    "HA_SATELLITE_PORT",
    "HA_SATELLITE_GREETING",
    "BILLY_MODEL",
    "BILLY_PINS",
    "MIC_TIMEOUT_SECONDS",
    "MIC_TIMEOUT_TAIL_FLAP",
    "SILENCE_THRESHOLD",
    "MIC_GAIN",
    "MQTT_HOST",
    "MQTT_PORT",
    "MQTT_USERNAME",
    "MQTT_PASSWORD",
    "HA_HOST",
    "HA_TOKEN",
    "HA_LANG",
    "MIC_PREFERENCE",
    "SPEAKER_PREFERENCE",
    "AEC_ENABLED",
    "AEC_BARGE_IN_SNR_DB",
    "MOOD_INSTRUCTIONS_ENABLED",
    "FLASK_PORT",
    "RUN_MODE",
    "SHOW_SUPPORT",
    "TURN_EAGERNESS",
    "FORCE_PASS_CHANGE",
    "MOUTH_ARTICULATION",
    "MOUTH_BOOST",
    "LOG_LEVEL",
    "DEFAULT_USER",
    "CURRENT_USER",
    "SHOW_RC_VERSIONS",
    "UPDATE_CHANNEL",
    "FLAP_ON_BOOT",
    "SHOW_TOOLTIPS",
    "NEWS_REQUEST_TIMEOUT_SECONDS",
    "HA_AGENT_ID",
    "WEB_SEARCH_ENABLED",
    "WEB_SEARCH_MODEL",
    "CAMERA_HARDWARE",
    "CAMERA_DEVICE_INDEX",
    "CAMERA_ROTATION",
    "FOLLOW_UP_RETRY_LIMIT",
    "WAKE_WORD_ENABLED",
    "WAKE_WORD_BACKEND",
    "WAKE_WORD_COOLDOWN_SECONDS",
    "PORCUPINE_ACCESS_KEY",
    "WAKE_WORD_PORCUPINE_KEYWORD_PATH",
    "WAKE_WORD_PORCUPINE_SENSITIVITY",
    "WAKE_WORD_OPENWAKEWORD_MODEL_PATH",
    "WAKE_WORD_OPENWAKEWORD_THRESHOLD",
    "STATUS_LED_ENABLED",
    "STATUS_LED_BRIGHTNESS",
    "WIFI_COUNTRY",
    "WIFI_ONBOARDING_MODE",
    "BLUETOOTH_RINGTONE",
    "LIVE_BACKCHANNELS",
    "LIVE_IGNORE_BACKGROUND",
]
# Keys saved by an extension device's settings panel (app/device_panels.py).
DEVICE_CONFIG_KEYS: set[str] = set()

BOOLEAN_CONFIG_KEYS = {
    "AEC_ENABLED",
    "WEB_SEARCH_ENABLED",
    "WAKE_WORD_ENABLED",
    "STATUS_LED_ENABLED",
    "FLAP_ON_BOOT",
    "MIC_TIMEOUT_TAIL_FLAP",
    "MOOD_INSTRUCTIONS_ENABLED",
    "LIVE_IGNORE_BACKGROUND",
    "SHOW_TOOLTIPS",
}
WAKEWORD_REL_ROOT = Path("wakewords")
WIFI_ONBOARDING_FLAG = Path(PROJECT_ROOT) / "setup" / ".wifi_onboarding_active"
WIFI_TEST_PREFIX = "billy-test-"
WIFI_CAPTIVE_PORTAL_DNSMASQ_CONF = "/etc/dnsmasq.d/billy-captive-portal.conf"
WIFI_NM_CAPTIVE_PORTAL_DNSMASQ_CONF = (
    "/etc/NetworkManager/dnsmasq-shared.d/billy-captive-portal.conf"
)
WIFI_UNIFIED_HOTSPOT_CON_NAME = "Billy-Onboarding-Hotspot"
WIFI_UNIFIED_HOTSPOT_SSID = "Billy_Bassistant"
# Leaving the setup access point means scanning before Billy can join the home
# network, which regularly takes longer than ordinary nmcli calls. NetworkManager
# finishes an activation even when nmcli is killed, so a short client timeout
# turned a successful join into a "failure" that reopened the hotspot.
WIFI_ACTIVATION_WAIT_SECONDS = 60
WIFI_COUNTRIES = [
    ("AU", "Australia"),
    ("BR", "Brazil"),
    ("CA", "Canada"),
    ("CN", "China"),
    ("DE", "Germany"),
    ("ES", "Spain"),
    ("FR", "France"),
    ("GB", "United Kingdom"),
    ("IN", "India"),
    ("IT", "Italy"),
    ("JP", "Japan"),
    ("KR", "South Korea"),
    ("NL", "Netherlands"),
    ("US", "United States"),
]


def _detect_rpi_camera_available() -> bool:
    camera_bin = str(getattr(core_config, "LIBCAMERA_STILL_BIN", "rpicam-still"))
    return detect_rpi_camera_available(camera_bin)


def _is_v4l2_capture_capable(sys_video_dir: Path) -> bool:
    """Return True only for nodes with video-capture capability."""
    # V4L2 capability bits (videodev2.h)
    v4l2_cap_video_capture = 0x00000001
    v4l2_cap_video_capture_mplane = 0x00001000
    v4l2_cap_meta_capture = 0x00800000

    caps_path = sys_video_dir / "device_caps"
    try:
        if not caps_path.exists():
            # Keep backward-compatible behavior on platforms without device_caps.
            return True
        caps = int(caps_path.read_text(encoding="utf-8").strip(), 16)
    except Exception:
        return True

    has_capture = bool(caps & (v4l2_cap_video_capture | v4l2_cap_video_capture_mplane))
    has_only_metadata = bool(caps & v4l2_cap_meta_capture) and not has_capture
    return has_capture and not has_only_metadata


def _is_primary_v4l2_node(sys_video_dir: Path) -> bool:
    """Prefer primary node index 0 to skip common metadata/helper siblings."""
    index_path = sys_video_dir / "index"
    try:
        if not index_path.exists():
            return True
        return index_path.read_text(encoding="utf-8").strip() == "0"
    except Exception:
        return True


def _detect_usb_video_nodes() -> list[dict[str, str | int]]:
    nodes: list[dict[str, str | int]] = []
    for path in sorted(glob("/dev/video*")):
        name = os.path.basename(path)
        suffix = name.removeprefix("video")
        if not suffix.isdigit():
            continue
        index = int(suffix)
        sys_video_dir = Path("/sys/class/video4linux") / name
        sys_name_path = sys_video_dir / "name"
        sys_device_path = sys_video_dir / "device"

        device_name = ""
        try:
            if sys_name_path.exists():
                device_name = sys_name_path.read_text(encoding="utf-8").strip()
        except Exception:
            device_name = ""

        # Keep the dropdown focused on real USB webcams only.
        try:
            real_device_path = os.path.realpath(str(sys_device_path))
        except Exception:
            real_device_path = ""
        is_usb_backed = "/usb" in real_device_path.lower()
        if not is_usb_backed:
            continue

        lower_name = device_name.lower()
        if "metadata" in lower_name:
            continue
        if not _is_v4l2_capture_capable(sys_video_dir):
            continue
        if not _is_primary_v4l2_node(sys_video_dir):
            continue

        if device_name:
            label = f"{device_name} ({path}) (#{index})"
        else:
            label = f"USB Webcam ({path}) (#{index})"
        nodes.append({
            "path": path,
            "index": index,
            "label": label,
        })
    return nodes


def _list_available_wakeword_files(*suffixes: str) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    abs_root = Path(PROJECT_ROOT) / WAKEWORD_REL_ROOT
    if not abs_root.exists():
        return paths
    normalized_suffixes = tuple(
        suffix if suffix.startswith(".") else f".{suffix}" for suffix in suffixes
    )
    for path in sorted(abs_root.rglob("*")):
        if not path.is_file():
            continue
        if path.parent != abs_root:
            continue
        if normalized_suffixes and path.suffix.lower() not in normalized_suffixes:
            continue
        filename = path.name
        if filename in seen:
            continue
        seen.add(filename)
        paths.append(filename)
    return paths


def _normalize_source_payload(data: dict) -> dict:
    name = str(data.get("name") or "").strip()
    url = str(data.get("url") or "").strip()
    topics_raw = data.get("topics", [])

    if not name:
        raise ValueError("Source name is required")
    if not url:
        raise ValueError("Source URL is required")
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("Source URL must start with http:// or https://")
    return {
        "name": name,
        "url": url,
        "topics": _normalize_topics(topics_raw),
    }


def _normalize_topics(raw_topics) -> list[str]:
    if isinstance(raw_topics, str):
        source = [part.strip().lower() for part in raw_topics.split(",")]
    elif isinstance(raw_topics, list):
        source = [str(part).strip().lower() for part in raw_topics]
    else:
        return []

    normalized: list[str] = []
    seen: set[str] = set()
    for topic in source:
        if not topic or topic in seen:
            continue
        seen.add(topic)
        normalized.append(topic)
    return normalized


def _is_wifi_onboarding_active() -> bool:
    return WIFI_ONBOARDING_FLAG.exists()


def _is_legacy_wifi_hotspot_onboarding() -> bool:
    return (
        _is_wifi_onboarding_active()
        and str(getattr(core_config, "WIFI_ONBOARDING_MODE", "legacy")).strip().lower()
        != "unified"
    )


def _is_unified_wifi_hotspot_onboarding() -> bool:
    return (
        _is_wifi_onboarding_active()
        and str(getattr(core_config, "WIFI_ONBOARDING_MODE", "legacy")).strip().lower()
        == "unified"
    )


def _set_wifi_onboarding_active(active: bool) -> None:
    try:
        if active:
            # wifi_check.sh creates the flag as root; touching an existing file
            # someone else owns fails, and there is nothing to change anyway.
            if not WIFI_ONBOARDING_FLAG.exists():
                WIFI_ONBOARDING_FLAG.touch()
        elif WIFI_ONBOARDING_FLAG.exists():
            WIFI_ONBOARDING_FLAG.unlink()
    except Exception as exc:
        logger.warning(f"[wifi] Failed to update onboarding flag: {exc}")


def _run_wifi_command(
    args: list[str], *, check: bool = False, timeout: float = 20.0
) -> subprocess.CompletedProcess:
    result = subprocess.run(
        args,
        check=check,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    # A hostname missing from /etc/hosts makes sudo print this on every call;
    # it replaced nmcli's own error in what the user was shown.
    if result.stderr and "unable to resolve host" in result.stderr:
        result.stderr = "\n".join(
            line
            for line in result.stderr.splitlines()
            if not (line.startswith("sudo:") and "unable to resolve host" in line)
        )
    return result


def _split_nmcli_terse_line(line: str, expected_parts: int) -> list[str]:
    parts: list[str] = []
    current: list[str] = []
    escaped = False

    for char in line:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == ":" and len(parts) < expected_parts - 1:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)

    parts.append("".join(current))
    return parts


def _list_active_wifi_connections() -> list[dict[str, str]]:
    try:
        result = _run_wifi_command([
            "nmcli",
            "-t",
            "-f",
            "NAME,TYPE,DEVICE",
            "connection",
            "show",
            "--active",
        ])
        if result.returncode != 0:
            return []
        active: list[dict[str, str]] = []
        for raw_line in result.stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            parts = _split_nmcli_terse_line(line, 3)
            if len(parts) < 3:
                continue
            name, conn_type, device = parts[0], parts[1], parts[2]
            if conn_type not in {"wifi", "802-11-wireless"}:
                continue
            active.append({"name": name, "device": device})
        return active
    except Exception as exc:
        logger.warning(f"[wifi] Failed to list active Wi-Fi connections: {exc}")
        return []


def _get_active_wifi_connection() -> dict[str, str] | None:
    active = _list_active_wifi_connections()
    for entry in active:
        if entry.get("device") == "wlan0":
            target = entry
            break
    else:
        target = active[0] if active else None

    if not target:
        return None

    name = str(target.get("name") or "")
    if name.startswith(WIFI_TEST_PREFIX):
        try:
            result = _run_wifi_command([
                "nmcli",
                "-g",
                "802-11-wireless.ssid",
                "connection",
                "show",
                name,
            ])
            ssid = (result.stdout or "").strip()
            if ssid:
                target = target.copy()
                target["name"] = ssid
        except Exception as exc:
            logger.warning(
                f"[wifi] Failed to resolve test Wi-Fi SSID for {name}: {exc}"
            )

    return target


def _delete_wifi_connection(name: str) -> None:
    if not name:
        return
    _run_wifi_command(["sudo", "nmcli", "connection", "delete", name], check=False)


def _set_wifi_autoconnect(
    connection_name: str,
    enabled: bool,
    *,
    priority: int | None = None,
) -> tuple[bool, str]:
    if not connection_name:
        return False, "Missing connection name"

    args = [
        "sudo",
        "nmcli",
        "connection",
        "modify",
        connection_name,
        "connection.autoconnect",
        "yes" if enabled else "no",
    ]
    if priority is not None:
        args.extend(["connection.autoconnect-priority", str(priority)])

    result = _run_wifi_command(args)
    if result.returncode != 0:
        return (
            False,
            result.stderr.strip()
            or result.stdout.strip()
            or "Failed to update Wi-Fi connection settings",
        )
    return True, connection_name


def _wifi_activation_command(name: str) -> list[str]:
    return [
        "sudo",
        "nmcli",
        "--wait",
        str(WIFI_ACTIVATION_WAIT_SECONDS),
        "connection",
        "up",
        name,
        "ifname",
        "wlan0",
    ]


def _run_wifi_activation(name: str) -> subprocess.CompletedProcess:
    started = time.monotonic()
    try:
        result = _run_wifi_command(
            _wifi_activation_command(name), timeout=WIFI_ACTIVATION_WAIT_SECONDS + 15
        )
    except subprocess.TimeoutExpired:
        logger.warning(f"[wifi] Activating '{name}' did not finish in time")
        raise
    output = (result.stderr or result.stdout or "").strip()
    logger.info(
        f"[wifi] Activating '{name}' returned {result.returncode} after "
        f"{time.monotonic() - started:.0f}s" + (f": {output}" if output else "")
    )
    return result


def _is_wifi_connection_active(name: str) -> bool:
    return bool(name) and any(
        entry.get("name") == name and entry.get("device") == "wlan0"
        for entry in _list_active_wifi_connections()
    )


def _activate_wifi_connection(name: str) -> tuple[bool, str]:
    if not name:
        return False, "Missing connection name"
    result = _run_wifi_activation(name)
    if result.returncode != 0:
        return (
            False,
            result.stderr.strip()
            or result.stdout.strip()
            or "Failed to activate Wi-Fi connection",
        )
    return True, name


def _cleanup_test_wifi_connections() -> None:
    try:
        result = _run_wifi_command(["nmcli", "-t", "-f", "NAME", "connection", "show"])
        if result.returncode != 0:
            return
        for raw_name in result.stdout.splitlines():
            name = raw_name.strip()
            if name.startswith(WIFI_TEST_PREFIX):
                _delete_wifi_connection(name)
    except Exception as exc:
        logger.warning(f"[wifi] Failed to clean test connections: {exc}")


def _set_wifi_country(country: str) -> None:
    normalized = str(country or "").strip().upper() or "US"
    if not normalized:
        return
    _run_wifi_command(["sudo", "iw", "reg", "set", normalized], check=False)
    set_env_key(ENV_PATH, "WIFI_COUNTRY", normalized)


def _get_wlan0_ip_address(device: str = "wlan0") -> str:
    """First IPv4 address on the interface, without its prefix length."""
    device = str(device or "wlan0").strip() or "wlan0"
    try:
        result = _run_wifi_command([
            "nmcli",
            "-t",
            "-f",
            "IP4.ADDRESS",
            "device",
            "show",
            device,
        ])
        if result.returncode != 0:
            return ""
        for raw_line in result.stdout.splitlines():
            line = raw_line.strip()
            if not line or ":" not in line:
                continue
            _, value = line.split(":", 1)
            value = value.strip()
            if value:
                return value.split("/", 1)[0]
    except Exception:
        return ""
    return ""


def _stop_wifi_onboarding_services() -> list[str]:
    errors: list[str] = []
    is_unified = _is_unified_wifi_hotspot_onboarding()
    stop_commands = [
        [
            "sudo",
            "rm",
            "-f",
            WIFI_CAPTIVE_PORTAL_DNSMASQ_CONF,
            WIFI_NM_CAPTIVE_PORTAL_DNSMASQ_CONF,
        ],
        ["sudo", "systemctl", "stop", "billy-wifi-setup.service"],
    ]
    if is_unified:
        stop_commands.extend([
            # Saves before 2.7.0 enabled autoconnect on the setup hotspot, which
            # lets NetworkManager reopen it whenever the home network drops.
            [
                "sudo",
                "nmcli",
                "connection",
                "modify",
                WIFI_UNIFIED_HOTSPOT_CON_NAME,
                "connection.autoconnect",
                "no",
            ],
            ["sudo", "nmcli", "connection", "down", WIFI_UNIFIED_HOTSPOT_CON_NAME],
            ["sudo", "systemctl", "reload", "NetworkManager"],
        ])
    else:
        stop_commands.extend([
            ["sudo", "systemctl", "stop", "hostapd"],
            ["sudo", "systemctl", "stop", "dnsmasq"],
        ])

    for args in stop_commands:
        try:
            result = _run_wifi_command(args)
            if result.returncode != 0:
                stderr = result.stderr.strip() or result.stdout.strip()
                if stderr:
                    errors.append(stderr)
        except Exception as exc:
            errors.append(str(exc))
    _set_wifi_onboarding_active(False)
    return errors


def _restore_unified_wifi_onboarding_hotspot() -> None:
    if not _is_unified_wifi_hotspot_onboarding():
        return
    logger.warning("[wifi] Reopening the setup hotspot")

    _set_wifi_onboarding_active(True)
    for args in (
        ["sudo", "systemctl", "stop", "hostapd"],
        ["sudo", "systemctl", "stop", "dnsmasq"],
        ["sudo", "systemctl", "mask", "--runtime", "hostapd"],
        ["sudo", "systemctl", "mask", "--runtime", "dnsmasq"],
        ["sudo", "systemctl", "start", "NetworkManager"],
        ["sudo", "nmcli", "radio", "wifi", "on"],
        ["sudo", "nmcli", "device", "set", "wlan0", "managed", "yes"],
        ["sudo", "nmcli", "connection", "down", WIFI_UNIFIED_HOTSPOT_CON_NAME],
        ["sudo", "nmcli", "device", "disconnect", "wlan0"],
        ["sudo", "nmcli", "connection", "up", WIFI_UNIFIED_HOTSPOT_CON_NAME],
    ):
        try:
            _run_wifi_command(args, check=False)
        except Exception as exc:
            logger.warning(
                f"[wifi] Failed to restore unified onboarding hotspot: {exc}"
            )


def _friendly_wifi_error_message(error: str, *, password_provided: bool) -> str:
    message = str(error or "").strip()
    lowered = message.lower()

    if "secrets were required" in lowered:
        return (
            "This Wi-Fi network requires a password."
            if not password_provided
            else f"{device_name()} could not join this Wi-Fi network. Check the password and try again."
        )
    if "activation failed" in lowered and "password" in lowered:
        return f"{device_name()} could not join this Wi-Fi network. Check the password and try again."
    if "no network with ssid" in lowered:
        return f"{device_name()} could not find that Wi-Fi network. Scan again and try once more."
    if "ssid not found" in lowered:
        return f"{device_name()} could not find that Wi-Fi network. Scan again and try once more."
    if "connection profile creation failed" in lowered:
        return f"{device_name()} could not save this Wi-Fi network. Try again."
    if "timed out" in lowered:
        return f"{device_name()} could not join this Wi-Fi network in time. Try again in a moment."

    return message or f"{device_name()} could not join this Wi-Fi network. Try again."


def _wifi_connect(
    ssid: str,
    password: str,
    country: str,
    *,
    connection_name: str,
    autoconnect: bool,
) -> tuple[bool, str]:
    try:
        _set_wifi_country(country)
        _run_wifi_command(["sudo", "systemctl", "start", "NetworkManager"], check=False)
        _run_wifi_command(
            ["sudo", "nmcli", "device", "set", "wlan0", "managed", "yes"], check=False
        )
        _run_wifi_command(
            ["sudo", "nmcli", "dev", "wifi", "rescan", "ifname", "wlan0"], check=False
        )
        time.sleep(2)
        _run_wifi_command(
            ["sudo", "nmcli", "dev", "wifi", "list", "ifname", "wlan0"], check=False
        )
        time.sleep(2)

        _delete_wifi_connection(connection_name)

        if password:
            create_result = _run_wifi_command([
                "sudo",
                "nmcli",
                "connection",
                "add",
                "type",
                "wifi",
                "ifname",
                "wlan0",
                "con-name",
                connection_name,
                "ssid",
                ssid,
                "wifi-sec.key-mgmt",
                "wpa-psk",
                "wifi-sec.psk",
                password,
            ])
        else:
            create_result = _run_wifi_command([
                "sudo",
                "nmcli",
                "connection",
                "add",
                "type",
                "wifi",
                "ifname",
                "wlan0",
                "con-name",
                connection_name,
                "ssid",
                ssid,
            ])

        if create_result.returncode != 0:
            error = (
                create_result.stderr.strip()
                or create_result.stdout.strip()
                or "Wi-Fi connection profile creation failed"
            )
            _delete_wifi_connection(connection_name)
            return False, _friendly_wifi_error_message(
                error,
                password_provided=bool(password),
            )

        modify_ok, modify_error = _set_wifi_autoconnect(connection_name, autoconnect)
        if not modify_ok:
            _delete_wifi_connection(connection_name)
            return False, modify_error

        up_result = _run_wifi_activation(connection_name)
        if up_result.returncode != 0:
            error = (
                up_result.stderr.strip()
                or up_result.stdout.strip()
                or "Wi-Fi connection failed"
            )
            _delete_wifi_connection(connection_name)
            return False, _friendly_wifi_error_message(
                error,
                password_provided=bool(password),
            )

        return True, connection_name
    except Exception as exc:
        with contextlib.suppress(Exception):
            _delete_wifi_connection(connection_name)
        return False, str(exc)


def _remove_path(path: Path, removed: list[str]) -> None:
    if not path.exists():
        return
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()
    removed.append(str(path))


def _remove_env_and_versions() -> dict:
    from flask import current_app

    removed: dict[str, bool] = {"env": False, "versions": False}
    errors: list[str] = []

    env_path = Path(ENV_PATH)
    example_path = Path(PROJECT_ROOT) / ".env.example"
    try:
        try:
            current = env_path.read_text(encoding="utf-8", errors="ignore")
        except FileNotFoundError:
            current = ""
        fixed = current_app.config.get("DEVICE_FIXED_SETTINGS")
        persist_env(env_path, reset_defaults(example_path, current, fixed))
        # Asked for and valid, so start normally: needs_setup would show only
        # the recovery page, without Wi-Fi setup, until .env is saved there.
        # No rollback either: a failing start must not restore erased settings.
        recovery = Recovery(PROJECT_ROOT)
        recovery.state(
            needs_setup=False,
            mode="probation",
            good=None,
            failures={},
            rollback_used=True,
        )
        removed["env"] = True
    except Exception as exc:
        errors.append(f"Failed to reset .env: {type(exc).__name__}")
    else:
        # Only once the new .env is in place: until then they are the way back.
        try:
            recovery.erase_backups()
        except Exception as exc:
            errors.append(f"Failed to delete .env backups: {type(exc).__name__}")

    versions_path = Path(PROJECT_ROOT) / "versions.ini"
    if versions_path.exists():
        try:
            versions_path.unlink()
            removed["versions"] = True
        except Exception as exc:
            errors.append(f"Failed to delete versions.ini: {exc}")

    return {"removed": removed, "errors": errors}


def _remove_custom_profiles() -> dict:
    with profile_lock(PROJECT_ROOT):
        removed: list[str] = []
        errors: list[str] = []

        profiles_dir = Path(PROJECT_ROOT) / "profiles"
        if profiles_dir.exists():
            for profile_file in profiles_dir.glob("*.ini"):
                if (
                    profile_file.name.lower() == "guest.ini"
                    or profile_file.stem.lower() == "guest"
                ):
                    continue
                try:
                    _remove_path(profile_file, removed)
                except Exception as exc:
                    errors.append(f"Failed to delete profile {profile_file}: {exc}")

        # Alarms and calendar links are personal data too.
        agenda_dir = Path(PROJECT_ROOT) / "state" / "agenda"
        if agenda_dir.exists():
            try:
                _remove_path(agenda_dir, removed)
            except Exception as exc:
                errors.append(f"Failed to delete the agenda: {exc}")

        return {"removed": removed, "errors": errors}


def _remove_custom_personas() -> dict:
    removed: list[str] = []
    errors: list[str] = []

    default_persona = Path(PROJECT_ROOT) / "persona.ini"
    personas_dir = Path(PROJECT_ROOT) / "personas"
    if personas_dir.exists():
        for persona_file in personas_dir.glob("*.ini"):
            if persona_file.stem.lower() == "default":
                continue
            try:
                _remove_path(persona_file, removed)
            except Exception as exc:
                errors.append(f"Failed to delete persona file {persona_file}: {exc}")
        for persona_dir in personas_dir.iterdir():
            if not persona_dir.is_dir():
                continue
            if persona_dir.name.lower() == "default":
                continue
            try:
                _remove_path(persona_dir, removed)
            except Exception as exc:
                errors.append(f"Failed to delete persona folder {persona_dir}: {exc}")

    # Always keep the default persona.ini in the project root
    if default_persona.exists():
        pass

    return {"removed": removed, "errors": errors}


def _clear_service_logs() -> dict:
    errors: list[str] = []
    units = ["billy.service", "billy-webconfig.service"]
    for unit in units:
        for args in (
            ["sudo", "journalctl", "-u", unit, "--rotate"],
            ["sudo", "journalctl", "-u", unit, "--vacuum-time=1s"],
        ):
            try:
                result = subprocess.run(
                    args, check=False, capture_output=True, text=True
                )
                if result.returncode != 0:
                    stderr = result.stderr.strip() or result.stdout.strip()
                    errors.append(f"{unit}: {' '.join(args[1:])} failed: {stderr}")
            except FileNotFoundError:
                errors.append("journalctl not available")
                break
            except Exception as exc:
                errors.append(f"{unit}: {' '.join(args[1:])} failed: {exc}")

    # Clear CLI history for the user running this service.
    try:
        import pwd

        current_user = pwd.getpwuid(os.getuid())
        current_home = Path(current_user.pw_dir)
        for history_file in (
            current_home / ".bash_history",
            current_home / ".zsh_history",
        ):
            if history_file.exists():
                history_file.write_text("")
    except Exception as exc:
        errors.append(f"Failed to clear CLI history: {exc}")
    return {"errors": errors}


def _remove_active_wifi_connections() -> dict:
    removed: list[str] = []
    errors: list[str] = []
    try:
        logger.info(
            "[factory_reset] Checking active NetworkManager connections...", "📡"
        )
        result = subprocess.run(
            ["nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "connection", "show", "--active"],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            stderr = result.stderr.strip() or result.stdout.strip()
            errors.append(f"nmcli list failed: {stderr}")
            logger.warning(f"[factory_reset] nmcli list failed: {stderr}")
            return {"removed": removed, "errors": errors}
        logger.info(f"[factory_reset] nmcli active output: {result.stdout.strip()}")
        for line in result.stdout.splitlines():
            parts = line.split(":")
            if len(parts) < 2:
                continue
            name, conn_type = parts[0], parts[1]
            if conn_type not in {"wifi", "802-11-wireless"} or not name:
                continue
            logger.info(f"[factory_reset] Deleting Wi-Fi connection: {name}")
            delete_result = subprocess.run(
                ["sudo", "nmcli", "connection", "delete", name],
                check=False,
                capture_output=True,
                text=True,
            )
            if delete_result.returncode != 0:
                stderr = delete_result.stderr.strip() or delete_result.stdout.strip()
                errors.append(f"Failed to delete Wi-Fi '{name}': {stderr}")
                logger.warning(
                    f"[factory_reset] Failed to delete Wi-Fi '{name}': {stderr}"
                )
                continue
            removed.append(name)
            logger.info(f"[factory_reset] Deleted Wi-Fi connection: {name}")
    except FileNotFoundError:
        errors.append("nmcli not available")
        logger.warning("[factory_reset] nmcli not available")
    except Exception as exc:
        errors.append(f"Wi-Fi removal failed: {exc}")
        logger.warning(f"[factory_reset] Wi-Fi removal failed: {exc}")
    return {"removed": removed, "errors": errors}


def _reset_git_worktree() -> dict:
    return {
        "errors": ["Use Reinstall current version to repair software safely."],
        "details": {},
    }


# core.config is reloaded so the UI sees values written since this process
# started. Doing that on every /config request reloaded a live module several
# times per page load; the file's own mtime says when it is actually needed.
_env_reload_stamp: tuple[int, int] | None = None


def _env_stamp() -> tuple[int, int]:
    try:
        stat = os.stat(ENV_PATH)
    except OSError:
        return (0, 0)
    return (stat.st_mtime_ns, stat.st_size)


def _mark_core_config_fresh() -> None:
    """Record that core.config matches the .env file as it is right now."""
    global _env_reload_stamp
    _env_reload_stamp = _env_stamp()


def _reload_core_config_if_env_changed() -> None:
    global _env_reload_stamp
    stamp = _env_stamp()
    if stamp == _env_reload_stamp:
        return

    load_environment(ENV_PATH, override=True)
    import importlib
    import sys

    if "core.config" in sys.modules:
        importlib.reload(sys.modules["core.config"])
    _env_reload_stamp = stamp


def _config_value_for_ui(key: str, config_module=None) -> str:
    config_module = config_module or core_config
    if key == "SHOW_SUPPORT" and _device_software_hides_support():
        return "false"
    value = getattr(config_module, key, "")
    # A bool from core.config would render as "True", which no template or
    # select option matches - they all compare against "true"/"false".
    if isinstance(value, bool):
        return "true" if value else "false"
    if key == "AEC_BARGE_IN_SNR_DB":
        try:
            numeric_value = float(value)
        except (TypeError, ValueError):
            pass
        else:
            if numeric_value.is_integer():
                return str(int(numeric_value))
    return str(value)


def _voice_options(provider_name: str) -> list[str]:
    # Shared by initial HTML and /config, including newly selected providers
    # that are not registered until the web service restarts.
    provider_name = str(provider_name).lower()
    try:
        current_provider = voice_provider_registry.get_provider(provider_name)
        voices = current_provider.get_supported_voices()
    except Exception as e:
        # A key/provider may have been added moments ago and therefore not be in
        # the startup registry yet. Voice metadata itself does not require a key.
        if provider_name == "xai":
            from core.providers.xai_provider import XAI_BUILT_IN_VOICES

            voices = list(XAI_BUILT_IN_VOICES)
        elif provider_name == "gpt-live":
            from core.providers.live_provider import LIVE_VOICES

            voices = list(LIVE_VOICES)
        elif provider_name in {"openai", "home-assistant"}:
            # Home Assistant chooses its own voice; personas keep an OpenAI
            # voice for when another provider is selected again.
            from core.providers.openai_provider import OpenAIProvider

            voices = OpenAIProvider(api_key="").get_supported_voices()
        else:
            logger.warning(
                f"[config] No realtime provider available for '{provider_name}': {e}"
            )
            voices = []
    if provider_name == "gpt-live":
        # The custom voices as saved now (the provider may predate the save).
        voices = list(voices) + [
            voice["id"] for voice in _custom_voices() if voice["id"] not in voices
        ]
    return voices


def _custom_voices() -> list[dict]:
    from core.live_voices import parse

    return parse(_config_value_for_ui("OPENAI_LIVE_CUSTOM_VOICES"))


def _voice_labels() -> dict:
    """Display names of the custom voices, by ID (persona voice choices)."""
    return {voice["id"]: f"{voice['name']} (custom)" for voice in _custom_voices()}


@bp.post("/voices/custom")
def create_custom_voice():
    """Create a GPT-Live voice from a description (Settings > Voice).

    The voice is made at OpenAI with the saved API key and returned for the
    custom voice list; it is kept once the settings are saved.
    """
    from core.live_voices import MAX_VOICES, VoiceError, create

    # JSON only: a cross-site form cannot send it without a CORS preflight.
    if not request.is_json:
        return jsonify({"error": "Expected JSON"}), 415
    data = request.get_json(silent=True) or {}
    if len(_custom_voices()) >= MAX_VOICES:
        return jsonify({"error": f"At most {MAX_VOICES} custom voices"}), 400
    try:
        voice = create(
            _config_value_for_ui("OPENAI_API_KEY"),
            data.get("name"),
            data.get("description"),
            data.get("script"),
        )
    except VoiceError as exc:
        return jsonify({"error": str(exc)}), 400
    logger.info(f"Created custom voice '{voice['name']}' ({voice['id']}).")
    return jsonify({"voice": voice})


def _ha_satellite_keys():
    from core.ha_satellite.keystore import KeyStore

    return KeyStore()


def _ha_satellite_key_state(store) -> str:
    if store.damaged:
        return "damaged"
    return "set" if store.get() is not None else "none"


@bp.get("/ha-satellite/encryption")
def ha_satellite_encryption():
    """Whether Home Assistant has set the satellite's encryption key."""
    return jsonify({"state": _ha_satellite_key_state(_ha_satellite_keys())})


@bp.post("/ha-satellite/encryption/key")
def ha_satellite_encryption_key():
    """The key, for adding Billy to Home Assistant by hand (JSON POST only)."""
    if not request.is_json:
        return jsonify({"error": "Expected JSON"}), 415
    key = _ha_satellite_keys().get_text()
    if key is None:
        return jsonify({"error": "No encryption key is set"}), 404
    response = jsonify({"key": key})
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.post("/ha-satellite/encryption/reset")
def ha_satellite_encryption_reset():
    """Forget the key; the satellite applies this within a few seconds."""
    if not request.is_json:
        return jsonify({"error": "Expected JSON"}), 415
    store = _ha_satellite_keys()
    try:
        store.clear()
    except OSError as exc:
        logger.warning(f"Could not reset the satellite encryption key: {exc}")
        return jsonify({"error": "The encryption key could not be reset"}), 500
    logger.info("Home Assistant satellite encryption key reset from the web UI.")
    return jsonify({"state": _ha_satellite_key_state(store)})


def _page_context(current_page: str) -> dict:
    return {
        "current_page": current_page,
        "config": {k: _config_value_for_ui(k) for k in CONFIG_KEYS}
        | {
            # A persona's fallback voice: one every OpenAI provider has.
            "VOICE_FALLBACK_OPTIONS": _voice_options("openai"),
            "VOICE_LABELS": _voice_labels(),
            "VOICE_OPTIONS": _voice_options(
                _config_value_for_ui("REALTIME_AI_PROVIDER")
            ),
            "WIFI_COUNTRIES": WIFI_COUNTRIES,
            "WIFI_ONBOARDING_ACTIVE": _is_wifi_onboarding_active(),
            # Only the fish has a speaker of its own to preview wake-up sounds
            # on; other devices, such as the phone with its handset, play the
            # preview in the browser.
            "IS_FISH": getattr(core_config, "BILLY_DEVICE", "fish") == "fish",
        },
    }


@bp.route("/")
def index():
    if _is_unified_wifi_hotspot_onboarding():
        return redirect("/settings")
    return redirect("/personas")


@bp.route("/profiles")
def profiles_page():
    return render_template("profiles.html", **_page_context("profiles"))


@bp.route("/personas")
def personas_page():
    return render_template("personas.html", **_page_context("personas"))


@bp.route("/songs-page")
def songs_page():
    return render_template("songs.html", **_page_context("songs"))


@bp.route("/brain")
def brain_page():
    return render_template("library.html", **_page_context("library"))


@bp.route("/library")
def library_page():
    # The page's address before 2.10.0, for bookmarks and tabs left open.
    return redirect("/brain")


@bp.route("/settings", defaults={"category": None})
@bp.route("/settings/<path:category>")
def settings_page(category=None):
    if category is not None and category not in {
        "voice",
        "audio",
        "wakeword",
        "network",
        "bluetooth",
        "mqtt",
        "home-assistant",
        "hardware",
        "software",
        "advanced",
    }:
        from flask import current_app

        # A device's own settings live on the Device page (/settings/hardware).
        panels = current_app.config.get("DEVICE_PANELS", [])
        if category in {panel["id"] for panel in panels}:
            return redirect("/settings/hardware", code=302)
        abort(404)
    return render_template(
        "settings.html", settings_category=category, **_page_context("settings")
    )


def _captive_portal_redirect():
    host = _get_wlan0_ip_address() or "192.168.4.1"
    port = str(getattr(core_config, "FLASK_PORT", "80"))
    # Wi-Fi is the only category that works during setup; open it directly.
    authority = host if port == "80" else f"{host}:{port}"
    target = f"http://{authority}/settings/network"
    return redirect(target, code=302)


@bp.route("/generate_204", methods=["GET", "HEAD"])
@bp.route("/gen_204", methods=["GET", "HEAD"])
@bp.route("/hotspot-detect.html", methods=["GET", "HEAD"])
@bp.route("/canonical.html", methods=["GET", "HEAD"])
@bp.route("/ncsi.txt", methods=["GET", "HEAD"])
@bp.route("/connecttest.txt", methods=["GET", "HEAD"])
@bp.route("/success.txt", methods=["GET", "HEAD"])
@bp.route("/library/test/success.html", methods=["GET", "HEAD"])
@bp.route("/kindle-wifi/wifistub.html", methods=["GET", "HEAD"])
def captive_portal_probe():
    if _is_unified_wifi_hotspot_onboarding():
        return _captive_portal_redirect()
    return "", 404


@bp.route("/<path:path>", methods=["GET", "HEAD"])
def captive_portal_fallback(path: str):
    if not _is_unified_wifi_hotspot_onboarding():
        return "", 404

    if path.startswith("static/"):
        return "", 404

    return _captive_portal_redirect()


@bp.route("/version")
def version_info():
    versions = load_versions()
    # Always check the current checked-out version from git
    current = get_current_version()
    latest = available_version(current, versions["version"].get("latest", "unknown"))

    logger.verbose(
        f"[version_info] Detected current version: {current}, stored: {versions['version'].get('current', 'unknown')}, latest: {latest}"
    )

    # Update the stored current version if it's different
    stored_current = versions["version"].get("current", "unknown")
    if current != stored_current:
        logger.info(
            f"[version_info] Updating stored version from {stored_current} to {current}"
        )
        save_versions(current, latest)

    try:
        update_available = (
            current != "unknown"
            and latest != "unknown"
            and parse_version(latest.lstrip("v")) > parse_version(current.lstrip("v"))
        )
    except Exception as e:
        logger.warning(f"[version_info] Error checking update availability: {e}")
        update_available = False

    response = {
        "current": current,
        "latest": latest,
        "update_available": update_available,
    }
    logger.verbose(f"[version_info] Returning: {response}")
    return jsonify(response)


def _software_action(action, version=None):
    # Browsers cannot submit this custom header from a cross-site HTML form.
    if request.headers.get('X-Billy-Update') != '1':
        return jsonify(error='Reload the settings page before updating'), 403
    from billy_runtime.updates import queue

    try:
        result = queue(action, version, root=PROJECT_ROOT)
        response = jsonify(result)
        return response, 202
    except (ValueError, RuntimeError, OSError) as exc:
        return jsonify(error=str(exc)), 409


@bp.get('/software/status')
def software_status():
    from billy_runtime.updates import status

    return jsonify(status(PROJECT_ROOT)), 200, {'Cache-Control': 'no-store'}


@bp.post('/update')
def perform_update():
    versions = load_versions()
    current = get_current_version()
    latest = available_version(current, versions['version'].get('latest', 'unknown'))
    if latest == current:
        return jsonify(status='up-to-date')
    return _software_action('update', latest)


@bp.post('/update-simulate')
def simulate_update():
    return _software_action('reinstall')


@bp.post('/software/packages')
def repair_system_packages():
    return _software_action('packages')


@bp.post('/software/optional/<identity>')
def install_optional_component(identity):
    return _software_action('optional', identity)


@bp.post('/software/rollback')
def software_rollback():
    return _software_action('rollback')


DEVICE_SOFTWARE_MAX_BYTES = 64 * 1024**2


def _device_software_hides_support() -> bool:
    """Installed device software with "support": false hides Support Development."""
    from billy_runtime.device_software import installed

    try:
        software = installed(PROJECT_ROOT)
    except Exception:  # noqa: BLE001 - the support section is not worth an error
        return False
    return bool(software) and software.get('support') is False


@bp.get('/software/device')
def device_software_status():
    from billy_runtime import device_updates
    from billy_runtime.device_software import installed

    return (
        jsonify(
            installed=installed(PROJECT_ROOT),
            updates=device_updates.status(PROJECT_ROOT),
        ),
        200,
        {'Cache-Control': 'no-store'},
    )


def _device_update_action(action):
    """Run a device_updates action for the settings page; JSON either way."""
    # Browsers cannot submit this custom header from a cross-site HTML form.
    if request.headers.get('X-Billy-Update') != '1':
        return jsonify(error='Reload the settings page and try again'), 403
    from billy_runtime import device_updates

    try:
        result = action(device_updates)
    except device_updates.UpdateError as exc:
        return jsonify(
            error=f'{exc}.', updates=device_updates.status(PROJECT_ROOT)
        ), 400
    except (OSError, TimeoutError) as exc:
        logger.error(f'Device software update failed: {exc}')
        return jsonify(error='Could not update the device software.'), 500
    return jsonify(updates=device_updates.status(PROJECT_ROOT), **(result or {}))


@bp.post('/software/device/license')
def device_software_license():
    key = (request.get_json(silent=True) or {}).get('key', '')
    return _device_update_action(
        lambda updates: updates.set_license(PROJECT_ROOT, key) and None
    )


@bp.post('/software/device/check')
def device_software_check():
    return _device_update_action(
        lambda updates: updates.check(PROJECT_ROOT, get_current_version()) and None
    )


@bp.post('/software/device/update')
def device_software_update():
    """Download and install the newer device software; the page restarts Billy."""

    def install(updates):
        manifest = updates.install(PROJECT_ROOT, get_current_version())
        logger.info(
            f"Device software updated: {manifest['title']} {manifest['version']}",
            '🔌',
        )
        return {'installed': manifest}

    return _device_update_action(install)


@bp.post('/software/device')
def install_device_software():
    """Install device software from an uploaded package file.

    The files are swapped in at once; Billy uses them after a restart, which
    the page starts when this succeeds.
    """
    # Browsers cannot submit this custom header from a cross-site HTML form.
    if request.headers.get('X-Billy-Update') != '1':
        return jsonify(error='Reload the settings page before installing'), 403
    from billy_runtime import device_updates
    from billy_runtime.device_software import SignerMismatch, install

    if device_updates.blocks_file_installs(PROJECT_ROOT):
        return jsonify(
            error=(
                'This device software updates online with its license key. '
                'Remove the license key to install a file.'
            )
        ), 403
    # Set only after the page asked the owner to confirm (see SignerMismatch).
    replace_signer = request.form.get('replace') == '1'
    upload = request.files.get('file')
    if upload is None or not upload.filename:
        return jsonify(error='Choose a device software file'), 400
    incoming = (
        Path(PROJECT_ROOT) / 'state' / f'device-software-{uuid.uuid4().hex}.tar.gz'
    )
    try:
        incoming.parent.mkdir(parents=True, exist_ok=True)
        size = 0
        with incoming.open('xb') as target:
            while chunk := upload.stream.read(1024 * 1024):
                size += len(chunk)
                if size > DEVICE_SOFTWARE_MAX_BYTES:
                    return jsonify(
                        error='This file is too large for device software'
                    ), 400
                target.write(chunk)
        manifest = install(
            incoming,
            PROJECT_ROOT,
            get_current_version(),
            replace_signer=replace_signer,
        )
    except SignerMismatch as exc:
        return jsonify(error=f'{exc}.', confirm='replace_signer'), 409
    except ValueError as exc:
        return jsonify(error=f'{exc}.'), 400
    except OSError as exc:
        logger.error(f'Device software installation failed: {exc}')
        return jsonify(error='Could not install the device software.'), 500
    finally:
        incoming.unlink(missing_ok=True)
    if replace_signer:
        logger.warning(
            f"Device software from another signer installed after confirmation: "
            f"{manifest['title']} {manifest['version']}"
        )
    logger.info(
        f"Device software installed: {manifest['title']} {manifest['version']}", '🔌'
    )
    return jsonify(installed=manifest)


@bp.route("/release-note")
def release_note():
    current = get_current_version()
    latest = available_version(current, load_versions()['version'].get('latest'))
    if RELEASE_NOTE.get('tag') != latest:
        return jsonify(tag=latest, body='', url='')
    return jsonify(RELEASE_NOTE)


def _ha_token_error(values) -> str | None:
    """Why these settings cannot be saved: Assist without a Home Assistant token."""
    provider = str(values.get("REALTIME_AI_PROVIDER") or "").strip().lower()
    token = str(values.get("HA_TOKEN") or "").strip()
    if provider == "home-assistant" and not token:
        return (
            "Home Assistant Assist needs a Home Assistant token. "
            "Add one in the Home Assistant settings first."
        )
    return None


@bp.route("/save", methods=["POST"])
def save():
    from flask import current_app

    # A device can fix settings (e.g. its audio devices) whatever is posted.
    fixed = current_app.config.get("DEVICE_FIXED_SETTINGS") or {}
    data = {**(request.json or {}), **fixed}
    existing_env = dotenv_values(ENV_PATH) if os.path.exists(ENV_PATH) else {}
    previous_channel = update_channel(existing_env)
    old_port = os.getenv("FLASK_PORT", "80")
    changed_port = False
    audio_restart_required = False
    audio_restart_keys = {
        "MIC_PREFERENCE",
        "SPEAKER_PREFERENCE",
        "MIC_TIMEOUT_SECONDS",
        "MIC_TIMEOUT_TAIL_FLAP",
        "SILENCE_THRESHOLD",
        "MIC_GAIN",
        "AEC_ENABLED",
        "AEC_BARGE_IN_SNR_DB",
    }
    updates = {}
    for key, value in data.items():
        if key in DEVICE_CONFIG_KEYS:
            updates[key] = str(value)
        elif key in CONFIG_KEYS:
            if key == "UPDATE_CHANNEL":
                value = str(value).strip().lower()
            elif key == "FOLLOW_UP_RETRY_LIMIT":
                try:
                    parsed = int(str(value).strip())
                except (TypeError, ValueError):
                    parsed = 1
                value = str(max(0, min(5, parsed)))
            elif key == "SILENCE_THRESHOLD":
                try:
                    parsed = float(str(value).strip())
                except (TypeError, ValueError):
                    parsed = 1000.0
                value = str(max(0.0, min(32768.0, parsed)))
                if value.endswith(".0"):
                    value = value[:-2]
            elif key in BOOLEAN_CONFIG_KEYS:
                value = (
                    "true"
                    if str(value).strip().lower()
                    in {"true", "1", "yes", "y", "on", "enabled"}
                    else "false"
                )
            elif key == "AEC_BARGE_IN_SNR_DB":
                try:
                    parsed = float(str(value).strip())
                except (TypeError, ValueError):
                    parsed = 9.0
                value = str(max(3.0, min(20.0, parsed)))
                if value.endswith(".0"):
                    value = value[:-2]
            elif key == "MIC_GAIN":
                raw_value = str(value).strip().lower()
                if raw_value not in {"", "max", "maximum", "default"}:
                    try:
                        parsed = int(float(raw_value))
                    except (TypeError, ValueError):
                        raw_value = "max"
                    else:
                        raw_value = str(max(0, parsed))
                value = raw_value or "max"
            elif key in {"MQTT_PORT", "HA_SATELLITE_PORT"}:
                default_port = 1883 if key == "MQTT_PORT" else 6053
                try:
                    parsed = int(str(value).strip())
                except (TypeError, ValueError):
                    parsed = default_port
                value = str(max(1, min(65535, parsed)))
            elif key == "STATUS_LED_BRIGHTNESS":
                try:
                    parsed = float(str(value).strip())
                except (TypeError, ValueError):
                    parsed = 0.2
                value = str(max(0.0, min(1.0, parsed)))
            elif key == "OPENAI_LIVE_CUSTOM_VOICES":
                from core.live_voices import normalize

                value = normalize(value)
            old_value = str(existing_env.get(key, ""))
            new_value = str(value)
            updates[key] = value
            if key == "FLASK_PORT" and str(value) != str(old_port):
                changed_port = True
            if key in audio_restart_keys and new_value != old_value:
                audio_restart_required = True
    if 'UPDATE_CHANNEL' in updates:
        # Keep the legacy preference meaningful if the user rolls back software.
        # Invalid explicit channels are rejected by patch_env before any write.
        updates['SHOW_RC_VERSIONS'] = (
            'False' if updates['UPDATE_CHANNEL'] == 'stable' else 'True'
        )
    if {"REALTIME_AI_PROVIDER", "HA_TOKEN"} & updates.keys() and (
        error := _ha_token_error({**existing_env, **updates})
    ):
        return jsonify({"error": error}), 400
    try:
        patch_env(ENV_PATH, updates)
    except ConfigError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError:
        return jsonify({"error": "Configuration could not be saved"}), 500
    response = {"status": "ok"}
    # Keep the web UI's in-memory configuration synchronized without restarting
    # billy-webconfig.service. This also makes subsequent server-rendered pages
    # preselect newly saved dropdown values correctly.

    load_environment(ENV_PATH, override=True)
    import importlib

    importlib.reload(core_config)
    # /config would otherwise reload it a second time on the next request.
    _mark_core_config_fresh()
    if update_channel() != previous_channel:
        # Refilter cached tags immediately, and refresh notes/network metadata
        # in the background without delaying a settings save or restarting audio.
        response['update_channel_changed'] = True
        threading.Thread(
            target=bootstrap_versions_and_release_note,
            daemon=True,
            name='update-channel-refresh',
        ).start()
    if audio_restart_required:
        response["audio_restart_required"] = True
    if changed_port:
        response["port_changed"] = True
    return jsonify(response)


@bp.route("/wifi/status", methods=["GET"])
def wifi_status():
    active = _get_active_wifi_connection()
    active_name = str(active.get("name") or "") if active else ""
    hotspot_active = active_name == WIFI_UNIFIED_HOTSPOT_CON_NAME
    return jsonify({
        "mac_address": wifi_mac_address(active.get("device") if active else "wlan0"),
        "ip_address": _get_wlan0_ip_address(
            active.get("device") if active else "wlan0"
        ),
        "connected": bool(active),
        "ssid": active.get("name") if active else "",
        "device": active.get("device") if active else "",
        "onboarding_active": _is_wifi_onboarding_active(),
        "onboarding_mode": str(getattr(core_config, "WIFI_ONBOARDING_MODE", "legacy")),
        "country": str(getattr(core_config, "WIFI_COUNTRY", "NL")),
        "hotspot_active": hotspot_active,
    })


@bp.route("/wifi/networks", methods=["GET"])
def wifi_networks():
    if _is_legacy_wifi_hotspot_onboarding():
        return jsonify({
            "error": "Legacy Wi-Fi setup is active. Open billy.local:8080 to scan and connect without dropping the Billy_Bassistant hotspot."
        }), 409
    try:
        _run_wifi_command(["sudo", "systemctl", "start", "NetworkManager"], check=False)
        _run_wifi_command(
            ["sudo", "nmcli", "device", "set", "wlan0", "managed", "yes"],
            check=False,
        )
        _run_wifi_command(["sudo", "nmcli", "radio", "wifi", "on"], check=False)
        _run_wifi_command(
            ["sudo", "nmcli", "dev", "wifi", "rescan", "ifname", "wlan0"],
            check=False,
        )
        time.sleep(2)
        result = _run_wifi_command([
            "nmcli",
            "-t",
            "-f",
            "SSID,SIGNAL,SECURITY,IN-USE",
            "dev",
            "wifi",
            "list",
            "ifname",
            "wlan0",
        ])
        if result.returncode != 0:
            error = (
                result.stderr.strip() or result.stdout.strip() or "Wi-Fi scan failed"
            )
            return jsonify({"error": error}), 500

        networks: list[dict[str, str | int | bool]] = []
        seen: set[str] = set()
        from billy_runtime import theme

        # This Billy's own setup hotspot (the device's name, theme.json).
        own_hotspots = {WIFI_UNIFIED_HOTSPOT_SSID, theme.load()["hotspot_ssid"]}
        for raw_line in result.stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            parts = _split_nmcli_terse_line(line, 4)
            if len(parts) < 4:
                continue
            ssid = parts[0].strip()
            if not ssid or ssid in seen:
                continue
            if ssid in own_hotspots:
                continue
            seen.add(ssid)
            signal = parts[1].strip()
            security = parts[2].strip()
            in_use = parts[3].strip() == "*"
            try:
                signal_value = int(signal)
            except ValueError:
                signal_value = 0
            networks.append({
                "ssid": ssid,
                "signal": signal_value,
                "security": security or "open",
                "active": in_use,
            })

        networks.sort(
            key=lambda item: (
                not item["active"],
                -int(item["signal"]),
                str(item["ssid"]).lower(),
            )
        )
        return jsonify({"networks": networks})
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


@bp.route("/wifi/test", methods=["POST"])
def wifi_test():
    if _is_legacy_wifi_hotspot_onboarding():
        return jsonify({
            "ok": False,
            "error": "Legacy Wi-Fi setup is active. Open billy.local:8080 to test the connection without disconnecting from Billy_Bassistant.",
        }), 409
    data = request.get_json(silent=True) or {}
    ssid = str(data.get("ssid") or "").strip()
    password = str(data.get("password") or "")
    country = (
        str(data.get("country") or getattr(core_config, "WIFI_COUNTRY", "NL"))
        .strip()
        .upper()
    )
    if not ssid:
        return jsonify({"error": "SSID is required"}), 400

    active_before = _get_active_wifi_connection()
    previous_connection_name = (
        str(active_before.get("name") or "").strip() if active_before else ""
    )
    _cleanup_test_wifi_connections()
    connection_name = f"{WIFI_TEST_PREFIX}{uuid.uuid4().hex[:8]}"
    success, detail = _wifi_connect(
        ssid,
        password,
        country,
        connection_name=connection_name,
        autoconnect=False,
    )
    if not success:
        _delete_wifi_connection(connection_name)
        if previous_connection_name and previous_connection_name != connection_name:
            _activate_wifi_connection(previous_connection_name)
        return jsonify({"ok": False, "error": detail}), 400

    return jsonify({
        "ok": True,
        "message": f"Connected to {ssid}. Save to keep it after reboot.",
        "test_connection": detail,
        "ssid": ssid,
        "country": country,
    })


def _request_reboot() -> None:
    subprocess.Popen(["sudo", "reboot"])


def _saved_wifi_connections() -> list[str]:
    result = _run_wifi_command(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"])
    if result.returncode != 0:
        return []
    return [
        parts[0]
        for line in result.stdout.splitlines()
        if len(parts := _split_nmcli_terse_line(line.strip(), 2)) == 2
        and parts[1] in {"wifi", "802-11-wireless"}
    ]


def _save_wifi_for_reboot(ssid: str, password: str, country: str):
    """Save a network to join at the next boot, then reboot into it.

    Nothing is connected now: the profile is stored with the highest priority
    and Billy reboots. If it cannot be joined after the reboot, NetworkManager
    falls back to another saved network, or the startup check opens the setup
    hotspot again.
    """
    if password and not (
        8 <= len(password) <= 63
        or (
            len(password) == 64 and all(c in "0123456789abcdefABCDEF" for c in password)
        )
    ):
        return jsonify({"error": "A Wi-Fi password has 8 to 63 characters."}), 400
    _set_wifi_country(country)
    staged = f"billy-new-{uuid.uuid4().hex[:8]}"
    args = [
        "sudo",
        "nmcli",
        "connection",
        "add",
        "type",
        "wifi",
        "ifname",
        "wlan0",
        "con-name",
        staged,
        "ssid",
        ssid,
    ]
    if password:
        args += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", password]
    created = _run_wifi_command(args)
    if created.returncode != 0:
        _delete_wifi_connection(staged)
        return jsonify({
            "error": _friendly_wifi_error_message(
                created.stderr.strip()
                or created.stdout.strip()
                or "Wi-Fi connection profile creation failed",
                password_provided=bool(password),
            )
        }), 400
    ok, error = _set_wifi_autoconnect(staged, True, priority=100)
    if not ok:
        _delete_wifi_connection(staged)
        return jsonify({"error": error}), 400
    # Never let the setup hotspot start by itself at boot.
    _run_wifi_command([
        "sudo",
        "nmcli",
        "connection",
        "modify",
        WIFI_UNIFIED_HOTSPOT_CON_NAME,
        "connection.autoconnect",
        "no",
    ])
    logger.info(f"[wifi] Saved '{ssid}'; rebooting to join it")
    threading.Thread(
        target=_finish_wifi_save_and_reboot,
        args=(staged, ssid),
        name="wifi-save-reboot",
        daemon=True,
    ).start()
    return jsonify({
        "ok": True,
        "ssid": ssid,
        "country": country,
        "rebooting": True,
        "warnings": [],
    })


def _finish_wifi_save_and_reboot(staged: str, ssid: str, delay: float = 2.0) -> None:
    # Let the answer reach the browser: replacing a profile of the network
    # Billy is on disconnects him straight away.
    time.sleep(delay)
    try:
        # The new network wins at boot; others stay saved as fallbacks.
        for name in _saved_wifi_connections():
            if name not in {staged, ssid, WIFI_UNIFIED_HOTSPOT_CON_NAME}:
                _run_wifi_command([
                    "sudo",
                    "nmcli",
                    "connection",
                    "modify",
                    name,
                    "connection.autoconnect-priority",
                    "0",
                ])
        _delete_wifi_connection(ssid)
        renamed = _run_wifi_command([
            "sudo",
            "nmcli",
            "connection",
            "modify",
            staged,
            "connection.id",
            ssid,
        ])
        if renamed.returncode != 0:
            # Still joins at boot under its temporary name.
            logger.warning(f"[wifi] Could not rename '{staged}' to '{ssid}'")
    except Exception as exc:
        logger.warning(f"[wifi] Finishing the saved network failed: {exc}")
    finally:
        _request_reboot()


@bp.route("/wifi/save", methods=["POST"])
def wifi_save():
    # The phone that started a save from the setup hotspot is cut off as soon
    # as Billy leaves it, so the journal is the only place its outcome shows.
    started = time.monotonic()
    result = _wifi_save()
    response, status = result if isinstance(result, tuple) else (result, 200)
    payload = (
        response.get_json(silent=True) if hasattr(response, "get_json") else response
    )
    payload = payload or {}
    elapsed = time.monotonic() - started
    if status == 200 and payload.get("ok"):
        logger.info(
            f"[wifi] Saved and joined '{payload.get('ssid')}' in {elapsed:.0f}s"
            + (
                f"; warnings: {payload.get('warnings')}"
                if payload.get("warnings")
                else ""
            )
        )
    else:
        logger.warning(
            f"[wifi] Saving Wi-Fi failed after {elapsed:.0f}s ({status}): "
            f"{payload.get('error')}"
        )
    return result


def _wifi_save():
    if _is_legacy_wifi_hotspot_onboarding():
        return jsonify({
            "ok": False,
            "error": "Legacy Wi-Fi setup is active. Open billy.local:8080 to save Wi-Fi credentials safely.",
        }), 409
    data = request.get_json(silent=True) or {}
    ssid = str(data.get("ssid") or "").strip()
    password = str(data.get("password") or "")
    country = (
        str(data.get("country") or getattr(core_config, "WIFI_COUNTRY", "NL"))
        .strip()
        .upper()
    )
    test_connection = str(data.get("test_connection") or "").strip()

    if not ssid:
        return jsonify({"error": "SSID is required"}), 400

    active_before = _get_active_wifi_connection()
    previous_connection_name = (
        str(active_before.get("name") or "").strip() if active_before else ""
    )
    # After being connected to a network, the Pi's Wi-Fi chip cannot join
    # another one (the router rejects it, status 16) until it reboots: when
    # switching networks, and from a hotspot opened by the 10-second button.
    # Only a hotspot opened at boot can hand over directly.
    from_hotspot = previous_connection_name == WIFI_UNIFIED_HOTSPOT_CON_NAME
    if not test_connection and (
        (previous_connection_name and not from_hotspot)
        or (from_hotspot and setup_follows_client())
    ):
        return _save_wifi_for_reboot(ssid, password, country)
    if previous_connection_name == WIFI_UNIFIED_HOTSPOT_CON_NAME:
        # The setup hotspot is not a network to fall back to: re-enabling its
        # autoconnect below would let NetworkManager start the access point by
        # itself whenever the home network drops. A failed save restores it
        # through _restore_unified_wifi_onboarding_hotspot instead.
        previous_connection_name = ""
    logger.info(
        f"[wifi] Saving Wi-Fi '{ssid}' (active: {active_before.get('name') if active_before else 'none'})"
    )
    target_name = ssid
    temporary_name = test_connection or f"{WIFI_TEST_PREFIX}{uuid.uuid4().hex[:8]}"
    finalize_warnings: list[str] = []

    try:
        if test_connection:
            temporary_name = test_connection
        else:
            success, detail = _wifi_connect(
                ssid,
                password,
                country,
                connection_name=temporary_name,
                autoconnect=False,
            )
            if not success:
                if previous_connection_name:
                    _activate_wifi_connection(previous_connection_name)
                if _is_unified_wifi_hotspot_onboarding():
                    _restore_unified_wifi_onboarding_hotspot()
                return jsonify({"error": detail}), 400

        if temporary_name != target_name:
            _delete_wifi_connection(target_name)
            rename_result = _run_wifi_command([
                "sudo",
                "nmcli",
                "connection",
                "modify",
                temporary_name,
                "connection.id",
                target_name,
            ])
            if rename_result.returncode != 0:
                _delete_wifi_connection(temporary_name)
                if previous_connection_name:
                    _activate_wifi_connection(previous_connection_name)
                if _is_unified_wifi_hotspot_onboarding():
                    _restore_unified_wifi_onboarding_hotspot()
                return jsonify({
                    "error": rename_result.stderr.strip()
                    or rename_result.stdout.strip()
                    or "Wi-Fi connected, but the saved connection name could not be updated",
                }), 400

        autoconnect_ok, autoconnect_error = _set_wifi_autoconnect(
            target_name,
            True,
            priority=100,
        )
        if not autoconnect_ok:
            _delete_wifi_connection(target_name)
            if previous_connection_name:
                _activate_wifi_connection(previous_connection_name)
            if _is_unified_wifi_hotspot_onboarding():
                _restore_unified_wifi_onboarding_hotspot()
            return jsonify({"error": autoconnect_error}), 400

        # Renaming keeps the joined connection active; activating it again
        # only drops and re-joins the network Billy is already on.
        if _is_wifi_connection_active(target_name):
            activate_ok, activate_detail = True, target_name
        else:
            activate_ok, activate_detail = _activate_wifi_connection(target_name)
        if not activate_ok:
            _delete_wifi_connection(target_name)
            if previous_connection_name:
                _activate_wifi_connection(previous_connection_name)
            if _is_unified_wifi_hotspot_onboarding():
                _restore_unified_wifi_onboarding_hotspot()
            return jsonify({"error": activate_detail}), 400

        if previous_connection_name and previous_connection_name != target_name:
            previous_ok, previous_detail = _set_wifi_autoconnect(
                previous_connection_name,
                True,
                priority=0,
            )
            if not previous_ok:
                finalize_warnings.append(previous_detail)

        _set_wifi_country(country)
        _cleanup_test_wifi_connections()
        stop_errors = _stop_wifi_onboarding_services()
        return jsonify({
            "ok": True,
            "ssid": ssid,
            "country": country,
            "onboarding_stopped": True,
            "rebooting": False,
            "warnings": stop_errors + finalize_warnings,
        })
    except Exception as exc:
        if _is_wifi_connection_active(target_name):
            # Billy did join the network; reopening the hotspot here would
            # throw him off it again and leave him unreachable until a reboot.
            logger.warning(f"[wifi] Finishing Wi-Fi setup after an error: {exc}")
            warnings = [str(exc), *finalize_warnings]
            try:
                autoconnect_ok, autoconnect_error = _set_wifi_autoconnect(
                    target_name, True, priority=100
                )
                if not autoconnect_ok:
                    warnings.append(autoconnect_error)
                set_env_key(ENV_PATH, "WIFI_COUNTRY", country or "US")
                _cleanup_test_wifi_connections()
            except Exception as finish_exc:
                warnings.append(str(finish_exc))
            warnings.extend(_stop_wifi_onboarding_services())
            return jsonify({
                "ok": True,
                "ssid": ssid,
                "country": country,
                "onboarding_stopped": True,
                "rebooting": False,
                "warnings": warnings,
            })
        if _is_unified_wifi_hotspot_onboarding():
            _restore_unified_wifi_onboarding_hotspot()
        return jsonify({"error": str(exc)}), 500


@bp.route("/wakeword/model/upload", methods=["POST"])
@bp.route("/wakeword/keyword/upload", methods=["POST"])
def upload_wakeword_file():
    wakeword_file = request.files.get("keyword_file")
    if wakeword_file is None:
        return jsonify({"error": "No file uploaded"}), 400

    filename = secure_filename(wakeword_file.filename or "")
    if not filename:
        return jsonify({"error": "Invalid filename"}), 400

    suffix = Path(filename).suffix.lower()
    if suffix not in {".ppn", ".onnx"}:
        return jsonify({"error": "Only .ppn and .onnx files are supported"}), 400

    target_rel_dir = WAKEWORD_REL_ROOT
    target_dir = Path(PROJECT_ROOT) / target_rel_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / filename

    try:
        wakeword_file.save(target_path)
        if suffix == ".ppn":
            patch_env(
                ENV_PATH,
                {
                    "WAKE_WORD_PORCUPINE_KEYWORD_PATH": filename,
                    "WAKE_WORD_BACKEND": "porcupine",
                },
            )
            backend = "porcupine"
            file_type = "keyword"
        else:
            patch_env(
                ENV_PATH,
                {
                    "WAKE_WORD_OPENWAKEWORD_MODEL_PATH": filename,
                    "WAKE_WORD_BACKEND": "openwakeword",
                },
            )
            backend = "openwakeword"
            file_type = "model"
        return jsonify({
            "status": "uploaded",
            "backend": backend,
            "file_type": file_type,
            "filename": filename,
            "keyword_path": filename,
        })
    except Exception as e:
        logger.warning(f"[wakeword] Upload failed: {e}", "⚠️")
        return jsonify({"error": f"Upload failed: {e}"}), 500


@bp.route("/wakeword/keywords", methods=["GET"])
def list_wakeword_keywords():
    return jsonify({
        "keywords": _list_available_wakeword_files(".ppn"),
        "models": _list_available_wakeword_files(".onnx"),
    })


@bp.route("/camera/devices", methods=["GET"])
def list_camera_devices():
    rpi_available = _detect_rpi_camera_available()
    usb_nodes = _detect_usb_video_nodes()

    options: list[dict[str, str]] = [
        {"value": "none", "label": "None"},
        {
            "value": "rpi_camera",
            "label": (
                "Raspberry Pi Camera Module"
                if rpi_available
                else "Raspberry Pi Camera Module (not detected)"
            ),
        },
    ]
    for node in usb_nodes:
        options.append({
            "value": f"usb_webcam:{node['index']}",
            "label": str(node["label"]),
        })

    return jsonify({
        "options": options,
        "detected": {
            "rpi_camera": rpi_available,
            "usb_webcams": usb_nodes,
        },
    })


@bp.route("/camera/preview", methods=["POST"])
def camera_preview():
    data = request.get_json(silent=True) or {}
    selection = str(data.get("selection") or "none").strip().lower()
    rotation = data.get("rotation", 0)

    camera_hardware = "none"
    camera_device_index = 0
    if selection == "rpi_camera":
        camera_hardware = "rpi_camera"
    elif selection.startswith("usb_webcam:"):
        camera_hardware = "usb_webcam"
        suffix = selection.split(":", 1)[1].strip()
        if suffix.isdigit():
            camera_device_index = int(suffix)
    elif selection == "usb_webcam":
        camera_hardware = "usb_webcam"

    result = describe_scene({
        "camera_hardware": camera_hardware,
        "camera_device_index": camera_device_index,
        "camera_rotation": rotation,
        "capture_timeout_seconds": 4,
        "usb_scan_fallback": False,
        "fresh_frame": True,
    })
    if not result.get("ok"):
        return jsonify({
            "ok": False,
            "error": result.get("error") or "Camera preview failed",
        }), 400

    image_url = str(result.get("image_url") or "")
    if not image_url.startswith("data:image/jpeg;base64,"):
        return jsonify({
            "ok": False,
            "error": "Camera preview did not return an image",
        }), 500

    return jsonify({
        "ok": True,
        "image_url": image_url,
        "bytes": len(b64decode(image_url.split(",", 1)[1])),
    })


@bp.route("/config")
def get_config():
    # Only reloads when .env has actually changed since the last reload.
    _reload_core_config_if_env_changed()

    # Re-import core_config to get fresh values
    from ..core_imports import core_config

    # Get basic configuration
    config_data = {k: _config_value_for_ui(k, core_config) for k in CONFIG_KEYS}

    # A persona's fallback voice: one every OpenAI provider has (Realtime).
    config_data["VOICE_FALLBACK_OPTIONS"] = _voice_options("openai")
    config_data["VOICE_LABELS"] = _voice_labels()
    config_data["VOICE_OPTIONS"] = _voice_options(
        config_data.get("REALTIME_AI_PROVIDER", "openai")
    )

    # Add user profile information
    try:
        from core.config import DEFAULT_USER
        from core.profile_manager import user_manager

        # Get current user from .env file (already reloaded above)
        current_user_name = (
            os.getenv("CURRENT_USER", "").strip().strip("'\"").lower()
        )  # Remove quotes, whitespace, and normalize to lowercase
        current_user = None

        # Update config_data with fresh CURRENT_USER value
        config_data["CURRENT_USER"] = current_user_name

        # If we have a current user in .env, try to load it
        if current_user_name and current_user_name.lower() != "guest":
            try:
                current_user = user_manager.identify_user(current_user_name, "high")
            except Exception as e:
                logger.warning(f"Failed to load current user {current_user_name}: {e}")

        # Only fall back to DEFAULT_USER if CURRENT_USER is completely empty (not set)
        # If CURRENT_USER is explicitly set to "guest", respect that choice
        if (
            not current_user
            and not current_user_name
            and DEFAULT_USER
            and DEFAULT_USER.lower() != "guest"
        ):
            try:
                current_user = user_manager.identify_user(DEFAULT_USER, "high")
                # Only update CURRENT_USER in .env if it was completely empty
                config_data["CURRENT_USER"] = DEFAULT_USER
            except Exception as e:
                logger.warning(f"Failed to load default user {DEFAULT_USER}: {e}")

        # Add user profile data
        if current_user:
            config_data["CURRENT_USER"] = {
                "name": current_user.name,
                "data": current_user.data,
                "memories": current_user.get_memories(10),
                "context": current_user.get_context_string(),
            }
        else:
            # If no user is loaded, preserve the CURRENT_USER value from .env
            # This could be "guest" or a user name that couldn't be loaded
            config_data["CURRENT_USER"] = (
                current_user_name if current_user_name else None
            )

        # Add available profiles with full data including preferred personas
        try:
            from core.profile_manager import UserProfile

            available_profiles = []
            for user_name in user_manager.list_all_users():
                try:
                    profile = UserProfile(user_name)
                    available_profiles.append({
                        "name": profile.name,
                        "data": profile.data,
                    })
                except Exception as e:
                    logger.warning(f"Failed to load profile {user_name}: {e}")
                    # Add basic info even if full profile can't be loaded
                    available_profiles.append({
                        "name": user_name,
                        "data": {"USER_INFO": {"preferred_persona": "default"}},
                    })
            config_data["AVAILABLE_PROFILES"] = available_profiles
        except Exception as e:
            logger.warning(f"Failed to load profile data: {e}")
            config_data["AVAILABLE_PROFILES"] = []

        # Add available personas and current persona
        try:
            from core.persona_manager import persona_manager

            config_data["AVAILABLE_PERSONAS"] = persona_manager.get_available_personas()
            config_data["CURRENT_PERSONA"] = persona_manager.current_persona
        except Exception as e:
            logger.warning(f"Failed to load personas: {e}")
            config_data["AVAILABLE_PERSONAS"] = []
            config_data["CURRENT_PERSONA"] = "default"

    except Exception as e:
        logger.warning(f"Failed to load user profile data: {e}")
        config_data["CURRENT_USER"] = None
        config_data["AVAILABLE_PROFILES"] = []
        config_data["AVAILABLE_PERSONAS"] = []

    return jsonify(config_data)


@bp.route("/profiles/current-user", methods=["PATCH"])
def update_current_user_profile():
    """Update the current user's profile settings."""
    try:
        from core.persona_manager import persona_manager
        from core.profile_manager import user_manager

        data = request.get_json()
        if not data:
            return jsonify({"error": "No data provided"}), 400

        current_user = user_manager.get_current_user()
        if not current_user:
            return jsonify({"error": "No current user"}), 400

        # Handle persona switching
        if data.get("action") == "switch_persona":
            new_persona = data.get("preferred_persona")
            if new_persona:
                # Update user's preferred persona
                current_user.data['USER_INFO']['preferred_persona'] = new_persona
                current_user._save_profile()

                # Switch persona manager to new persona
                persona_manager.switch_persona(new_persona)

                return jsonify({
                    "success": True,
                    "message": f"Switched to {new_persona} persona",
                })

        return jsonify({"error": "Invalid action"}), 400

    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/config/refresh", methods=["POST"])
def refresh_config():
    """Refresh core configuration modules to pick up new settings."""
    try:
        # Reload .env file first

        load_environment(ENV_PATH, override=True)

        # Import and reload core modules that might have cached configuration
        import importlib
        import sys

        # Reload core modules that contain configuration
        modules_to_reload = [
            'core.config',
            'core.personality',
            'core.wakeup',
            'core.say',
            'core.audio',
        ]

        for module_name in modules_to_reload:
            if module_name in sys.modules:
                importlib.reload(sys.modules[module_name])

        # Also reload the core_imports to get fresh references
        if 'webconfig.app.core_imports' in sys.modules:
            importlib.reload(sys.modules['webconfig.app.core_imports'])

        return jsonify({"status": "ok", "message": "Configuration refreshed"})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/config/auto-refresh", methods=["POST"])
def auto_refresh_config():
    """Automatically refresh configuration when .env changes are detected."""
    try:
        # Reload .env file

        load_environment(ENV_PATH, override=True)

        # Reload core config module
        import importlib
        import sys

        if 'core.config' in sys.modules:
            importlib.reload(sys.modules['core.config'])

        # Get updated configuration
        from ..core_imports import core_config

        # Return updated config data
        config_data = {k: str(getattr(core_config, k, "")) for k in CONFIG_KEYS}
        if _device_software_hides_support():
            config_data["SHOW_SUPPORT"] = "false"

        # Add user profile information
        try:
            from core.config import DEFAULT_USER
            from core.profile_manager import user_manager

            # Get current user from .env file (fresh read)
            current_user_name = os.getenv("CURRENT_USER", "").strip().strip("'\"")
            current_user = None

            # Update config_data with fresh CURRENT_USER value
            config_data["CURRENT_USER"] = current_user_name

            # If we have a current user in .env, try to load it
            if current_user_name and current_user_name.lower() != "guest":
                try:
                    current_user = user_manager.identify_user(current_user_name, "high")
                except Exception as e:
                    logger.warning(
                        f"Failed to load current user {current_user_name}: {e}"
                    )

            # Only fall back to DEFAULT_USER if CURRENT_USER is completely empty
            if (
                not current_user
                and not current_user_name
                and DEFAULT_USER
                and DEFAULT_USER.lower() != "guest"
            ):
                try:
                    current_user = user_manager.identify_user(DEFAULT_USER, "high")
                    config_data["CURRENT_USER"] = DEFAULT_USER
                except Exception as e:
                    logger.warning(f"Failed to load default user {DEFAULT_USER}: {e}")

            # Add user profile data
            if current_user:
                config_data["CURRENT_USER"] = {
                    "name": current_user.name,
                    "data": current_user.data,
                    "memories": current_user.get_memories(10),
                    "context": current_user.get_context_string(),
                }
            else:
                config_data["CURRENT_USER"] = (
                    current_user_name if current_user_name else None
                )

            # Add available profiles with full data including preferred personas
            try:
                from core.profile_manager import UserProfile

                available_profiles = []
                for user_name in user_manager.list_all_users():
                    try:
                        profile = UserProfile(user_name)
                        available_profiles.append({
                            "name": profile.name,
                            "data": profile.data,
                        })
                    except Exception as e:
                        logger.warning(f"Failed to load profile {user_name}: {e}")
                        # Add basic info even if full profile can't be loaded
                        available_profiles.append({
                            "name": user_name,
                            "data": {"USER_INFO": {"preferred_persona": "default"}},
                        })
                config_data["AVAILABLE_PROFILES"] = available_profiles
            except Exception as e:
                logger.warning(f"Failed to load profile data: {e}")
                config_data["AVAILABLE_PROFILES"] = []

            # Add available personas
            try:
                from core.persona_manager import persona_manager

                config_data["AVAILABLE_PERSONAS"] = (
                    persona_manager.get_available_personas()
                )
            except Exception as e:
                logger.warning(f"Failed to load personas: {e}")
                config_data["AVAILABLE_PERSONAS"] = []

        except Exception as e:
            logger.warning(f"Failed to load user profile data: {e}")
            config_data["CURRENT_USER"] = None
            config_data["AVAILABLE_PROFILES"] = []
            config_data["AVAILABLE_PERSONAS"] = []

        return jsonify({
            "status": "ok",
            "message": "Configuration auto-refreshed",
            "config": config_data,
        })
    except Exception as e:
        return jsonify({"status": "error", "error": str(e)}), 500


@bp.route("/news/sources", methods=["GET"])
def get_news_sources():
    try:
        return jsonify({"sources": load_news_sources()})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/news/sources", methods=["POST"])
def add_news_source():
    data = request.get_json(silent=True) or {}
    try:
        normalized = _normalize_source_payload(data)
        sources = load_news_sources()
        normalized["id"] = str(data.get("id") or f"src-{uuid.uuid4().hex[:10]}")
        if any(source.get("id") == normalized["id"] for source in sources):
            return jsonify({"error": "Source id already exists"}), 409
        sources.append(normalized)
        saved = save_news_sources(sources)
        return jsonify({"status": "ok", "sources": saved})
    except ValueError as ve:
        return jsonify({"error": str(ve)}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/news/sources/<source_id>", methods=["PATCH"])
def update_news_source(source_id: str):
    data = request.get_json(silent=True) or {}
    try:
        sources = load_news_sources()
        source = next((src for src in sources if src.get("id") == source_id), None)
        if not source:
            return jsonify({"error": "Source not found"}), 404

        merged = dict(source)
        merged.update({
            "name": data.get("name", source.get("name")),
            "url": data.get("url", source.get("url")),
            "topics": data.get("topics", source.get("topics", [])),
        })
        normalized = _normalize_source_payload(merged)
        normalized["id"] = source_id

        updated_sources = [
            normalized if src.get("id") == source_id else src for src in sources
        ]
        saved = save_news_sources(updated_sources)
        return jsonify({"status": "ok", "sources": saved})
    except ValueError as ve:
        return jsonify({"error": str(ve)}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route("/news/sources/<source_id>", methods=["DELETE"])
def delete_news_source(source_id: str):
    try:
        sources = load_news_sources()
        filtered = [source for source in sources if source.get("id") != source_id]
        if len(filtered) == len(sources):
            return jsonify({"error": "Source not found"}), 404
        saved = save_news_sources(filtered)
        return jsonify({"status": "ok", "sources": saved})
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@bp.route('/env-history')
def env_history():
    try:
        return (
            jsonify(files=Recovery(Path(ENV_PATH).parent).environment_files()),
            200,
            {"Cache-Control": "no-store"},
        )
    except OSError:
        return jsonify(error="Configuration history could not be read"), 500


@bp.route('/get-env')
def get_env():
    try:
        content, digest = Recovery(Path(ENV_PATH).parent).environment_content(
            request.args.get('source', '.env')
        )
        return (
            content,
            200,
            {
                "X-Config-Revision": digest,
                "Cache-Control": "no-store",
                "Content-Type": "text/plain; charset=utf-8",
                "X-Content-Type-Options": "nosniff",
            },
        )
    except ValueError:
        return "Unknown configuration source", 404
    except OSError:
        return "Configuration could not be read; check storage permissions", 500


@bp.route('/save-env', methods=['POST'])
def save_env():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify(error='Expected a JSON object'), 400
    try:
        expected = data.get('revision')
        if not expected:
            return jsonify({"error": "Reload the editor before saving"}), 409
        digest = persist_env(ENV_PATH, data.get('content', ''), expected=expected)
        Recovery(Path(ENV_PATH).parent).approve_setup()
        return jsonify({"status": "ok", "revision": digest, "message": ".env saved"})
    except ConflictError as exc:
        return jsonify({"error": str(exc)}), 409
    except ConfigError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError:
        return jsonify({"error": "Configuration could not be saved; use /repair/"}), 500


@bp.route("/factory-reset", methods=["POST"])
def factory_reset():
    data = request.get_json(silent=True) or {}
    if not data.get("confirm"):
        return jsonify({"status": "error", "error": "Confirmation required"}), 400
    options = data.get("options") or {}
    env_enabled = options.get("env", True)
    profiles_enabled = options.get("profiles", True)
    personas_enabled = options.get("personas", True)
    logs_enabled = options.get("logs", True)
    wifi_enabled = options.get("wifi", True)
    git_enabled = options.get("git", False)
    if git_enabled:
        return jsonify(
            error='Use Reinstall current version to repair software safely.'
        ), 409
    reboot_enabled = options.get("reboot", True)

    env_results = (
        _remove_env_and_versions() if env_enabled else {"removed": {}, "errors": []}
    )
    profile_results = (
        _remove_custom_profiles() if profiles_enabled else {"removed": [], "errors": []}
    )
    persona_results = (
        _remove_custom_personas() if personas_enabled else {"removed": [], "errors": []}
    )
    log_results = _clear_service_logs() if logs_enabled else {"errors": []}
    git_results = (
        _reset_git_worktree() if git_enabled else {"errors": [], "details": {}}
    )
    wifi_results = (
        _remove_active_wifi_connections()
        if wifi_enabled
        else {"removed": [], "errors": []}
    )

    errors = (
        env_results.get("errors", [])
        + profile_results.get("errors", [])
        + persona_results.get("errors", [])
        + log_results.get("errors", [])
        + wifi_results.get("errors", [])
        + git_results.get("errors", [])
    )

    response = {
        "status": "ok" if not errors else "partial",
        "removed": {
            "env": env_results.get("removed", {}).get("env", False),
            "versions": env_results.get("removed", {}).get("versions", False),
            "profiles": profile_results.get("removed", []),
            "personas": persona_results.get("removed", []),
        },
        "logs_cleared": logs_enabled and not log_results.get("errors"),
        "wifi_removed": wifi_results.get("removed", []),
        "git_reset": git_enabled and not git_results.get("errors"),
        "git_details": git_results.get("details", {}),
        "requested": {
            "env": env_enabled,
            "profiles": profiles_enabled,
            "personas": personas_enabled,
            "logs": logs_enabled,
            "wifi": wifi_enabled,
            "git": git_enabled,
            "reboot": reboot_enabled,
        },
        "errors": errors,
    }
    logger.info(f"[factory_reset] Completed with status: {response['status']}")
    if reboot_enabled and response["status"] == "ok":
        try:
            threading.Thread(
                target=lambda: (
                    time.sleep(2),
                    subprocess.Popen(["sudo", "reboot"]),
                )
            ).start()
            response["rebooting"] = True
        except Exception as exc:
            response["rebooting"] = False
            response["errors"].append(f"Failed to reboot: {exc}")
    else:
        response["rebooting"] = False
        response["restarting_services"] = response["status"] == "ok"
    return jsonify(response)


def _current_timezone() -> str:
    """The device's configured timezone, empty when it cannot be determined."""
    try:
        result = subprocess.run(
            ["timedatectl", "show", "-p", "Timezone", "--value"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        value = (result.stdout or "").strip()
        if value:
            return value
    except Exception:
        pass
    # Systems without timedatectl (a dev machine, say) still have the symlink.
    try:
        link = os.path.realpath("/etc/localtime")
        if "/zoneinfo/" in link:
            return link.split("/zoneinfo/", 1)[1]
    except Exception:
        pass
    return ""


def _device_now() -> str:
    """The device's own clock, ISO 8601 with its UTC offset."""
    try:
        return datetime.now().astimezone().isoformat(timespec="seconds")
    except Exception:
        return ""


def _available_timezones() -> list[str]:
    """Timezone names this device accepts, newline-free and sorted."""
    global _TIMEZONE_CACHE
    if _TIMEZONE_CACHE is not None:
        return _TIMEZONE_CACHE
    zones: list[str] = []
    try:
        result = subprocess.run(
            ["timedatectl", "list-timezones"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        zones = [
            line.strip() for line in (result.stdout or "").splitlines() if line.strip()
        ]
    except Exception:
        zones = []
    if not zones:
        try:
            from zoneinfo import available_timezones

            zones = sorted(available_timezones())
        except Exception:
            zones = []
    _TIMEZONE_CACHE = zones
    return zones


@bp.route("/timezone", methods=["GET", "POST"])
def timezone():
    if request.method == "GET":
        return jsonify({
            "timezone": _current_timezone(),
            "timezones": _available_timezones(),
            "now": _device_now(),
        })

    data = request.get_json(silent=True) or {}
    new_timezone = str(data.get("timezone") or "").strip()
    if not new_timezone:
        return jsonify({"error": "Invalid timezone"}), 400
    available = _available_timezones()
    # An empty list means this device could not report its zones; do not refuse
    # the change on that basis - timedatectl validates it anyway.
    if available and new_timezone not in available:
        return jsonify({"error": f"Unknown timezone: {new_timezone}"}), 400
    try:
        subprocess.check_call(["sudo", "timedatectl", "set-timezone", new_timezone])
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500
    # This process keeps the zone it started with until the C library is told to
    # re-read it, so without this the time reported below stays on the old zone.
    # Not every platform has tzset; the device this runs on does.
    with contextlib.suppress(AttributeError):
        time.tzset()
    return jsonify({
        "status": "ok",
        "timezone": new_timezone,
        "now": _device_now(),
    })


@bp.route("/ha/agents")
def ha_agents():
    """List the conversation agents this Home Assistant exposes.

    Every agent is a `conversation.*` entity, so the states API is enough and
    no websocket connection is needed.
    """
    host = str(getattr(core_config, "HA_HOST", "") or "").strip()
    token = str(getattr(core_config, "HA_TOKEN", "") or "").strip()
    if not host or not token:
        return jsonify({"agents": [], "error": "Home Assistant is not configured"})
    try:
        import requests

        response = requests.get(
            f"{host.rstrip('/')}/api/states",
            headers={"Authorization": f"Bearer {token}"},
            timeout=6,
        )
        response.raise_for_status()
        states = response.json()
    except Exception as exc:
        return jsonify({"agents": [], "error": str(exc)})

    agents = []
    for state in states if isinstance(states, list) else []:
        entity_id = str(state.get("entity_id") or "")
        if not entity_id.startswith("conversation."):
            continue
        attributes = state.get("attributes") or {}
        agents.append({
            "id": entity_id,
            "name": str(attributes.get("friendly_name") or entity_id),
        })
    agents.sort(key=lambda agent: agent["name"].lower())
    return jsonify({"agents": agents, "preferred": _preferred_ha_agent()})


def _preferred_ha_agent() -> str:
    """The agent Home Assistant itself prefers, or empty when unknown."""
    try:
        import asyncio

        from core.ha import preferred_agent_id

        return asyncio.run(preferred_agent_id(force=True))
    except Exception:
        return ""


def _update_hosts_file(new_hostname: str, *, add_missing: bool = True) -> None:
    """Point 127.0.1.1 at the new hostname, as Raspberry Pi OS's own tools do.

    Without it every sudo call prints "unable to resolve host" and waits for a
    DNS lookup that cannot succeed while Billy is offline.
    """
    try:
        lines = Path("/etc/hosts").read_text().splitlines()
    except OSError as exc:
        logger.warning(f"[hostname] Could not read /etc/hosts: {exc}")
        return
    entry = f"127.0.1.1\t{new_hostname}"
    updated = [entry if line.split()[:1] == ["127.0.1.1"] else line for line in lines]
    if entry not in updated and add_missing:
        updated.append(entry)
    if updated == lines:
        return
    result = subprocess.run(
        ["sudo", "-n", "tee", "/etc/hosts"],
        input="\n".join(updated) + "\n",
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        logger.warning(
            f"[hostname] Could not update /etc/hosts: {result.stderr.strip()}"
        )


def repair_hosts_file() -> None:
    """Fix a 127.0.1.1 line left behind by an earlier hostname change.

    Hostname changes before this release did not update /etc/hosts. Runs at
    web startup so devices already in the field heal themselves; it only
    writes when the line exists and names another host.
    """
    _update_hosts_file(os.uname().nodename, add_missing=False)


@bp.route("/hostname", methods=["GET", "POST"])
def hostname():
    if request.method == "GET":
        return jsonify({"hostname": os.uname().nodename})
    if request.method == "POST":
        data = request.get_json()
        new_hostname = data.get("hostname", "").strip()
        if not re.fullmatch(
            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", new_hostname
        ):
            return jsonify({"error": "Invalid hostname"}), 400
        try:
            subprocess.check_call(["sudo", "hostnamectl", "set-hostname", new_hostname])
            _update_hosts_file(new_hostname)
            subprocess.run(["sudo", "systemctl", "restart", "avahi-daemon"])
            return jsonify({"status": "ok", "hostname": new_hostname})
        except Exception as e:
            return jsonify({"error": str(e)}), 500
    return jsonify({"error": "Unsupported method"}), 405


# ---------------------------------------------------------------------------
# Combined first-paint payload
# ---------------------------------------------------------------------------
# The settings page used to open with a round of separate requests - one each
# for the configuration, the audio devices, the camera devices, the mic gain,
# the volume, the Wi-Fi status, the timezone, the hostname, the version and the
# device names. Each one costs a connection, a handler thread and, on a Pi, a
# subprocess or two. This returns them together in one request.
#
# Sections run concurrently, so the request costs about as long as its slowest
# section rather than the sum of all of them. That is what makes it worth
# including the ones that shell out to nmcli, git or a device enumeration.
#
# Every individual route is still there and unchanged: this is an addition, not
# a replacement, so an older page or an external caller keeps working.
_BOOTSTRAP_SECTIONS = (
    "config",
    "hostname",
    "timezone",
    "version",
    "release_note",
    "mic_gain",
    "volume",
    "device_info",
    "audio_devices",
    "camera",
    "wifi",
    "ha_agents",
    "wakeword_keywords",
    "service",
)

_BOOTSTRAP_DEFAULT = _BOOTSTRAP_SECTIONS

# A 1GB Pi should not get a thread per section. Four covers the slow ones -
# which are all waiting on a subprocess rather than burning CPU - without
# turning a page load into a fork storm.
_BOOTSTRAP_MAX_WORKERS = 4

# No section should be able to hold the whole response open. A section that
# overruns is reported as failed and the rest of the payload still goes out.
_BOOTSTRAP_SECTION_TIMEOUT = 15.0


def _bootstrap_producer(name: str):
    """The route function that owns one section's payload."""
    from .audio import audio_devices, device_info, mic_gain, volume
    from .misc import service_status

    return {
        "config": get_config,
        "hostname": hostname,
        "timezone": timezone,
        "version": version_info,
        "release_note": release_note,
        "mic_gain": mic_gain,
        "volume": volume,
        "device_info": device_info,
        "audio_devices": audio_devices,
        "camera": list_camera_devices,
        "wifi": wifi_status,
        "ha_agents": ha_agents,
        "wakeword_keywords": list_wakeword_keywords,
        "service": service_status,
    }[name]


def _bootstrap_section(name: str):
    """Produce one section's payload by calling the route that owns it."""
    result = _bootstrap_producer(name)()
    # A route may answer (body, status); only the body is of interest here.
    response = result[0] if isinstance(result, tuple) else result
    return response.get_json()


def _bootstrap_section_safely(name: str):
    try:
        return _bootstrap_section(name)
    except Exception as exc:
        # One failing section must not cost the page all the others.
        logger.warning(f"[bootstrap] {name} failed: {exc}")
        return {"error": str(exc)}


@bp.route("/ui/bootstrap")
def ui_bootstrap():
    requested = (request.args.get("include") or "").strip()
    names = (
        [n for n in requested.split(",") if n]
        if requested
        else list(_BOOTSTRAP_DEFAULT)
    )
    unknown = [n for n in names if n not in _BOOTSTRAP_SECTIONS]
    if unknown:
        return jsonify({
            "error": f"Unknown section(s): {', '.join(unknown)}",
            "sections": list(_BOOTSTRAP_SECTIONS),
        }), 400

    payload: dict = {}

    # "config" is the one section that mutates process-wide state: it reloads
    # core.config when .env has changed. Running it here, before any worker
    # starts, keeps that reload away from threads reading the same module.
    if "config" in names:
        payload["config"] = _bootstrap_section_safely("config")
        names = [n for n in names if n != "config"]

    if not names:
        return jsonify(payload)
    if len(names) == 1:
        payload[names[0]] = _bootstrap_section_safely(names[0])
        return jsonify(payload)

    from concurrent.futures import ThreadPoolExecutor

    from flask import copy_current_request_context

    # The producers are ordinary view functions and expect a request context,
    # which does not follow a call onto another thread by itself.
    def job(section: str):
        @copy_current_request_context
        def run():
            return _bootstrap_section_safely(section)

        return run

    workers = min(len(names), _BOOTSTRAP_MAX_WORKERS)
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        futures = {name: pool.submit(job(name)) for name in names}
        deadline = time.monotonic() + _BOOTSTRAP_SECTION_TIMEOUT
        for name, future in futures.items():
            try:
                payload[name] = future.result(
                    timeout=max(0.0, deadline - time.monotonic())
                )
            except Exception as exc:
                # Reported as failed so the page falls back to this section's
                # own endpoint rather than waiting any longer for it.
                logger.warning(f"[bootstrap] {name} did not finish: {exc}")
                payload[name] = {"error": str(exc)}
    finally:
        # Not a "with" block: that waits for every worker, which would let one
        # slow section hold the whole response open and make the deadline
        # above pointless. Sections that have not started are dropped; one
        # already running finishes on its own and its result is discarded.
        pool.shutdown(wait=False, cancel_futures=True)
    return jsonify(payload)
