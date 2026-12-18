from __future__ import annotations

import asyncio
import base64
import glob
import json
import os
import random
import re
import threading
import time
import wave
from queue import Queue

import numpy as np
import sounddevice as sd
from scipy.signal import butter, resample, resample_poly, sosfilt

from . import movements
from .config import (
    AEC_ENABLED,
    CHUNK_MS,
    MIC_PREFERENCE,
    PLAYBACK_VOLUME,
    SPEAKER_PREFERENCE,
    TEXT_ONLY_MODE,
)
from .echo_canceller import EchoCanceller
from .logger import logger
from .movements import (
    flap_from_pcm_chunk,
    interlude,
    move_head,
    move_tail_async,
)
from .playback_queue import PlaybackError as PlaybackError
from .playback_queue import PlaybackQueue


# === Audio Device Globals ===
MIC_DEVICE_INDEX = None
MIC_RATE = None
MIC_CHANNELS = 2
OUTPUT_DEVICE_INDEX = None
OUTPUT_CHANNELS = 2
OUTPUT_RATE = None
CHUNK_SIZE = None
WAKE_UP_DIR = "sounds/wake-up/custom"
WAKE_UP_DIR_DEFAULT = "sounds/wake-up/default"
RESPONSE_HISTORY_DIR = "sounds/response-history"
os.makedirs(RESPONSE_HISTORY_DIR, exist_ok=True)

playback_queue = PlaybackQueue()
head_move_queue = Queue()
tail_move_queue = Queue()
# List of (start_seconds, duration_seconds) windows during which mouth-flap
# driving is suppressed. Unlike head/tail moves this isn't a one-shot fire -
# checked by song-position on every chunk, so it's a plain list, not a Queue.
mouth_mute_windows = []
playback_done_event = threading.Event()
_playback_thread = None
_playback_shutdown = threading.Event()
_playback_start_lock = threading.Lock()
_playback_output_latency_seconds = 0.0
last_played_time = time.time()
song_mode = False
beat_length = 0.5
compensate_tail_beats = 0.0
# Drum-triggered tail-flap beat tracking, read/written by the persistent
# playback_worker() thread and reset per-song by reset_for_new_song().
next_beat_time = 0.0
drums_peak = 0.0
drums_peak_time = 0.0
song_mouth_threshold = 1500
song_tail_threshold = 1500
song_mouth_articulation = None  # None = fall back to the current persona's setting

# A play_song() call whose session_thread couldn't be stopped in time gets
# "detached" by button.py (session_thread = None) rather than actually
# killed - Python can't forcibly kill a thread. Without this, that orphaned
# call keeps feeding the shared playback_queue and reading/writing the
# song_* globals above right alongside whatever song starts next, causing
# audible glitches, drum-tail detection silently breaking (wrong thresholds),
# or the new song's "wait for completion" loop hanging on a queue a zombie
# keeps refilling. Same pattern as echo_canceller's render generation.
_song_generation_lock = threading.Lock()
_song_generation = 0


def begin_song_generation() -> int:
    """Claim a new song-playback epoch; invalidates any earlier one."""
    global _song_generation
    with _song_generation_lock:
        _song_generation += 1
        return _song_generation


def is_current_song_generation(generation: int) -> bool:
    with _song_generation_lock:
        return generation == _song_generation


PROVIDER_MIC_RATE = 24000
PROVIDER_OUTPUT_RATE = 24000

echo_canceller = EchoCanceller(AEC_ENABLED)


def echo_cancellation_active() -> bool:
    """Return whether AEC initialized successfully and barge-in is safe."""
    return echo_canceller.initialize() and echo_canceller.healthy


def recover_echo_cancellation() -> bool:
    """Allow one recovery attempt at the start of a new AI session, never in a callback."""
    return echo_canceller.recover()


def process_mic_with_aec(samples, *, render_active=True):
    return echo_canceller.process_capture(
        samples,
        MIC_RATE or PROVIDER_MIC_RATE,
        render_active=render_active,
    )


def aec_voice_detected() -> bool | None:
    """Return WebRTC VAD's latest decision on the echo-cancelled mic frame."""
    return echo_canceller.voice_detected


def aec_playback_reference_level() -> float | None:
    return echo_canceller.playback_reference_level()


def aec_playback_similarity() -> float | None:
    """Return gain-independent similarity of cleaned mic to Billy's playback."""
    return echo_canceller.playback_similarity


def set_aec_capture_latency(seconds):
    echo_canceller.set_capture_latency(seconds)


def set_aec_render_latency(seconds):
    echo_canceller.set_render_latency(seconds)


def begin_aec_playback_generation() -> int:
    """Start a new isolated speaker-reference generation."""
    return echo_canceller.begin_render_generation()


def is_current_aec_playback_generation(generation: int) -> bool:
    return echo_canceller.is_current_render_generation(generation)


def aec_heard_audio_ms(generation=None) -> int:
    return echo_canceller.heard_audio_ms(generation)


def mic_input_samples_for_meter(indata):
    """Return the input samples used for local mic RMS/threshold decisions."""
    return indata[:, 0] if getattr(indata, "ndim", 1) > 1 else indata


def calculate_input_rms(indata) -> float:
    """Calculate RMS in int16-equivalent units so thresholds stay on 0-32768 scale."""
    samples = mic_input_samples_for_meter(indata)
    samples_f32 = samples.astype(np.float32, copy=False)
    rms = float(np.sqrt(np.mean(np.square(samples_f32))))
    if np.issubdtype(samples.dtype, np.floating):
        max_abs = float(np.max(np.abs(samples_f32))) if samples_f32.size else 0.0
        if max_abs <= 1.5:
            rms *= 32768.0
    return rms


def _normalize_device_preference(value: str) -> str:
    normalized = (value or "").strip().lower()
    normalized = re.sub(r"\s*\(hw:\d+,\d+\)\s*", " ", normalized)
    normalized = re.sub(r"\s*\(#\d+\)\s*", " ", normalized)
    return re.sub(r"\s+", " ", normalized).strip()


