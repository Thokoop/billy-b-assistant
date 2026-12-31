"""Alarms, reminders and calendars on the Brain page (core.agenda).

The assistant notices changes by itself; nothing here needs a restart.
"""

import re
import time
from datetime import datetime, timedelta

from core.agenda import editing, feeds, linking, oauth, reminders, store
from core.agenda.services import homeassistant
from flask import Blueprint, jsonify, request


bp = Blueprint("agenda", __name__, url_prefix="/agenda")

MAX_DAYS = 42  # six weeks: the largest month view


@bp.before_request
def only_json_changes():
    # Another website can post a form here, but not JSON.
    if request.method != "GET" and not request.is_json:
        return jsonify({"error": "Send JSON."}), 415
    return None


@bp.errorhandler(store.AgendaError)
def refused(exc):
    return jsonify({"error": str(exc)}), 400


@bp.errorhandler(KeyError)
def unknown(_exc):
    return jsonify({"error": "It is no longer there; reload the page."}), 404


@bp.errorhandler(OSError)
@bp.errorhandler(ValueError)
def broken(_exc):
    return jsonify({"error": "The agenda could not be read or saved."}), 500


def _fields() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise store.AgendaError("Nothing to save.")
    allowed = ("kind", "label", "prompt", "persona", "time", "date", "days")
    allowed += ("repeat", "enabled")
    return {key: data[key] for key in allowed if key in data}


def _personas() -> list[dict]:
    try:
        from core.persona_manager import persona_manager

        return [
            {
                "name": persona["name"],
                "title": persona.get("description") or persona["name"],
            }
            for persona in persona_manager.get_available_personas()
        ]
    except Exception:
        return []


def _day(name: str) -> datetime:
    try:
        day = datetime.strptime(request.args.get(name, ""), "%Y-%m-%d")
    except ValueError:
        raise store.AgendaError("Enter a date as YYYY-MM-DD.") from None
    if not 2000 <= day.year <= 2100:
        raise store.AgendaError("Enter a date as YYYY-MM-DD.")
    return day.astimezone()


def _event(event: dict, chosen: dict) -> dict:
    """Times are the device's own, without a zone: the page draws them as is."""
    form = "%Y-%m-%d" if event["all_day"] else "%Y-%m-%dT%H:%M"
    return {
        "title": event["title"],
        "location": event["location"],
        "all_day": event["all_day"],
        "start": event["begins"].strftime(form),
        "end": event["ends"].strftime(form),
        "calendars": event["calendars"],
        "colour": event["colour"],
        # Only these can be changed; the page edits the whole series.
        "own": event.get("own"),
        "keys": event["keys"],
        "remind": reminders.minutes_for(event["keys"], chosen),
    }


def _wall(moment: float) -> str:
    """The device's own time; with seconds when it has them, as a timer does."""
    at = datetime.fromtimestamp(moment)
    return at.strftime("%Y-%m-%dT%H:%M:%S" if at.second else "%Y-%m-%dT%H:%M")


def _alarms(start: datetime, end: datetime) -> list[dict]:
    """When alarms and reminders go off, from now on: the past is not known."""
    since = max(start.timestamp(), time.time())
    return [
        {
            "id": entry["id"],
            "kind": entry["kind"],
            "title": entry.get("label") or entry["kind"].capitalize(),
            "prompt": entry.get("prompt") or "",
            "start": _wall(moment),
        }
        for entry in store.load()
        if not entry.get("about")  # the event itself is shown
        for moment in store.occurrences(entry, since, end.timestamp())
    ]


def _event_fields() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise store.AgendaError("Nothing to save.")
    allowed = ("title", "location", "date", "time", "end_date", "end_time")
    allowed += ("repeat", "until", "remind")
    return {key: data[key] for key in allowed if key in data}


@bp.get("/data")
def data():
    now = time.time()
    entries = [
        {
            key: entry.get(key)
            for key in (
                "id",
                "kind",
                "label",
                "prompt",
                "persona",
                "time",
                "date",
                "days",
                "repeat",
                "enabled",
                "last_result",
            )
        }
        | {"next": store.next_time(entry, now)}
        for entry in store.load()
        # A reminder of an event is only here while it rings or is snoozed.
        if entry["enabled"] or not entry.get("about")
    ]
    # What goes off first on top; what is off at the bottom.
    entries.sort(key=lambda e: (e["next"] is None, e["next"] or 0, e["time"]))
    # The page formats times itself, in the device's zone, not the browser's.
    for entry in entries:
        moment = entry.pop("next")
        entry["next"] = _wall(moment) if moment else None
        # For counting down, whatever the browser's clock says.
        entry["seconds_left"] = round(moment - now, 1) if moment else None
    today = datetime.fromtimestamp(now)
    return jsonify({
        "now": today.strftime("%Y-%m-%dT%H:%M"),
        "today": today.date().isoformat(),
        "first": (today - timedelta(days=feeds.DAYS_BACK)).date().isoformat(),
        "last": (today + timedelta(days=feeds.DAYS_AHEAD)).date().isoformat(),
        "entries": entries,
        "feeds": feeds.public(),
        "services": {
            "homeassistant": homeassistant.available(),
            # Without a built-in client ID the page asks for one.
            **{name: bool(known) for name, known in oauth.BUILT_IN.items()},
        },
        "personas": _personas(),
    })


