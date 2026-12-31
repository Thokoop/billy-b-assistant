"""Assistant lifecycle, loaded only after worker configuration validation."""

import signal
import sys
import threading
import traceback

import core.button
from core.audio import initialize_devices, shutdown_playback_worker
from core.bluetooth import watcher as bluetooth_watcher

# --- Reload logger level after environment is loaded ---
from core.logger import logger, reload_log_level
from core.movements import start_motor_watchdog
from core.mqtt import start_mqtt, stop_mqtt
from core.readiness import clear_ready, mark_ready
from core.status_led import (
    cleanup_status_led,
    initialize_status_led,
    set_status_led_state,
)


current_level = reload_log_level()
logger.info(f"🔧 Log level set to: {current_level.name}")


_shutting_down = False


def signal_handler(sig, frame):
    global _shutting_down
    if _shutting_down:
        return
    _shutting_down = True
    logger.info("Exiting cleanly (signal received).", "👋")
    clear_ready()
    set_status_led_state("stopping")
    from core.agenda import scheduler as agenda

    agenda.stop()
    from core.devices import stop_active_device

    stop_active_device()
    from core.ha_satellite.service import stop_service

    stop_service()
    stop_mqtt()
    core.button.stop_background_services()
    shutdown_playback_worker()
    from core.movements import cleanup_gpio

    cleanup_gpio()
    cleanup_status_led()
    sys.exit(0)


def main():
    clear_ready()
    from core.providers import initialize_providers

    initialize_providers()
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    initialize_status_led()
    set_status_led_state("starting")

    # Load default user profile BEFORE starting button loop
    # This ensures the persona manager is set to the correct persona before any sessions start
    from core.profile_manager import user_manager

    user_manager.load_default_user()

    initialize_devices()
    start_motor_watchdog()

    from core import config
    from core.devices import load_active_device, start_active_device

    load_active_device(config.BILLY_DEVICE)

    def ready():
        # Button setup and the boot animation finish before a connected phone
        # or MQTT command can take the audio hardware over.
        bluetooth_watcher.start()
        threading.Thread(target=start_mqtt, daemon=True).start()
        # Home Assistant voice satellite, only for REALTIME_AI_PROVIDER=home-assistant.
        from core.ha_satellite.service import start_service

        threading.Thread(target=start_service, daemon=True).start()
        start_active_device()
        from core.agenda import scheduler as agenda

        agenda.start()
        mark_ready()
        from billy_runtime.worker import ready as report_runtime_ready

        report_runtime_ready()

    core.button.start_loop(on_ready=ready)


def run():
    try:
        main()
    except Exception as e:
        logger.error(f"Unhandled exception occurred: {e}")
        traceback.print_exc()
        clear_ready()
        set_status_led_state("error")
        from core.agenda import scheduler as agenda

        agenda.stop()
        from core.devices import stop_active_device

        stop_active_device()
        from core.ha_satellite.service import stop_service

        stop_service()
        core.button.stop_background_services()
        shutdown_playback_worker()
        from core.movements import cleanup_gpio

        cleanup_gpio()
        cleanup_status_led()
        stop_mqtt()
        sys.exit(1)
