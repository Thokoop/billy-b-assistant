from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import re
import socket
import time
from collections import deque
from typing import Any

import websockets.exceptions

from billy_runtime.worker import monitored_session

from . import audio
from .agenda.delivery import note_presence
from .config import (
    AEC_BARGE_IN_SNR_DB,
    FOLLOW_UP_RETRY_LIMIT,
    MIC_TIMEOUT_SECONDS,
    MOOD_INSTRUCTIONS_ENABLED,
    MOOD_INSTRUCTIONS_MIN_INTERVAL_SECONDS,
    REALTIME_AI_PROVIDER,
    RUN_MODE,
    SERVER_VAD_PARAMS,
    SILENCE_THRESHOLD,
    TEXT_ONLY_MODE,
    TURN_EAGERNESS,
    is_conversation_state_enabled,
)
from .tool_calls import ToolCalls


MANUAL_HANDOFF_ECHO_SETTLE_SECONDS = 1.5
# Maximum time without successful output while draining a response. Healthy
# long answers keep playing; a stalled worker must not hold the session forever.
PLAYBACK_DRAIN_TIMEOUT_SECONDS = 25.0
# Room/speaker tail after playback stops. Mic evidence inside this window does
# not count as the user continuing an item that began during playback.
POST_PLAYBACK_ECHO_SETTLE_SECONDS = 0.5
# Frames of independent (non-echo) voice a provider item must total before an
# overlap turn that never confirmed as a barge-in may still be answered.
LATE_BARGE_IN_INDEPENDENT_FRAMES = 3
# Longest tool-call argument string worth waiting for. A model that derails
# while writing arguments can stream thousands of tokens of its own reasoning
# into them, which costs money and leaves the session silent for a minute.
MAX_TOOL_ARGUMENT_CHARS = 4000
# Interruptions in one conversation before Billy takes it personally. Being cut
# off once is just how people talk; being cut off again and again is the thing
# worth getting short about.
BARGE_INS_BEFORE_IRRITATION = 2
from .logger import logger
from .mood import mood_manager
from .movements import stop_all_motors
from .persona_manager import persona_manager
from .profile_manager import user_manager
from .providers.realtime import voice_provider_registry
from .status_led import show_status_led_interruption


_CONVERSATION_END_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(bye|goodbye|see you|see ya|later|farewell)\b",
        r"\b(that'?s all|that is all|nothing else|no more|we'?re done|we are done)\b",
        r"^(stop|cancel|end|quit)[.! ]*$",
        r"\b(stop|cancel|end|quit)\b\s+(the\s+)?(conversation|chat|session)\b",
        r"\b(ok|okay|alright|thanks|thank you|cheers)\b.*\b(for now|that'?s enough|that is enough|bye|goodbye)\b",
    )
)


def _user_clearly_ended_conversation(transcript: str) -> bool:
    text = re.sub(r"\s+", " ", (transcript or "").strip().lower())
    if not text:
        return False
    return any(pattern.search(text) for pattern in _CONVERSATION_END_PATTERNS)


def _aec_vad_threshold(sensitivity_db: float) -> float:
    """Map the existing UI profiles to provider speech confidence thresholds."""
    if sensitivity_db <= 6.0:
        return 0.55
    if sensitivity_db <= 9.0:
        return 0.65
    return 0.82


EXPLICIT_FOLLOW_UP_SOURCES = {
    "mode_always",
    "conversation_state",
    "conversation_state_low_conf",
    "interactive_question",
    "heuristic_question",
}
DEFAULT_LISTEN_SOURCES = {
    "default_listen",
    "default_listen_missing_conversation_state",
    "default_listen_suggested_prompt",
}


def _strip_tools_section_for_provider(instructions: str, provider_name: str) -> str:
    """Hook for provider-specific prompt shaping."""
    _ = provider_name
    return instructions


# What the device says about how this conversation came about (for example
# "the user called you" or "you called the user"). Set by core.button for one
# session at a time; every instruction build during that session includes it.
_session_situation: str | None = None


def set_session_situation(text: str | None) -> None:
    global _session_situation
    _session_situation = (text or "").strip() or None


# A persona for this one conversation (for example chosen by a dialled
# number). The user's own persona comes back when the conversation ends.
_session_persona: str | None = None
_persona_before_session: str | None = None


def session_persona() -> str | None:
    return _session_persona


def set_session_persona(name: str | None) -> None:
    global _session_persona, _persona_before_session
    name = (name or "").strip() or None
    if name == _session_persona:
        return
    if name is None:
        previous, _persona_before_session = _persona_before_session, None
        _session_persona = None
        if previous:
            try:
                persona_manager.switch_persona(previous)
            except Exception as exc:
                logger.warning(f"Could not restore persona {previous}: {exc}")
        return
    previous = persona_manager.current_persona
    if not persona_manager.switch_persona(name):
        return  # unknown persona: keep the current one
    if _session_persona is None:
        _persona_before_session = previous
    _session_persona = name


def get_instructions_with_user_context(provider_name: str | None = None):
    """Generate instructions with current user context and persona if available."""
    import os

    from dotenv import load_dotenv

    from .config import ENV_PATH
    from .session import InstructionContext, instruction_builder

    load_dotenv(ENV_PATH, override=True)
    current_user_env = os.getenv("CURRENT_USER", "").strip().strip("'\"")
    current_user = user_manager.get_current_user()

    if current_user_env and current_user_env.lower() == "guest":
        mode = "guest"
    elif current_user:
        mode = "user"
    else:
        mode = "guest"

    context = InstructionContext(
        mode=mode,
        persona_name=persona_manager.current_persona,
        user_profile=current_user,
    )

    instructions = instruction_builder.build(context)
    if _session_situation:
        instructions = f"{instructions}\n---\n# Situation\n{_session_situation}"
    provider_name = (provider_name or REALTIME_AI_PROVIDER or "").strip().lower()
    return _strip_tools_section_for_provider(instructions, provider_name)


def get_tools_for_current_mode(provider_name: str | None = None):
    """Get tools list based on current mode (guest vs user mode)."""
    import os

    from dotenv import load_dotenv

    from .config import ENV_PATH
    from .session import tool_manager

    load_dotenv(ENV_PATH, override=True)
    current_user_env = os.getenv("CURRENT_USER", "").strip().strip("'\"")

    logger.verbose(
        f"get_tools_for_current_mode: CURRENT_USER='{current_user_env}'", "🔧"
    )

    if current_user_env and current_user_env.lower() == "guest":
        mode = "guest"
    else:
        mode = "user"

    tools = tool_manager.get_tools(mode)

    # Add provider-specific tools
    provider_tools = voice_provider_registry.get_provider().get_provider_tools()
    tools.extend(provider_tools)

    return tools


