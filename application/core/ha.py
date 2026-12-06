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


async def resolve_agent_id() -> str:
    """The agent to send with a request; empty means Home Assistant decides."""
    configured = os.getenv("HA_AGENT_ID", HA_AGENT_ID).strip()
    if configured and configured.lower() != "auto":
        return configured
    # Unset, or explicitly automatic: follow whatever Home Assistant prefers.
    return await preferred_agent_id()


async def send_conversation_prompt(prompt: str) -> str | None:
    if not ha_available():
        logger.info("Home Assistant not configured, skipping.")
        return None

    url = f"{HA_HOST.rstrip('/')}/api/conversation/process"
    headers = {
        "Authorization": f"Bearer {HA_TOKEN}",
        "Content-Type": "application/json",
    }

    payload: dict[str, str] = {"text": prompt, "language": HA_LANG}
    agent_id = await resolve_agent_id()
    if agent_id:
        payload["agent_id"] = agent_id

    try:
        async with (
            aiohttp.ClientSession() as session,
            session.post(url, headers=headers, json=payload) as resp,
        ):
            if resp.status == 200:
                data = await resp.json()
                return data.get("response", "")
            logger.warning(f"HA API returned HTTP {resp.status}")
            return None
    except Exception as e:
        logger.error(f"Error reaching Home Assistant API: {e}")
        return None
