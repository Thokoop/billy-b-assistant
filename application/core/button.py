from __future__ import annotations

import asyncio
import contextlib
import subprocess
import threading
import time
from concurrent.futures import CancelledError

from billy_runtime.paths import CODE_ROOT
from billy_runtime.worker import progress as runtime_progress

from . import audio, config, session_events
from .agenda import delivery as agenda_delivery
from .bluetooth import controls as bluetooth_controls
from .bluetooth import mode as bluetooth_mode
from .logger import logger
from .movements import move_head, move_tail
from .status_led import (
    flash_status_led_state,
    get_status_led_state,
    set_status_led_state,
    status_led,
)
from .wifi_setup import PROJECT_ROOT, SetupHoldGesture, mark_setup_after_client


try:
    from gpiozero import Button
    from gpiozero.mixins import HoldThread

    gpiozero_available = True
except ImportError:
    gpiozero_available = False

if config.MOCKFISH or not gpiozero_available:
    # Mock button in mockfish mode or if gpiozero not available
    class MockButton:
        def __init__(self, pin, pull_up=True):
            self.pin = pin
            self.when_pressed = None
            self.is_pressed = False
            if config.MOCKFISH:
                logger.info(f"Mockfish: Button on pin {pin} mocked", "🐟")
            elif not gpiozero_available:
                logger.info(f"gpiozero not available: Button on pin {pin} mocked", "🐟")
                # Start thread to listen for Enter key using pynput
                import threading

                threading.Thread(target=self._listen, daemon=True).start()

        def _listen(self):
            # Use fallback input() method for mock button
            self._fallback_listen()

        def _fallback_listen(self):
            import sys

            if not sys.stdin.isatty():
                logger.warning(
                    "stdin is not a tty, mock button input not available", "⚠️"
                )
                return
            while True:
                try:
                    user_input = input("Press Enter to simulate button press: ")
                    if user_input == "" and self.when_pressed:
                        self.when_pressed()
                except (EOFError, KeyboardInterrupt):
                    break

        def close(self):
            pass

    Button = MockButton
from .movements import move_head
from .session_manager import BillySession
from .song_manager import song_manager


# Button and session globals
is_active = False
session_thread = None
interrupt_event = threading.Event()
session_instance: BillySession | None = None


def new_session(**kwargs):
    """The conversation object for the configured voice provider.

    With ``REALTIME_AI_PROVIDER=home-assistant`` Home Assistant's Assist
    pipeline answers through Billy's satellite connection instead of an AI
    provider session; it offers the same start/stop/interrupt surface.
    """
    if config.REALTIME_AI_PROVIDER == "home-assistant":
        from .ha_satellite.session import HaAssistSession

        return HaAssistSession(**kwargs)
    return BillySession(**kwargs)


def plays_wake_up_clip():
    """Whether a new conversation opens with a persona wake-up clip.

    Home Assistant Assist answers with its own pipeline voice, so a persona
    clip would only delay listening.
    """
    return config.REALTIME_AI_PROVIDER != "home-assistant"


wakeword_listener = None
last_button_time = 0
_button_was_pressed = False
_button_interrupt_armed = False
button_debounce_delay = 0.12  # seconds debounce against switch bounce
button_release_settle_delay = 0.20
SONG_MODE_WAKEWORD_RESUME_DELAY = 1.5  # let room echo/reverb decay before re-arming
_button_rearm_required = False
_button_released_since = 0.0
_button_state_lock = threading.Lock()
_setup_monitor_stop = threading.Event()
_shutdown_requested = threading.Event()
_setup_monitor_thread = None
_session_start_lock = threading.Lock()  # Lock to prevent concurrent session starts
_session_stop_lock = threading.Lock()  # Serializes stops requested from outside

# Session lifecycle bookkeeping for core.session_events listeners. Every
# session that starts gets exactly one session_ended, whichever way it ends.
_session_events_lock = threading.Lock()
_session_counter = 0
_current_session_id: int | None = None
_open_sessions: dict[int, str] = {}  # session id -> start source
_stop_sources: dict[int, str] = {}  # session id -> who asked it to stop

# Setup hardware button
button = Button(config.BUTTON_PIN, pull_up=True)


def _force_release_session_start_lock(reason: str):
    """Best-effort lock release to recover from stuck session threads."""
    if _session_start_lock.locked():
        try:
            _session_start_lock.release()
            logger.warning(f"Force-released session start lock ({reason})", "🧹")
        except RuntimeError:
            # Lock may have been released concurrently.
            pass