@bp.get("/events")
def list_events():
    """Events of all calendars, and alarms, from ``start`` up to and excluding ``end``."""
    start, end = _day("start"), _day("end")
    if not start < end <= start + timedelta(days=MAX_DAYS, hours=2):
        raise store.AgendaError("Choose at most six weeks.")
    chosen = reminders.load()
    return jsonify({
        "events": [_event(e, chosen) for e in feeds.events_between(start, end)],
        "alarms": _alarms(start, end),
    })


@bp.post("/events")
def create_event():
    fields = _event_fields()
    if (calendar := _json().get("calendar")) is not None:  # else the default one
        fields["calendar"] = str(calendar)
    made = editing.create(fields)
    return jsonify({"status": "ok", "id": made["id"], "reminded": made["reminded"]})


@bp.post("/reminders")
def set_reminders():
    """When to remind of an event, also one that cannot be changed itself."""
    fields = _json()
    keys = fields.get("keys")
    if not isinstance(keys, list) or not 0 < len(keys) <= 50:
        raise KeyError("event")
    if not all(re.fullmatch(r"[0-9a-f]{12}(-[0-9a-f]{16})?", str(k)) for k in keys):
        raise KeyError("event")
    key, *others = keys
    return jsonify({
        "status": "ok",
        "remind": reminders.put(key, fields.get("remind"), others=others),
    })


@bp.patch("/events/<event_id>")
def update_event(event_id):
    editing.update(event_id, _event_fields())
    return jsonify({"status": "ok"})


@bp.delete("/events/<event_id>")
def delete_event(event_id):
    """The whole event, or with ``only`` one day of a repeating one."""
    fields = request.get_json(silent=True) or {}
    editing.remove(event_id, only=fields.get("only"))
    return jsonify({"status": "ok"})


@bp.post("/entries")
def create_entry():
    return jsonify({"status": "ok", "id": store.create(_fields())["id"]})


@bp.patch("/entries/<entry_id>")
def update_entry(entry_id):
    store.update(entry_id, _fields())
    return jsonify({"status": "ok"})


@bp.delete("/entries/<entry_id>")
def delete_entry(entry_id):
    store.remove(entry_id)
    return jsonify({"status": "ok"})


@bp.post("/entries/<entry_id>/test")
def test_entry(entry_id):
    """Go off now, once. The entry keeps its own schedule."""
    entry = next((e for e in store.load() if e["id"] == entry_id), None)
    if entry is None:
        raise KeyError(entry_id)
    if not entry.get("enabled"):
        raise store.AgendaError("Switch it on first.")
    # The attempts are used up already, so a test never rings again later.
    store.ring_at(entry_id, time.time(), attempts=99)
    return jsonify({"status": "ok"})


@bp.post("/feeds")
def add_feed():
    fields = request.get_json(silent=True) or {}
    feeds.add(fields.get("name"), fields.get("url"))
    return jsonify({"status": "ok"})


def _json() -> dict:
    fields = request.get_json(silent=True)
    return fields if isinstance(fields, dict) else {}


@bp.post("/links")
def begin_link():
    """Sign in to a calendar service; see core.agenda.linking."""
    return jsonify({"status": "ok", **linking.begin(_json())})


@bp.post("/links/<link_id>/finish")
def finish_link(link_id):
    return jsonify({"status": "ok", **linking.finish(link_id, _json())})


@bp.post("/links/<link_id>/calendars")
def choose_calendars(link_id):
    return jsonify({"status": "ok", "added": linking.choose(link_id, _json())})


@bp.patch("/feeds/<feed_id>")
def update_feed(feed_id):
    fields = request.get_json(silent=True) or {}
    feeds.update(
        feed_id, {k: fields[k] for k in ("name", "enabled", "target") if k in fields}
    )
    return jsonify({"status": "ok"})


@bp.delete("/feeds/<feed_id>")
def delete_feed(feed_id):
    feeds.remove(feed_id)
    return jsonify({"status": "ok"})


@bp.post("/feeds/refresh")
def refresh_feeds():
    return jsonify({"status": "ok", "failed": feeds.refresh()})
