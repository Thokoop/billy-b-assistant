"""Read iCalendar (ICS) files into plain events, repeating ones included.

Covers what calendar services publish: time zones by name (also Windows names,
as Outlook writes them), all-day events, durations, RRULE by day, week, month
and year, extra and excluded dates, and moved or cancelled occurrences.
Rules it does not know (hourly, by week number) give the first occurrence only
rather than wrong dates. Calendar files come from outside: everything in them
is treated as data and the work per file is bounded.
"""

from __future__ import annotations

import calendar
import hashlib
import re
from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo


MAX_PERIODS = 20_000
MAX_OCCURRENCES = 6_000
MAX_TEXT = 200
WEEKDAYS = {'MO': 0, 'TU': 1, 'WE': 2, 'TH': 3, 'FR': 4, 'SA': 5, 'SU': 6}
# Outlook and Exchange name zones as Windows does (Unicode CLDR windowsZones).
WINDOWS_ZONES = {
    'AUS Eastern Standard Time': 'Australia/Sydney',
    'Arabian Standard Time': 'Asia/Dubai',
    'Atlantic Standard Time': 'America/Halifax',
    'Cen. Australia Standard Time': 'Australia/Adelaide',
    'Central Europe Standard Time': 'Europe/Budapest',
    'Central European Standard Time': 'Europe/Warsaw',
    'Central Standard Time': 'America/Chicago',
    'China Standard Time': 'Asia/Shanghai',
    'E. Australia Standard Time': 'Australia/Brisbane',
    'E. South America Standard Time': 'America/Sao_Paulo',
    'Eastern Standard Time': 'America/New_York',
    'Egypt Standard Time': 'Africa/Cairo',
    'FLE Standard Time': 'Europe/Kiev',
    'GMT Standard Time': 'Europe/London',
    'GTB Standard Time': 'Europe/Bucharest',
    'Greenwich Standard Time': 'Atlantic/Reykjavik',
    'India Standard Time': 'Asia/Kolkata',
    'Israel Standard Time': 'Asia/Jerusalem',
    'Korea Standard Time': 'Asia/Seoul',
    'Mountain Standard Time': 'America/Denver',
    'New Zealand Standard Time': 'Pacific/Auckland',
    'Pacific Standard Time': 'America/Los_Angeles',
    'Romance Standard Time': 'Europe/Paris',
    'Russian Standard Time': 'Europe/Moscow',
    'SE Asia Standard Time': 'Asia/Bangkok',
    'Singapore Standard Time': 'Asia/Singapore',
    'South Africa Standard Time': 'Africa/Johannesburg',
    'Tokyo Standard Time': 'Asia/Tokyo',
    'Turkey Standard Time': 'Europe/Istanbul',
    'US Mountain Standard Time': 'America/Phoenix',
    'UTC': 'UTC',
    'W. Australia Standard Time': 'Australia/Perth',
    'W. Europe Standard Time': 'Europe/Berlin',
}


class CalendarError(ValueError):
    """The file is not a calendar."""


# ----- lines ---------------------------------------------------------------


def _split(line: str) -> tuple[str, dict[str, str], str]:
    """``NAME;PARAM="a:b":value`` -> name, params, value."""
    quoted = False
    for index, char in enumerate(line):
        if char == '"':
            quoted = not quoted
        elif char == ':' and not quoted:
            head, value = line[:index], line[index + 1 :]
            break
    else:
        return '', {}, ''
    name, *parts = re.findall(r'(?:[^;"]|"[^"]*")+', head) or ['']
    params = {}
    for part in parts:
        key, _, param = part.partition('=')
        params[key.upper()] = param.strip('"')
    return name.upper(), params, value


def _components(text: str):
    """(calendar properties, [event properties]); each {name: [(params, value)]}."""
    unfolded = re.sub(r'\r?\n[ \t]', '', text.lstrip('\ufeff'))
    if 'BEGIN:VCALENDAR' not in unfolded[:2000].upper():
        raise CalendarError('This link does not lead to a calendar (ICS).')
    top: dict = {}
    events: list[dict] = []
    stack: list[str] = []
    for line in unfolded.splitlines():
        name, params, value = _split(line)
        if name == 'BEGIN':
            stack.append(value.strip().upper())
            if stack == ['VCALENDAR', 'VEVENT']:
                events.append({})
        elif name == 'END':
            if stack:
                stack.pop()
        elif stack == ['VCALENDAR']:
            top.setdefault(name, []).append((params, value))
        elif stack == ['VCALENDAR', 'VEVENT']:
            events[-1].setdefault(name, []).append((params, value))
    return top, events


def _text(event: dict, name: str) -> str:
    value = event.get(name, [({}, '')])[0][1]
    return plain(
        re.sub(r'\\([nN,;\\])', lambda m: ' ' if m[1] in 'nN' else m[1], value)
    )