def _ensure_button_hold_thread():
    """Work around rare gpiozero race where _hold_thread becomes None."""
    if config.MOCKFISH or not gpiozero_available:
        return
    try:
        hold_thread = getattr(button, "_hold_thread", None)
        if hold_thread is None:
            button._hold_thread = HoldThread(button)
            logger.warning("Repaired gpiozero button hold thread", "🛠️")
    except Exception as e:
        logger.warning(f"Failed to repair button hold thread: {e}", "⚠️")


def _require_button_release():
    """Prevent a session-ending press from becoming a standby start press."""
    global _button_was_pressed, _button_rearm_required, _button_released_since
    with _button_state_lock:
        _button_was_pressed = True
        _button_rearm_required = True
        _button_released_since = 0.0


def _observe_button_level(pressed: bool, now: float | None = None):
    """Re-arm only after the physical switch has remained released."""
    global _button_was_pressed, _button_rearm_required, _button_released_since
    now = time.monotonic() if now is None else float(now)
    with _button_state_lock:
        if pressed:
            _button_released_since = 0.0
            return
        _button_was_pressed = False
        if not _button_rearm_required:
            return
        if _button_released_since <= 0.0:
            _button_released_since = now
            return
        if now - _button_released_since >= button_release_settle_delay:
            _button_rearm_required = False
            _button_released_since = 0.0


def is_billy_speaking():
    """Return True if Billy is playing audio (wake-up or response)."""
    if not audio.playback_done_event.is_set():
        return True
    return bool(not audio.playback_queue.empty())


def _is_wakeword_paused() -> bool:
    """Return True whenever wake-word should NOT touch the mic device."""
    if bluetooth_mode.active():
        # A Bluetooth session owns the microphone. The listener re-checks this
        # before opening the device on every cycle, so a resume arriving from a
        # session thread that is still tearing down idles here instead of
        # colliding on ALSA (-9985).
        return True
    if is_active:
        return True
    if _session_start_lock.locked():
        return True

    si = session_instance
    if si is None:
        return False

    try:
        if si.session_active.is_set():
            return True
    except Exception:
        pass

    try:
        if getattr(si.mic_manager, "mic_running", False):
            return True
    except Exception:
        pass

    return False


def _pause_wakeword_listener():
    global wakeword_listener
    listener = wakeword_listener
    if not listener:
        return
    try:
        listener.stop()
        logger.info("Wake-word listener paused for active session.", "⏸️")
    except Exception as e:
        logger.warning(f"Failed to pause wake-word listener: {e}", "⚠️")


def _resume_wakeword_listener():
    if _shutdown_requested.is_set() or not config.WAKE_WORD_ENABLED:
        return
    listener = wakeword_listener
    if not listener:
        return
    try:
        listener.start()
        logger.info("Wake-word listener resumed.", "▶️")
    except Exception as e:
        logger.warning(f"Failed to resume wake-word listener: {e}", "⚠️")


def _open_session_events(source: str) -> int:
    global _session_counter, _current_session_id
    with _session_events_lock:
        _session_counter += 1
        session_id = _session_counter
        _open_sessions[session_id] = source
        _current_session_id = session_id
    session_events.emit(
        session_events.SESSION_STARTED, session_id=session_id, source=source
    )
    return session_id


def _set_situation(text: str | None):
    with contextlib.suppress(Exception):
        from .session_manager import set_session_situation

        set_session_situation(text)


def _set_persona(name: str | None):
    with contextlib.suppress(Exception):
        from .session_manager import set_session_persona

        set_session_persona(name)


def _close_session_events(session_id: int | None):
    """Announce the end of ``session_id``; later calls for it do nothing."""
    global _current_session_id
    if session_id is None:
        return
    with _session_events_lock:
        source = _open_sessions.pop(session_id, None)
        stopped_by = _stop_sources.pop(session_id, None)
        was_current = _current_session_id == session_id
        if was_current:
            _current_session_id = None
    if was_current:
        _set_situation(None)
        _set_persona(None)
    if source is None:
        return
    session_events.emit(
        session_events.SESSION_ENDED,
        session_id=session_id,
        source=source,
        stopped_by=stopped_by,
    )


def _record_stop_source(source: str) -> int | None:
    with _session_events_lock:
        session_id = _current_session_id
        if session_id is not None:
            _stop_sources.setdefault(session_id, source)
    return session_id