def _parse_hw_card_index(name: str) -> int | None:
    match = re.search(r"\(hw\s*:\s*(\d+)\s*,\s*\d+\)", name or "", re.IGNORECASE)
    if not match:
        return None
    try:
        return int(match.group(1))
    except Exception:
        return None


def _usb_path_for_card(card_index: int | None) -> str | None:
    if card_index is None:
        return None
    try:
        sysfs = f"/sys/class/sound/card{card_index}/device"
        real = os.path.realpath(sysfs)
        base = os.path.basename(real).split(":", 1)[0]
        if re.match(r"^\d+-\d+(?:\.\d+)*$", base):
            return base
        return None
    except Exception:
        return None


def _preference_matches_device(preference: str, device_name: str) -> bool:
    if not preference:
        return True
    if preference.lower().startswith("usbpath:"):
        wanted = preference.split(":", 1)[1].strip().lower()
        card_index = _parse_hw_card_index(device_name)
        actual = (_usb_path_for_card(card_index) or "").lower()
        return bool(wanted and actual and wanted == actual)
    pref_norm = _normalize_device_preference(preference)
    name_norm = _normalize_device_preference(device_name)
    return pref_norm in name_norm or name_norm in pref_norm


def _preference_is_exact(preference: str, device_name: str) -> bool:
    """The device's name is the preference itself, not merely contains it."""
    if not preference or preference.lower().startswith("usbpath:"):
        return False
    return _normalize_device_preference(preference) == _normalize_device_preference(
        device_name
    )


def _only_usb_device(devices, channels_key: str, preference: str, role: str):
    """Fall back from a saved USB port that no longer matches to the only USB device.

    A USB port selection stops matching when the device moves to another port or
    an SD card image is used in another build. With exactly one USB device of
    that kind there is nothing to confuse it with; with several, the caller
    still refuses to guess.
    """
    if not (preference or "").lower().startswith("usbpath:"):
        return None
    candidates: dict[str, int] = {}
    for index, device in enumerate(devices):
        if device[channels_key] <= 0:
            continue
        path = _usb_path_for_card(_parse_hw_card_index(str(device["name"])))
        if path:
            candidates.setdefault(path, index)
    if len(candidates) != 1:
        return None
    ((path, index),) = candidates.items()
    logger.warning(
        f"The saved {role} USB port ({preference.split(':', 1)[1].strip()}) has no "
        f"{role}; using the only USB {role}, on port {path}. Select it in "
        "Settings > Audio to save this port."
    )
    return index


def _pick_mic_rate(device_index: int, channels: int, preferred_rate=PROVIDER_MIC_RATE):
    for rate in [preferred_rate, 48000, 44100]:
        try:
            sd.check_input_settings(
                device=device_index, samplerate=rate, channels=channels, dtype="int16"
            )
        except Exception:
            continue
        return rate
    raise RuntimeError("Failed to pick mic rate")


def detect_devices(debug=False):
    """Select by preference before probing, publishing settings only on success."""
    global MIC_DEVICE_INDEX, MIC_RATE, MIC_CHANNELS, CHUNK_SIZE
    global OUTPUT_DEVICE_INDEX, OUTPUT_RATE, OUTPUT_CHANNELS

    devices = sd.query_devices()
    logger.info("Enumerating audio devices...", "🔢")
    mic_index = output_index = None
    # A device named exactly like the preference wins over a looser match: a
    # preference "billy_phone_mic" must not land on a device called "mic"
    # just because that one is listed first.
    mic_exact = output_exact = None
    for index, device in enumerate(devices):
        name = str(device["name"])
        if debug:
            logger.verbose(
                f"  {index}: {name} (inputs: {device['max_input_channels']}, "
                f"outputs: {device['max_output_channels']})"
            )
        if (
            mic_index is None
            and device["max_input_channels"] > 0
            and _preference_matches_device(MIC_PREFERENCE, name)
        ):
            mic_index = index
        if (
            output_index is None
            and device["max_output_channels"] > 0
            and _preference_matches_device(SPEAKER_PREFERENCE, name)
        ):
            output_index = index
        if (
            mic_exact is None
            and device["max_input_channels"] > 0
            and _preference_is_exact(MIC_PREFERENCE, name)
        ):
            mic_exact = index
        if (
            output_exact is None
            and device["max_output_channels"] > 0
            and _preference_is_exact(SPEAKER_PREFERENCE, name)
        ):
            output_exact = index
    if mic_exact is not None:
        mic_index = mic_exact
    if output_exact is not None:
        output_index = output_exact
    if mic_index is None:
        mic_index = _only_usb_device(
            devices, "max_input_channels", MIC_PREFERENCE, "microphone"
        )
    if output_index is None and not TEXT_ONLY_MODE:
        output_index = _only_usb_device(
            devices, "max_output_channels", SPEAKER_PREFERENCE, "speaker"
        )

    if mic_index is None:
        raise RuntimeError(
            f"The configured microphone ({MIC_PREFERENCE!r}) is not available. "
            "Check the USB connection, then open Settings > Audio "
            "(/settings/audio), select the connected microphone, save settings "
            "and restart Billy. A saved USB port selection may no longer match "
            "after moving devices or restoring an SD card image."
        )
    if output_index is None and not TEXT_ONLY_MODE:
        raise RuntimeError(
            f"The configured speaker ({SPEAKER_PREFERENCE!r}) is not available. "
            "Check the USB connection, then open Settings > Audio "
            "(/settings/audio), select the connected speaker, save settings "
            "and restart Billy. A saved USB port selection may no longer match "
            "after moving devices or restoring an SD card image."
        )
    mic_channels = devices[mic_index]["max_input_channels"]
    mic_rate = _pick_mic_rate(mic_index, mic_channels)
    if output_index is not None and not TEXT_ONLY_MODE:
        # Both AI and Bluetooth render 48 kHz stereo. Fail before either starts.
        sd.check_output_settings(
            device=output_index, samplerate=48000, channels=2, dtype="int16"
        )
    MIC_DEVICE_INDEX, MIC_CHANNELS, MIC_RATE = mic_index, mic_channels, mic_rate
    CHUNK_SIZE = int(mic_rate * CHUNK_MS / 1000)
    OUTPUT_DEVICE_INDEX = output_index
    OUTPUT_RATE = 48000 if output_index is not None else None
    OUTPUT_CHANNELS = 2 if output_index is not None else 0
    logger.success(f"Input device index {mic_index} selected.")
    if output_index is not None:
        logger.success(f"Output device index {output_index} selected.")
    if mic_rate != PROVIDER_MIC_RATE:
        logger.info(
            f"Mic capture at {mic_rate}Hz; resampling to {PROVIDER_MIC_RATE}Hz."
        )