def plain(value) -> str:
    """One printable line: this ends up in a prompt and on a page."""
    value = str(value or '')
    value = ''.join(c if c.isprintable() else ' ' for c in value)
    return ' '.join(value.split())[:MAX_TEXT]


# ----- values --------------------------------------------------------------


def _zone(name: str | None, fallback: tzinfo) -> tzinfo:
    if not name:
        return fallback
    name = WINDOWS_ZONES.get(name.strip(), name.strip())
    # Some programs prefix the name: "/example.org/2020/Europe/Amsterdam".
    parts = name.strip('/').split('/')
    for start in range(len(parts)):
        try:
            return ZoneInfo('/'.join(parts[start:]))
        except (KeyError, ValueError, OSError):  # not found, or not a zone name
            continue
    return fallback


def _value(params: dict, value: str, fallback: tzinfo) -> date | datetime:
    value = value.strip()
    if params.get('VALUE') == 'DATE' or re.fullmatch(r'\d{8}', value):
        return datetime.strptime(value[:8], '%Y%m%d').date()
    if value.endswith('Z'):
        return datetime.strptime(value, '%Y%m%dT%H%M%SZ').replace(tzinfo=UTC)
    parsed = datetime.strptime(value, '%Y%m%dT%H%M%S')
    return parsed.replace(tzinfo=_zone(params.get('TZID'), fallback))


def _duration(value: str) -> timedelta:
    match = re.fullmatch(
        r'([+-]?)P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?',
        value.strip(),
    )
    if not match or match[1] == '-':
        return timedelta(0)
    weeks, days, hours, minutes, seconds = (int(g or 0) for g in match.groups()[1:])
    return timedelta(
        weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds
    )


# ----- repeating -----------------------------------------------------------


def _month_days(year: int, month: int, rule: dict, start: date) -> list[date]:
    """The rule's days in one month, before BYSETPOS."""
    length = calendar.monthrange(year, month)[1]
    days = [date(year, month, d) for d in range(1, length + 1)]
    if rule['monthdays']:
        wanted = {d if d > 0 else length + 1 + d for d in rule['monthdays']}
        days = [d for d in days if d.day in wanted]
    if rule['weekdays']:
        days = _pick_weekdays(days, date(year, month, 1), rule['weekdays'], length)
    if not rule['monthdays'] and not rule['weekdays']:
        days = [d for d in days if d.day == start.day]
    return days


def _pick_weekdays(days, first: date, weekdays, length: int) -> list[date]:
    """Days matching e.g. MO, 2TU or -1FR within a period from ``first``."""
    chosen = []
    for day in days:
        offset = (day - first).days
        nth, from_end = offset // 7 + 1, -((length - 1 - offset) // 7 + 1)
        if any(
            day.weekday() == weekday and position in (0, nth, from_end)
            for position, weekday in weekdays
        ):
            chosen.append(day)
    return chosen


