from __future__ import annotations

import os
import time

import aiohttp

from core.config import HA_AGENT_ID, HA_HOST, HA_LANG, HA_TOKEN

from .logger import logger


def ha_available():
    return bool(HA_HOST and HA_TOKEN)


# Home Assistant's preferred Assist pipeline (its assistant, voice and
# language). Only the websocket API knows, so the answer is cached: this runs
# in the middle of a spoken turn.
_PREFERRED_PIPELINE_CACHE_SECONDS = 600.0
_preferred_pipeline: dict | None = None
_preferred_pipeline_checked_at = 0.0


def _websocket_url(host: str) -> str:
    base = host.rstrip("/")
    if base.startswith("https://"):
        return "wss://" + base[len("https://") :] + "/api/websocket"
    if base.startswith("http://"):
        return "ws://" + base[len("http://") :] + "/api/websocket"
    return base + "/api/websocket"


def _http_url(host: str, path: str) -> str:
    base = host.rstrip("/")
    if "://" not in base:
        base = "http://" + base
    return base + path


async def preferred_pipeline(force: bool = False) -> dict:
    """Home Assistant's preferred Assist pipeline; {} if it cannot be read."""
    global _preferred_pipeline, _preferred_pipeline_checked_at
    if not ha_available():
        return {}
    fresh = (
        time.monotonic() - _preferred_pipeline_checked_at
        < _PREFERRED_PIPELINE_CACHE_SECONDS
    )
    if not force and _preferred_pipeline is not None and fresh:
        return _preferred_pipeline

    found: dict = {}
    try:
        # No connect-timeout argument here on purpose: its type changed across
        # aiohttp versions, and shipped Billys do not all run the same one.
        # Each read below is bounded instead.
        async with (
            aiohttp.ClientSession() as session,
            session.ws_connect(_websocket_url(HA_HOST)) as ws,
        ):
            await ws.receive_json(timeout=5)  # auth_required
            await ws.send_json({"type": "auth", "access_token": HA_TOKEN})
            auth = await ws.receive_json(timeout=5)
            if auth.get("type") != "auth_ok":
                raise RuntimeError(f"authentication failed: {auth.get('type')}")
            await ws.send_json({"id": 1, "type": "assist_pipeline/pipeline/list"})
            while True:
                message = await ws.receive_json(timeout=5)
                if message.get("id") == 1 and message.get("type") == "result":
                    break
            found = select_preferred_pipeline(message.get("result") or {})
    except Exception as exc:
        logger.warning(f"Could not read Home Assistant's preferred assistant: {exc}")
        found = {}

    _preferred_pipeline = found
    _preferred_pipeline_checked_at = time.monotonic()
    return found


def select_preferred_pipeline(result: dict) -> dict:
    """The preferred pipeline in an ``assist_pipeline/pipeline/list`` result."""
    preferred = result.get("preferred_pipeline")
    for pipeline in result.get("pipelines") or []:
        if pipeline.get("id") == preferred:
            return pipeline
    return {}


async def preferred_agent_id(force: bool = False) -> str:
    """The conversation agent of Home Assistant's preferred Assist pipeline."""
    pipeline = await preferred_pipeline(force)
    return str(pipeline.get("conversation_engine") or "").strip()


def tts_url_request(pipeline: dict, message: str) -> dict | None:
    """``/api/tts_get_url`` body for the pipeline's voice; None without TTS."""
    engine = str(pipeline.get("tts_engine") or "").strip()
    if not engine:
        return None
    body: dict = {"engine_id": engine, "message": message}
    language = str(pipeline.get("tts_language") or "").strip()
    if language:
        body["language"] = language
    voice = str(pipeline.get("tts_voice") or "").strip()
    if voice:
        body["options"] = {"voice": voice}
    return body


async def tts_url(message: str) -> str | None:
    """A URL of ``message`` spoken in Home Assistant's preferred pipeline's
    voice, or None (no token, no TTS in the pipeline, or an error)."""
    if not ha_available() or not message.strip():
        return None
    body = tts_url_request(await preferred_pipeline(), message)
    if body is None:
        logger.info("Home Assistant's preferred assistant has no voice set.")
        return None
    headers = {
        "Authorization": f"Bearer {HA_TOKEN}",
        "Content-Type": "application/json",
    }
    try:
        async with (
            aiohttp.ClientSession() as session,
            session.post(
                _http_url(HA_HOST, "/api/tts_get_url"), headers=headers, json=body
            ) as resp,
        ):
            if resp.status != 200:
                logger.warning(f"Home Assistant speech returned HTTP {resp.status}")
                return None
            data = await resp.json()
    except Exception as exc:
        logger.warning(f"Could not get speech from Home Assistant: {exc}")
        return None
    url = str(data.get("url") or data.get("path") or "")
    if url.startswith("/"):
        url = _http_url(HA_HOST, url)
    return url or None


# Home Assistant's own sentence-matching agent ("Home Assistant" in Assist).
HOME_ASSISTANT_AGENT = "conversation.home_assistant"


def conversation_requests(
    prompt: str, language: str, configured: str, pipeline: dict
) -> list[dict]:
    """The ``/api/conversation/process`` bodies to try, in order.

    A chosen assistant gets the prompt as it is. Left automatic, Billy follows
    Home Assistant's preferred pipeline, including its "Prefer handling
    commands locally": the built-in agent tries first (it sets colours,
    brightness and the like reliably) and the pipeline's own agent only
    answers what it does not understand, as in Home Assistant's Assist.
    """
    base = {"text": prompt, "language": language}
    configured = configured.strip()
    if configured and configured.lower() != "auto":
        return [{**base, "agent_id": configured}]
    agent_id = str(pipeline.get("conversation_engine") or "").strip()
    if not agent_id:
        return [base]
    requests = [{**base, "agent_id": agent_id}]
    if pipeline.get("prefer_local_intents") and agent_id != HOME_ASSISTANT_AGENT:
        requests.insert(0, {**base, "agent_id": HOME_ASSISTANT_AGENT})
    return requests


def handled(response) -> bool:
    """Whether a conversation response did what was asked (not an error)."""
    return isinstance(response, dict) and response.get("response_type") != "error"


async def send_conversation_prompt(prompt: str) -> str | None:
    if not ha_available():
        logger.info("Home Assistant not configured, skipping.")
        return None

    url = f"{HA_HOST.rstrip('/')}/api/conversation/process"
    headers = {
        "Authorization": f"Bearer {HA_TOKEN}",
        "Content-Type": "application/json",
    }

    configured = os.getenv("HA_AGENT_ID", HA_AGENT_ID)
    automatic = not configured.strip() or configured.strip().lower() == "auto"
    pipeline = await preferred_pipeline() if automatic else {}
    requests = conversation_requests(prompt, HA_LANG, configured, pipeline)

    response = None
    for index, payload in enumerate(requests):
        last = index == len(requests) - 1
        try:
            async with (
                aiohttp.ClientSession() as session,
                session.post(url, headers=headers, json=payload) as resp,
            ):
                if resp.status != 200:
                    logger.warning(f"HA API returned HTTP {resp.status}")
                    if last:
                        return None
                    continue
                data = await resp.json()
        except Exception as e:
            logger.error(f"Error reaching Home Assistant API: {e}")
            if last:
                return None
            continue
        response = data.get("response", "")
        if not last:
            if handled(response):
                logger.verbose("Home Assistant handled the command locally.", "🏠")
                return response
            logger.verbose(
                "Home Assistant's built-in agent did not handle it; "
                "asking the preferred assistant.",
                "🏠",
            )
    return response