def request_session_start(
    source: str,
    *,
    opening: dict | None = None,
    situation: str | None = None,
    persona: str | None = None,
    song: str | None = None,
) -> bool:
    """Start a conversation on behalf of ``source`` (for example a device).

    Same rules as any other non-button trigger: ignored while a session is
    already active or while another mode owns the audio path.

    ``opening`` makes Billy speak first instead of playing a wake-up clip, as
    an MQTT "say" does, but as a normal tracked session (session events,
    outside stop). Keys: ``text``; ``kind`` "literal" (say these words) or
    "prompt" (respond to this instruction); ``interactive`` True (listen
    afterwards), False (say it and end) or None (decide automatically).

    ``situation`` describes how this conversation came about (for example who
    called whom); it is added to Billy's instructions for this session only.

    ``persona`` uses that persona for this conversation only; the user's own
    persona returns when it ends. An unknown name keeps the user's persona.

    ``song`` plays that song instead of a conversation, as song mode does,
    with the same session events: the session ends when the song does, and
    request_session_stop() stops the song.
    """
    return trigger_session_start(
        source=source,
        opening=opening,
        situation=situation,
        persona=persona,
        song=song,
    )


def _opening_session_options(opening: dict | None) -> dict:
    """BillySession keyword arguments for an opening line; {} for none."""
    if not opening:
        return {}
    text = str(opening.get("text") or "").strip()
    if not text:
        return {}
    interactive = opening.get("interactive")
    options = {}
    announcement = opening.get("announcement")
    if announcement is not None and not plays_wake_up_clip():
        # A Home Assistant announcement a device rang for (HaAssistSession).
        options["announcement"] = announcement
    return options | {
        "kickoff_text": text,
        "kickoff_kind": "prompt" if opening.get("kind") == "prompt" else "literal",
        "kickoff_to_interactive": interactive is True,
        "autofollowup": (
            "always"
            if interactive is True
            else "never"
            if interactive is False
            else "auto"
        ),
    }


def _pickup_options(opening_options: dict, greets) -> dict:
    """Extra session options when a device was picked up for an opening.

    A device that greets on pickup (a phone's handset) rang for a prompt that
    the voice still has to work out: Billy greets the person first instead of
    leaving the line silent. A literal opening is already spoken at once.
    ``greets`` is only asked for prompt openings.
    """
    if opening_options.get("kickoff_kind") == "prompt" and greets():
        return {"greet_on_pickup": True}
    return {}


def request_session_stop(source: str) -> bool:
    """Stop the active conversation on behalf of ``source``.

    Safe to call when nothing is running and safe to call more than once or
    concurrently with the session ending by itself. The session's
    ``session_ended`` event reports ``stopped_by=source`` unless something
    else already asked it to stop. Returns True if there was something to stop.
    """
    _record_stop_source(source)
    with _session_stop_lock:
        if not (is_active or bool(session_thread and session_thread.is_alive())):
            return False
        logger.info(f"Stop requested by {source}.", "🛑")
        _stop_active_session()
    return True


def _stop_active_session():
    global is_active, session_thread, session_instance, _button_interrupt_armed

    _button_interrupt_armed = False
    interrupt_event.set()
    audio.stop_playback()

    if (
        session_instance
        and session_instance.loop
        and session_instance.loop.is_running()
    ):
        try:
            logger.info("Stopping active session...", "🛑")
            # A concurrent.futures.CancelledError is expected here, because the last
            # thing that BillySession.stop_session does is `await asyncio.sleep`,
            # and that will raise CancelledError because it's a logical place to
            # stop.
            with contextlib.suppress(CancelledError):
                future = asyncio.run_coroutine_threadsafe(
                    session_instance.stop_session(), session_instance.loop
                )
                # Add timeout to prevent hanging
                try:
                    future.result(timeout=5.0)  # Wait up to 5 seconds
                    logger.success("Session stopped.")
                except TimeoutError:
                    logger.warning("Session stop timeout, forcing cleanup")
                    with contextlib.suppress(Exception):
                        force_stop_future = asyncio.run_coroutine_threadsafe(
                            session_instance.request_stop(), session_instance.loop
                        )
                        force_stop_future.result(timeout=1.0)
                    with contextlib.suppress(Exception):
                        force_close_future = asyncio.run_coroutine_threadsafe(
                            session_instance._close_ws(timeout=0.5),
                            session_instance.loop,
                        )
                        force_close_future.result(timeout=2.0)
        except Exception as e:
            logger.warning(f"Error stopping session ({type(e)}): {e}")
        finally:
            # Always ensure cleanup
            session_instance = None
            # Wait for session thread to finish to ensure mic is fully closed
            if session_thread and session_thread.is_alive():
                logger.info("Waiting for session thread to finish...", "⏳")
                session_thread.join(timeout=2.0)
                if session_thread.is_alive():
                    logger.warning("Session thread did not finish in time", "⚠️")
                    # Do not keep the start lock blocked forever by a stuck thread.
                    _force_release_session_start_lock("session thread timeout")
    elif session_thread and session_thread.is_alive():
        # Song-mode playback has no BillySession/websocket to tear down; just
        # wait for the playback thread to notice the interrupt and exit.
        session_thread.join(timeout=2.0)
    is_active = False  # Ensure this is always set after stopping