def _periods(rule: dict, start: date, skip_to: date):
    """Candidate days per period, in order, from around ``skip_to``."""
    step = rule['interval']
    freq = rule['freq']
    if freq == 'DAILY':
        index = max(0, (skip_to - start).days // step - 1)
        while True:
            yield [start + timedelta(days=index * step)]
            index += 1
    elif freq == 'WEEKLY':
        monday = start - timedelta(days=(start.weekday() - rule['week_start']) % 7)
        wanted = {w for _, w in rule['weekdays']} or {start.weekday()}
        index = max(0, (skip_to - monday).days // 7 // step - 1)
        while True:
            week = monday + timedelta(weeks=index * step)
            days = (week + timedelta(days=d) for d in range(7))
            yield [d for d in days if d.weekday() in wanted]
            index += 1
    elif freq == 'MONTHLY':
        base = start.year * 12 + start.month - 1
        goal = skip_to.year * 12 + skip_to.month - 1
        index = max(0, (goal - base) // step - 1)
        while True:
            year, month = divmod(base + index * step, 12)
            yield _month_days(year, month + 1, rule, start)
            index += 1
    else:  # YEARLY
        index = max(0, (skip_to.year - start.year) // step - 1)
        while True:
            year = start.year + index * step
            if rule['weekdays'] and not rule['months'] and not rule['monthdays']:
                first = date(year, 1, 1)
                length = 366 if calendar.isleap(year) else 365
                days = [first + timedelta(days=d) for d in range(length)]
                yield _pick_weekdays(days, first, rule['weekdays'], length)
            else:
                months = rule['months'] or (
                    range(1, 13) if rule['monthdays'] else [start.month]
                )
                yield [
                    day
                    for month in sorted(months)
                    for day in _month_days(year, month, rule, start)
                ]
            index += 1


def _numbers(value: str) -> list[int]:
    return [int(part) for part in value.split(',') if part.strip()]


def _rule(text: str) -> dict | None:
    """A parsed RRULE; None for rules this module does not know."""
    parts = dict(
        part.upper().split('=', 1) for part in text.strip().split(';') if '=' in part
    )
    unknown = {'BYWEEKNO', 'BYYEARDAY', 'BYHOUR', 'BYMINUTE', 'BYSECOND'}
    freq = parts.get('FREQ')
    if freq not in {'DAILY', 'WEEKLY', 'MONTHLY', 'YEARLY'} or unknown & set(parts):
        return None
    weekdays = []
    for item in parts.get('BYDAY', '').split(','):
        match = re.fullmatch(r'([+-]?\d+)?(MO|TU|WE|TH|FR|SA|SU)', item.strip())
        if match:
            weekdays.append((int(match[1] or 0), WEEKDAYS[match[2]]))
    return {
        'freq': freq,
        'interval': max(1, int(parts.get('INTERVAL', 1))),
        'count': int(parts['COUNT']) if 'COUNT' in parts else None,
        'until': parts.get('UNTIL'),
        'weekdays': weekdays,
        'monthdays': _numbers(parts.get('BYMONTHDAY', '')),
        'months': _numbers(parts.get('BYMONTH', '')),
        'positions': _numbers(parts.get('BYSETPOS', '')),
        'week_start': WEEKDAYS.get(parts.get('WKST', 'MO'), 0),
    }


def _repeat(start: date | datetime, rule: dict, window: tuple[datetime, datetime]):
    """Every start of a repeating event up to the end of the window."""
    all_day = not isinstance(start, datetime)
    first_day = start if all_day else start.date()
    until = _value({}, rule['until'], UTC) if rule['until'] else None
    # Counting needs every occurrence from the first one on.
    skip_to = first_day if rule['count'] else window[0].date() - timedelta(days=1)
    seen = 0
    for number, days in enumerate(_periods(rule, first_day, skip_to)):
        if number >= MAX_PERIODS:
            return
        if rule['freq'] in {'DAILY', 'WEEKLY'}:
            if rule['months']:
                days = [d for d in days if d.month in rule['months']]
            if rule['freq'] == 'DAILY':
                if rule['monthdays']:
                    days = [
                        d
                        for d in days
                        if d.day in rule['monthdays']
                        or d.day - calendar.monthrange(d.year, d.month)[1] - 1
                        in rule['monthdays']
                    ]
                if rule['weekdays']:
                    wanted = {w for _, w in rule['weekdays']}
                    days = [d for d in days if d.weekday() in wanted]
        elif rule['freq'] == 'MONTHLY' and rule['months']:
            days = [d for d in days if d.month in rule['months']]
        if rule['positions']:
            size = len(days)
            wanted = {p - 1 if p > 0 else size + p for p in rule['positions']}
            days = [d for i, d in enumerate(days) if i in wanted]
        for day in days:
            if day < first_day:
                continue
            moment = (
                day
                if all_day
                else datetime.combine(day, start.time(), tzinfo=start.tzinfo)
            )
            if until is not None and _after(moment, until):
                return
            seen += 1
            if rule['count'] and seen > rule['count']:
                return
            if day > window[1].date() + timedelta(days=1):
                return
            yield moment
        # An empty period (31 February) must not search forever.
        if not days and _period_after(rule, first_day, number, window[1], skip_to):
            return


def _period_after(rule, first_day, number, end, skip_to) -> bool:
    size = {'DAILY': 1, 'WEEKLY': 7, 'MONTHLY': 28, 'YEARLY': 365}[rule['freq']]
    begin = max(first_day, skip_to) - timedelta(days=size * rule['interval'] * 2)
    try:
        reached = begin + timedelta(days=size * rule['interval'] * number)
    except OverflowError:
        return True
    return reached > end.date() + timedelta(days=366)


def _after(moment, until) -> bool:
    if isinstance(until, datetime) and isinstance(moment, datetime):
        return moment > until
    left = moment.date() if isinstance(moment, datetime) else moment
    right = until.date() if isinstance(until, datetime) else until
    return left > right


# ----- events --------------------------------------------------------------


def _key(moment: date | datetime) -> str:
    if isinstance(moment, datetime):
        return moment.astimezone(UTC).isoformat()
    return moment.isoformat()


def _dates(event: dict, name: str, zone: tzinfo) -> list[date | datetime]:
    found = []
    for params, value in event.get(name, []):
        for part in value.split(','):
            try:
                found.append(_value(params, part.split('/')[0], zone))
            except ValueError:
                continue
    return found


def parse(text: str, start: datetime, end: datetime, local: tzinfo) -> list[dict]:
    """Events overlapping [start, end): title, location, start, end, all_day.

    ``start``/``end`` of an event are ISO dates for an all-day event (the end
    is the first day after it) and ISO times in UTC otherwise.
    """
    top, raw_events = _components(text)
    zone = _zone(top.get('X-WR-TIMEZONE', [({}, '')])[0][1], local)
    window = (start, end)
    # Occurrences that were moved or cancelled on their own: skip the original.
    replaced: dict[str, set[str]] = {}
    for event in raw_events:
        for moment in _dates(event, 'RECURRENCE-ID', zone):
            replaced.setdefault(_text(event, 'UID'), set()).add(_key(moment))

    results: list[dict] = []
    for event in raw_events:
        try:
            # Which event it is, the same for every day of a repeating one.
            uid = _text(event, 'UID') or _text(event, 'SUMMARY') + str(event['DTSTART'])
            ref = hashlib.sha256(uid.encode()).hexdigest()[:16]
            results += [
                item | {'ref': ref}
                for item in _expand(event, zone, window, replaced, local)
            ]
        except (ValueError, OverflowError, KeyError):
            continue  # one odd event must not hide the rest
        if len(results) >= MAX_OCCURRENCES:
            break
    results.sort(key=lambda item: (item['start'], item['title']))
    return results[:MAX_OCCURRENCES]


class _LocalZone(tzinfo):
    """The device's own time zone, with its clock changes.

    datetime.astimezone() only gives today's offset, which is an hour wrong
    for events on the other side of a clock change.
    """

    def utcoffset(self, dt):
        naive = (dt or datetime.now()).replace(tzinfo=None)
        return naive.astimezone().utcoffset()

    def dst(self, dt):
        return None

    def tzname(self, dt):
        return 'local'

    def fromutc(self, dt):
        moment = dt.replace(tzinfo=UTC).timestamp()
        return datetime.fromtimestamp(moment).replace(tzinfo=self)


LOCAL = _LocalZone()


def expand(event: dict, start: datetime, end: datetime) -> list[dict]:
    """The occurrences in [start, end) of one event in the device's own time."""
    return _expand(event, LOCAL, (start, end), {}, LOCAL)


def span(event: dict, zone: tzinfo) -> tuple[date | datetime, timedelta]:
    """When the (first) event starts and how long it takes."""
    params, value = event['DTSTART'][0]
    begin = _value(params, value, zone)
    all_day = not isinstance(begin, datetime)
    if 'DTEND' in event:
        finish = _value(*event['DTEND'][0], zone)
        # Wall-clock length, so an event keeps its times when clocks change.
        length = (
            finish - begin
            if all_day == (not isinstance(finish, datetime))
            else timedelta(days=1 if all_day else 0)
        )
        length = max(length, timedelta(0))
    elif 'DURATION' in event:
        length = _duration(event['DURATION'][0][1])
    else:
        length = timedelta(days=1) if all_day else timedelta(0)
    if all_day:
        length = max(length, timedelta(days=1))
    return begin, length


def _expand(event, zone, window, replaced, local) -> list[dict]:
    if 'DTSTART' not in event or _text(event, 'STATUS').upper() == 'CANCELLED':
        return []
    begin, length = span(event, zone)
    all_day = not isinstance(begin, datetime)
    starts = [begin]
    is_exception = 'RECURRENCE-ID' in event
    if 'RRULE' in event and not is_exception:
        rule = _rule(event['RRULE'][0][1])
        if rule:
            margin = (window[0] - length, window[1])
            starts = [*_repeat(begin, rule, margin)]
            if not rule['count'] and _overlaps(begin, length, window, local):
                starts.append(begin)
    if not is_exception:
        starts += [
            moment
            for moment in _dates(event, 'RDATE', zone)
            if isinstance(moment, datetime) != all_day
        ]
    skipped = {_key(moment) for moment in _dates(event, 'EXDATE', zone)}
    skipped_days = {
        moment.isoformat()
        for moment in _dates(event, 'EXDATE', zone)
        if not isinstance(moment, datetime)
    }
    if not is_exception:
        skipped |= replaced.get(_text(event, 'UID'), set())

    found = {}
    for moment in starts:
        key = _key(moment)
        day = moment if all_day else moment.date()
        if key in skipped or day.isoformat() in skipped_days:
            continue
        if not _overlaps(moment, length, window, local):
            continue
        ending = moment + length
        found[key] = {
            'title': _text(event, 'SUMMARY') or 'Untitled',
            'location': _text(event, 'LOCATION'),
            'start': key,
            'end': _key(ending),
            'all_day': all_day,
        }
    return list(found.values())


def _overlaps(moment, length, window, local) -> bool:
    ending = moment + length
    if not isinstance(moment, datetime):
        moment = datetime.combine(moment, datetime.min.time(), tzinfo=local)
        ending = datetime.combine(ending, datetime.min.time(), tzinfo=local)
    return moment < window[1] and (ending > window[0] or moment >= window[0])
