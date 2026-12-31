import os
import threading
import time

from flask import Flask


try:
    from .sock_compat import SOCK_AVAILABLE
except ModuleNotFoundError:
    # Older/stale deployments may not include sock_compat yet.
    SOCK_AVAILABLE = False


DEVICE_UPDATE_FIRST_DELAY_SECONDS = 120
DEVICE_UPDATE_INTERVAL_SECONDS = 15 * 60


def _repair_system_files():
    """Heal system files of installations made by an older release.

    Runs the selected release's code at every web start; the software updater
    cannot do this, since it runs the installation root's older copy.
    """
    from core.logger import logger

    from billy_runtime import wifi_service
    from billy_runtime.paths import INSTALL_ROOT
    from billy_runtime.system_packages import run

    from .routes.system import repair_hosts_file

    repair_hosts_file()
    try:
        if wifi_service.install(INSTALL_ROOT, run):
            logger.info("Wi-Fi check now runs the selected release.")
    except Exception as exc:  # the installation's own script keeps working
        logger.warning(f"Wi-Fi check launcher not installed: {exc}")


def _device_software_updates():
    """Check for device software updates once a day; the owner installs them.

    Does nothing (and contacts nobody) unless the installed device software
    names an update address and a license key is entered; see
    billy_runtime/device_updates.py.
    """
    from core.logger import logger

    from billy_runtime import device_updates

    from .state import PROJECT_ROOT, get_current_version

    time.sleep(DEVICE_UPDATE_FIRST_DELAY_SECONDS)
    while True:
        try:
            update = device_updates.run_scheduled(PROJECT_ROOT, get_current_version())
            if update:
                logger.info(
                    f"Device software update available: {update['version']}", "🔌"
                )
        except Exception as exc:  # the loop must survive anything
            logger.warning(f"Device software update check failed: {exc}")
        time.sleep(DEVICE_UPDATE_INTERVAL_SECONDS)


def header_context():
    # The device name comes from the OS, also when the UI is opened by IP.
    from billy_runtime import theme

    hostname = os.uname().nodename
    current = theme.load()
    return {
        'device_hostname': hostname,
        # The name the interface calls this Billy by: the hostname, so a
        # renamed device or another character reads right (theme.py).
        'device_name': theme.display_name(current, hostname),
        'product_name': current['product_name'],
        'persona_icon': current['persona_icon'],
        # The page gradient's colours, or None for the stylesheet's (theme.py).
        'page_background': theme.background(),
        # The device's colours as a style sheet, or None (theme.py).
        'page_palette': theme.palette_css(),
    }


def create_app() -> Flask:
    from core.providers import initialize_providers

    initialize_providers()
    base_dir = os.path.dirname(__file__)
    app = Flask(
        __name__,
        template_folder=os.path.join(base_dir, "..", "templates"),
        static_folder=os.path.join(base_dir, "..", "static"),
    )

    app.context_processor(header_context)

    # Late imports to avoid circulars
    from . import websocket
    from .routes.agenda import bp as agenda_bp
    from .routes.audio import apply_configured_mic_gain
    from .routes.audio import bp as audio_bp
    from .routes.bluetooth import bp as bluetooth_bp
    from .routes.knowledge import knowledge_bp
    from .routes.misc import bp as misc_bp
    from .routes.persona import bp as persona_bp
    from .routes.profiles import profiles_bp
    from .routes.ringtones import bp as ringtones_bp
    from .routes.songs import songs_bp
    from .routes.system import bp as system_bp
    from .state import bootstrap_versions_and_release_note

    # Register blueprints
    app.register_blueprint(system_bp)
    app.register_blueprint(persona_bp)
    app.register_blueprint(profiles_bp)
    app.register_blueprint(audio_bp)
    app.register_blueprint(bluetooth_bp)
    app.register_blueprint(ringtones_bp)
    app.register_blueprint(knowledge_bp)
    app.register_blueprint(agenda_bp)
    app.register_blueprint(misc_bp)
    app.register_blueprint(songs_bp)

    from .theme import bp as theme_bp

    app.register_blueprint(theme_bp)

    # An extension device may add its own settings section (core.devices).
    from .device_panels import install as install_device_panels

    install_device_panels(app)

    # Register WebSocket routes when flask_sock is available.
    if SOCK_AVAILABLE:
        websocket.sock.init_app(app)
        app.register_blueprint(websocket.bp)
    else:
        app.logger.warning("flask_sock is unavailable; WebSocket updates are disabled.")

    def refresh_version_metadata():
        # Let Flask bind its port before doing any external network work.
        time.sleep(0.25)
        started = time.monotonic()
        bootstrap_versions_and_release_note()
        app.logger.info(
            "Background version metadata refresh completed in %.2fs",
            time.monotonic() - started,
        )

    def apply_mic_gain_after_startup():
        # ALSA probing is local but can still pause while devices settle. It must
        # not keep the web interface from accepting connections.
        time.sleep(0.25)
        started = time.monotonic()
        mic_gain_result = apply_configured_mic_gain()
        if mic_gain_result.get("status") == "updated":
            app.logger.info(
                "Applied configured mic gain: %(old)s -> %(gain)s",
                mic_gain_result,
            )
        elif mic_gain_result.get("status") not in {"kept"}:
            app.logger.info("Configured mic gain skipped: %s", mic_gain_result)
        app.logger.info(
            "Background microphone gain check completed in %.2fs",
            time.monotonic() - started,
        )

    threading.Thread(
        target=refresh_version_metadata,
        name="webconfig-version-refresh",
        daemon=True,
    ).start()
    threading.Thread(
        target=apply_mic_gain_after_startup,
        name="webconfig-mic-gain",
        daemon=True,
    ).start()
    threading.Thread(
        target=_repair_system_files,
        name="webconfig-system-repair",
        daemon=True,
    ).start()

    threading.Thread(
        target=_device_software_updates,
        name="webconfig-device-updates",
        daemon=True,
    ).start()

    from core.bluetooth.provisioning import start_setup

    start_setup()
    return app