def initialize_devices():
    """Verify selected streams can open before background audio users start."""
    detect_devices(debug=True)
    with sd.InputStream(
        device=MIC_DEVICE_INDEX,
        samplerate=MIC_RATE,
        channels=MIC_CHANNELS,
        dtype="int16",
        blocksize=CHUNK_SIZE,
    ):
        if not TEXT_ONLY_MODE:
            with sd.OutputStream(
                device=OUTPUT_DEVICE_INDEX,
                samplerate=48000,
                channels=2,
                dtype="int16",
            ):
                pass
    echo_cancellation_active()


# === External PCM mouth driver ===
# Songs flap the mouth from an isolated vocals stem. Bluetooth media is a full
# mix, so a raw envelope flaps on bass and kick as hard as on voice. Restricting
# the flap signal to the speech band is the closest real-time equivalent: it
# leaves speech essentially untouched and drops the low end music flaps on.
VOICE_BAND_HZ = (300.0, 3400.0)
_voice_band_sos = None
_voice_band_state = None


def reset_voice_band():
    """Drop filter history so a new stream never inherits the previous tail."""
    global _voice_band_state
    _voice_band_state = None


def voice_band(mono):
    global _voice_band_sos, _voice_band_state
    if _voice_band_sos is None:
        _voice_band_sos = butter(4, VOICE_BAND_HZ, btype="band", fs=48000, output="sos")
    if _voice_band_state is None:
        _voice_band_state = np.zeros((_voice_band_sos.shape[0], 2))
    filtered, _voice_band_state = sosfilt(
        _voice_band_sos, mono.astype(np.float32), zi=_voice_band_state
    )
    return np.clip(filtered, -32768, 32767).astype(np.int16)


def render_external_pcm(stream, mono, canceller):
    """Render 48 kHz external PCM with Billy's AEC reference and mouth driver.

    The isolated Bluetooth prototype owns the physical output stream. Keep this
    path free of AI generation and song side effects so it can later be used by
    the central mode manager.
    """
    mono = np.clip(
        np.asarray(mono, dtype=np.float32) * PLAYBACK_VOLUME, -32768, 32767
    ).astype(np.int16)
    stereo = np.repeat(mono[:, None], 2, axis=1)
    canceller.feed_render(mono, 48000)
    # CHUNK_MS, not the 20 ms frame length, so flap duration can reach the
    # same ceiling as the song path instead of being clamped shorter.
    flap_from_pcm_chunk(voice_band(mono), sample_rate=48000, chunk_ms=CHUNK_MS)
    started = time.monotonic()
    stream.write(stereo)
    canceller.mark_render_written(len(mono), 48000, write_started_at=started)