def stop_for_takeover(reason: str = "bluetooth"):
    """Hand the audio path to another mode as fast as the session allows.

    _stop_active_session() on its own is not enough here. It can spend five
    seconds on stop_session(), another three on the force-close branch and two
    more joining the thread, which on an incoming call is that much dead air;
    and it returns while the thread may still be running, so the thread's
    cleanup can land in the middle of whatever took over.

    So pre-empt first and detach afterwards. request_stop() clears
    session_active and closes the websocket with a 0.5 s timeout, which makes
    run_stream break out of its loop and reach its own mic_manager.stop() -
    that is what actually frees the microphone, and it is the only part the
    caller is waiting for.

    Returns True if there was something to stop.
    """
    global session_thread, session_instance

    logger.info(f"Handing the audio path to {reason}...", "🔀")
    # First, and unconditionally: when Billy is idle it is the wake-word
    # listener that holds the capture device, and idle is the usual state for
    # an incoming call to interrupt. The listener would stand down on its own
    # once the mode flag is set, but only after it next checks, and this waits
    # for it to actually let go of the device.
    _pause_wakeword_listener()

    if not (is_active or bool(session_thread and session_thread.is_alive())):
        return False

    taken_over_session_id = _record_stop_source(reason)
    session = session_instance
    if session is not None and session.loop is not None:
        with contextlib.suppress(Exception):
            future = asyncio.run_coroutine_threadsafe(
                session.request_stop(), session.loop
            )
            future.result(timeout=1.0)

    _stop_active_session()

    if session_thread and session_thread.is_alive():
        # Detach it: its finally sees the global has moved on and skips the
        # cleanup that would otherwise land mid-call. The two things that
        # cleanup does which still need doing are done here instead, since
        # nothing else is going to do them.
        logger.info(f"Detaching session thread for {reason} takeover.", "🧹")
        session_thread = None
        session_instance = None
        move_head("off")
        _force_release_session_start_lock(f"{reason} takeover")
        # The detached thread may take a while to notice; listeners should
        # not have to wait for it to learn the session is over.
        _close_session_events(taken_over_session_id)
    return True


def resume_after_takeover():
    """Return to idle once another mode is done with the audio path.

    The mirror of stop_for_takeover(). Call it while the other mode still owns
    the hardware: the wake-word listener re-checks _is_wakeword_paused() before
    it touches the capture device, so re-arming early is safe and re-arming
    late would leave a window where neither mode is listening.
    """
    state = get_status_led_state()
    if state in {"stopping", "off"}:
        # The process is shutting down and stop_background_services() is what
        # called the other mode home. Re-arming anything now would open the
        # microphone on the way out.
        return
    if state != "error":
        # Published rather than set directly, so the LED and any MQTT listener
        # both learn the mode ended - the Bluetooth session announced itself
        # the same way when it took over.
        from .mqtt import mqtt_publish

        mqtt_publish("billy/state", "idle")
    _resume_wakeword_listener()
    logger.info("Waiting for button press...", "🕐")


def _handle_active_session_button_press(force_stop: bool = False):
    global _button_interrupt_armed

    logger.info("Button pressed during active session.", "🔁")

    # Once a button press has interrupted Billy, the next press is an explicit
    # request to leave the session. Keep this state for the whole session so the
    # result does not depend on how quickly the second press happens or whether
    # the provider has finished updating its turn flags yet.
    if force_stop or _button_interrupt_armed:
        logger.info("Second button press. Ending session.", "🛑")
        _require_button_release()
        _stop_active_session()
        return

    if (
        session_instance
        and session_instance.loop
        and session_instance.is_assistant_turn()
    ):
        try:
            _button_interrupt_armed = True
            logger.info("Assistant is speaking. Handing turn back to user...", "🎙️")
            # Stop audible output synchronously in the GPIO callback. The
            # websocket cancellation and mic handoff can finish asynchronously,
            # but the physical button must always feel immediate.
            audio.stop_playback()
            future = asyncio.run_coroutine_threadsafe(
                session_instance.interrupt_to_user_turn(source="button"),
                session_instance.loop,
            )

            def handoff_done(completed_future):
                try:
                    completed_future.result()
                    logger.success("Turn handed back to user (mic open).")
                except Exception as e:
                    logger.warning(
                        f"Turn handoff failed, stopping session instead: {e}"
                    )
                    # A Future callback can run on the session event-loop thread;
                    # stop from a separate thread so waiting for that loop cannot
                    # deadlock it.
                    threading.Thread(
                        target=_stop_active_session,
                        daemon=True,
                    ).start()

            future.add_done_callback(handoff_done)
            return
        except Exception as e:
            logger.warning(f"Turn handoff failed, stopping session instead: {e}")

    if config.RUN_MODE == "song":
        logger.info("Button pressed during song playback. Stopping song.", "🛑")
    else:
        logger.info("Billy is listening. Ending session.", "🛑")
    _require_button_release()
    _stop_active_session()


