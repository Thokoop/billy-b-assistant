"""Make and change the calendar file (ICS) of one event.

A change only touches the lines it is about, so notes, reminders and whatever
another calendar app keeps in the file stay as they are.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta

from .. import ics
from ..store import AgendaError
from . import common


def _lines(text: str) -> list[str]:
    return re.sub(r'\r?\n[ \t]', '', text.lstrip('\ufeff')).splitlines()


def _join(lines: list[str]) -> str:
    folded = []
    for line in lines:
        # At most 75 bytes a line, never in the middle of a character.
        part, size = '', 0
        for char in line:
            width = len(char.encode())
            if size + width > 74:
                folded.append(part)
                part, size = ' ', 1
            part += char
            size += width
        folded.append(part)
    return '\r\n'.join(folded) + '\r\n'


def _blocks(lines: list[str]) -> list[tuple[int, int]]:
    """First and last line of every event, not of what is nested in it."""
    stack, found, begin = [], [], 0
    for index, line in enumerate(lines):
        name, _, value = ics._split(line)
        if name == 'BEGIN':
            stack.append(value.strip().upper())
            if stack == ['VCALENDAR', 'VEVENT']:
                begin = index
        elif name == 'END' and stack:
            if stack == ['VCALENDAR', 'VEVENT']:
                found.append((begin, index))
            stack.pop()
    return found


def _events(text: str) -> tuple[dict | None, list[dict]]:
    """The event itself, and the days of it that were changed on their own."""
    found = ics._components(text)[1]
    main = [e for e in found if 'RECURRENCE-ID' not in e]
    return (
        main[0] if len(main) == 1 and 'DTSTART' in main[0] else None,
        [e for e in found if 'RECURRENCE-ID' in e],
    )


def read(text: str) -> dict | None:
    """The event as an own event, or None when Billy must not change it.

    That is one with guests: the calendar service would send them mail.
    """
    main, days = _events(text)
    if main is None or any('ATTENDEE' in e for e in (main, *days)):
        return None
    begin, length = ics.span(main, ics.LOCAL)
    skip = {
        (common.wall(d).date() if isinstance(d, datetime) else d).isoformat()
        for d in ics._dates(main, 'EXDATE', ics.LOCAL)
    }
    rule = main['RRULE'][0][1] if 'RRULE' in main else None
    own = common.as_own(
        ics._text(main, 'SUMMARY'),
        ics._text(main, 'LOCATION'),
        begin,
        begin + length,
        rule,
        skip,
    )
    if 'RDATE' in main:
        own |= {'repeat': 'custom', 'until': None}
    return own


# ----- writing -------------------------------------------------------------


def _escape(value: str) -> str:
    return ''.join(f'\\{c}' if c in '\\,;' else c for c in value)


def _now() -> str:
    return f'{datetime.now(UTC):%Y%m%dT%H%M%SZ}'


def _zone_lines(name: str, year: int) -> list[str]:
    """A VTIMEZONE with the clock changes from this year on, written out."""
    zone = ics._zone(name, UTC)

    def offset(delta):
        minutes = int(delta.total_seconds() // 60)
        sign = '-' if minutes < 0 else '+'
        return f'{sign}{abs(minutes) // 60:02}{abs(minutes) % 60:02}'

    start = datetime(year, 1, 1, tzinfo=UTC)
    base = start.astimezone(zone).utcoffset()
    # (offset before, offset after, kind) -> local times of the change
    seen = {(base, base, 'STANDARD'): [datetime(year, 1, 1)]}
    before = base
    for hour in range(24, 24 * 366 * 15, 24):
        after = (start + timedelta(hours=hour)).astimezone(zone).utcoffset()
        if after == before:
            continue
        moment = start + timedelta(hours=hour - 24)
        while moment.astimezone(zone).utcoffset() == before:
            moment += timedelta(minutes=15)
        kind = 'DAYLIGHT' if moment.astimezone(zone).dst() else 'STANDARD'
        local = (moment + before).replace(tzinfo=None)
        seen.setdefault((before, after, kind), []).append(local)
        before = after
    lines = ['BEGIN:VTIMEZONE', f'TZID:{name}']
    for (old, new, kind), changes in seen.items():
        stamps = [f'{change:%Y%m%dT%H%M%S}' for change in changes]
        lines += [f'BEGIN:{kind}', f'DTSTART:{stamps[0]}']
        lines += [f'RDATE:{stamp}' for stamp in stamps[1:]]
        lines += [
            f'TZOFFSETFROM:{offset(old)}',
            f'TZOFFSETTO:{offset(new)}',
            f'END:{kind}',
        ]
    return [*lines, 'END:VTIMEZONE']


def _property(name: str, moment, zone: str | None) -> str:
    """``zone``: a name, "" for UTC, or None for a time without any zone."""
    if not isinstance(moment, datetime):
        return f'{name};VALUE=DATE:{moment:%Y%m%d}'
    if zone is None:
        return f'{name}:{common.wall(moment):%Y%m%dT%H%M%S}'
    if zone == '':
        return f'{name}:{moment.astimezone(UTC):%Y%m%dT%H%M%SZ}'
    local = moment.astimezone(ics._zone(zone, ics.LOCAL))
    param = f'"{zone}"' if re.search('[:;,]', zone) else zone
    return f'{name};TZID={param}:{local:%Y%m%dT%H%M%S}'


def _form(main: dict) -> str | None:
    """How this event writes its times; see _property()."""
    params, value = main['DTSTART'][0]
    return params.get('TZID') or ('' if value.strip().endswith('Z') else None)


def _schedule(own: dict, zone: str | None) -> list[str]:
    begin, finish = common.moments(own)
    lines = [_property('DTSTART', begin, zone), _property('DTEND', finish, zone)]
    if rule := common.write_rule(own):
        if zone is None and own['time'] and own['until']:
            # Times without a zone have an end without one as well.
            rule = re.sub(
                r'UNTIL=.*', f'UNTIL={own["until"].replace("-", "")}T235959', rule
            )
        lines.append(f'RRULE:{rule}')
        lines += [
            _property('EXDATE', _on_day(own, day), zone) for day in own['skip'] or ()
        ]
    return lines


def _on_day(own: dict, day: str):
    if own['time']:
        return datetime.fromisoformat(f'{day}T{own["time"]}').astimezone()
    return date.fromisoformat(day)


def _zone_for(own: dict) -> str:
    """UTC does for one moment; a repeating time needs the clock changes."""
    return common.zone_name() if own['time'] and own['repeat'] != 'none' else ''


def build(own: dict, uid: str) -> str:
    zone = _zone_for(own)
    lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//Billy B-Assistant//EN']
    if zone:
        lines += _zone_lines(zone, int(own['date'][:4]))
    lines += ['BEGIN:VEVENT', f'UID:{uid}', f'DTSTAMP:{_now()}']
    lines += _schedule(own, zone)
    lines.append(f'SUMMARY:{_escape(own["title"])}')
    if own['location']:
        lines.append(f'LOCATION:{_escape(own["location"])}')
    return _join([*lines, 'END:VEVENT', 'END:VCALENDAR'])


def _replace(lines, block, names: set[str], new: list[str]) -> list[str]:
    """The event's own ``names`` replaced; those of nested alarms stay."""
    begin, end = block
    kept, depth = [], 0
    for line in lines[begin + 1 : end]:
        name = ics._split(line)[0]
        if name == 'BEGIN':
            depth += 1
        if depth or name not in names:
            kept.append(line)
        if name == 'END':
            depth -= 1
    return [*lines[: begin + 1], *new, *kept, *lines[end:]]