def playback_worker(chunk_ms):
    global last_played_time
    global song_start_time
    global _playback_output_latency_seconds
    # This worker is a single persistent thread for the process's whole
    # lifetime (see ensure_playback_worker_started() - it only ever starts
    # once), but reset_for_new_song() runs fresh at the top of every
    # play_song() call and is meant to zero these out per-song. They must be
    # the same globals reset_for_new_song() resets, not locals re-initialized
    # only on this function's first (and only) call - otherwise next_beat_time
    # keeps climbing from song 1's playback and is never caught up to by a
    # later, shorter song's elapsed time, so its drum-triggered tail flaps
    # silently never fire past the first song played since a restart.
    global next_beat_time, drums_peak, drums_peak_time

    interlude_counter = 0
    interlude_target = random.randint(150000, 300000)
    head_move_active = False
    head_move_end_time = 0
    next_head_move = None

    try:
        with sd.OutputStream(
            samplerate=48000, channels=2, dtype='int16', device=OUTPUT_DEVICE_INDEX
        ) as stream:
            try:
                _playback_output_latency_seconds = max(
                    0.0, float(getattr(stream, "latency", 0.0) or 0.0)
                )
            except (TypeError, ValueError):
                _playback_output_latency_seconds = 0.0
            set_aec_render_latency(_playback_output_latency_seconds)
            logger.info("Output stream opened", "🔈")
            while True:
                item = playback_queue.get()
                try:
                    if _playback_shutdown.is_set():
                        break
                    now = time.time()

                    if head_move_active and now >= head_move_end_time:
                        move_head("off")
                        movements.head_out = False
                        head_move_active = False
                        if movements.MOTORS_ENABLED:
                            logger.verbose("🛑 Head move ended")

                    if not head_move_active and not head_move_queue.empty():
                        move_time, move_duration = head_move_queue.queue[0]  # peek
                        if now - song_start_time >= move_time:
                            head_move_queue.get()
                            move_head("on")
                            movements.head_out = True
                            head_move_active = True
                            head_move_end_time = now + move_duration
                            if movements.MOTORS_ENABLED:
                                logger.verbose(
                                    f"🐟 Head move started for {move_duration:.2f} seconds"
                                )

                    if not tail_move_queue.empty() and not movements.head_out:
                        # Modern (2-motor) hardware shares one bridge between head and
                        # tail, so a tail flap while the head is out would yank the
                        # head back down. Defer - the move stays queued and fires as
                        # soon as head_out clears, same as the automatic drums path.
                        move_time, move_duration = tail_move_queue.queue[0]  # peek
                        if now - song_start_time >= move_time:
                            tail_move_queue.get()
                            move_tail_async(duration=move_duration)
                            if movements.MOTORS_ENABLED:
                                logger.verbose(
                                    f"🐟 Manual tail move started for {move_duration:.2f} seconds"
                                )

                    if item is None:
                        logger.info("Received stop signal, cleaning up.", "🧵")
                        break

                    if isinstance(item, tuple):
                        mode = item[0]
                        if mode == "song":
                            audio_chunk, flap_chunk, rms_drums = (
                                item[1],
                                item[2],
                                item[3],
                            )

                            flap_samples = np.frombuffer(flap_chunk, dtype=np.int16)
                            song_position = now - song_start_time
                            if mouth_mute_windows and any(
                                start <= song_position < start + duration
                                for start, duration in mouth_mute_windows
                            ):
                                # Feed silence rather than skip the call entirely, so
                                # flap_from_pcm_chunk's own "too quiet, stop motor"
                                # path actively closes the mouth instead of leaving it
                                # stuck wherever it was when the mute window began.
                                flap_samples = np.zeros_like(flap_samples)

                            flap_from_pcm_chunk(
                                flap_samples,
                                threshold=song_mouth_threshold,
                                chunk_ms=chunk_ms,
                                articulation_override=song_mouth_articulation,
                            )

                            if rms_drums > drums_peak:
                                drums_peak = rms_drums
                                drums_peak_time = now

                            adjusted_now = (now - song_start_time) + (
                                compensate_tail_beats * beat_length
                            )
                            elapsed_song_time = now - song_start_time

                            # print(f"[DEBUG] ⏱ elapsed: {elapsed_song_time:.2f}s | 🥁 adjusted: {adjusted_now:.2f}s | 🎯 next beat at {next_beat_time:.2f}s | 🐟 head_move_queue: {list(head_move_queue.queue)}")

                            if adjusted_now >= next_beat_time:
                                if (
                                    drums_peak > song_tail_threshold
                                    and not movements.head_out
                                ):
                                    move_tail_async(duration=0.2)
                                drums_peak = 0
                                drums_peak_time = 0
                                next_beat_time += beat_length

                            mono = np.frombuffer(audio_chunk, dtype=np.int16)
                            stream.write(_resample_24k_mono_to_48k_stereo(mono))
                            playback_queue.mark_progress()

                        elif mode == "bluetooth":
                            # 48 kHz mono already, and carrying its own canceller:
                            # the module-level one is built from AEC_ENABLED, which
                            # governs the AI path and is off by default, while a
                            # call needs cancellation either way.
                            chunk, canceller = item[1], item[2]
                            render_external_pcm(
                                stream, np.frombuffer(chunk, dtype=np.int16), canceller
                            )
                            playback_queue.mark_progress()

                        elif mode == "tts":
                            chunk = item[1]
                            generation = item[2] if len(item) > 2 else None
                            mono = np.frombuffer(chunk, dtype=np.int16)
                            chunk_len = int(PROVIDER_OUTPUT_RATE * chunk_ms / 1000)
                            for i in range(0, len(mono), chunk_len):
                                if _playback_shutdown.is_set() or (
                                    generation is not None
                                    and not is_current_aec_playback_generation(
                                        generation
                                    )
                                ):
                                    break
                                sub = mono[i : i + chunk_len]
                                if len(sub) == 0:
                                    continue
                                speaker_pcm = _resample_24k_mono_to_48k_stereo(sub)
                                echo_canceller.feed_render(
                                    speaker_pcm[:, 0], 48000, generation
                                )
                                flap_from_pcm_chunk(sub, chunk_ms=chunk_ms)
                                write_started_at = time.monotonic()
                                stream.write(speaker_pcm)
                                playback_queue.mark_progress()
                                echo_canceller.mark_render_written(
                                    len(speaker_pcm),
                                    48000,
                                    generation,
                                    write_started_at,
                                )

                                interlude_counter, interlude_target = (
                                    _maybe_trigger_interlude(
                                        interlude_counter, interlude_target, sub
                                    )
                                )

                    else:
                        chunk = item
                        mono = np.frombuffer(chunk, dtype=np.int16)
                        chunk_len = int(PROVIDER_OUTPUT_RATE * chunk_ms / 1000)
                        for i in range(0, len(mono), chunk_len):
                            if _playback_shutdown.is_set():
                                break
                            sub = mono[i : i + chunk_len]
                            if len(sub) == 0:
                                continue
                            speaker_pcm = _resample_24k_mono_to_48k_stereo(sub)
                            echo_canceller.feed_render(speaker_pcm[:, 0], 48000)
                            flap_from_pcm_chunk(sub, chunk_ms=chunk_ms)
                            write_started_at = time.monotonic()
                            stream.write(speaker_pcm)
                            playback_queue.mark_progress()
                            echo_canceller.mark_render_written(
                                len(speaker_pcm),
                                48000,
                                write_started_at=write_started_at,
                            )

                            interlude_counter, interlude_target = (
                                _maybe_trigger_interlude(
                                    interlude_counter, interlude_target, sub
                                )
                            )

                except Exception as exc:
                    # Publish failure before task_done can release a waiter.
                    playback_queue.fail(exc)
                    raise
                finally:
                    playback_queue.task_done()
                last_played_time = time.time()

    except Exception as e:
        playback_queue.fail(e)
        movements.stop_all_motors()
        logger.error(f"Playback stream failed: {e}")
    finally:
        playback_done_event.set()


def ensure_playback_worker_started(chunk_ms):
    global _playback_thread
    if TEXT_ONLY_MODE:
        return
    with _playback_start_lock:
        if _playback_shutdown.is_set():
            return
        if _playback_thread and _playback_thread.is_alive():
            return
        playback_queue.recover()
        _playback_thread = threading.Thread(
            target=playback_worker, args=(chunk_ms,), daemon=True
        )
        try:
            _playback_thread.start()
        except Exception as exc:
            playback_queue.fail(exc)
            raise


def shutdown_playback_worker(timeout=2.0):
    """Close the native output stream before PortAudio's atexit termination."""
    with _playback_start_lock:
        _playback_shutdown.set()
        stop_playback()
        playback_queue.close()
        worker = _playback_thread
    if worker and worker is not threading.current_thread():
        worker.join(timeout=timeout)
        if worker.is_alive():
            logger.warning('Output stream did not close before the shutdown deadline.')
            return False
    return True