def trigger_session_start(
    source: str = "button",
    opening: dict | None = None,
    situation: str | None = None,
    persona: str | None = None,
    song: str | None = None,
):
    global \
        is_active, \
        session_thread, \
        interrupt_event, \
        session_instance, \
        _button_interrupt_armed

    if _shutdown_requested.is_set():
        return False
    if agenda_delivery.answer_ringing(source):
        # Billy's alarm bell: this stops it, and its own message follows.
        logger.info(f"Alarm answered ({source}).", "⏰")
        return False
    if bluetooth_mode.active():
        # Above the is_active branch on purpose: during a Bluetooth session
        # there is no BillySession to interrupt, and routing the press into
        # _handle_active_session_button_press() would call is_assistant_turn()
        # on None. Physical presses are handled by on_button() before reaching
        # here; wake-word, MQTT and UI triggers must not control the phone.
        logger.info(
            f"Ignoring {source} trigger: Bluetooth audio owns the speaker and mic.",
            "🔕",
        )
        return False

    bluetooth_controls.clear_resume()
    if is_active:
        if source == "button":
            _handle_active_session_button_press()
        elif source == "button-double":
            _handle_active_session_button_press(force_stop=True)
        else:
            logger.info(
                f"Ignoring {source} trigger while session is already active.", "🔕"
            )
        return False

    # Use lock to prevent concurrent session starts (but allow interruption above)
    if not _session_start_lock.acquire(blocking=False):
        # Recovery path: if no active session is running, try to clear a stale lock/thread.
        if not is_active:
            logger.warning(
                "Session start lock busy while inactive; attempting recovery", "🧯"
            )
            if session_thread and session_thread.is_alive():
                interrupt_event.set()
                audio.stop_playback()
                if session_instance and session_instance.loop:
                    try:
                        future = asyncio.run_coroutine_threadsafe(
                            session_instance.stop_session(), session_instance.loop
                        )
                        with contextlib.suppress(Exception):
                            future.result(timeout=1.5)
                    except Exception as e:
                        logger.warning(
                            f"Stale-session stop during recovery failed: {e}", "⚠️"
                        )
                session_thread.join(timeout=1.0)
            if session_thread and session_thread.is_alive():
                logger.warning(
                    "Session thread still alive during recovery; forcing stale cleanup",
                    "⚠️",
                )
            # Always attempt to recover lock here; stale thread may linger but should not
            # block new button presses indefinitely.
            session_instance = None
            session_thread = None
            _force_release_session_start_lock("inactive stale lock recovery")
            if _session_start_lock.acquire(blocking=False):
                logger.info("Recovered stale session lock; continuing start", "✅")
            else:
                logger.warning("Could not recover session lock yet, try again", "⚠️")
                return False
        else:
            logger.warning(
                f"Session start already in progress, ignoring {source} trigger", "⚠️"
            )
            return False

    try:
        _pause_wakeword_listener()

        # Ensure previous session thread is fully finished before starting new one
        if session_thread and session_thread.is_alive():
            logger.warning("Previous session thread still running, waiting...", "⏳")
            session_thread.join(timeout=2.0)
            if session_thread.is_alive():
                logger.warning(
                    "Previous session thread did not finish, attempting forced stop",
                    "⚠️",
                )
                if session_instance and session_instance.loop:
                    with contextlib.suppress(Exception):
                        future = asyncio.run_coroutine_threadsafe(
                            session_instance.request_stop(), session_instance.loop
                        )
                        future.result(timeout=1.0)
                    with contextlib.suppress(Exception):
                        future = asyncio.run_coroutine_threadsafe(
                            session_instance._close_ws(timeout=0.5),
                            session_instance.loop,
                        )
                        future.result(timeout=2.0)
                session_thread.join(timeout=1.5)
                if session_thread.is_alive():
                    if not is_active:
                        logger.warning(
                            "Detaching stale inactive session thread and continuing",
                            "🧹",
                        )
                        session_thread = None
                        session_instance = None
                    else:
                        logger.error(
                            "Previous session thread did not finish, aborting new session",
                            "❌",
                        )
                        _session_start_lock.release()
                        return False

        if _shutdown_requested.is_set():
            _session_start_lock.release()
            return False
        audio.ensure_playback_worker_started(config.CHUNK_MS)
        _button_interrupt_armed = False
        is_active = True
        interrupt_event = threading.Event()  # Fresh event for each session
        _set_situation(situation)
        _set_persona(persona)
        my_session_id = _open_session_events(source)

        if song or config.RUN_MODE == "song":
            logger.info(
                f"{source} trigger received: playing {song}."
                if song
                else f"{source} trigger received (song mode). Playing a song...",
                "🎵",
            )

            def run_session():
                global is_active, _button_interrupt_armed
                my_thread = threading.current_thread()
                try:
                    if _shutdown_requested.is_set():
                        return
                    song_name = song or song_manager.pick_random_song()
                    if not song_name:
                        logger.warning(
                            "Song mode is active, but no songs are available.", "⚠️"
                        )
                        return
                    asyncio.run(
                        audio.play_song(song_name, interrupt_event=interrupt_event)
                    )
                except Exception as e:
                    logger.error(f"Song playback error: {e}")
                finally:
                    # A thread that got "detached" (trigger_session_start()
                    # gave up waiting for it and reassigned/cleared the
                    # session_thread global to start a newer session) must
                    # not run this cleanup - it would stop the *new*
                    # session's head move, clear its is_active flag, and
                    # release the lock the new session is actively holding,
                    # letting a third session start prematurely on top of it.
                    if session_thread is not my_thread:
                        logger.info(
                            "Detached song session finished; skipping cleanup "
                            "(a newer session is active)",
                            "🧹",
                        )
                        _close_session_events(my_session_id)
                        return
                    move_head("off")
                    is_active = False
                    _button_interrupt_armed = False
                    if get_status_led_state() not in {"error", "stopping", "off"}:
                        set_status_led_state("idle")
                    # Songs are louder/more bass-heavy than short TTS clips and the
                    # wake-word listener has no echo cancellation at all (unlike a
                    # BillySession, which has AEC while a response plays) - give
                    # room reverb time to decay so it doesn't false-trigger on the
                    # song's own tail and immediately start another one.
                    time.sleep(SONG_MODE_WAKEWORD_RESUME_DELAY)
                    _resume_wakeword_listener()
                    logger.info("Waiting for button press...", "🕐")
                    with contextlib.suppress(Exception):
                        _session_start_lock.release()
                    _close_session_events(my_session_id)

        else:
            opening_options = _opening_session_options(opening)
            if opening_options:
                # Billy speaks first, so there is no wake-up clip to wait for.
                audio.playback_done_event.set()
                set_status_led_state("starting")
                logger.info(f"{source} trigger received with an opening line.", "🗣️")
            elif not plays_wake_up_clip():
                audio.playback_done_event.set()
                set_status_led_state("starting")
                logger.info(f"{source} trigger received. Listening...", "🎤")
            else:
                # Clear the playback done event so session waits for wake-up sound
                audio.playback_done_event.clear()
                logger.info(
                    "🔧 playback_done_event cleared (waiting for wake-up sound)", "🔧"
                )
                set_status_led_state("starting")
                threading.Thread(
                    target=audio.play_random_wake_up_clip, daemon=True
                ).start()
                logger.info(f"{source} trigger received. Listening...", "🎤")

            def run_session():
                global session_instance, is_active, _button_interrupt_armed
                my_thread = threading.current_thread()
                try:
                    session_options = dict(opening_options)
                    if opening_options:
                        from .devices import device_greets

                        session_options.update(
                            _pickup_options(
                                opening_options, lambda: device_greets(source)
                            )
                        )
                    if source == "wake-word" and not plays_wake_up_clip():
                        from .wakeword import wake_word_phrase

                        session_options["wake_word_phrase"] = wake_word_phrase()
                    elif (
                        not opening_options
                        and not plays_wake_up_clip()
                        and config.HA_SATELLITE_GREETING
                    ):
                        from .devices import device_greets

                        if device_greets(source):
                            session_options["greeting"] = config.HA_SATELLITE_GREETING
                    session_instance = new_session(
                        interrupt_event=interrupt_event, **session_options
                    )
                    if opening_options.get("autofollowup") == "never":
                        session_instance.run_mode = "dory"  # one-and-done
                    if _shutdown_requested.is_set():
                        return
                    session_instance.last_activity[0] = time.time()
                    asyncio.run(session_instance.start())
                except ValueError as e:
                    if "Realtime AI provider" in str(e) and "not found" in str(e):
                        logger.error(
                            f"Session error: {e} - no API key configured for this "
                            "provider (check OPENAI_API_KEY/XAI_API_KEY in .env)"
                        )
                        from .session.error_handler import play_standalone_error_sound

                        asyncio.run(play_standalone_error_sound("error", str(e)))
                    else:
                        logger.error(f"Session error: {e}")
                except Exception as e:
                    logger.error(f"Session error: {e}")
                finally:
                    # A detached thread - one that trigger_session_start() or a
                    # takeover gave up waiting for, and cleared/reassigned the
                    # session_thread global to move on from - must not run this
                    # cleanup. Arriving late, it would clear the *successor's*
                    # is_active flag, reset the status LED out from under it,
                    # resume the wake-word listener on top of whatever now owns
                    # the microphone, and release a start lock it no longer
                    # holds. The song path above has guarded this since song
                    # mode landed; this path never did, and a Bluetooth
                    # takeover makes the window routine rather than rare.
                    if session_thread is not my_thread:
                        logger.info(
                            "Detached session finished; skipping cleanup "
                            "(something newer owns the audio path)",
                            "🧹",
                        )
                        _close_session_events(my_session_id)
                        return
                    move_head("off")
                    is_active = False
                    _button_interrupt_armed = False
                    session_instance = None  # Clear reference
                    if get_status_led_state() not in {"error", "stopping", "off"}:
                        set_status_led_state("idle")
                    # Give ALSA a short moment to release the capture handle.
                    time.sleep(0.3)
                    _resume_wakeword_listener()
                    logger.info("Waiting for button press...", "🕐")
                    # Release lock when session finishes
                    with contextlib.suppress(Exception):
                        _session_start_lock.release()  # Lock might already be released
                    _close_session_events(my_session_id)

        session_thread = threading.Thread(target=run_session, daemon=True)
        session_thread.start()
        # Lock will be released by the session thread when it finishes
        return True
    except Exception as e:
        # If anything goes wrong, release the lock
        logger.error(f"Error starting session: {e}")
        if not (session_thread and session_thread.is_alive()):
            is_active = False
            with _session_events_lock:
                failed_session_id = _current_session_id
            _close_session_events(failed_session_id)
        with contextlib.suppress(Exception):
            _session_start_lock.release()
        return False