def _touch(main: dict) -> tuple[set[str], list[str]]:
    try:
        sequence = int(main['SEQUENCE'][0][1]) + 1
    except (KeyError, ValueError):
        sequence = 1
    now = _now()
    return {'DTSTAMP', 'LAST-MODIFIED', 'SEQUENCE'}, [
        f'DTSTAMP:{now}',
        f'LAST-MODIFIED:{now}',
        f'SEQUENCE:{sequence}',
    ]


def _main_block(lines: list[str]) -> tuple[int, int]:
    return next(
        (begin, end)
        for begin, end in _blocks(lines)
        if not any(ics._split(line)[0] == 'RECURRENCE-ID' for line in lines[begin:end])
    )


def change(text: str, resource: dict, changes: dict) -> str | None:
    """The file with these changes to an own event; None when it is the same."""
    main, days = _events(text)
    new, changed = common.apply(resource, read(text), changes, exceptions=bool(days))
    if not changed:
        return None
    lines = _lines(text)
    names, added = _touch(main)
    for name, field in (('SUMMARY', 'title'), ('LOCATION', 'location')):
        if field in changed:
            names.add(name)
            added.append(f'{name}:{_escape(new[field])}')
    if changed & {'schedule', 'repeat'}:
        zone = _form(main)
        all_day = not isinstance(ics.span(main, ics.LOCAL)[0], datetime)
        if all_day or not zone:
            zone = _zone_for(new) or (None if zone is None and not all_day else '')
        names |= {'DTSTART', 'DTEND', 'DURATION', 'RRULE', 'EXDATE', 'RDATE'}
        added += _schedule(new, zone)
        known = [line for line in lines if line.upper().startswith('TZID')]
        if zone and new['time'] and not any(zone in line for line in known):
            lines[1:1] = _zone_lines(zone, int(new['date'][:4]))
    return _join(_replace(lines, _main_block(lines), names, added))


def exclude(text: str, day: str) -> str:
    """The file without the occurrence that starts on this day."""
    main, days = _events(text)
    if main is None:
        raise AgendaError(common.CHANGED)
    moment = None
    replaced = set()
    for event in days:
        original = ics._dates(event, 'RECURRENCE-ID', ics.LOCAL)[0]
        replaced.add(ics._key(original))
        begin = ics.span(event, ics.LOCAL)[0]
        own_day = common.wall(begin).date() if isinstance(begin, datetime) else begin
        if own_day.isoformat() == day:
            moment = original
    if moment is None:
        for item in ics.expand(main, *common.day_span(day)):
            begin = (
                date.fromisoformat(item['start'])
                if item['all_day']
                else datetime.fromisoformat(item['start'])
            )
            on = common.wall(begin).date() if not item['all_day'] else begin
            if on.isoformat() == day and item['start'] not in replaced:
                moment = begin
    if moment is None:
        raise AgendaError('This event is not on that day.')
    lines = _lines(text)
    # A day that was changed on its own has an event of its own in the file.
    for begin, end in reversed(_blocks(lines)):
        for line in lines[begin:end]:
            name, params, value = ics._split(line)
            if name == 'RECURRENCE-ID' and ics._key(
                ics._value(params, value, ics.LOCAL)
            ) == ics._key(moment):
                del lines[begin : end + 1]
                break
    names, added = _touch(main)
    added.append(_property('EXDATE', moment, _form(main)))
    return _join(_replace(lines, _main_block(lines), names, added))