def save_audio_to_wav(audio_bytes, filename):
    full_path = os.path.join(RESPONSE_HISTORY_DIR, filename)
    with wave.open(full_path, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(PROVIDER_OUTPUT_RATE)
        wf.writeframes(audio_bytes)
    logger.verbose(f"Saved response audio to {full_path}", "🎨")


def rotate_and_save_response_audio(audio_bytes):
    # Rotate old files first (2 -> 3, 1 -> 2)
    for i in range(2, 0, -1):
        src = os.path.join(RESPONSE_HISTORY_DIR, f"response-{i}.wav")
        dst = os.path.join(RESPONSE_HISTORY_DIR, f"response-{i + 1}.wav")
        if os.path.exists(src):
            os.replace(src, dst)

    save_audio_to_wav(audio_bytes, "response-1.wav")


def handle_incoming_audio_chunk(audio_b64, buffer):
    audio_chunk = base64.b64decode(audio_b64)
    buffer.extend(audio_chunk)
    playback_queue.put(audio_chunk)
    return len(audio_chunk)


def mic_audio_payload(samples):
    """Encode the existing mono PCM conversion at the provider's 24 kHz rate."""
    # Ensure samples is a proper numpy array
    if not isinstance(samples, np.ndarray):
        samples = np.array(samples)

    # Ensure samples is 1D
    if samples.ndim > 1:
        samples = samples.flatten()

    # Check if samples is empty
    if len(samples) == 0:
        return None

    if np.issubdtype(samples.dtype, np.floating):
        max_abs = float(np.max(np.abs(samples))) if samples.size else 0.0
        if max_abs <= 1.5:
            # Normalized float stream (-1..1) -> int16 PCM scale.
            samples = np.clip(samples, -1.0, 1.0) * 32767.0
        samples = np.clip(samples, -32768.0, 32767.0)
        samples = samples.astype(np.int16)
    else:
        samples = samples.astype(np.int16)

    if MIC_RATE and MIC_RATE != PROVIDER_MIC_RATE:
        # Normalize mic input to 24KHz for provider expectations.
        target_len = int(len(samples) * PROVIDER_MIC_RATE / MIC_RATE)
        samples = resample(samples.astype(np.float32), target_len).astype(np.int16)
    pcm = samples.tobytes()
    return json.dumps({
        "type": "input_audio_buffer.append",
        "audio": base64.b64encode(pcm).decode("utf-8"),
    })


def send_mic_audio(ws, samples, loop):
    try:
        # Session teardown races can call this with invalid websocket/loop.
        if ws is None or loop is None:
            return None
        if getattr(ws, "closed", False):
            return None
        if getattr(loop, "is_closed", lambda: False)():
            return None

        payload = mic_audio_payload(samples)
        if payload is None:
            return None

        return asyncio.run_coroutine_threadsafe(
            ws.send(payload),
            loop,
        )

        # Keep capture non-blocking; callers may inspect the future if needed.
    except RuntimeError as e:
        # Typical during shutdown (event loop closed / scheduling after stop).
        logger.verbose(f"Skipping mic chunk during shutdown: {e}", "ℹ️")
    except Exception as e:
        logger.warning(f"Failed to send audio chunk: {e}")
        logger.verbose(
            f"Mic chunk debug | type={type(samples)} "
            f"| shape={getattr(samples, 'shape', 'no shape')}",
            "🔍",
        )


def enqueue_wav_to_playback(filepath):
    """Reads a WAV file and enqueues its PCM audio data to the playback queue."""
    with wave.open(filepath, 'rb') as wf:
        if (
            wf.getframerate() != PROVIDER_OUTPUT_RATE
            or wf.getnchannels() != 1
            or wf.getsampwidth() != 2
        ):
            raise ValueError(f"WAV file must be {PROVIDER_OUTPUT_RATE}Hz, mono, 16-bit")

        chunk_size = int(PROVIDER_OUTPUT_RATE * CHUNK_MS / 1000)
        while True:
            frames = wf.readframes(chunk_size)
            if not frames:
                break
            playback_queue.put(frames)


def play_random_wake_up_clip():
    """Select and enqueue a random wake-up WAV file with mouth movement."""
    clips = []

    # First, try to get current persona and check appropriate directory
    try:
        from .persona_manager import persona_manager

        current_persona = persona_manager.current_persona
        if current_persona and current_persona != "default":
            # For non-default personas, check persona-specific directory
            persona_wakeup_dir = os.path.join("personas", current_persona, "wakeup")
            if os.path.exists(persona_wakeup_dir):
                clips = _filter_wake_up_clips_for_mood(
                    glob.glob(os.path.join(persona_wakeup_dir, "*.wav")),
                    current_persona,
                )
                if clips:
                    logger.info(
                        f"Using wake-up clips from persona: {current_persona}", "🎭"
                    )
        elif current_persona == "default":
            # For default persona, use the custom folder
            clips = _filter_wake_up_clips_for_mood(
                glob.glob(os.path.join(WAKE_UP_DIR, "*.wav")),
                current_persona,
            )
            if clips:
                logger.info("Using custom wake-up clips for default persona", "🔧")
    except Exception as e:
        logger.warning(f"Failed to get current persona wake-up folder: {e}")

    # If no clips found yet, check custom folder as fallback
    if not clips:
        clips = glob.glob(os.path.join(WAKE_UP_DIR, "*.wav"))
        if clips:
            logger.info("Using custom wake-up clips (fallback)", "🔧")

    # If still no clips, fall back to default
    if not clips:
        logger.info("No custom clips found, falling back to default.", "🔁")
        clips = glob.glob(os.path.join(WAKE_UP_DIR_DEFAULT, "*.wav"))

    if not clips:
        logger.warning("No wake-up clips found in any directory.")
        return None

    clip = random.choice(clips)

    # Track how many tasks were pending before enqueue
    already_pending = playback_queue.unfinished_tasks
    logger.verbose(
        f"Enqueuing wake-up clip: {os.path.basename(clip)}, already_pending={already_pending}",
        "🔧",
    )

    # Enqueue the WAV file
    enqueue_wav_to_playback(clip)

    # Give the queue a moment to register the new tasks
    time.sleep(0.05)

    new_tasks = playback_queue.unfinished_tasks
    logger.verbose(
        f"After enqueue: unfinished_tasks={new_tasks} (added {new_tasks - already_pending} chunks)",
        "🔧",
    )

    # Wait for exactly those new chunks to finish
    # Use a minimum wait to ensure at least some playback happens
    start_time = time.time()
    while playback_queue.unfinished_tasks > already_pending:
        time.sleep(0.01)

    elapsed = time.time() - start_time
    logger.verbose(f"Wake-up sound playback completed in {elapsed:.2f}s", "🔧")

    # Once done, set the event
    playback_done_event.set()
    logger.verbose("playback_done_event set (wake-up sound finished)", "🔧")

    return clip


def _filter_wake_up_clips_for_mood(clips: list[str], persona_name: str) -> list[str]:
    """Return clips matching the current mood, falling back to untagged/all clips."""
    if not clips:
        return clips

    try:
        import configparser

        from .config import PERSONA_PATH
        from .mood import mood_manager

        mood_label = str(mood_manager.snapshot().get("label") or "neutral").strip()
        config = configparser.ConfigParser()
        persona_file = (
            PERSONA_PATH
            if persona_name == "default"
            else os.path.join("personas", persona_name, "persona.ini")
        )
        config.read(persona_file)
        wakeup_moods = (
            dict(config["WAKEUP_MOODS"]) if config.has_section("WAKEUP_MOODS") else {}
        )
        if not wakeup_moods:
            return clips

        tagged_matches = []
        untagged = []
        for clip in clips:
            index = os.path.splitext(os.path.basename(clip))[0]
            moods = {
                mood.strip().lower()
                for mood in wakeup_moods.get(index, "").split(",")
                if mood.strip()
            }
            if not moods:
                untagged.append(clip)
            elif mood_label in moods:
                tagged_matches.append(clip)

        return tagged_matches or untagged or clips
    except Exception as e:
        logger.verbose(f"Could not filter wake-up clips by mood: {e}", "🎭")
        return clips


def stop_playback():
    """Immediately stop playback and flush queue."""
    # Invalidate first so a chunk already owned by the playback worker cannot
    # add cancelled response audio to the next response's AEC reference.
    echo_canceller.invalidate_render_generation()
    playback_queue.discard_pending()
    playback_done_event.set()


def is_billy_speaking():
    """Return True if Billy is still playing audio."""
    if not playback_done_event.is_set():
        return True
    return bool(not playback_queue.empty())


def reset_for_new_song():
    global \
        last_played_time, \
        song_start_time, \
        next_beat_time, \
        drums_peak, \
        drums_peak_time
    playback_queue.discard_pending()
    head_move_queue.queue.clear()
    tail_move_queue.queue.clear()
    mouth_mute_windows.clear()
    playback_done_event.clear()
    last_played_time = time.time()
    song_start_time = time.time()
    next_beat_time = 0
    drums_peak = 0
    drums_peak_time = 0


async def play_song(song_name, interrupt_event=None):
    """Play a full Billy song: main audio, vocals for mouth, drums for tail.
    Args:
        song_name: Name of the song to play
        interrupt_event: Optional event to check for interruption during playback
    """
    import contextlib

    from core import audio
    from core.movements import stop_all_motors
    from core.mqtt import mqtt_publish
    from core.song_manager import song_manager
    from core.status_led import status_led

    my_generation = begin_song_generation()
    reset_for_new_song()

    # Only songs actually copied to custom_songs are playable. Examples are a
    # template gallery, not a live song - otherwise there'd be no way to
    # "remove" a bundled example from Billy's rotation, since the example
    # files themselves ship with every install and can't be deleted by users.
    song_metadata = song_manager.get_song_metadata(song_name, is_custom=True)

    # If not found by name, try to find by title (custom songs only)
    if not song_metadata:
        songs = song_manager.list_songs()
        for song in songs:
            if (
                song.get('is_custom')
                and song.get('title', '').lower() == song_name.lower()
            ):
                song_metadata = song
                break

    if not song_metadata:
        logger.error(f"Song not found in custom_songs: {song_name}")
        logger.info(
            f"💡 Tip: Use the web UI to copy example songs to custom_songs first"
        )
        return

    # Get the actual song directory path using the song name (directory name)
    actual_song_name = song_metadata['name']
    SONG_DIR = f"./custom_songs/{actual_song_name}"

    # Double-check the directory exists
    if not os.path.exists(SONG_DIR):
        logger.error(f"Song directory not found: {SONG_DIR}")
        logger.info(f"💡 Tip: Use the web UI to copy example songs or create new ones")
        return

    has_full = bool(song_metadata.get('has_full'))
    has_vocals = bool(song_metadata.get('has_vocals'))
    has_drums = bool(song_metadata.get('has_drums'))

    # Vocals is the only required stem, so a bare quote/line (no separate
    # full mix) can just be a vocals.wav. If full.wav exists, it always wins
    # as the main audio - vocals stays purely a mouth-flap driver in that case.
    if not has_vocals:
        logger.error(f"Song '{song_name}' has no vocals stem (required to play)")
        return

    song_manager.set_last_song(actual_song_name)

    VOCALS_AUDIO = os.path.join(SONG_DIR, "vocals.wav")
    MAIN_AUDIO = os.path.join(SONG_DIR, "full.wav") if has_full else VOCALS_AUDIO
    DRUMS_AUDIO = os.path.join(SONG_DIR, "drums.wav")

    def load_metadata(song_dir):
        """Load metadata from metadata.ini or fallback to metadata.txt"""
        import configparser

        metadata = {
            "bpm": None,
            "head_moves": [],
            "tail_moves": [],
            "mouth_mutes": [],
            "mouth_threshold": 1500,
            "tail_threshold": 1500,
            "gain": 1.0,
            "compensate_tail": 0.0,
            "half_tempo_tail_flap": False,
            "mouth_articulation": None,
            "led_color": "",
        }

        # Try new metadata.ini format first
        metadata_ini = os.path.join(song_dir, "metadata.ini")
        if os.path.exists(metadata_ini):
            config = configparser.ConfigParser()
            config.read(metadata_ini)

            if config.has_section('SONG'):
                metadata['bpm'] = config.getfloat('SONG', 'bpm', fallback=120.0)
                metadata['gain'] = config.getfloat('SONG', 'gain', fallback=1.0)
                metadata['mouth_threshold'] = config.getfloat(
                    'SONG', 'mouth_threshold', fallback=1500.0
                )
                metadata['tail_threshold'] = config.getfloat(
                    'SONG', 'tail_threshold', fallback=1500.0
                )
                metadata['compensate_tail'] = config.getfloat(
                    'SONG', 'compensate_tail', fallback=0.0
                )
                metadata['half_tempo_tail_flap'] = config.getboolean(
                    'SONG', 'half_tempo_tail_flap', fallback=False
                )

                articulation_str = config.get(
                    'SONG', 'mouth_articulation', fallback=''
                ).strip()
                if articulation_str:
                    metadata['mouth_articulation'] = max(
                        0.0, min(10.0, float(articulation_str))
                    )

                metadata['led_color'] = config.get(
                    'SONG', 'led_color', fallback=''
                ).strip()

                head_moves_str = config.get('SONG', 'head_moves', fallback='')
                if head_moves_str:
                    metadata['head_moves'] = [
                        (float(v.split(':')[0]), float(v.split(':')[1]))
                        for v in head_moves_str.split(',')
                        if ':' in v
                    ]

                tail_moves_str = config.get('SONG', 'tail_moves', fallback='')
                if tail_moves_str:
                    metadata['tail_moves'] = [
                        (float(v.split(':')[0]), float(v.split(':')[1]))
                        for v in tail_moves_str.split(',')
                        if ':' in v
                    ]

                mouth_mutes_str = config.get('SONG', 'mouth_mutes', fallback='')
                if mouth_mutes_str:
                    metadata['mouth_mutes'] = [
                        (float(v.split(':')[0]), float(v.split(':')[1]))
                        for v in mouth_mutes_str.split(',')
                        if ':' in v
                    ]
            return metadata

        # Fallback to old metadata.txt format
        metadata_txt = os.path.join(song_dir, "metadata.txt")
        if not os.path.exists(metadata_txt):
            logger.warning(f"No metadata found at {song_dir}")
            return metadata

        with open(metadata_txt) as f:
            for line in f:
                if '=' in line:
                    key, value = line.strip().split('=', 1)
                    if key == "head_moves":
                        metadata[key] = [
                            (float(v.split(':')[0]), float(v.split(':')[1]))
                            for v in value.split(',')
                        ]
                    elif key in (
                        "bpm",
                        "mouth_threshold",
                        "tail_threshold",
                        "gain",
                        "compensate_tail",
                    ):
                        metadata[key] = float(value.strip())
                    elif key == "half_tempo_tail_flap":
                        metadata[key] = value.strip().lower() == "true"
        return metadata

    # Real audio length - manual head/tail moves must never outlast it. Once
    # the last audio chunk is consumed, nothing else ticks the playback loop
    # to notice a move's timer has expired, so an unclamped move would leave
    # the head/tail stuck out until the *next* sound plays (if ever).
    with wave.open(MAIN_AUDIO, 'rb') as _probe:
        song_duration_seconds = _probe.getnframes() / _probe.getframerate()

    def _clamp_moves(moves):
        clamped = []
        for move_time, move_duration in moves:
            if move_time >= song_duration_seconds:
                continue
            duration = min(move_duration, song_duration_seconds - move_time)
            if duration > 0:
                clamped.append((move_time, duration))
        return clamped

    # --- Load metadata ---
    metadata = load_metadata(SONG_DIR)
    GAIN = metadata.get("gain", 1.0)
    BPM = metadata.get("bpm", 120)
    mouth_threshold = metadata.get("mouth_threshold", 1500)
    tail_threshold = metadata.get("tail_threshold", 1500)
    global compensate_tail_beats
    compensate_tail_beats = metadata.get("compensate_tail", 0.0)
    global song_mouth_threshold, song_tail_threshold, song_mouth_articulation
    song_mouth_threshold = mouth_threshold
    song_tail_threshold = tail_threshold
    song_mouth_articulation = metadata.get("mouth_articulation")
    head_move_schedule = _clamp_moves(metadata.get("head_moves", []))
    for move in head_move_schedule:
        audio.head_move_queue.put(move)
    tail_move_schedule = _clamp_moves(metadata.get("tail_moves", []))
    for move in tail_move_schedule:
        audio.tail_move_queue.put(move)
    audio.mouth_mute_windows.extend(metadata.get("mouth_mutes", []))
    half_tempo_tail_flap = metadata.get("half_tempo_tail_flap", False)

    audio.beat_length = 60.0 / BPM
    if metadata.get("half_tempo_tail_flap"):
        audio.beat_length *= 2

    # Start the playback worker, passing the schedule
    audio.song_mode = True
    ensure_playback_worker_started(CHUNK_MS)

    # led_color is one of three things: empty/unset -> default rainbow, the
    # sentinel "off" -> stay dark all song, or a "#rrggbb" string -> solid
    # pulse in that color. All three are cleared again in the finally block
    # below.
    led_color_setting = str(metadata.get("led_color") or "").strip().lower()
    status_led.set_song_led_off(led_color_setting == "off")
    status_led.set_song_color(
        None
        if led_color_setting == "off"
        else status_led.parse_hex_color(led_color_setting)
    )
    mqtt_publish("billy/state", "playing_song")
    logger.info(
        f"\n🎧 Playing {song_name}"
        + (" (vocals-only)" if not has_full else "")
        + (
            " with mouth (vocals) flaps"
            + (
                " and tail (drums) flaps"
                if has_drums
                else " (no drums stem, tail idle)"
            )
            # A device without motors just plays the song.
            if movements.MOTORS_ENABLED
            else ""
        )
    )

    try:
        with contextlib.ExitStack() as stack:
            wf_main = stack.enter_context(wave.open(MAIN_AUDIO, 'rb'))
            wf_vocals = stack.enter_context(wave.open(VOCALS_AUDIO, 'rb'))
            wf_drums = (
                stack.enter_context(wave.open(DRUMS_AUDIO, 'rb')) if has_drums else None
            )

            rate_main = wf_main.getframerate()
            rate_vocals = wf_vocals.getframerate()

            chunk_size_main = int(rate_main * CHUNK_MS / 1000)
            chunk_size_vocals = int(rate_vocals * CHUNK_MS / 1000)
            chunk_size_drums = (
                int(wf_drums.getframerate() * CHUNK_MS / 1000) if wf_drums else 0
            )

            while True:
                # Check for interruption - a newer play_song() call (this
                # thread failed to stop in time and got detached, see
                # begin_song_generation()'s comment) means we must stop
                # feeding the shared queue even if interrupt_event was never
                # set for us specifically.
                if (interrupt_event and interrupt_event.is_set()) or not (
                    is_current_song_generation(my_generation)
                ):
                    logger.info("🛑 Song playback interrupted")
                    break

                frames_main = wf_main.readframes(chunk_size_main)
                frames_vocals = wf_vocals.readframes(chunk_size_vocals)
                frames_drums = (
                    wf_drums.readframes(chunk_size_drums) if wf_drums else b""
                )

                if not frames_main:
                    break

                # --- Main audio (24kHz mono)
                samples_main = np.frombuffer(frames_main, dtype=np.int16)
                samples_main = samples_main.reshape((-1, 2)).mean(axis=1)
                if rate_main == 48000:
                    samples_main = resample(
                        samples_main, len(samples_main) // 2
                    ).astype(np.int16)
                samples_main = np.clip(samples_main * GAIN, -32768, 32767).astype(
                    np.int16
                )

                # --- Vocals (for mouth flap)
                samples_vocals = np.frombuffer(frames_vocals, dtype=np.int16)
                samples_vocals = samples_vocals.reshape((-1, 2)).mean(axis=1)
                if rate_vocals == 48000:
                    samples_vocals = resample(
                        samples_vocals, len(samples_vocals) // 2
                    ).astype(np.int16)
                samples_vocals = np.clip(samples_vocals * GAIN, -32768, 32767).astype(
                    np.int16
                )

                # --- Drums (for automatic tail flap; optional stem)
                if wf_drums and frames_drums:
                    samples_drums = np.frombuffer(frames_drums, dtype=np.int16)
                    samples_drums = samples_drums.reshape((-1, 2)).mean(axis=1)
                    if wf_drums.getframerate() == 48000:
                        samples_drums = resample(
                            samples_drums, len(samples_drums) // 2
                        ).astype(np.int16)
                    samples_drums = np.clip(samples_drums * GAIN, -32768, 32767).astype(
                        np.int16
                    )
                    rms_drums = np.sqrt(np.mean(samples_drums.astype(np.float32) ** 2))
                else:
                    rms_drums = 0.0

                # --- Enqueue combined chunk
                audio.playback_queue.put((
                    "song",
                    samples_main.tobytes(),
                    samples_vocals.tobytes(),
                    rms_drums,
                ))

        logger.info("⌛ Waiting for song playback to complete...")
        # Wait for playback with periodic interrupt checks
        max_wait_time = 300  # 5 minutes maximum
        check_interval = 0.5  # Check every 500ms
        elapsed = 0

        while elapsed < max_wait_time:
            # Check for interruption
            if interrupt_event and interrupt_event.is_set():
                logger.info("🛑 Song playback wait interrupted")
                # Flush remaining queue items
                audio.playback_queue.discard_pending()
                break

            if not is_current_song_generation(my_generation):
                # A newer song now owns the shared queue - it's no longer
                # ours to flush or wait on, just stop (see
                # begin_song_generation()'s comment).
                logger.info("🛑 Superseded by a newer song, abandoning wait")
                break

            # Check if queue is done
            if (
                audio.playback_queue.empty()
                and audio.playback_queue.unfinished_tasks == 0
            ):
                break

            # Wait a bit before checking again
            await asyncio.sleep(check_interval)
            elapsed += check_interval

    except Exception as e:
        logger.error(f"Playback failed: {e}")

    finally:
        # A superseded call must not run end-of-song cleanup - stop_all_motors()
        # would yank the *new* song's active head/tail move mid-motion, and the
        # state publishes/song_mode flag would clobber what the new song has
        # already set for itself (see begin_song_generation()'s comment).
        if is_current_song_generation(my_generation):
            audio.song_mode = False
            stop_all_motors()
            status_led.set_song_color(None)
            status_led.set_song_led_off(False)
            mqtt_publish("billy/state", "idle")
            logger.info("🎶 Song finished, waiting for button press.")
        else:
            logger.info(
                "🧹 Superseded song cleanup skipped (a newer song owns playback state now)"
            )


def _resample_24k_mono_to_48k_stereo(mono: np.ndarray) -> np.ndarray:
    """Resample 24kHz mono int16 -> 48kHz stereo int16 with volume applied.

    Uses polyphase filtering (resample_poly) instead of FFT-based resampling
    to avoid phase discontinuities at chunk boundaries that cause pitch glitches
    in streaming audio.
    """
    resampled = resample_poly(mono, up=2, down=1).astype(np.int16)
    stereo = np.repeat(resampled[:, np.newaxis], 2, axis=1)
    return np.clip(stereo * PLAYBACK_VOLUME, -32768, 32767).astype(np.int16)


def _maybe_trigger_interlude(
    interlude_counter: int, interlude_target: int, samples: np.ndarray
) -> tuple[int, int]:
    # Live streams silence even while Billy listens. Preserve that audio for
    # playback/AEC, but only audible samples may trigger head/tail gestures.
    # Match LiveSession's audible-output floor; int32 avoids abs(-32768) overflow.
    if not samples.size or np.max(np.abs(samples.astype(np.int32))) <= 32:
        return interlude_counter, interlude_target
    interlude_counter += len(samples)
    if interlude_counter >= interlude_target:
        interlude()
        interlude_counter = 0
        interlude_target = random.randint(80000, 160000)
    return interlude_counter, interlude_target