def on_wake_word():
    trigger_session_start(source="wake-word")


def on_button(source: str = "gpio-edge"):
    global last_button_time, _button_was_pressed, _button_released_since

    now = time.time()
    with _button_state_lock:
        if _button_rearm_required:
            # A release/rebound from the press that ended the previous session
            # must not be interpreted as a new standby trigger.
            _button_was_pressed = True
            _button_released_since = 0.0
            return
        if _button_was_pressed:
            return
        if now - last_button_time < button_debounce_delay:
            return  # Ignore very quick repeat presses (debounce)
        last_button_time = now
        _button_was_pressed = True

    if source == "poll":
        logger.warning(
            "Button press recovered by GPIO polling fallback.",
            "🛠️",
        )

    if not bluetooth_controls.handle_button(ai_active=is_active):
        trigger_session_start(source="button")


def _force_wifi_setup():
    """Reuse the installed onboarding flow without waiting for a reboot."""
    _require_button_release()
    logger.info("Button held for 10 seconds. Opening Wi-Fi setup hotspot.", "📶")
    status_led.set_wifi_setup_starting(True)
    # Saving a network from this hotspot needs a reboot; see wifi_setup.
    mark_setup_after_client()
    try:
        subprocess.run(
            [
                "sudo",
                "-n",
                "bash",
                # This release's script, for the installation: one made
                # before 2.9 keeps an old copy (billy_runtime/wifi_service.py).
                str(CODE_ROOT / "setup" / "wifi_check.sh"),
                "--force-offline",
                f"--project-root={PROJECT_ROOT}",
            ],
            cwd=PROJECT_ROOT,
            check=True,
            timeout=120,
        )
        from billy_runtime import theme

        logger.success(
            f"Wi-Fi setup hotspot opened: {theme.load()['hotspot_ssid']}", "📶"
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.error(f"Could not open Wi-Fi setup hotspot: {exc}")
        flash_status_led_state("error", 5.0)
    finally:
        status_led.set_wifi_setup_starting(False)


def _monitor_setup_hold():
    # A separate worker keeps the gesture available even while a normal button
    # callback is waiting for session startup or cleanup.
    gesture = SetupHoldGesture()
    while not _setup_monitor_stop.is_set():
        try:
            if gesture.observe(bool(button.is_pressed), time.monotonic()):
                _force_wifi_setup()
        except Exception as exc:
            logger.verbose(f"Wi-Fi setup button monitoring skipped: {exc}", "ℹ️")
        _setup_monitor_stop.wait(0.05)


def stop_background_services():
    global wakeword_listener
    from .bluetooth import watcher as bluetooth_watcher

    _shutdown_requested.set()
    # Before the playback worker is retired: a live session would otherwise
    # keep handing frames to a queue nothing is draining.
    bluetooth_watcher.stop()
    bluetooth_controls.clear_resume()
    _setup_monitor_stop.set()
    if wakeword_listener:
        wakeword_listener.stop()
        wakeword_listener = None
    _stop_active_session()


def start_loop(*, on_ready=None):
    global wakeword_listener, _button_was_pressed, _setup_monitor_thread

    if (
        not config.MOCKFISH
        and gpiozero_available
        and (_setup_monitor_thread is None or not _setup_monitor_thread.is_alive())
    ):
        _setup_monitor_stop.clear()
        _setup_monitor_thread = threading.Thread(
            target=_monitor_setup_hold, daemon=True
        )
        _setup_monitor_thread.start()

    # main() initializes audio before starting any hardware consumers.
    _ensure_button_hold_thread()

    if config.FLAP_ON_BOOT:
        logger.info("Starting Billy startup animation", "🎭")
        move_head("on")
        time.sleep(0.5)
        move_tail(0.3)
        move_tail(0.3)
        move_head("off")
        time.sleep(0.5)
        move_tail(0.3)
        move_tail(0.3)
        logger.info("Billy startup animation complete", "✅")

    button.when_pressed = on_button

    if config.WAKE_WORD_ENABLED:
        try:
            from .wakeword.listener import LocalWakeWordListener

            wakeword_listener = LocalWakeWordListener(
                backend=config.WAKE_WORD_BACKEND,
                callback=on_wake_word,
                is_session_active=_is_wakeword_paused,
                cooldown_seconds=config.WAKE_WORD_COOLDOWN_SECONDS,
                device_index=audio.MIC_DEVICE_INDEX,
                capture_rate=audio.MIC_RATE,
                capture_channels=audio.MIC_CHANNELS,
                porcupine_access_key=config.PORCUPINE_ACCESS_KEY,
                porcupine_keyword_path=config.WAKE_WORD_PORCUPINE_KEYWORD_PATH,
                porcupine_sensitivity=config.WAKE_WORD_PORCUPINE_SENSITIVITY,
                openwakeword_model_path=config.WAKE_WORD_OPENWAKEWORD_MODEL_PATH,
                openwakeword_threshold=config.WAKE_WORD_OPENWAKEWORD_THRESHOLD,
                openwakeword_melspec_model_path=config.WAKE_WORD_OPENWAKEWORD_MELSPEC_MODEL_PATH,
                openwakeword_embedding_model_path=config.WAKE_WORD_OPENWAKEWORD_EMBEDDING_MODEL_PATH,
            )
            wakeword_listener.start()
        except Exception as e:
            logger.warning(f"Wake-word listener failed to start: {e}", "⚠️")

    set_status_led_state("idle")
    if on_ready is not None:
        on_ready()

    logger.info(
        "Ready. Press button to start a voice session. Press Ctrl+C to quit.", "🎦"
    )
    logger.info("Waiting for button press...", "🕐")
    if config.MOCKFISH:
        logger.info("Mockfish mode: use Enter to simulate button press", "🐟")
        try:
            while True:
                import select
                import sys

                while not select.select([sys.stdin], [], [], 2)[0]:
                    runtime_progress()
                runtime_progress()
                input("Press Enter to simulate button press: ")
                button.is_pressed = True
                on_button()
                button.is_pressed = False
                _observe_button_level(False)
        except KeyboardInterrupt:
            pass
    else:
        while True:
            runtime_progress()
            _ensure_button_hold_thread()
            # gpiozero normally supplies the falling-edge callback. Polling the
            # level as well makes the physical control recover if its callback
            # worker misses an edge or stops after a long-running handler.
            try:
                pressed = bool(button.is_pressed)
                if pressed:
                    on_button(source="poll")
                    _observe_button_level(True)
                else:
                    _observe_button_level(False)
            except Exception as e:
                logger.verbose(f"Button polling skipped: {e}", "ℹ️")
            time.sleep(0.02)