class BillySession:
    def __init__(
        self,
        interrupt_event=None,
        *,
        conversation_provider=None,
        kickoff_text: str | None = None,
        kickoff_kind: str = "literal",
        kickoff_to_interactive: bool = False,
        autofollowup: str = "auto",
        greet_on_pickup: bool = False,
    ):
        self.realtime_ai_provider = (
            conversation_provider
            or voice_provider_registry.get_provider(REALTIME_AI_PROVIDER)
        )
        self.ws = None
        self._live = None
        self.ws_lock: asyncio.Lock = asyncio.Lock()
        self.loop = None
        self.last_activity = [time.time()]
        self.session_active = asyncio.Event()
        self.interrupt_event = interrupt_event or asyncio.Event()

        # Track session initialization
        self.session_initialized = False
        self.run_mode = RUN_MODE
        self._stopping = False
        self._interaction_count_recorded = False

        # Kickoff (MQTT say)
        self.kickoff_text = (kickoff_text or "").strip() or None
        self.kickoff_kind = kickoff_kind
        self.kickoff_to_interactive = kickoff_to_interactive
        self.kickoff_first_turn_done = False
        # A device rang for this opening and was just picked up: Billy greets
        # at once instead of leaving the line silent while the opening is
        # prepared (GPT-Live; other providers ignore it).
        self.greet_on_pickup = greet_on_pickup

        # Follow-up
        self.autofollowup = autofollowup
        self.session_intent = self._resolve_session_intent()

        # Tool args buffer (for streamed args)
        self._tool_args_buffer: dict[str, str] = {}

        self._logged_user_transcript_item_ids: set[str] = set()
        self._asked_for_answer_this_turn = False
        # A real tool has answered and nothing has said that answer out loud
        # yet. Only then is a silent response a failure worth nudging: any
        # other silence is the model choosing to leave the turn where it is.
        self._tool_answer_awaiting_speech = False
        self._runaway_tool_args = False
        self._response_done_event = asyncio.Event()
        self._current_response_id: str | None = None
        self._cancelled_response_ids: set[str] = set()
        self._interrupted_response_ids: deque[str] = deque(maxlen=64)
        self._server_barge_in_enabled = False
        self._server_barge_in_in_progress = False
        self._server_barge_in_response_id: str | None = None
        self._client_managed_vad = False
        self._barge_in_confirmation_scheduled = False
        self._pending_client_response_create = False
        self._pending_barge_in_mood_event = False
        self._confirmed_barge_ins = 0
        self._next_response_follows_interruption = False
        self._last_mood_instruction_signature = mood_manager.get_response_signature()
        self._last_mood_instruction_pushed_at = 0.0
        self._active_server_speech_item_id: str | None = None
        self._assistant_overlap_speech_item_ids: set[str] = set()
        # Provider turns whose speech_started arrived while Billy was quiet:
        # the person answered after he finished, whatever the buffer held.
        self._quiet_speech_item_ids: set[str] = set()
        self._locally_confirmed_barge_in_item_ids: set[str] = set()
        self._manual_handoff_discard_item_ids: set[str] = set()
        self._manual_handoff_accept_after = 0.0
        self._next_response_is_tool_continuation = False
        self._current_response_is_tool_continuation = False
        # Finishing a response waits for local playback to drain, which can take
        # many seconds after response.done. That wait runs in this task so the
        # websocket loop keeps handling input-audio events live; other events
        # are deferred until it completes, preserving the old ordering.
        self._last_barge_in_evidence_log = 0.0
        self._response_finish_task: asyncio.Task | None = None
        self._deferred_messages: deque[dict[str, Any]] = deque()

        # Initialize handlers
        from .session import (
            AudioHandler,
            ErrorHandler,
            FunctionHandler,
            MicManagerWrapper,
            PersonaHandler,
            SessionState,
            UserHandler,
        )

        self.function_handler = FunctionHandler(self)
        self.tool_calls = ToolCalls(self)
        self.audio_handler = AudioHandler(self)
        self.state = SessionState(self)
        self.user_handler = UserHandler(self)
        self.persona_handler = PersonaHandler(self)
        self.mic_manager = MicManagerWrapper(self)
        self.error_handler = ErrorHandler(self)

    def _resolve_session_intent(self) -> str:
        """Classify session behavior for follow-up policy."""
        # MQTT announce-only sessions should be one-and-done.
        if (
            self.autofollowup == "never"
            and self.kickoff_text
            and not self.kickoff_to_interactive
        ):
            return "announcement"
        return "interactive"

    def is_assistant_turn(self) -> bool:
        return self.session_active.is_set() and bool(
            self.state.assistant_speaking
            or self.state.response_active
            or audio.is_billy_speaking()
        )

    def is_user_turn(self) -> bool:
        return self.state.is_user_turn()

    def _set_listening_state(self):
        self.state.set_listening_state()

    def _set_speaking_state(self):
        self.state.set_speaking_state()

    def _set_idle_state(self):
        self.state.set_idle_state()

    # ---- Websocket helpers ---------------------------------------------
    async def _ws_send_json(self, payload: dict[str, Any]):
        """Send a JSON payload over the session websocket with locking.

        This method is a small convenience to avoid repeating the lock and
        json.dumps boilerplate across the codebase.
        """
        if getattr(self, "_live", None) is not None:
            await self._live.application_event(payload)
            return
        self.tool_calls.guard()
        if payload.get("type") == "response.create":
            if self.tool_calls.in_call():
                await asyncio.wait_for(self._response_done_event.wait(), timeout=5.0)
                self.tool_calls.guard()
            await self.refresh_mood_instructions()
            self.tool_calls.guard()

        lock_acquired = False
        try:
            await asyncio.wait_for(self.ws_lock.acquire(), timeout=2.0)
            lock_acquired = True
            self.tool_calls.guard()
            if self.ws is not None:
                if (
                    payload.get("type") == "response.create"
                    and self.tool_calls.in_call()
                ):
                    self._next_response_is_tool_continuation = True
                await asyncio.wait_for(
                    self.realtime_ai_provider.send_message(self.ws, payload),
                    timeout=5.0,
                )
        except asyncio.TimeoutError:
            logger.warning("Timed out sending a session event", "⚠️")
            raise
        finally:
            if lock_acquired:
                self.ws_lock.release()

    async def refresh_mood_instructions(self, *, force: bool = False) -> bool:
        """Refresh realtime instructions when mood delivery has changed."""
        if not MOOD_INSTRUCTIONS_ENABLED:
            return False
        current_mood = mood_manager.snapshot()
        signature = mood_manager.get_response_signature(current_mood)
        previous = getattr(self, "_last_mood_instruction_signature", None)
        if not force and signature == previous:
            return False
        if not force:
            elapsed = time.monotonic() - self._last_mood_instruction_pushed_at
            if elapsed < MOOD_INSTRUCTIONS_MIN_INTERVAL_SECONDS:
                # Mood state itself already updated (MQTT, get_mood/set_mood);
                # this only throttles how often that gets folded into a fresh,
                # billable session.update, so a burst of barge-ins/mood events
                # collapses into one push instead of resending the full
                # persona prompt on every single one. Leave the signature
                # stale so the next allowed push still picks this change up.
                return False
        if not self.ws:
            self._last_mood_instruction_signature = signature
            return False
        # Append the mood delta as a conversation item instead of resending
        # the full persona instructions via session.update. Per OpenAI's
        # realtime caching docs, instructions sit at the start of the
        # conversation, so changing them mid-session busts the cache from
        # that point forward; appending a new item at the end does not, and
        # this delta is a fraction of the size of the full persona prompt.
        mood_note = (
            "[Internal mood update — background context only, not a message "
            "from the user. Do not acknowledge, mention, or respond to this "
            "note directly; just let it inform delivery starting now.]\n"
            f"{mood_manager.get_prompt_section()}"
        )
        await self._ws_send_json({
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": mood_note}],
            },
        })
        self._last_mood_instruction_signature = signature
        self._last_mood_instruction_pushed_at = time.monotonic()
        logger.info(
            f"Updated realtime mood delivery: {current_mood['label']} "
            f"({current_mood['intensity']})",
            "🎭",
        )
        return True

    def mark_mood_instructions_current(self) -> None:
        """Record that current full instructions already contain the mood."""
        self._last_mood_instruction_signature = mood_manager.get_response_signature()

    async def apply_mood_event(self, event: str) -> dict[str, Any]:
        result = mood_manager.apply_event(event)
        if result.get("ok", True):
            await self.refresh_mood_instructions()
        return result

    async def _register_barge_in(self):
        """Count an interruption, and let it sour the mood only once repeated.

        Every caller here has already established that the user really spoke -
        Billy's own speaker leaking into the microphone is rejected further
        down, and those rejections clear the pending event instead of reaching
        this. So the only question left is how often it has happened, and the
        first time is not worth a grudge: it used to be, and a run of
        interruptions pinned him at maximum irritability for hours, because
        irritability only comes back down by four points an hour.
        """
        self._confirmed_barge_ins += 1
        if self._confirmed_barge_ins < BARGE_INS_BEFORE_IRRITATION:
            logger.verbose(
                "First interruption of this conversation; mood left alone.",
                "\U0001f3ad",
            )
            return None
        return await self.apply_mood_event("barge_in")

    def _create_user_response_payload(self) -> dict[str, Any]:
        """Create a response request, adding one-turn barge-in guidance if needed."""
        payload: dict[str, Any] = {"type": "response.create"}
        if not self._next_response_follows_interruption:
            return payload

        self._next_response_follows_interruption = False
        provider_name = self.realtime_ai_provider.get_provider_name()
        instructions = get_instructions_with_user_context(provider_name)
        instructions += (
            "\n\n---\n# Interrupted-turn handoff\n"
            "The user interrupted the preceding assistant response. Respond only "
            "to the user's latest audio turn. Do not resume, repeat, or finish the "
            "interrupted answer unless the user explicitly asks you to continue it."
        )
        payload["response"] = {"instructions": instructions}
        return payload

    async def _close_ws(self, timeout: float = 1.0):
        if getattr(self, "_live", None) is not None:
            await self._live.close(timeout=timeout)
            return
        lock_acquired = False
        ws_to_close = None
        try:
            await asyncio.wait_for(self.ws_lock.acquire(), timeout=2.0)
            lock_acquired = True
            ws_to_close = self.ws
            if not ws_to_close:
                return
        except asyncio.TimeoutError:
            # Lock contention during shutdown should not wedge session teardown.
            ws_to_close = self.ws
            logger.warning(
                "Timed out acquiring ws_lock during close; forcing websocket close without lock",
                "⚠️",
            )

        if not ws_to_close:
            return

        try:
            await asyncio.wait_for(ws_to_close.close(), timeout=max(0.5, timeout))
        except asyncio.TimeoutError:
            # Close timeout is common during teardown races; detach quietly.
            logger.info("Websocket close timed out during shutdown; continuing.", "⏱️")
        except websockets.exceptions.ConnectionClosed:
            # Already closed by remote/local side.
            pass
        except Exception as e:
            logger.warning(f"Error closing websocket ({type(e).__name__}): {e!r}", "⚠️")
        finally:
            if self.ws is ws_to_close:
                self.ws = None
            if lock_acquired:
                self.ws_lock.release()

    # ---- Message type constants ----------------------------------------
    AUDIO_OUT_TYPES = {
        "response.output_audio",
        "response.output_audio.delta",
    }
    TRANSCRIPT_DELTA_TYPES = {
        "response.output_audio_transcript.delta",
        "response.audio_transcript.delta",
        "response.text.delta",
    }
    TRANSCRIPT_DONE_TYPES = {
        "response.output_audio_transcript.done",
        "response.audio_transcript.done",
        "response.text.done",
    }
    USER_TRANSCRIPT_TYPES = {
        "conversation.item.input_audio_transcription.completed",
    }
    # Input events that must be handled when they arrive, even while the
    # previous response is still playing. Their echo/barge-in decisions depend
    # on whether Billy is speaking at that moment.
    LIVE_INPUT_EVENT_TYPES = {
        "input_audio_buffer.speech_started",
        "input_audio_buffer.speech_stopped",
        "input_audio_buffer.committed",
    }

    # ---- Private handlers -----------------------------------------------
    def _on_response_created(self, data: dict[str, Any]):
        self.tool_calls.cancel_input_wait()
        if not self._next_response_is_tool_continuation:
            self.tool_calls.cancel()
            self._tool_args_buffer.clear()
        response = data.get("response") or {}
        response_id = response.get("id")
        if (
            self._server_barge_in_in_progress
            and response_id != self._server_barge_in_response_id
        ):
            self._cancelled_response_ids.discard(self._server_barge_in_response_id)
            self._server_barge_in_in_progress = False
            self._server_barge_in_response_id = None
            self._pending_barge_in_mood_event = False
            # The candidate never became a real interruption. Leaving the flag
            # armed makes the next ordinary turn carry the interrupted-turn
            # handoff note, and Billy accuses the user of cutting him off.
            self._next_response_follows_interruption = False
        self._current_response_id = response_id
        self._runaway_tool_args = False
        self._response_done_event.clear()
        self._current_response_is_tool_continuation = (
            self._next_response_is_tool_continuation
        )
        self._next_response_is_tool_continuation = False
        self.state.on_response_created()
        self.mic_manager.reset_barge_in_evidence()
        # Clear buffered audio only for OpenAI. This was added to prevent echo
        # there, but xAI has different realtime behavior and should not get this
        # extra client event.
        if self.realtime_ai_provider.get_provider_name() == "openai":
            asyncio.create_task(self._clear_input_audio_buffer())

    async def _clear_input_audio_buffer(self):
        """Clear OpenAI's input audio buffer to prevent echo."""
        try:
            await self._ws_send_json({"type": "input_audio_buffer.clear"})
            logger.verbose("Cleared input audio buffer to prevent echo", "🧹")
        except Exception as e:
            logger.warning(f"Failed to clear audio buffer: {e}")

    def _on_input_speech_started(self, data: dict[str, Any] | None = None):
        assistant_was_active = bool(
            self.state.response_active
            or self.state.assistant_speaking
            or audio.is_billy_speaking()
        )
        self._active_server_speech_item_id = (data or {}).get("item_id")
        if (
            self._manual_handoff_accept_after
            and time.monotonic() < self._manual_handoff_accept_after
            and self._active_server_speech_item_id
        ):
            # Echo from Billy's tail often starts a fresh provider item right
            # after a manual button handoff because assistant state was cleared.
            self._manual_handoff_discard_item_ids.add(
                self._active_server_speech_item_id
            )
        if assistant_was_active and self._active_server_speech_item_id:
            # Remember how this provider turn began. It may only be committed
            # after response.done/playback completion, when a point-in-time
            # assistant_active check can no longer distinguish echo from a real
            # follow-up.
            self._assistant_overlap_speech_item_ids.add(
                self._active_server_speech_item_id
            )
        elif self._active_server_speech_item_id:
            self._quiet_speech_item_ids.add(self._active_server_speech_item_id)
        if self._client_managed_vad and assistant_was_active:
            self.mic_manager.start_barge_in_candidate()
        self.state.on_input_speech_started()
        if self._client_managed_vad and assistant_was_active:
            confirmed, details = self.mic_manager.has_barge_in_evidence(
                AEC_BARGE_IN_SNR_DB
            )
            if not confirmed:
                playback_similarity = details.get("playback_similarity")
                similarity_text = (
                    "n/a"
                    if playback_similarity is None
                    else f"{playback_similarity:.2f}"
                )
                trend_limit = details.get("trend_limit")
                trend_limit_text = (
                    "n/a" if trend_limit is None else f"{trend_limit:.2f}"
                )
                logger.verbose(
                    (
                        "Provider VAD barge-in candidate awaiting local evidence "
                        f"({details['evidence']}/{details['required']}, "
                        f"peak={details['peak']:.1f}, "
                        f"threshold={details['threshold']:.1f}, "
                        "post_aec_voice="
                        f"{details['voice_evidence']}/"
                        f"{details['voice_required']}, "
                        "independent_voice="
                        f"{details.get('independent_evidence', 0)}/"
                        f"{details.get('independent_required', 0)}, "
                        f"playback_similarity={similarity_text}, "
                        f"trend_voice="
                        f"{details.get('trend_evidence', 0)}/"
                        f"{details.get('independent_required', 0)} "
                        f"(limit={trend_limit_text}), "
                        "echo_baseline="
                        + (
                            "n/a"
                            if details.get("candidate_echo_baseline") is None
                            else f"{details['candidate_echo_baseline']:.2f}"
                        )
                        + f" from {details.get('echo_samples', 0)} samples, "
                        + "playback_frames="
                        + f"{details.get('playback_frames', 0)}/"
                        + f"{details.get('onset_frames', 0)}, "
                        + f"residual_floor={details['residual_floor']:.1f})."
                    ),
                    "🎚️",
                )
                return False
        return (
            self._server_barge_in_enabled
            and assistant_was_active
            and not self._server_barge_in_in_progress
        )

    def _on_input_speech_stopped(self):
        self.state.on_input_speech_stopped()

    def _on_conversation_item_done(self, data: dict[str, Any]):
        meaningful = self.state.on_conversation_item_done(data)
        self._log_user_transcript_from_item(data)
        return meaningful

    def _log_user_transcript_from_item(self, data: dict[str, Any]):
        """Log finalized user transcript when present in conversation.item.done."""
        item = data.get("item") or {}
        if item.get("role") != "user":
            return

        item_id = item.get("id")
        content = item.get("content") or []
        transcript_parts: list[str] = []
        for part in content:
            transcript = (part.get("transcript") or "").strip()
            if transcript:
                transcript_parts.append(transcript)

        transcript = " ".join(transcript_parts).strip()
        if not transcript:
            return
        if item_id and item_id in self._logged_user_transcript_item_ids:
            return

        logger.info(f"User said: {transcript!r}", "🗣️")
        if item_id:
            self._logged_user_transcript_item_ids.add(item_id)
        mood_manager.apply_user_text(transcript)
        note_presence()

    def _on_user_transcript_done(self, data: dict[str, Any]):
        """Handle direct user transcription completion events."""
        transcript = (data.get("transcript") or "").strip()
        item_id = data.get("item_id")
        if transcript:
            # Meaningful user reply received: clear follow-up retry counter.
            self.state.mark_user_turn_meaningful()
            self.state.mark_user_transcript(transcript)
            already_logged = (
                item_id and item_id in self._logged_user_transcript_item_ids
            )
            if not already_logged:
                logger.info(f"User said: {transcript!r}", "🗣️")
                if item_id:
                    self._logged_user_transcript_item_ids.add(item_id)
                mood_manager.apply_user_text(transcript)
                note_presence()
            return

        logger.verbose(
            f"User transcription completed but empty (item_id={item_id!r})",
            "ℹ️",
        )
        self.state.on_transcript_done(data)

    def _on_audio_out(self, data: dict[str, Any]):
        if (
            data.get("response_id") in self._cancelled_response_ids
            or data.get("response_id") in self._interrupted_response_ids
        ):
            return
        self.audio_handler.on_audio_delta(data)

    def _on_transcript_done(self, data: dict[str, Any]):
        self.state.on_transcript_done(data)

    def _on_transcript_delta(self, t: str, data: dict[str, Any]):
        delta = data.get("delta", "")
        self.state.on_transcript_delta(t, delta, data.get("item_id"))

    def _on_tool_args_delta(self, data: dict[str, Any]):
        key = data.get("item_id") or data.get("call_id") or data.get("name")
        if not key:
            return
        if self._runaway_tool_args:
            return
        self._tool_args_buffer[key] = self._tool_args_buffer.get(key, "") + data.get(
            "arguments", ""
        )
        if len(self._tool_args_buffer[key]) > MAX_TOOL_ARGUMENT_CHARS:
            self._tool_args_buffer.pop(key, None)
            self._runaway_tool_args = True
            logger.warning("Tool arguments exceeded the limit; cancelling response.")
            asyncio.create_task(self._cancel_runaway_response())

    async def _cancel_runaway_response(self):
        self.tool_calls.cancel()
        with contextlib.suppress(Exception):
            await self._ws_send_json({"type": "response.cancel"})

    async def _on_tool_args_done(self, data: dict[str, Any]):
        name = data.get("name")
        call_id = data.get("call_id")
        key = data.get("item_id") or call_id or name
        buffered = self._tool_args_buffer.pop(key, "{}")
        raw_args = data.get("arguments") or buffered
        response_id = data.get("response_id") or self._current_response_id
        if (
            not name
            or self._runaway_tool_args
            or response_id in self._interrupted_response_ids
            or not self.session_active.is_set()
        ):
            return
        if len(raw_args) > MAX_TOOL_ARGUMENT_CHARS:
            await self._cancel_runaway_response()
            return
        if name not in {
            "web_search",
            "get_news_digest",
            "describe_scene",
            "search_local_knowledge",
            "smart_home_command",
        }:
            # Local turn/profile/song controls retain their existing ordering.
            # Only external work runs independently of the receive loop.
            await self.function_handler.handle(name, raw_args, call_id)
        elif call_id:
            self._tool_answer_awaiting_speech = True
            self.tool_calls.start(name, raw_args, call_id, response_id)

    def _on_tool_calls_finished(self, response_id):
        if (
            self.session_active.is_set()
            and response_id == self._current_response_id
            and not self.state.response_active
            and not self.state._triggered_new_response
        ):
            self._response_finish_task = asyncio.create_task(
                self._finish_response_after_playback(response_id)
            )

    async def _report_tool_failure(self, call_id, name, error):
        logger.warning(f"Tool {name} failed or timed out: {error}")
        await self._ws_send_json({
            "type": "conversation.item.create",
            "item": {
                "type": "function_call_output",
                "call_id": call_id,
                "output": json.dumps({
                    "ok": False,
                    "error": "Tool failed or timed out; completion is unknown.",
                }),
            },
        })
        self.state._triggered_new_response = True
        self._next_response_is_tool_continuation = True
        await self._ws_send_json({
            "type": "response.create",
            "response": {"tool_choice": "none"},
        })

    @staticmethod
    def _response_spoke_an_answer(response: dict[str, Any]) -> bool:
        """Whether this response is the one that spoke the answer out loud.

        A response that speaks a lead-in and then calls a real tool has not
        answered anything: "Checking." is not the price. The answer is still
        owed until the continuation says it.
        """
        spoke = False
        for item in response.get("output") or []:
            if item.get("type") == "function_call":
                if item.get("name") != "conversation_state":
                    return False
                continue
            if item.get("type") != "message" or item.get("role") != "assistant":
                continue
            if item.get("content"):
                spoke = True
        return spoke

    @staticmethod
    def _response_said_nothing(response: dict[str, Any]) -> bool:
        """Whether a completed response spoke no words at all.

        The 2.x models do this even after a tool has handed them the answer to
        read out: the search comes back with a price, the model spends its turn
        reasoning, calls the end-of-turn signal and never speaks.

        Silence is judged on spoken content only, never on the "phase" label.
        A short but complete reply often arrives tagged "commentary" - Billy's
        "Goodbye for now." was one - and treating that as an unfinished lead-in
        made him answer a second time, at length, over the top of himself.

        A real tool call is different: that response is meant to be silent,
        because the tool's own continuation carries the spoken answer.
        """
        if response.get("status") != "completed":
            return False
        items = response.get("output") or []
        if not items:
            # A completed response carrying nothing at all says only that the
            # provider closed it out; it is not evidence the model chose to
            # stay silent. Speaking here would answer echo.
            return False
        for item in items:
            if item.get("type") == "function_call":
                if item.get("name") != "conversation_state":
                    return False
                continue
            if item.get("type") != "message" or item.get("role") != "assistant":
                continue
            if item.get("content"):
                return False
        return True

    async def _ask_for_the_actual_answer(self):
        """Nudge the model to answer after it closed the turn without one."""
        from .session.function_handler import turn_directive_response

        self._asked_for_answer_this_turn = True
        logger.info(
            "Response closed the turn without saying anything; asking for the "
            "answer itself.",
            "🔁",
        )
        self._tool_answer_awaiting_speech = False
        self.state._triggered_new_response = True
        self._next_response_is_tool_continuation = True
        await self._ws_send_json(
            turn_directive_response(
                "Your previous response ended without saying anything out loud. "
                "Say the answer now, using what the tool just returned. Speak it "
                "exactly once, as a single spoken part: do not open with a lead-in, "
                "do not announce what you are about to do, and do not say the same "
                "thing again in different words afterwards. Never mention or answer "
                "this note - it is not something the user said."
            )
        )

    async def _on_response_done(self, data: dict[str, Any]):
        response = data.get("response") or {}
        response_id = response.get("id")
        if response_id == self._current_response_id:
            self._response_done_event.set()
        # The provider response is no longer cancellable as soon as response.done
        # arrives, even though locally queued speaker audio may continue playing.
        self.state.response_active = False
        if (
            self._server_barge_in_in_progress
            and response_id == self._server_barge_in_response_id
        ):
            self._cancelled_response_ids.discard(response_id)
            self.state._skip_post_response_once = False
            self.state.allow_mic_input = True
            self.state.assistant_speaking = False
            self.last_activity[0] = time.time()
            logger.info(
                "Interrupted response closed; provider VAD is collecting the "
                "rest of the user's turn.",
                "🎤",
            )
            if self._pending_client_response_create:
                self._pending_client_response_create = False
                await self._ws_send_json(self._create_user_response_payload())
                logger.info(
                    "Confirmed user audio turn; requested assistant response.",
                    "✅",
                )
            return
        if self.state._skip_post_response_once:
            response = data.get("response") or {}
            raw_status_details = response.get("status_details")
            status_details = (
                raw_status_details if isinstance(raw_status_details, dict) else {}
            )
            cancelled_by_client = (
                status_details.get("type") == "cancelled"
                and status_details.get("reason") == "client_cancelled"
            )
            output_items = response.get("output") or []
            has_meaningful_output = bool(
                self.state._turn_had_speech
                or self.state._saw_follow_up_call
                or any(
                    (item.get("type") == "message" and (item.get("content") or []))
                    or item.get("type") == "function_call"
                    for item in output_items
                )
            )

            # Manual turn-handoff interrupts intentionally cancel the current response.
            # Even if partial transcript/audio exists, post-response follow-up logic
            # should be skipped because the mic was already reopened explicitly.
            if cancelled_by_client:
                self._cancelled_response_ids.discard(response_id)
                self.state._skip_post_response_once = False
                self.state.allow_mic_input = True
                self.state.assistant_speaking = False
                self.last_activity[0] = time.time()
                logger.info(
                    "Skipping post-response handling for client-cancelled interrupt; mic handoff already active.",
                    "🔇",
                )
                return

            # We only skip post-response handling when the cancelled turn truly produced
            # no assistant output. If output exists, process it normally to avoid getting
            # stuck in a half-open "listening/retry" state.
            if not has_meaningful_output:
                self._cancelled_response_ids.discard(response_id)
                self.state._skip_post_response_once = False
                self.state.allow_mic_input = True
                self.state.assistant_speaking = False
                self.last_activity[0] = time.time()
                logger.info(
                    "Skipping post-response handling for cancelled short/noise turn; staying in listening mode.",
                    "🔇",
                )
                return

            logger.info(
                "Skip flag was set, but assistant output was present; continuing normal post-response handling.",
                "🔄",
            )
            self.state._skip_post_response_once = False

        response = data.get("response") or {}
        raw_status_details = response.get("status_details")
        status_details = (
            raw_status_details if isinstance(raw_status_details, dict) else {}
        )
        error = status_details.get("error")
        if error:
            error_type = (error.get("type") or error.get("code") or "error").lower()
            error_message = error.get("message", "Unknown error")
            logger.error(f"OpenAI API Error [{error_type}]: {error_message}")
            mapped_code = "noapikey" if "invalid_api_key" in error_type else "error"
            await self.error_handler.play_error_sound(mapped_code, error_message)
            return
        if self.tool_calls.pending(response_id):
            # The tool owns completion/continuation. Do not reopen the mic or
            # end an announcement just because its initial response has ended.
            self.tool_calls.release_input_after_playback(response_id)
            return
        logger.success("Assistant response complete.", "✿")

        if self._response_spoke_an_answer(response):
            # The answer has been said out loud, so nothing is outstanding.
            self._tool_answer_awaiting_speech = False

        if (
            self._tool_answer_awaiting_speech
            and not self._asked_for_answer_this_turn
            and not self.state._triggered_new_response
            and self._response_said_nothing(response)
        ):
            await self._ask_for_the_actual_answer()
            return

        if TEXT_ONLY_MODE:
            await self._complete_response()
            return

        self._response_finish_task = asyncio.create_task(
            self._finish_response_after_playback(response_id)
        )

    def _should_defer_message(self, data: dict[str, Any]) -> bool:
        """Whether to hold a message until the pending response has finished."""
        task = self._response_finish_task
        if task is None or task.done():
            return False
        if not self._client_managed_vad:
            # Without client-managed VAD there is no local echo gate to keep
            # accurate, so keep the original fully sequential behavior.
            return True
        t = data.get("type") or ""
        if t in self.LIVE_INPUT_EVENT_TYPES:
            return False
        if t == "conversation.item.done":
            item = data.get("item") or {}
            return item.get("role") != "user"
        return True

    async def _finish_response_after_playback(self, response_id: str | None):
        """Wait for local playback, then run post-response handling."""
        try:
            await self._wait_for_response_playback(response_id)
        except asyncio.CancelledError:
            self._deferred_messages.clear()
            raise
        except Exception as e:
            logger.error(f"Error finishing response: {e}")
            self.session_active.clear()
        await self._flush_deferred_messages()

    async def _flush_deferred_messages(self):
        """Handle messages that arrived while the response was finishing."""
        current = asyncio.current_task()
        try:
            while self._deferred_messages:
                if self._response_finish_task is not current:
                    # A deferred response.done started a new finish task; it
                    # now owns the remaining messages.
                    return
                if not self.session_active.is_set():
                    self._deferred_messages.clear()
                    return
                await self.handle_message(self._deferred_messages.popleft())
        except Exception as e:
            logger.error(f"Error handling deferred message: {e}")
            self._deferred_messages.clear()
            self.session_active.clear()

    async def _wait_for_response_playback(self, response_id: str | None):
        """Wait for queued speaker audio, then complete the response."""
        try:
            completed = await self.audio_handler.wait_for_playback_complete(
                timeout=PLAYBACK_DRAIN_TIMEOUT_SECONDS
            )
            if completed is False or not self.session_active.is_set():
                return
        except audio.PlaybackError as exc:
            logger.warning(f"Response playback failed: {exc}")
            await self.stop_session(reason="playback_failed")
            return
        except asyncio.TimeoutError:
            logger.warning(
                "Playback made no progress for "
                f"{PLAYBACK_DRAIN_TIMEOUT_SECONDS:.0f}s of response "
                "completion; ending the session because output is stalled.",
                "⚠️",
            )
            audio.playback_queue.fail(TimeoutError("Speaker playback stalled"))
            audio.stop_playback()
            await self.stop_session(reason="playback_timeout")
            return
        # A local barge-in may have stopped queued playback while this
        # handler was awaiting completion. That path already owns the mic
        # handoff, so do not save an emptied buffer or transition twice.
        if self.state._skip_post_response_once:
            self._cancelled_response_ids.discard(response_id)
            self.state._skip_post_response_once = False
            self.audio_handler.signal_playback_done()
            self.state.on_response_done()
            logger.info(
                "Skipping post-response handling after late playback interruption; mic handoff already active.",
                "🔇",
            )
            return
        # Any provider item still open from playback may only be answered
        # on evidence captured from here on (after the speaker tail).
        self.state.begin_post_playback_window(POST_PLAYBACK_ECHO_SETTLE_SECONDS)
        self.audio_handler.save_response_audio()
        self.audio_handler.clear_buffer()
        self.audio_handler.signal_playback_done()
        self.last_activity[0] = time.time()

        await self._complete_response()

    async def _complete_response(self):
        # Only mark assistant turn complete after local playback has finished.
        self.state.on_response_done()

        # Check if conversation_state was called - if not, log warning
        # (heuristic will be used in _post_response_handling)
        if (
            is_conversation_state_enabled()
            and not self.state._saw_follow_up_call
            and self.state._turn_had_speech
        ):
            logger.warning(
                "⚠️ conversation_state was NOT called by the model - using heuristic fallback"
            )
            heuristic_result = self.state.wants_follow_up_heuristic()
            logger.verbose(
                f"Using heuristic fallback: follow_up_expected={heuristic_result}",
                "🔍",
            )

        # Kickoff follow-up switch
        if self.kickoff_text and not self.kickoff_first_turn_done:
            if self.state._turn_had_speech:
                self.kickoff_first_turn_done = True
                if self.kickoff_to_interactive:
                    logger.info(
                        "Kickoff complete — switching to interactive mode.", "🔁"
                    )
                    self.mic_manager.start()
                    self.state._saw_follow_up_call = False
                    self.state._last_user_turn_meaningful = False
                    self.state.full_response_text = ""
                    self.last_activity[0] = time.time()
                    return
                if self.autofollowup == "auto":
                    asked_question = self.state.wants_follow_up_heuristic()
                    wants_follow_up, kickoff_source = self._decide_follow_up_policy(
                        asked_question=asked_question,
                        # Kickoff has no prior user turn in this session; this
                        # flag is only relevant for retry accounting.
                        last_user_turn_meaningful=False,
                    )
                    logger.info(
                        f"Kickoff follow-up decision | wants={wants_follow_up} | source={kickoff_source}",
                        "🧭",
                    )
                    if wants_follow_up:
                        logger.info("Auto follow-up detected — opening mic.", "🔁")
                        opened = await self.mic_manager.start_after_playback()
                        if not opened:
                            logger.error(
                                "Failed to reopen mic for kickoff follow-up. Ending session.",
                                "❌",
                            )
                            await self.stop_session(
                                reason="kickoff_followup_open_failed"
                            )
                            return
                        self.last_activity[0] = time.time()
                        # Kickoff path already handled follow-up reopening.
                        # Do not also run generic post-response handling.
                        self.state._saw_follow_up_call = False
                        self.state._last_user_turn_meaningful = False
                        self.state.full_response_text = ""
                        return
                    logger.info(
                        "Kickoff complete — no follow-up needed. Closing session.",
                        "🔁",
                    )
                    await self.stop_session(reason="kickoff_no_followup")
                    return
            else:
                logger.verbose(
                    "Kickoff turn ended with no speech (tool-only). Waiting for next turn.",
                    "ℹ️",
                )

        if self.run_mode == "dory":
            logger.info("Dory mode active. Ending session after single response.", "🎣")
            await self.stop_session(reason="run_mode_dory")
            return

        # Post-response handling: decide whether to reopen mic or end session
        await self._post_response_handling()

    def _decide_follow_up_policy(
        self, *, asked_question: bool, last_user_turn_meaningful: bool
    ) -> tuple[bool, str]:
        """Centralized follow-up policy decision.

        Returns:
            (wants_follow_up, source)
            source is a stable reason label for logging/debugging.
        """
        if self.autofollowup == "always":
            return True, "mode_always"
        if self.autofollowup == "never":
            return False, "mode_never"

        # Announcement sessions (MQTT say one-shot) should never reopen mic.
        if self.session_intent == "announcement":
            return False, "announcement"

        user_ended = (
            self.session_intent == "interactive"
            and _user_clearly_ended_conversation(self.state._last_user_transcript)
        )
        if user_ended:
            return False, "user_ended"

        # Honor explicit conversation_state whenever present.
        # This is especially important on models that reliably call the tool
        # (e.g. realtime-1.5), where rhetorical phrasing may contain '?' but
        # still not require a follow-up turn.
        if self.state._saw_follow_up_call:
            if self.state.follow_up_expected:
                if last_user_turn_meaningful:
                    return True, "conversation_state"
                return True, "conversation_state_low_conf"
            return False, "conversation_state"

        # Enforce deterministic UX fallback for interactive sessions.
        if self.session_intent == "interactive" and asked_question:
            return True, "interactive_question"

        if (
            self.session_intent == "interactive"
            and is_conversation_state_enabled()
            and not self.state._post_response_listen_opened
        ):
            return True, "default_listen_missing_conversation_state"

        if (
            self.session_intent == "interactive"
            and not self.state._post_response_listen_opened
        ):
            return True, "default_listen"

        # Fallback heuristic for models that skipped conversation_state.
        return asked_question, "heuristic_question" if asked_question else "heuristic"

    async def _post_response_handling(self):
        """Handle post-response logic: reopen mic or end session."""
        last_user_turn_meaningful = self.state._last_user_turn_meaningful
        if not last_user_turn_meaningful:
            total_chunks = int(self.state._last_committed_audio_chunks or 0)
            loud_chunks = int(self.state._last_committed_loud_audio_chunks or 0)
            peak_rms = float(self.state._last_committed_peak_rms or 0.0)
            had_server_speech = bool(self.state._last_committed_had_server_speech)
            local_speech_floor = max(300.0, SILENCE_THRESHOLD * 0.5)
            audio_evidence_meaningful = (
                (loud_chunks >= 2 and peak_rms >= local_speech_floor)
                or loud_chunks >= 4
                or (
                    had_server_speech
                    and total_chunks >= 8
                    and (
                        (loud_chunks >= 2 and peak_rms >= local_speech_floor)
                        or loud_chunks >= 4
                    )
                )
            )
            if audio_evidence_meaningful:
                last_user_turn_meaningful = True
                self.state._last_user_turn_meaningful = True
                logger.verbose(
                    (
                        "Promoting last user turn to meaningful from audio evidence "
                        f"(chunks={total_chunks}, loud={loud_chunks}, peak_rms={peak_rms:.1f}, "
                        f"server_speech={had_server_speech}, floor={local_speech_floor:.1f})."
                    ),
                    "🎤",
                )
        if self.state.full_response_text.strip():
            logger.info(
                f"📝 Transcript completed: \"{self.state.full_response_text.strip()}\""
            )
        logger.verbose(f"Full response: {self.state.full_response_text.strip()}", "🧠")

        # If a new response was triggered (greeting, HA command, etc), skip post-response handling
        if self.state._triggered_new_response:
            logger.info("New response triggered, skipping post-response handling", "🔄")
            return

        if not self.session_active.is_set():
            logger.info(
                "Session inactive after timeout or interruption. Not restarting.", "🚪"
            )
            self._set_idle_state()
            stop_all_motors()
            await self._close_ws()
            return

        # If the model produced no spoken output this turn (tool-only/empty turn),
        # keep listening and avoid follow-up heuristics/retry accounting.
        if not self.state._turn_had_speech:
            logger.info(
                "No assistant speech this turn; staying in listening mode.",
                "🔇",
            )
            self.state._saw_follow_up_call = False
            self.state.full_response_text = ""
            self.state._last_user_turn_meaningful = False
            self.last_activity[0] = time.time()
            opened = await self.mic_manager.start_after_playback()
            if not opened:
                logger.error(
                    "Failed to reopen mic after tool-only turn. Ending session.",
                    "❌",
                )
                self._set_idle_state()
                stop_all_motors()
                await self._close_ws()
            return

        # Determine if follow-up is expected
        asked_question = self.state.wants_follow_up_heuristic()

        # Detailed follow-up decisions are available at Verbose level
        logger.verbose(
            f"Follow-up decision | mode={self.autofollowup}"
            f" | intent={self.session_intent}"
            f" | tool_expects={self.state.follow_up_expected}"
            f" | qmark={asked_question}"
            f" | had_speech={self.state._turn_had_speech}"
            f" | saw_follow_up_call={self.state._saw_follow_up_call}",
            "🧪",
        )

        wants_follow_up, follow_up_source = self._decide_follow_up_policy(
            asked_question=asked_question,
            last_user_turn_meaningful=last_user_turn_meaningful,
        )
        logger.verbose(
            f"Follow-up policy result | wants={wants_follow_up} | source={follow_up_source}",
            "🧭",
        )
        if follow_up_source == "interactive_question" and wants_follow_up:
            logger.info(
                "Interactive question detected; forcing follow-up window.", "🔁"
            )

        if is_conversation_state_enabled() and not self.state._saw_follow_up_call:
            logger.verbose(
                "conversation_state not called this turn; using heuristic instead."
            )

        if wants_follow_up:
            if follow_up_source in DEFAULT_LISTEN_SOURCES:
                self.state._post_response_listen_opened = True
                logger.info(
                    f"Opening default post-response listen window (source={follow_up_source}).",
                    "🔁",
                )
            elif follow_up_source in EXPLICIT_FOLLOW_UP_SOURCES:
                if not last_user_turn_meaningful:
                    had_server_speech = bool(
                        self.state._last_committed_had_server_speech
                    )
                    loud_chunks = int(self.state._last_committed_loud_audio_chunks or 0)
                    credible_server_speech = had_server_speech and loud_chunks >= 2
                    if credible_server_speech:
                        logger.info(
                            "Explicit follow-up detected credible server speech with low-confidence transcript; not consuming retry budget.",
                            "🔁",
                        )
                    elif self.state.follow_up_retry_count >= FOLLOW_UP_RETRY_LIMIT:
                        logger.info(
                            f"Follow-up retry limit reached ({FOLLOW_UP_RETRY_LIMIT}, source={follow_up_source}). Ending session.",
                            "🛑",
                        )
                        self.state._saw_follow_up_call = False
                        self.state.follow_up_retry_count = 0
                        self.state._last_user_turn_meaningful = False
                        self._set_idle_state()
                        stop_all_motors()
                        await self._close_ws()
                        return
                    else:
                        self.state.increment_follow_up_retry()
                        logger.info(
                            f"Explicit follow-up expected after empty/noisy turn (source={follow_up_source}). "
                            f"Keeping session open (retry {self.state.follow_up_retry_count}/{FOLLOW_UP_RETRY_LIMIT}).",
                            "🔁",
                        )
                else:
                    self.state.follow_up_retry_count = 0
                    logger.info(
                        f"Explicit follow-up expected after meaningful user input (source={follow_up_source}). Keeping session open.",
                        "🔁",
                    )
            else:
                if not last_user_turn_meaningful:
                    if self.state.follow_up_retry_count >= FOLLOW_UP_RETRY_LIMIT:
                        logger.info(
                            f"Follow-up retry limit reached ({FOLLOW_UP_RETRY_LIMIT}, source={follow_up_source}). Ending session.",
                            "🛑",
                        )
                        self.state._saw_follow_up_call = False
                        self.state.follow_up_retry_count = 0
                        self.state._last_user_turn_meaningful = False
                        self._set_idle_state()
                        stop_all_motors()
                        await self._close_ws()
                        return
                    self.state.increment_follow_up_retry()
                    logger.info(
                        f"Follow-up expected after empty/noisy turn (source={follow_up_source}). "
                        f"Keeping session open (retry {self.state.follow_up_retry_count}/{FOLLOW_UP_RETRY_LIMIT}).",
                        "🔁",
                    )
                else:
                    self.state.follow_up_retry_count = 0
                    logger.info(
                        f"Follow-up expected after meaningful user input (source={follow_up_source}). Keeping session open.",
                        "🔁",
                    )
            # Reset the flag after using it
            self.state._saw_follow_up_call = False
            self.state._last_user_turn_meaningful = False
            opened = await self.mic_manager.start_after_playback()
            if not opened:
                logger.error(
                    "Failed to reopen mic for follow-up window. Ending session.",
                    "❌",
                )
                self.state.follow_up_retry_count = 0
                self._set_idle_state()
                stop_all_motors()
                await self._close_ws()
                return
            self.state.full_response_text = ""
            self.last_activity[0] = time.time()
            return

        logger.info("No follow-up. Ending session.", "🛑")
        # Reset the flag after using it
        self.state._saw_follow_up_call = False
        self.state.follow_up_retry_count = 0
        self.state._last_user_turn_meaningful = False
        self._set_idle_state()
        stop_all_motors()
        await self._close_ws()

    # ---- Mic helpers -------------------------------------------------
    @monitored_session
    async def start(self):
        if getattr(self.realtime_ai_provider, "continuous_audio", False) is True:
            from .session.live_session import LiveSession

            self._live = LiveSession(self)
            await self._live.start()
            return
        self.loop = asyncio.get_running_loop()
        logger.info("Session starting...", "⏱️")

        # Load the configured user and preferred persona before opening the
        # realtime session. Otherwise startup configures a guest/default session
        # and immediately sends a second full session.update after auto-identify.
        await self.user_handler.auto_identify_default_user()

        await self.persona_handler.reload_persona_from_profile()

        # One bounded retry per new session. Never construct the DSP in the
        # realtime microphone callback or repeatedly retry a broken engine.
        aec_active = not TEXT_ONLY_MODE and await asyncio.to_thread(
            audio.recover_echo_cancellation
        )
        provider_name = self.realtime_ai_provider.get_provider_name()
        self._server_barge_in_enabled = aec_active
        self._client_managed_vad = aec_active and provider_name == "openai"
        self._server_barge_in_in_progress = False
        self._server_barge_in_response_id = None
        self._barge_in_confirmation_scheduled = False
        self._pending_client_response_create = False
        self._next_response_follows_interruption = False
        self._pending_barge_in_mood_event = False
        self._confirmed_barge_ins = 0
        self._active_server_speech_item_id = None
        self._assistant_overlap_speech_item_ids.clear()
        self._quiet_speech_item_ids.clear()
        self._locally_confirmed_barge_in_item_ids.clear()
        self._manual_handoff_discard_item_ids.clear()
        self._manual_handoff_accept_after = 0.0
        vad_params = dict(SERVER_VAD_PARAMS[TURN_EAGERNESS])
        if aec_active:
            vad_params["threshold"] = _aec_vad_threshold(AEC_BARGE_IN_SNR_DB)
        logger.verbose(f"🔧 VAD Parameters (eagerness={TURN_EAGERNESS}): {vad_params}")
        if aec_active:
            logger.info(
                "Natural barge-in uses WebRTC AEC3 voice detection plus provider VAD "
                f"(speech threshold={vad_params['threshold']:.2f}).",
                "🎙️",
            )
        logger.info(
            f"🔧 Audio Config: SILENCE_THRESHOLD={SILENCE_THRESHOLD}, MIC_TIMEOUT_SECONDS={MIC_TIMEOUT_SECONDS}"
        )

        # Reset state
        self.audio_handler.clear_buffer()
        self.state.reset_for_new_session()
        self._logged_user_transcript_item_ids.clear()
        self.last_activity[0] = time.time()
        self.session_active.set()
        self._stopping = False
        self._interaction_count_recorded = False
        self._local_vad_active = False
        self._local_vad_hold_until = 0.0

        logger.info(
            f"🔧 Mic state check: allow_mic_input={self.state.allow_mic_input}, "
            f"session_active={self.session_active.is_set()}, "
            f"playback_done_event={'SET' if audio.playback_done_event.is_set() else 'CLEAR (waiting for wake-up)'}, "
            f"TEXT_ONLY_MODE={TEXT_ONLY_MODE}",
            "🔧",
        )

        # Open the capture stream while the realtime session connects. The mic
        # callback ignores wake-up playback and buffers post-wake audio until the
        # websocket/session is ready, so early words are not dropped.
        if not TEXT_ONLY_MODE and not self.kickoff_text:
            self.mic_manager.start()

        async with self.ws_lock:
            if self.ws is None:
                try:
                    persona_voice = persona_manager.get_current_persona_voice()
                    provider_name = self.realtime_ai_provider.get_provider_name()
                    logger.info(
                        f"Using persona '{persona_manager.current_persona}' voice '{persona_voice}' for session startup",
                        "🎭",
                    )
                    self.ws = await self.realtime_ai_provider.connect(
                        instructions=get_instructions_with_user_context(provider_name),
                        tools=get_tools_for_current_mode(),
                        server_vad_params=vad_params,
                        create_response=not self._client_managed_vad,
                        interrupt_response=(
                            aec_active and not self._client_managed_vad
                        ),
                        text_only_mode=TEXT_ONLY_MODE,
                        voice=persona_voice,
                    )

                    # Kickoff message (from MQTT say)
                    if self.kickoff_text:
                        if self.kickoff_kind == "prompt":
                            kickoff_payload = self.kickoff_text
                        elif self.kickoff_kind == "literal":
                            follow_up_clause = (
                                "After you finish speaking, call `conversation_state` once. "
                                "If the line is not a question and needs no reply, set expects_follow_up=false."
                                if is_conversation_state_enabled()
                                else "After you finish speaking, end naturally. Do not include internal tool-call text."
                            )
                            kickoff_payload = (
                                "Speak EXACTLY the literal MQTT text below, verbatim, and nothing else.\n"
                                "Rules:\n"
                                "- Do not add commentary, style, jokes, or follow-up questions.\n"
                                "- Do not paraphrase or expand.\n"
                                "- Do not prepend or append any words.\n"
                                "- Only include quote characters if they are part of the literal message itself.\n\n"
                                f"Literal message: {self.kickoff_text}"
                                "\n\n"
                                f"{follow_up_clause}"
                            )
                        else:
                            kickoff_payload = self.kickoff_text

                        await self.realtime_ai_provider.send_message(
                            self.ws,
                            {
                                "type": "conversation.item.create",
                                "item": {
                                    "type": "message",
                                    "role": "user",
                                    "content": [
                                        {"type": "input_text", "text": kickoff_payload}
                                    ],
                                },
                            },
                        )
                        await self.realtime_ai_provider.send_message(
                            self.ws, {"type": "response.create"}
                        )

                except websockets.exceptions.ConnectionClosedError as e:
                    reason = getattr(e, "reason", str(e))
                    if "invalid_api_key" in reason:
                        await self.error_handler.play_error_sound("noapikey", reason)
                    else:
                        await self.error_handler.play_error_sound("error", reason)
                    return

                except socket.gaierror:
                    await self.error_handler.play_error_sound(
                        "nowifi", "Network unreachable or DNS failed"
                    )
                    return

                except Exception as e:
                    await self.error_handler.play_error_sound("error", str(e))
                    return

        if not TEXT_ONLY_MODE:
            self.audio_handler.ensure_playback_worker()

        await self.run_stream()

    async def run_stream(self):
        if not TEXT_ONLY_MODE and not audio.playback_done_event.is_set():
            while not audio.playback_done_event.is_set():
                if not self.session_active.is_set():
                    return
                await asyncio.sleep(0.01)

        logger.info(
            "Mic stream active. Say something..."
            if not self.kickoff_text
            else "Announcing kickoff...",
            "🎙️" if not self.kickoff_text else "📣",
        )
        if self.kickoff_text:
            self._set_speaking_state()

        try:
            # Start mic immediately for normal interactive sessions.
            # Keep the session.updated fallback below in case startup races.
            if not self.kickoff_text:
                self.mic_manager.start()

            assert self.ws is not None
            ws = self.ws
            while True:
                if not self.session_active.is_set():
                    logger.verbose(
                        "Session marked inactive, stopping stream loop.", "🚪"
                    )
                    break

                try:
                    message = await asyncio.wait_for(ws.recv(), timeout=1.0)
                except asyncio.TimeoutError:
                    # Periodic wake-up so stop/session_active changes are respected
                    # even if provider websocket is quiet.
                    continue
                except websockets.exceptions.ConnectionClosed:
                    if self.session_active.is_set():
                        logger.info("Websocket stream closed.", "🔌")
                    break

                data = json.loads(message)
                if not (data.get("type") or "").endswith("delta"):
                    logger.verbose(f"Raw message: {data}", "🔁")

                if data.get("type") in ("session.updated", "session_updated"):
                    self.session_initialized = True
                    self.mic_manager.flush_prebuffer()
                    # Fallback: start mic if it wasn't already started.
                    if not self.kickoff_text and not self.mic_manager.mic_running:
                        logger.info(
                            "🎵 Session initialized with VAD settings, starting mic",
                            "✅",
                        )
                        self.mic_manager.start()

                if self._should_defer_message(data):
                    self._deferred_messages.append(data)
                    continue
                await self.handle_message(data)

        except Exception as e:
            if (
                isinstance(e, websockets.exceptions.ConnectionClosed)
                and not self.session_active.is_set()
            ):
                logger.info(f"Websocket closed during shutdown: {e}", "🔌")
            else:
                logger.error(f"Error opening mic input: {e}")
            self.session_active.clear()

        finally:
            self.tool_calls.cancel()
            # Let a pending response finish (playback drain + post-response
            # handling) before tearing the stream down, as the inline await did.
            finish_task = self._response_finish_task
            if finish_task is not None and not finish_task.done():
                with contextlib.suppress(Exception):
                    await finish_task
            try:
                self.mic_manager.stop()
                logger.info("Mic stream closed.", "🎙️")
            except Exception as e:
                logger.warning(f"Error while stopping mic: {e}")

    async def handle_message(self, data):
        t = data.get("type") or ""

        if t == "response.created":
            if self.state.should_ignore_short_response():
                self.state._skip_post_response_once = True
                with contextlib.suppress(Exception):
                    await self._ws_send_json({"type": "response.cancel"})
                self.state.allow_mic_input = True
                self.state.assistant_speaking = False
                self.last_activity[0] = time.time()
                logger.info(
                    "Cancelled response triggered by short audio turn; staying in listening mode.",
                    "🔇",
                )
                return
            self._on_response_created(data)
            return
        if t == "input_audio_buffer.speech_started":
            if self._on_input_speech_started(data):
                await self._handle_server_barge_in()
            return
        if t == "input_audio_buffer.speech_stopped":
            self._on_input_speech_stopped()
            return
        if t in self.TRANSCRIPT_DONE_TYPES:
            self._on_transcript_done(data)
            return
        if t in self.AUDIO_OUT_TYPES:
            self._on_audio_out(data)
            return
        if t == "input_audio_buffer.committed":
            # A commit can still be rejected as echo/noise below. It must not
            # cancel a valid pending search before that decision is made.
            if not self.tool_calls.pending(self._current_response_id):
                self._asked_for_answer_this_turn = False
                self._tool_answer_awaiting_speech = False
            self.state.on_audio_committed(self.state._pending_input_audio_chunks)
            return
        if t == "conversation.item.done":
            meaningful = self._on_conversation_item_done(data)
            if self._client_managed_vad and meaningful is not None:
                await self._finish_client_managed_audio_turn(data, meaningful)
            return
        if t in self.USER_TRANSCRIPT_TYPES:
            self._on_user_transcript_done(data)
            return
        if t in self.TRANSCRIPT_DELTA_TYPES and "delta" in data:
            self._on_transcript_delta(t, data)
            return
        if t == "response.function_call_arguments.delta":
            self._on_tool_args_delta(data)
            return
        if t == "response.function_call_arguments.done":
            await self._on_tool_args_done(data)
            return
        if t == "response.done":
            await self._on_response_done(data)
            return
        if t == "error":
            error: dict[str, Any] = data.get("error") or {}
            code = error.get("code", "error").lower()
            message = error.get("message", "Unknown error")
            normalized_message = str(message).strip().lower()
            if code == "response_cancel_not_active" or (
                code == "invalid_request_error"
                and "cancellation failed" in normalized_message
                and "no active response found" in normalized_message
            ):
                logger.verbose(
                    "Ignoring non-fatal cancel race: no active response to cancel.",
                    "ℹ️",
                )
                return
            if code == "conversation_already_has_active_response":
                logger.verbose(
                    "Ignoring non-fatal race: response already in progress.",
                    "ℹ️",
                )
                return
            if code == "invalid_value" and "already shorter than" in normalized_message:
                # The heard position no longer applies to this item (for
                # example playback had already passed its end). Nothing is
                # broken: the unheard tail simply stays in context.
                logger.verbose(
                    "Ignoring truncation past the end of the interrupted item.",
                    "ℹ️",
                )
                return
            if code == "input_audio_buffer_commit_empty":
                logger.verbose(
                    "Ignoring an empty input-audio commit.",
                    "ℹ️",
                )
                return
            mapped_code = "noapikey" if "invalid_api_key" in code else "error"
            logger.error(f"API Error ({mapped_code}): {message}")
            await self.error_handler.play_error_sound(mapped_code, message)
            return
        # else: ignore unrecognized messages silently

    async def stop_session(self, reason: str | None = None):
        if self._stopping:
            return
        self._stopping = True
        # The Live runner must not finish its event loop while another caller
        # is still stopping capture or draining the final session events.
        self._stop_complete = asyncio.Event()
        try:
            self.tool_calls.cancel()
            self._tool_args_buffer.clear()
            if not reason:
                with contextlib.suppress(Exception):
                    caller = inspect.stack()[1]
                    reason = f"caller={caller.function}"
            logger.info(f"Stopping session... ({reason or 'unspecified'})", "🛑")

            # Stop capture forwarding before optional persistence or driver cleanup.
            self.session_active.clear()
            try:
                try:
                    await asyncio.wait_for(
                        asyncio.to_thread(self.mic_manager.stop), timeout=1.0
                    )
                except asyncio.TimeoutError:
                    logger.warning(
                        "Mic stop timed out during session shutdown; continuing teardown.",
                        "⚠️",
                    )
                    self.mic_manager.mic_running = False
                except Exception as exc:
                    logger.warning(f"Mic stop failed during session shutdown: {exc}")
            finally:
                # A mic error or cancellation must not skip connection cleanup.
                await self._close_ws()

            if not self._interaction_count_recorded:
                self._interaction_count_recorded = True
                try:
                    user_manager.increment_current_user_interaction_count()
                except Exception as exc:
                    logger.warning(f"Could not save session interaction count: {exc}")

            # Give the message loop a moment to exit.
            await asyncio.sleep(0.1)
        finally:
            self._stop_complete.set()

    async def request_stop(self):
        logger.info("Stop requested via external signal.", "🛑")
        self.tool_calls.cancel()
        self._tool_args_buffer.clear()
        self.session_active.clear()
        # Ensure run_stream is not left waiting on recv() keepalive timeouts.
        await self._close_ws(timeout=0.5)

    def _barge_in_candidate_active(self) -> bool:
        """Whether speech over Billy is still worth judging.

        The stale-speech release clears the provider's speech flag when its
        segment never resolves, which used to end every chance of confirming an
        interruption: the user could talk for half a minute and nothing would
        happen. Local evidence is still worth judging while Billy is audible
        and the candidate is open.
        """
        if self.state._server_input_speaking:
            return True
        return bool(
            self.mic_manager.candidate_open()
            and (self.state.assistant_speaking or audio.is_billy_speaking())
        )

    def schedule_server_barge_in_confirmation(self):
        """Promote a provider VAD candidate once local adaptive evidence agrees."""
        if (
            not self._client_managed_vad
            or self._server_barge_in_in_progress
            or self._barge_in_confirmation_scheduled
            or not self._barge_in_candidate_active()
        ):
            return
        confirmed, details = self.mic_manager.has_barge_in_evidence(AEC_BARGE_IN_SNR_DB)
        if not confirmed:
            # Say every couple of seconds why an open candidate is still not
            # accepted, so a failed interruption leaves a trail instead of
            # only the single line logged when it started.
            now = time.time()
            if now - self._last_barge_in_evidence_log >= 2.0:
                self._last_barge_in_evidence_log = now
                similarity = details.get("playback_similarity")
                trend_limit = details.get("trend_limit")
                baseline = details.get("candidate_echo_baseline")
                logger.verbose(
                    (
                        "Barge-in candidate still unconfirmed "
                        f"(energy={details['evidence']}/{details['required']}, "
                        f"voice={details['voice_evidence']}/"
                        f"{details['voice_required']}, "
                        "independent="
                        f"{details.get('independent_evidence', 0)}/"
                        f"{details.get('independent_required', 0)}, "
                        "trend="
                        f"{details.get('trend_evidence', 0)} "
                        + (
                            "(limit=n/a)"
                            if trend_limit is None
                            else f"(limit={trend_limit:.2f})"
                        )
                        + ", similarity="
                        + ("n/a" if similarity is None else f"{similarity:.2f}")
                        + ", echo_baseline="
                        + ("n/a" if baseline is None else f"{baseline:.2f}")
                        + f" from {details.get('echo_samples', 0)} samples, "
                        + f"peak={details['peak']:.1f}, "
                        + f"threshold={details['threshold']:.1f})."
                    ),
                    "🎚️",
                )
            return
        if self.loop is None:
            return

        self._barge_in_confirmation_scheduled = True

        def create_confirmation_task():
            asyncio.create_task(self._run_server_barge_in_confirmation())

        self.loop.call_soon_threadsafe(create_confirmation_task)

    async def _run_server_barge_in_confirmation(self):
        try:
            if not self._barge_in_candidate_active():
                return
            confirmed, details = self.mic_manager.has_barge_in_evidence(
                AEC_BARGE_IN_SNR_DB
            )
            if not confirmed:
                return

            evidence_threshold = float(details.get("threshold") or 0.0)
            item_id = self._active_server_speech_item_id
            if item_id:
                self._locally_confirmed_barge_in_item_ids.add(item_id)
            playback_similarity_min = details.get("playback_similarity_min")
            playback_similarity_min_text = (
                "n/a"
                if playback_similarity_min is None
                else f"{float(playback_similarity_min):.2f}"
            )
            confirmed_via_trend = bool(details.get("trend_confirmed"))
            logger.info(
                "Post-AEC independent voice and provider VAD agreed "
                f"(energy={details['evidence']}/{details['required']}, "
                "voice="
                f"{details['voice_evidence']}/{details['voice_required']}, "
                "independent_voice="
                f"{details.get('independent_evidence', 0)}/"
                f"{details.get('independent_required', 0)}, "
                "trend_voice="
                f"{details.get('trend_evidence', 0)}/"
                f"{details.get('independent_required', 0)}, "
                "playback_similarity_min="
                f"{playback_similarity_min_text}"
                + (", via declining-trend fast-confirm" if confirmed_via_trend else "")
                + "); confirming interruption without pausing playback.",
                "🗣️",
            )
            await self._handle_server_barge_in(
                track_continuation=True,
                locally_confirmed=True,
                evidence_threshold=evidence_threshold,
            )
        finally:
            self._barge_in_confirmation_scheduled = False

    async def _finish_client_managed_audio_turn(
        self, data: dict[str, Any], meaningful: bool
    ):
        """Create a response only for locally confirmed OpenAI audio turns."""
        item = data.get("item") or {}
        item_id = item.get("id")
        content = item.get("content") or []
        if item.get("role") != "user" or not all(
            part.get("type") == "input_audio" for part in content
        ):
            return

        overlapped_assistant = bool(
            item_id and item_id in self._assistant_overlap_speech_item_ids
        )
        locally_confirmed = bool(
            item_id and item_id in self._locally_confirmed_barge_in_item_ids
        )
        # Speech that started after Billy finished is an ordinary answer. The
        # chunk counts below cover the whole buffer since the last commit,
        # including his reply before the person spoke, so a quick answer to a
        # long reply would otherwise look like audio captured over him.
        started_while_quiet = bool(item_id and item_id in self._quiet_speech_item_ids)
        if (
            not overlapped_assistant
            and not locally_confirmed
            and not started_while_quiet
            and self.state.last_commit_overlapped_playback()
        ):
            # No speech_started was seen for this item - the provider opened it
            # silently, which clearing the input buffer mid-playback causes -
            # but the audio was captured over Billy, so judge it as echo.
            overlapped_assistant = True
            untagged_overlap = True
            logger.verbose(
                "Committed turn carries no speech-start tag but was captured "
                "over playback; treating it as assistant overlap.",
                "\U0001f507",
            )
        else:
            untagged_overlap = False

        if item_id:
            self._assistant_overlap_speech_item_ids.discard(item_id)
            self._locally_confirmed_barge_in_item_ids.discard(item_id)
            self._quiet_speech_item_ids.discard(item_id)

        rejected_manual_handoff_echo = bool(
            item_id and item_id in self._manual_handoff_discard_item_ids
        )
        if rejected_manual_handoff_echo:
            self._manual_handoff_discard_item_ids.discard(item_id)
            meaningful = False

        # An item that began as echo during playback can still hold the user's
        # real reply if the provider never split it. Accept it only on speech
        # captured after playback ended; the rest of its audio is Billy's echo.
        # An untagged overlap is audio the provider opened silently while Billy
        # was talking: his own voice, near enough always. The rescues below are
        # for turns that began with a real speech_started, so a room that is
        # merely noisy cannot talk Billy into answering himself.
        continued_after_playback = bool(
            overlapped_assistant
            and not untagged_overlap
            and not locally_confirmed
            and meaningful
            and not rejected_manual_handoff_echo
            and self.state.last_commit_continued_after_playback()
        )
        if continued_after_playback:
            logger.info(
                "Accepting assistant-overlap turn: speech continued after "
                "playback ended ("
                f"{self.state._last_committed_post_playback_loud_audio_chunks}/"
                f"{self.state._last_committed_post_playback_audio_chunks} loud "
                "post-playback chunks).",
                "🎤",
            )

        # Barge-in confirmation needs several independent (non-echo) voice
        # frames inside one short window. Real speech over Billy does not
        # always land that way — an interruption can end before the window
        # fills — and the whole turn used to be discarded as echo. Accept it
        # here when the candidate's independent frames add up over the item
        # and the audio carries real loud content.
        independent_frames = self.mic_manager.candidate_independent_frames()
        late_confirmed = bool(
            overlapped_assistant
            and not untagged_overlap
            and not locally_confirmed
            and not continued_after_playback
            and not rejected_manual_handoff_echo
            and independent_frames >= LATE_BARGE_IN_INDEPENDENT_FRAMES
            and self.state.last_commit_has_speech_energy()
        )
        if late_confirmed:
            self.mic_manager.clear_candidate_independent_frames()
            meaningful = True
            logger.info(
                "Accepting assistant-overlap turn: "
                f"{independent_frames} independent (non-echo) voice frames "
                "during playback, but confirmation never landed inside one "
                "window.",
                "🗣️",
            )
        rejected_assistant_overlap = (
            overlapped_assistant
            and not (locally_confirmed and meaningful)
            and not continued_after_playback
            and not late_confirmed
        )
        if rejected_assistant_overlap:
            # Aggregate RMS over a completed assistant response mostly measures
            # how much Billy leaked into his own microphone. A turn that began
            # during playback is valid only if post-AEC voice detection confirmed
            # it and speech continued briefly after playback stopped.
            meaningful = False

        assistant_active = bool(
            self.state.response_active
            or self.state.assistant_speaking
            or audio.is_billy_speaking()
        )
        if meaningful and assistant_active and not self._server_barge_in_in_progress:
            # Overlapping audio was validated by post-AEC voice detection. A
            # provider item that did not begin during playback is a normal turn.
            meaningful = (
                not overlapped_assistant
                or locally_confirmed
                or continued_after_playback
                or late_confirmed
            )

        if not meaningful:
            # No response is automatically created in client-managed mode. Remove
            # the echo/noise item so Billy cannot answer his own speaker audio.
            self.state.should_ignore_short_response()
            if item_id:
                with contextlib.suppress(Exception):
                    await self._ws_send_json({
                        "type": "conversation.item.delete",
                        "item_id": item_id,
                    })
            if rejected_manual_handoff_echo:
                logger.info(
                    "Discarded echo turn from manual button handoff.",
                    "🔇",
                )
            elif rejected_assistant_overlap:
                logger.info(
                    "Discarded assistant-overlap audio turn because the "
                    "post-AEC voice evidence did not remain valid.",
                    "🔇",
                )
            else:
                logger.info(
                    "Discarded provider VAD turn without local barge-in evidence.",
                    "🔇",
                )
            if self._server_barge_in_in_progress:
                self._cancelled_response_ids.discard(self._server_barge_in_response_id)
                self._server_barge_in_in_progress = False
                self._server_barge_in_response_id = None
                self._pending_client_response_create = False
                self._pending_barge_in_mood_event = False
                # Same reason as in _on_response_created: a discarded candidate
                # must not tag a later clean turn as an interruption.
                self._next_response_follows_interruption = False
                logger.info(
                    "AEC candidate did not continue after playback stopped; "
                    "remaining in listening mode.",
                    "🎤",
                )
            return

        self.tool_calls.cancel()
        self._tool_args_buffer.clear()
        self._next_response_is_tool_continuation = False
        if late_confirmed and (
            self.state.response_active
            or self.state.assistant_speaking
            or audio.is_billy_speaking()
        ):
            # Billy is still talking over what the user just said. Hand the
            # turn over the same way a confirmed barge-in would.
            await self._handle_server_barge_in(
                track_continuation=False,
                locally_confirmed=True,
            )
        if self._pending_barge_in_mood_event:
            self._pending_barge_in_mood_event = False
            await self._register_barge_in()
        if self.state.response_active:
            self._pending_client_response_create = True
            logger.verbose(
                "Confirmed user turn is waiting for response cancellation.",
                "⏳",
            )
            return
        await self._ws_send_json(self._create_user_response_payload())
        logger.info("Confirmed user audio turn; requested assistant response.", "✅")

    async def _handle_server_barge_in(
        self,
        *,
        track_continuation=True,
        locally_confirmed=False,
        evidence_threshold=0.0,
    ):
        """Stop an assistant turn after provider VAD detects cleaned user speech."""
        if not self.session_active.is_set() or self._server_barge_in_in_progress:
            return
        if (
            self._client_managed_vad
            and track_continuation
            and not self._barge_in_candidate_active()
        ):
            return

        if self._client_managed_vad and not locally_confirmed:
            confirmed, details = self.mic_manager.has_barge_in_evidence(
                AEC_BARGE_IN_SNR_DB
            )
            if not confirmed:
                return
            evidence_threshold = float(details.get("threshold") or 0.0)

        self.tool_calls.cancel()
        self._tool_args_buffer.clear()
        self._next_response_is_tool_continuation = False
        self._server_barge_in_in_progress = True
        self._next_response_follows_interruption = True
        # Remember that this provider item is the interruption itself. Without
        # it the turn comes back at commit time looking like any other audio
        # that began during playback, and the overlap guard deletes the very
        # speech that stopped Billy — he then says nothing and the session
        # times out. Confirmations coming from the mic callback already tagged
        # the item; ones confirmed straight from speech_started did not.
        if self._active_server_speech_item_id:
            self._locally_confirmed_barge_in_item_ids.add(
                self._active_server_speech_item_id
            )
        self._server_barge_in_response_id = self._current_response_id
        interrupted_response_id = self._current_response_id
        interruption_points = self.audio_handler.interruption_points()
        provider_name = self.realtime_ai_provider.get_provider_name()

        logger.info(
            "Provider VAD confirmed user speech over Billy; stopping playback.",
            "🗣️",
        )
        if self._client_managed_vad:
            # Hold it until the committed turn proves the user actually spoke.
            self._pending_barge_in_mood_event = True
        else:
            await self._register_barge_in()
        if track_continuation:
            self.state.begin_confirmed_barge_in(evidence_threshold)
        if interrupted_response_id:
            self._cancelled_response_ids.add(interrupted_response_id)
            self._interrupted_response_ids.append(interrupted_response_id)
        self.state._skip_post_response_once = True

        show_status_led_interruption()
        audio.stop_playback()
        self.audio_handler.clear_buffer()
        self.state.allow_mic_input = True
        self.state.assistant_speaking = False
        self._set_listening_state()
        self.last_activity[0] = time.time()

        # WebSocket clients own playback, so tell OpenAI exactly how much of the
        # item was heard. This removes the unheard tail from conversation context.
        if provider_name == "openai":
            for interruption_point in interruption_points:
                try:
                    await self._ws_send_json({
                        "type": "conversation.item.truncate",
                        **interruption_point,
                    })
                    logger.info(
                        "Truncated interrupted assistant audio at "
                        f"{interruption_point['audio_end_ms']} ms.",
                        "✂️",
                    )
                except Exception as exc:
                    logger.warning(f"Could not truncate interrupted audio: {exc}")

        # Client-managed OpenAI VAD deliberately disables automatic interruption
        # so echo-only speech events cannot cancel playback. Confirmed speech and
        # providers without that option are cancelled explicitly here.
        if (
            provider_name != "openai" or self._client_managed_vad
        ) and self.state.response_active:
            with contextlib.suppress(Exception):
                await self._ws_send_json({"type": "response.cancel"})

    async def interrupt_to_user_turn(self, *, source="button"):
        """Interrupt the assistant from a physical/manual control."""
        if getattr(self, "_live", None) is not None:
            await self._live.interrupt()
            return
        if not self.session_active.is_set():
            return

        logger.info(
            f"Interrupting assistant turn from {source} and reopening mic...",
            "🛑",
        )
        if source != "button":
            await self._register_barge_in()
        self._next_response_follows_interruption = True
        self.interrupt_event.clear()

        self.tool_calls.cancel()
        self._tool_args_buffer.clear()
        self._next_response_is_tool_continuation = False
        handoff_at = time.monotonic()
        # Reject provider items that begin while speaker tail/room echo settles.
        self._manual_handoff_accept_after = (
            handoff_at + MANUAL_HANDOFF_ECHO_SETTLE_SECONDS
        )
        if self._active_server_speech_item_id:
            self._manual_handoff_discard_item_ids.add(
                self._active_server_speech_item_id
            )
        self._manual_handoff_discard_item_ids.update(
            self._assistant_overlap_speech_item_ids
        )

        provider_response_active = self.state.response_active
        provider_name = self.realtime_ai_provider.get_provider_name()
        interrupted_response_id = self._current_response_id
        # stop_playback invalidates the generation; clear_buffer erases item
        # boundaries. Snapshot what was heard before either one runs.
        interruption_points = self.audio_handler.interruption_points()

        # Stop capture forwarding before clearing the provider buffer. Without
        # this short gate, speech immediately after the button can be appended to
        # the echo-triggered item that began while Billy was still speaking; the
        # assistant-overlap guard must then reject the entire mixed item.
        self.state.allow_mic_input = False
        self.state.response_active = False
        self.state.assistant_speaking = False
        show_status_led_interruption()
        audio.stop_playback()
        self.audio_handler.clear_buffer()

        # Manual control owns this handoff. Discard any simultaneous automatic
        # AEC candidate so it cannot keep the button path in barge-in state.
        self._server_barge_in_in_progress = False
        self._server_barge_in_response_id = None
        self._barge_in_confirmation_scheduled = False
        self._pending_client_response_create = False
        self._pending_barge_in_mood_event = False
        self._locally_confirmed_barge_in_item_ids.clear()
        self.mic_manager.reset_barge_in_evidence()
        self.state._server_input_speaking = False
        self.state._server_input_speech_started_at = 0.0

        if interrupted_response_id:
            self._cancelled_response_ids.add(interrupted_response_id)
            self._interrupted_response_ids.append(interrupted_response_id)
        self.state._skip_post_response_once = True
        await self.mic_manager.reset_uplink()
        if provider_name == "openai" and self._client_managed_vad:
            with contextlib.suppress(Exception):
                await self._ws_send_json({"type": "input_audio_buffer.clear"})
                logger.info(
                    "Cleared echo-contaminated input for manual button handoff.",
                    "🧹",
                )
            self._active_server_speech_item_id = None

        if provider_response_active:
            with contextlib.suppress(Exception):
                await self._ws_send_json({"type": "response.cancel"})
        if provider_name == "openai":
            for interruption_point in interruption_points:
                try:
                    await self._ws_send_json({
                        "type": "conversation.item.truncate",
                        **interruption_point,
                    })
                except Exception as exc:
                    logger.warning(
                        f"Could not truncate manually interrupted audio: {exc}"
                    )

        self.state.allow_mic_input = True
        if provider_response_active:
            self.state._saw_follow_up_call = False
        self.last_activity[0] = time.time()
        opened = await self.mic_manager.start_after_playback(delay=0.2, retries=2)
        if not opened:
            logger.warning(
                "Mic reopen failed after startup race fallback; session may need restart.",
                "⚠️",
            )
        asyncio.create_task(self._verify_interruption_handoff())

    async def _verify_interruption_handoff(self):
        """Ensure a barge-in cannot leave the session silently wedged."""
        await asyncio.sleep(1.0)
        if not self.session_active.is_set() or self.state.response_active:
            return

        audio.playback_done_event.set()
        self.state.allow_mic_input = True
        self.state.assistant_speaking = False

        if not self.mic_manager.mic_running:
            await self.mic_manager.start_after_playback(delay=0.2, retries=2)

        timeout_task = self.mic_manager.mic_timeout_task
        if timeout_task is None or timeout_task.done():
            self.mic_manager.mic_timeout_task = asyncio.create_task(
                self.mic_manager.timeout_checker()
            )

        logger.info(
            (
                "Interruption handoff verified "
                f"(mic_running={self.mic_manager.mic_running}, "
                "timeout_monitor=active)."
            ),
            "✅",
        )
