"""Calendar services Billy writes to, against stand-ins on this computer."""

import base64
import http.client
import http.server
import importlib
import importlib.util
import json
import re
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest


NOW = datetime(2026, 3, 10, 12, tzinfo=UTC)


@pytest.fixture
def agenda(isolated, monkeypatch, tmp_path):
    monkeypatch.setenv('TZ', 'Europe/Amsterdam')
    time.tzset()
    isolated.config.HA_HOST = isolated.config.HA_TOKEN = ''

    for name in list(sys.modules):
        if name.startswith('isolated_core.agenda'):
            monkeypatch.delitem(sys.modules, name)

    def load(name):
        return importlib.import_module(f'isolated_core.agenda.{name}')

    names = [
        'accounts',
        'editing',
        'events',
        'feeds',
        'ics',
        'linking',
        'oauth',
        'reminders',
        'tools',
        'store',
    ]
    ns = SimpleNamespace(**{name: load(name) for name in names})
    for name in ('caldav', 'common', 'google', 'homeassistant', 'icsfile', 'microsoft'):
        setattr(ns, name, load(f'services.{name}'))
    ns.config = isolated.config
    ns.directory = tmp_path / 'agenda'
    monkeypatch.setattr(ns.feeds, 'DIRECTORY', ns.directory)
    monkeypatch.setattr(ns.events, 'PATH', ns.directory / 'events.json')
    window = (NOW - timedelta(days=62), NOW + timedelta(days=366))
    monkeypatch.setattr(ns.feeds, '_window', lambda now=None: window)
    yield ns
    for name in list(sys.modules):
        if name.startswith('isolated_core.agenda'):
            del sys.modules[name]
    monkeypatch.undo()
    time.tzset()


def shown(agenda, first, last):
    def moment(day):
        return datetime.fromisoformat(day).astimezone()

    return [
        (e['title'], e['begins'].strftime('%m-%d %H:%M'))
        for e in agenda.feeds.events_between(moment(first), moment(last))
    ]


def own_id(agenda, title):
    return next(e['id'] for e in agenda.editing.load() if e['title'] == title)


# ----- the file of one event -------------------------------------------------


APPLE = '\r\n'.join([
    'BEGIN:VCALENDAR',
    'VERSION:2.0',
    'BEGIN:VTIMEZONE',
    'TZID:Europe/Amsterdam',
    'BEGIN:STANDARD',
    'DTSTART:19701025T030000',
    'TZOFFSETFROM:+0200',
    'TZOFFSETTO:+0100',
    'END:STANDARD',
    'END:VTIMEZONE',
    'BEGIN:VEVENT',
    'UID:swim',
    'SUMMARY:Swimming',
    'DESCRIPTION:Bring a towel\\, and a very long note that takes more than one ',
    ' line in the file',
    'DTSTART;TZID=Europe/Amsterdam:20260310T190000',
    'DTEND;TZID=Europe/Amsterdam:20260310T200000',
    'RRULE:FREQ=WEEKLY;BYDAY=TU',
    'SEQUENCE:4',
    'X-APPLE-STRUCTURED-LOCATION:geo:1,2',
    'BEGIN:VALARM',
    'TRIGGER:-PT15M',
    'ACTION:DISPLAY',
    'SUMMARY:Alarm text',
    'END:VALARM',
    'END:VEVENT',
    'END:VCALENDAR',
    '',
])


def occurrences(agenda, text, start='2026-03-01', end='2026-05-01'):
    window = (datetime.fromisoformat(d).astimezone() for d in (start, end))
    return [
        datetime.fromisoformat(e['start']).astimezone().strftime('%m-%d %H:%M')
        for e in agenda.ics.parse(text, *window, agenda.ics.LOCAL)
    ]


def change(agenda, text, **changes):
    resource = {'own': agenda.icsfile.read(text)}
    return agenda.icsfile.change(text, resource, changes)


def test_a_change_leaves_the_rest_of_the_event_alone(agenda):
    own = agenda.icsfile.read(APPLE)
    assert (own['repeat'], own['date'], own['time']) == (
        'weekly',
        '2026-03-10',
        '19:00',
    )
    text = change(agenda, APPLE, title='Swim; again, é', time='20:00')
    plain = re.sub('\r\n ', '', text)
    assert 'SUMMARY:Swim\\; again\\, é' in plain
    for kept in (
        'more than one line in the file',
        'X-APPLE-STRUCTURED-LOCATION:geo:1,2',
        'SUMMARY:Alarm text',
        'TRIGGER:-PT15M',
        'SEQUENCE:5',
        'DTSTART;TZID=Europe/Amsterdam:20260310T200000',
        'DTEND;TZID=Europe/Amsterdam:20260310T210000',
    ):
        assert kept in plain
    assert plain.count('UID:swim') == 1
    assert plain.count('BEGIN:VTIMEZONE') == 1
    assert all(len(line.encode()) <= 75 for line in text.split('\r\n'))
    # Eight stays eight after the clock change on 29 March.
    assert occurrences(agenda, text)[2:5] == [
        '03-24 20:00',
        '03-31 20:00',
        '04-07 20:00',
    ]
    assert change(agenda, APPLE, title='Swimming') is None


def test_one_day_of_a_series_goes_also_when_it_was_moved(agenda):
    text = agenda.icsfile.exclude(APPLE, '2026-03-17')
    assert occurrences(agenda, text)[:2] == ['03-10 19:00', '03-24 19:00']
    moved = APPLE.replace(
        'END:VCALENDAR',
        'BEGIN:VEVENT\r\nUID:swim\r\nSUMMARY:Swim late\r\n'
        'RECURRENCE-ID;TZID=Europe/Amsterdam:20260317T190000\r\n'
        'DTSTART;TZID=Europe/Amsterdam:20260318T210000\r\n'
        'DTEND;TZID=Europe/Amsterdam:20260318T220000\r\nEND:VEVENT\r\nEND:VCALENDAR',
    )
    assert occurrences(agenda, moved)[1] == '03-18 21:00'
    without = agenda.icsfile.exclude(moved, '2026-03-18')
    assert 'Swim late' not in without
    assert occurrences(agenda, without)[:2] == ['03-10 19:00', '03-24 19:00']
    with pytest.raises(agenda.store.AgendaError, match='not on that day'):
        agenda.icsfile.exclude(moved, '2026-03-17')
    # Moving the whole series would leave that one day behind.
    with pytest.raises(agenda.store.AgendaError, match='repeats in a way'):
        change(agenda, moved, time='20:00')
    assert 'SUMMARY:Swim' in change(agenda, moved, title='Swim')


def test_events_with_guests_and_odd_repetitions_are_left_alone(agenda):
    guests = APPLE.replace('SEQUENCE:4', 'ATTENDEE:mailto:henk@example.test')
    assert agenda.icsfile.read(guests) is None
    odd = APPLE.replace('BYDAY=TU', 'BYDAY=TU,TH')
    assert agenda.icsfile.read(odd)['repeat'] == 'custom'
    with pytest.raises(agenda.store.AgendaError):
        change(agenda, odd, date='2026-03-11')
    assert 'RRULE:FREQ=WEEKLY;BYDAY=TU,TH' in change(agenda, odd, title='Other')


@pytest.mark.parametrize(
    'rule,first,expected',
    [
        ('FREQ=DAILY', '2026-03-10', 'daily'),
        ('FREQ=WEEKLY;INTERVAL=2;BYDAY=TU;WKST=SU', '2026-03-10', 'biweekly'),
        ('FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR', '2026-03-10', 'weekdays'),
        ('FREQ=WEEKLY;INTERVAL=3', '2026-03-10', 'custom'),
        ('FREQ=MONTHLY;BYMONTHDAY=10', '2026-03-10', 'monthly'),
        ('FREQ=MONTHLY;BYDAY=2TU', '2026-03-10', 'custom'),
        ('FREQ=YEARLY;BYMONTH=3;BYMONTHDAY=10', '2026-03-10', 'yearly'),
        ('FREQ=WEEKLY;COUNT=5', '2026-03-10', 'custom'),
        ('FREQ=HOURLY', '2026-03-10', 'custom'),
    ],
)
def test_repetitions_of_other_apps(agenda, rule, first, expected):
    first = datetime.fromisoformat(first).date()
    assert agenda.common.read_rule(rule, first)[0] == expected


@pytest.mark.parametrize(
    'repeat', ['daily', 'weekdays', 'weekly', 'biweekly', 'yearly']
)
@pytest.mark.parametrize('clock', [None, '23:30'])
def test_what_is_written_reads_back_the_same(agenda, repeat, clock):
    own = agenda.events.apply(
        agenda.events.BLANK,
        {'title': 'A, b; c\\', 'date': '2026-03-10', 'time': clock, 'repeat': repeat,
         'until': '2028-03-10', 'location': 'Utrecht'},
    )  # fmt: skip
    text = agenda.icsfile.build(own, 'x')
    assert agenda.icsfile.read(text) | {'skip': []} == own | {'skip': []}
    everything = occurrences(agenda, text, '2026-03-01', '2029-01-01')
    assert everything[-1] <= '03-10 23:30'
    assert {o[-5:] for o in everything} == ({clock} if clock else {'00:00'})


def test_the_written_time_zone_has_the_real_clock_changes(agenda):
    text = '\n'.join(agenda.icsfile._zone_lines('Europe/Amsterdam', 2026))
    summer = text.split('BEGIN:DAYLIGHT')[1].split('END:DAYLIGHT')[0]
    assert 'DTSTART:20260329T020000' in summer
    assert 'RDATE:20270328T020000' in summer
    assert 'TZOFFSETFROM:+0100\nTZOFFSETTO:+0200' in summer
    assert 'DTSTART:20261025T030000' in text.split('BEGIN:DAYLIGHT')[1] + text


# ----- CalDAV ----------------------------------------------------------------


class CalendarServer(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def answer(self, status, body='', **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace('_', '-'), value)
        self.send_header('Content-Length', str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def multi(self, *parts):
        self.answer(
            207,
            '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
            + ''.join(
                f'<d:response><d:href>{href}</d:href><d:propstat><d:prop>{prop}</d:prop>'
                '<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
                for href, prop in parts
            )
            + '</d:multistatus>',
        )

    def handle_method(self):
        store = self.server.store
        size = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(size).decode()
        self.server.log.append((self.command, self.path))
        sent = self.headers.get('Authorization', '')
        if sent != 'Basic ' + base64.b64encode(b'me@example.test:app-pass').decode():
            return self.answer(401)
        if self.command == 'PROPFIND':
            if self.path == '/':
                return self.answer(301, Location='/dav/')
            if self.path == '/dav/':
                return self.multi((
                    '/dav/',
                    '<d:current-user-principal><d:href>/me/</d:href>'
                    '</d:current-user-principal>',
                ))
            if self.path == '/me/':
                return self.multi((
                    '/me/',
                    '<c:calendar-home-set><d:href>/cal/</d:href></c:calendar-home-set>',
                ))
            kind = '<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>'
            rights = (
                '<d:current-user-privilege-set><d:privilege><d:{}/></d:privilege>'
                '</d:current-user-privilege-set>'
            )
            tasks = (
                '<c:supported-calendar-component-set><c:comp name="VTODO"/>'
                '</c:supported-calendar-component-set>'
            )
            return self.multi(
                ('/cal/', '<d:resourcetype><d:collection/></d:resourcetype>'),
                ('/cal/home/', f'{kind}<d:displayname>Home</d:displayname>'
                 + rights.format('write')),
                ('/cal/shared/', f'{kind}<d:displayname>Shared</d:displayname>'
                 + rights.format('read')),
                ('/cal/tasks/', kind + tasks),
            )  # fmt: skip
        if self.command == 'REPORT':
            return self.multi(*[
                (path, f'<c:calendar-data><![CDATA[{text}]]></c:calendar-data>')
                for path, (text, _) in store.items()
                if path.startswith(self.path)
            ])
        text, tag = store.get(self.path, (None, None))
        if self.command == 'GET':
            return self.answer(200, text, ETag=tag) if text else self.answer(404)
        wanted = self.headers.get('If-Match')
        if wanted and wanted != tag:
            return self.answer(412)
        if self.command == 'PUT':
            if text and self.headers.get('If-None-Match') == '*':
                return self.answer(412)
            store[self.path] = (body, f'"{time.monotonic_ns()}"')
            return self.answer(204 if text else 201)
        del store[self.path]
        return self.answer(204)

    do_PROPFIND = do_REPORT = do_GET = do_PUT = do_DELETE = handle_method


@pytest.fixture
def server():
    httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), CalendarServer)
    httpd.store = {'/cal/home/swim.ics': (APPLE, '"1"')}
    httpd.log = []
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def simple_send(answer_type):
    """common.send() without requests, which the CI environment does not have."""

    def send(method, url, *, data=None, headers=None, auth=None):
        parts = urlsplit(url)
        connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10)
        name = base64.b64encode(b':'.join(auth)).decode()
        headers = (headers or {}) | {'Authorization': f'Basic {name}'}
        connection.request(method, parts.path, data, headers)
        response = connection.getresponse()
        answer = answer_type(response.status, response.headers, response.read())
        connection.close()
        return answer

    return send


@pytest.fixture
def linked(agenda, server, monkeypatch):
    if importlib.util.find_spec('requests') is None:
        monkeypatch.setattr(agenda.common, 'send', simple_send(agenda.common.Answer))
    fields = {
        'service': 'caldav',
        'server': f'http://127.0.0.1:{server.server_port}',
        'username': 'me@example.test',
        'password': 'app-pass',
    }
    answer = agenda.linking.begin(fields)
    assert answer['calendars'] == [
        {'name': 'Home', 'writable': True},
        {'name': 'Shared', 'writable': False},
    ]
    assert not (agenda.directory / 'accounts.json').exists()
    agenda.linking.choose(answer['link'], {'calendars': [0, 1], 'write': 0})
    return agenda


def test_a_calendar_of_a_server_is_linked_and_the_password_stays_private(linked):
    assert shown(linked, '2026-03-16', '2026-03-23') == [('Swimming', '03-17 19:00')]
    public = linked.feeds.public()
    assert [(f['name'], f['target'], f['writable']) for f in public] == [
        ('Home', True, True),
        ('Shared', False, False),
    ]
    assert 'app-pass' not in json.dumps(public)
    assert 'example.test' not in json.dumps(public)
    path = linked.directory / 'accounts.json'
    assert path.stat().st_mode & 0o777 == 0o600
    # The details go together with the last calendar of the account.
    for feed in public:
        assert 'app-pass' in path.read_text()
        linked.feeds.remove(feed['id'])
    assert 'app-pass' not in path.read_text()


def test_new_events_go_to_the_chosen_calendar(linked, server):
    made = linked.editing.create({
        'title': 'Lunch met Henk', 'date': '2026-03-12', 'time': '12:00',
    })  # fmt: skip
    assert made['calendar'] == 'Home'
    assert linked.events.load() == []
    assert ('Lunch met Henk', '03-12 12:00') in shown(
        linked, '2026-03-12', '2026-03-13'
    )
    path = next(p for p in server.store if 'swim' not in p)
    assert re.fullmatch(r'/cal/home/[\w-]+\.ics', path)
    event = own_id(linked, 'Lunch met Henk')
    linked.editing.update(event, {'end_time': '14:00'})
    assert 'DTEND:20260312T130000Z' in server.store[path][0]
    linked.editing.remove(event)
    assert list(server.store) == ['/cal/home/swim.ics']


def test_a_reminder_stays_here_and_belongs_to_the_event(linked, server):
    made = linked.editing.create({
        'title': 'Lunch', 'date': '2026-03-12', 'time': '12:00', 'remind': [60],
    })  # fmt: skip
    assert made['reminded']
    assert not any(
        'VALARM' in t for p, (t, _) in server.store.items() if 'swim' not in p
    )
    start = datetime.fromisoformat('2026-03-12T11:00+01:00').timestamp()
    linked.reminders.put(*_since_long_ago(linked, own_id(linked, 'Lunch')))
    assert [e['title'] for *_, e in linked.reminders.due(start)] == ['Lunch']
    # Changing only the reminder does not touch the real calendar.
    before = dict(server.store)
    linked.editing.update(own_id(linked, 'Lunch'), {'remind': [5]})
    assert server.store == before
    linked.editing.remove(own_id(linked, 'Lunch'))
    assert linked.reminders.load() == {}


def _since_long_ago(agenda, event_id):
    """Chosen before the days these tests are about."""
    path = agenda.directory / 'reminders.json'
    data = json.loads(path.read_text())
    for chosen in data['events'].values():
        chosen['since'] = dict.fromkeys(chosen['since'], 0)
    path.write_text(json.dumps(data))
    return event_id, data['events'][event_id]['minutes']


def test_a_series_loses_one_day_or_goes_as_a_whole(linked, server):
    event = own_id(linked, 'Swimming')
    linked.editing.remove(event, only='2026-03-17')
    assert shown(linked, '2026-03-16', '2026-03-31') == [('Swimming', '03-24 19:00')]
    assert (
        'EXDATE;TZID=Europe/Amsterdam:20260317T190000'
        in (server.store['/cal/home/swim.ics'][0])
    )
    linked.editing.remove(event)
    assert server.store == {}


def test_a_change_made_elsewhere_is_never_undone(linked, server):
    event = own_id(linked, 'Swimming')
    server.store['/cal/home/swim.ics'] = (APPLE.replace('T190000', 'T180000'), '"2"')
    with pytest.raises(linked.store.AgendaError, match='changed in the meantime'):
        linked.editing.update(event, {'title': 'Swim', 'time': '19:00'})
    assert 'T180000' in server.store['/cal/home/swim.ics'][0]
    # The page now shows how it is, so a second try works.
    assert shown(linked, '2026-03-17', '2026-03-18') == [('Swimming', '03-17 18:00')]
    linked.editing.update(event, {'title': 'Swim'})
    assert 'SUMMARY:Swim\r\n' in server.store['/cal/home/swim.ics'][0]


def test_an_event_can_go_to_any_calendar_that_allows_it(linked, server):
    home, shared = linked.feeds.public()
    with pytest.raises(linked.store.AgendaError, match='only read'):
        linked.feeds.update(shared['id'], {'target': True})
    linked.feeds.update(home['id'], {'target': False})
    fields = {'title': 'Here', 'date': '2026-03-12'}
    assert linked.editing.create(fields)['id']
    # Not the default any more, but it can still be chosen and changed.
    made = linked.editing.create({'title': 'There', 'date': '2026-03-12',
                                  'calendar': home['id']})  # fmt: skip
    assert made['calendar'] == 'Home'
    linked.editing.update(own_id(linked, 'There'), {'title': 'There too'})
    linked.feeds.update(home['id'], {'target': True})
    assert linked.editing.create(fields | {'title': 'Me', 'calendar': ''})['id']
    assert [e['title'] for e in linked.events.load()] == ['Here', 'Me']
    for wrong in (shared['id'], 'nothing'):
        with pytest.raises(linked.store.AgendaError, match='cannot write'):
            linked.editing.create(fields | {'calendar': wrong})
    event = own_id(linked, 'Swimming')
    linked.feeds.update(home['id'], {'enabled': False})
    with pytest.raises(linked.store.AgendaError):
        linked.editing.remove(event)


def test_a_calendar_named_by_voice(linked):
    manage = linked.tools.manage_events
    fields = {'action': 'create', 'title': 'Lunch', 'date': '2099-01-02'}
    linked.feeds.update(linked.feeds.public()[0]['id'], {'target': False})
    assert manage(fields | {'calendar': 'home'})['created']['calendar'] == 'Home'
    assert 'calendar' not in manage(fields | {'calendar': 'my events'})['created']
    # One that can only be read is not among those it may offer.
    refused = manage(fields | {'calendar': 'Shared'})
    assert not refused['ok']
    assert '"My events", "Home"' in refused['error']
    # Both are called Lunch; the calendar tells them apart.
    cancel = {'action': 'cancel', 'title': 'lunch'}
    assert len(manage(cancel)['events']) == 2
    assert manage(cancel | {'calendar': 'my events'})['ok']
    assert linked.events.load() == []


def test_voice_changes_a_real_calendar_only_after_a_yes(linked, server):
    manage = linked.tools.manage_events
    made = manage({'action': 'create', 'title': 'Tandarts', 'date': '2099-01-02',
                   'time': '14:00'})  # fmt: skip
    assert made['ok'] and made['created']['calendar'] == 'Home'
    before = dict(server.store)
    for args in (
        {'action': 'update', 'title': 'swim', 'time': '20:00'},
        {'action': 'cancel', 'title': 'swim', 'whole_series': True},
        {'action': 'cancel', 'title': 'swim', 'date': '2026-03-17'},
    ):
        refused = manage(args)
        assert not refused['ok'] and server.store == before
    # The proposed call does exactly what was asked, and does not rename.
    proposed = manage({'action': 'update', 'title': 'swim', 'time': '20:00'})
    assert manage(proposed['after_yes'])['updated']['time'] == '20:00'
    text = server.store['/cal/home/swim.ics'][0]
    assert 'T200000' in text and 'SUMMARY:Swimming' in text


def test_a_refused_password_and_an_old_answer(linked, server, agenda):
    feed = agenda.feeds.target()
    old = agenda.feeds._events(feed['id'], None)
    path = agenda.directory / 'accounts.json'
    path.write_text(path.read_text().replace('app-pass', 'gone'))
    assert agenda.feeds.refresh() == ['Home', 'Shared']
    assert shown(agenda, '2026-03-17', '2026-03-18') == [('Swimming', '03-17 19:00')]
    assert 'app password' in agenda.feeds.public()[0]['error']
    # A refresh that began before a change must not hide that change.
    agenda.feeds._store_events(
        feed['id'], [], None, agenda.directory, {}, old['started'] - 1
    )
    assert shown(agenda, '2026-03-17', '2026-03-18')


@pytest.mark.parametrize(
    'address',
    ['', 'http://calendar.example.com', 'https://me:pass@example.com', 'ftp://x.local',
     'https://apidata.googleusercontent.com/caldav/v2/'],
)  # fmt: skip
def test_a_password_never_goes_over_an_open_line(agenda, address):
    with pytest.raises(agenda.store.AgendaError):
        agenda.caldav.clean_server(address)


@pytest.mark.parametrize(
    'old,new,allowed',
    [
        ('https://caldav.icloud.com/', 'https://p12-caldav.icloud.com/1', True),
        ('https://caldav.icloud.com/', 'http://caldav.icloud.com/', False),
        ('https://caldav.icloud.com/', 'https://icloud.com.evil.test/', False),
        ('https://example.com/', 'https://other.com/', False),
        ('https://example.com/', 'https://dav.example.com/', True),
        ('http://192.168.1.5/', 'http://192.168.1.6/', False),
        ('http://nas.local/', 'https://nas.local/', True),
    ],
)
def test_where_a_password_may_travel(agenda, old, new, allowed):
    assert agenda.caldav._may_follow(old, new) is allowed


# ----- Google and Microsoft --------------------------------------------------


@pytest.fixture
def web(agenda, monkeypatch):
    """Answers by a function of (method, path, query, json body or form)."""
    log = []

    def send(method, url, **options):
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        data = options.get('json') or options.get('data')
        log.append((method, parts.path, query, data, options.get('headers') or {}))
        status, body = ns.answer(method, parts.netloc + parts.path, query, data)
        raw = json.dumps(body).encode() if body is not None else b''
        return agenda.common.Answer(status, {}, raw)

    ns = SimpleNamespace(log=log, answer=None)
    monkeypatch.setattr(agenda.common, 'send', send)
    return ns


def google(events, instances=()):
    """A tiny Google Calendar with these events."""

    def answer(method, path, query, data):
        if path == 'oauth2.googleapis.com/token':
            if data['grant_type'] == 'authorization_code':
                assert data['code'] == 'abc' and data['code_verifier']
            return 200, {'access_token': 'short', 'refresh_token': 'long',
                         'expires_in': 3600}  # fmt: skip
        path = path.removeprefix('www.googleapis.com/calendar/v3')
        if path == '/users/me/calendarList':
            return 200, {'items': [
                {'id': 'me@example.test', 'summary': 'Me', 'accessRole': 'owner'},
                {'id': 'hol', 'summary': 'Holidays', 'accessRole': 'reader'},
            ]}  # fmt: skip
        if path.endswith('/instances'):
            return 200, {'items': list(instances)}
        name = path.split('/events')[-1].strip('/')
        if method == 'POST':
            events['new'] = data | {'id': 'new', 'status': 'confirmed'}
            return 200, events['new']
        if name and method == 'GET':
            return (200, events[name]) if name in events else (404, None)
        if method == 'PATCH':
            events[name] = events[name] | data
            return 200, events[name]
        if method == 'DELETE':
            events.pop(name, None)
            return 204, None
        if query.get('singleEvents'):
            single = [e for e in events.values() if not e.get('recurrence')]
            return 200, {'items': single + list(instances)}
        return 200, {'items': list(events.values())}

    return answer


def hours(day, start, end, **more):
    return {
        'start': {
            'dateTime': f'{day}T{start}:00+01:00',
            'timeZone': 'Europe/Amsterdam',
        },
        'end': {'dateTime': f'{day}T{end}:00+01:00', 'timeZone': 'Europe/Amsterdam'},
    } | more


@pytest.fixture
def with_google(agenda, web):
    events = {
        'one': hours('2026-03-12', '14:00', '15:00', id='one', summary='Dentist',
                     etag='"7"', description='Bring card'),
        'party': hours('2026-03-13', '20:00', '23:00', id='party', summary='Party',
                       attendees=[{'email': 'henk@example.test'}]),
        'gym': hours('2026-03-09', '18:00', '19:00', id='gym', summary='Gym',
                     recurrence=['RRULE:FREQ=WEEKLY;BYDAY=MO']),
    }  # fmt: skip
    days = [
        hours(day, '18:00', '19:00', id=f'gym_{day}', summary='Gym',
              recurringEventId='gym')
        for day in ('2026-03-09', '2026-03-16')
    ]  # fmt: skip
    web.answer = google(events, days)
    web.events = events
    begun = agenda.linking.begin({
        'service': 'google',
        'client_id': 'app',
        'client_secret': 'sec',
    })
    query = {k: v[0] for k, v in parse_qs(urlsplit(begun['url']).query).items()}
    assert query['code_challenge_method'] == 'S256' and 'sec' not in begun['url']
    with pytest.raises(agenda.store.AgendaError, match='whole address'):
        agenda.linking.finish(
            begun['link'], {'answer': 'http://127.0.0.1:8765/?code=abc&state=other'}
        )
    found = agenda.linking.finish(
        begun['link'],
        {'answer': f'http://127.0.0.1:8765/?state={query["state"]}&code=abc'},
    )
    assert [c['writable'] for c in found['calendars']] == [True, False]
    agenda.linking.choose(begun['link'], {'calendars': [0], 'write': 0})
    return agenda


def test_google_shows_adds_changes_and_removes(with_google, web):
    agenda = with_google
    assert ('Dentist', '03-12 14:00') in shown(agenda, '2026-03-09', '2026-03-20')
    # A party with guests is shown, but Billy leaves it alone.
    assert {e['title'] for e in agenda.editing.load()} == {'Dentist', 'Gym'}
    agenda.editing.update(own_id(agenda, 'Dentist'), {'time': '15:00'})
    method, _, query, body, headers = next(e for e in web.log if e[0] == 'PATCH')
    assert body.keys() == {'start', 'end'} and headers['If-Match'] == '"7"'
    assert query['sendUpdates'] == 'none'
    assert body['start']['dateTime'] == '2026-03-12T15:00:00+01:00'
    agenda.editing.create({'title': 'Yoga', 'date': '2026-03-30', 'time': '09:00',
                           'repeat': 'biweekly', 'until': '2026-06-01'})  # fmt: skip
    made = web.events['new']
    assert made['recurrence'] == ['RRULE:FREQ=WEEKLY;INTERVAL=2;UNTIL=20260601T215959Z']
    assert made['start'] == {'dateTime': '2026-03-30T09:00:00+02:00',
                             'timeZone': 'Europe/Amsterdam'}  # fmt: skip
    agenda.editing.remove(own_id(agenda, 'Dentist'))
    assert 'one' not in web.events


def test_google_one_day_of_a_series(with_google, web):
    agenda = with_google
    web.answer = google(
        web.events,
        [hours('2026-03-16', '18:00', '19:00', id='gym_2', recurringEventId='gym')],
    )
    agenda.editing.remove(own_id(agenda, 'Gym'), only='2026-03-16')
    deleted = [path for method, path, *_ in web.log if method == 'DELETE']
    assert deleted == ['/calendar/v3/calendars/me%40example.test/events/gym_2']
    assert 'gym' in web.events


def test_google_whole_days_to_hours_and_back(agenda):
    own = agenda.events.apply(agenda.events.BLANK, {'title': 'x', 'date': '2026-03-10'})
    times = agenda.google._times(own, patch=True)
    assert times['end'] == {'date': '2026-03-11', 'dateTime': None, 'timeZone': None}
    own = agenda.events.apply(own, {'time': '09:00'})
    assert agenda.google._times(own, patch=True)['start']['date'] is None


def test_an_expired_sign_in_is_explained_and_a_token_is_renewed(with_google, web):
    agenda = with_google
    account = agenda.accounts.get(agenda.feeds.target()['account'])
    agenda.oauth._tokens.clear()
    answer = web.answer

    def renewed(method, path, query, data):
        if path.endswith('/token'):
            return 200, {'access_token': 'next', 'refresh_token': 'rotated'}
        return answer(method, path, query, data)

    web.answer = renewed
    assert agenda.feeds.refresh() == []
    assert 'rotated' in (agenda.directory / 'accounts.json').read_text()
    agenda.oauth._tokens.clear()
    web.answer = lambda *_: (400, {'error': 'invalid_grant'})
    with pytest.raises(agenda.store.AgendaError, match='Link this calendar again'):
        agenda.oauth.token(account)


def outlook(day, start, end, **more):
    return {
        'start': {'dateTime': f'{day}T{start}:00.0000000', 'timeZone': 'UTC'},
        'end': {'dateTime': f'{day}T{end}:00.0000000', 'timeZone': 'UTC'},
        'isAllDay': False, 'type': 'singleInstance', 'isOrganizer': True,
        'attendees': [], 'location': {'displayName': ''},
    } | more  # fmt: skip


@pytest.fixture
def with_outlook(agenda, web):
    weekly = {
        'pattern': {'type': 'weekly', 'interval': 1, 'daysOfWeek': ['monday'],
                    'firstDayOfWeek': 'sunday'},
        'range': {'type': 'noEnd', 'startDate': '2026-03-09'},
    }  # fmt: skip
    web.events = {
        'AA=': outlook('2026-03-12', '13:00', '14:00', id='AA=', subject='Dentist'),
        'gym': outlook('2026-03-09', '17:00', '18:00', id='gym', subject='Gym',
                       type='seriesMaster', recurrence=weekly),
        'meet': outlook('2026-03-12', '09:00', '10:00', id='meet', subject='Meeting',
                        attendees=[{'type': 'required'}]),
    }  # fmt: skip
    day = outlook('2026-03-16', '17:00', '18:00', id='gym-16', subject='Gym',
                  type='occurrence', seriesMasterId='gym')  # fmt: skip
    asked = []

    def answer(method, path, query, data):
        if path.endswith('/devicecode'):
            return 200, {'device_code': 'dev', 'user_code': 'ABCD-1234', 'interval': 5,
                         'verification_uri': 'https://microsoft.com/devicelogin'}  # fmt: skip
        if path.endswith('/token'):
            asked.append(data)
            if data['grant_type'].endswith('device_code') and len(asked) == 1:
                return 400, {'error': 'authorization_pending'}
            return 200, {'access_token': 'a', 'refresh_token': 'r', 'expires_in': 3600}
        path = path.removeprefix('graph.microsoft.com/v1.0')
        if path == '/me/calendars':
            return 200, {'value': [{'id': 'c=', 'name': 'Calendar', 'canEdit': True}]}
        if path.endswith('/calendarView'):
            single = [e for e in web.events.values() if e['type'] == 'singleInstance']
            return 200, {'value': [*single, day]}
        if path == '/$batch':
            return 200, {'responses': [
                {'id': r['id'], 'status': 200, 'body': web.events['gym']}
                for r in data['requests']
            ]}  # fmt: skip
        if path.endswith('/instances'):
            return 200, {'value': [day]}
        name = path.split('/events')[-1].strip('/').replace('%3D', '=')
        if method == 'GET':
            return 200, web.events[name]
        if method == 'DELETE':
            web.events.pop(name, None)
            return 204, None
        if method == 'PATCH':
            web.events[name] |= data
        return 200, {}

    web.answer = answer
    begun = agenda.linking.begin({'service': 'microsoft', 'client_id': 'app'})
    assert begun['code'] == 'ABCD-1234' and 'dev' not in begun.values()
    assert agenda.linking.finish(begun['link'], {}) == {'waiting': True}
    assert agenda.linking.finish(begun['link'], {})['calendars'][0]['writable']
    agenda.linking.choose(begun['link'], {'calendars': [0], 'write': 0})
    return agenda


def test_outlook_shows_adds_changes_and_removes(with_outlook, web):
    agenda = with_outlook
    assert shown(agenda, '2026-03-12', '2026-03-17') == [
        ('Meeting', '03-12 10:00'),
        ('Dentist', '03-12 14:00'),
        ('Gym', '03-16 18:00'),
    ]
    mine = {e['title']: e for e in agenda.editing.load()}
    assert mine.keys() == {'Dentist', 'Gym'}
    assert (mine['Gym']['repeat'], mine['Gym']['date']) == ('weekly', '2026-03-09')
    agenda.editing.update(mine['Dentist']['id'], {'location': 'Utrecht'})
    patch = next(e for e in web.log if e[0] == 'PATCH')
    assert patch[1] == '/v1.0/me/events/AA%3D'
    assert patch[3] == {'location': {'displayName': 'Utrecht'}}
    agenda.editing.create({'title': 'Yoga', 'date': '2026-03-31', 'time': '09:00',
                           'repeat': 'biweekly'})  # fmt: skip
    body = next(e[3] for e in web.log if e[0] == 'POST' and e[1].endswith('/events'))
    # Graph does not know Europe/Amsterdam, but this zone has the same clock.
    assert body['start'] == {'dateTime': '2026-03-31T09:00:00',
                             'timeZone': 'W. Europe Standard Time'}  # fmt: skip
    assert body['recurrence']['pattern'] == {
        'type': 'weekly', 'interval': 2, 'firstDayOfWeek': 'monday',
        'daysOfWeek': ['tuesday'],
    }  # fmt: skip
    agenda.editing.remove(mine['Gym']['id'], only='2026-03-16')
    agenda.editing.remove(mine['Dentist']['id'])
    deleted = [e[1].rsplit('/', 1)[1] for e in web.log if e[0] == 'DELETE']
    assert deleted == ['gym-16', 'AA%3D']


# ----- Home Assistant --------------------------------------------------------


@pytest.fixture
def with_home(agenda, monkeypatch):
    """Home Assistant with one local calendar and one that is only shown."""
    agenda.config.HA_HOST, agenda.config.HA_TOKEN = 'http://ha.test:8123/', 'tok'
    ns = SimpleNamespace(agenda=agenda, features=7, sent=[], events=[
        {'uid': 'u1', 'summary': 'Bins', 'description': 'Green one',
         'start': {'dateTime': '2026-03-12T08:00:00+01:00'},
         'end': {'dateTime': '2026-03-12T08:30:00+01:00'}},
        {'uid': 'u2', 'summary': 'Choir', 'recurrence_id': '20260311T200000',
         'rrule': 'FREQ=WEEKLY', 'start': {'dateTime': '2026-03-11T20:00:00+01:00'},
         'end': {'dateTime': '2026-03-11T22:00:00+01:00'}},
        {'summary': 'No id', 'start': {'date': '2026-03-13'},
         'end': {'date': '2026-03-14'}},
    ])  # fmt: skip

    def send(method, url, headers):
        assert headers == {'Authorization': 'Bearer tok'}
        path = urlsplit(url).path
        if path == '/api/calendars':
            body = [{'entity_id': 'calendar.home', 'name': 'Home'}]
        elif path.startswith('/api/states/'):
            body = {'attributes': {'supported_features': ns.features}}
        else:
            body = ns.events
        return agenda.common.Answer(200, {}, json.dumps(body).encode())

    monkeypatch.setattr(agenda.common, 'send', send)
    monkeypatch.setattr(agenda.homeassistant, '_send', ns.sent.append)
    begun = agenda.linking.begin({'service': 'homeassistant'})
    agenda.linking.choose(begun['link'], {'calendars': [0], 'write': 0})
    return ns


def test_home_assistant_calendars(with_home):
    agenda = with_home.agenda
    assert 'tok' not in (agenda.directory / 'accounts.json').read_text()
    assert ('No id', '03-13 00:00') in shown(agenda, '2026-03-09', '2026-03-20')
    can = {e['title']: e['can'] for e in agenda.editing.load()}
    assert can == {
        'Bins': ['edit', 'delete'],
        'Choir': ['delete', 'delete-one'],
    }
    agenda.editing.update(own_id(agenda, 'Bins'), {'time': '09:00'})
    # Home Assistant replaces the event, so the description goes along.
    assert with_home.sent.pop() == {
        'type': 'calendar/event/update', 'entity_id': 'calendar.home', 'uid': 'u1',
        'event': {'summary': 'Bins', 'description': 'Green one',
                  'dtstart': '2026-03-12T09:00:00+01:00',
                  'dtend': '2026-03-12T09:30:00+01:00'},
    }  # fmt: skip
    agenda.editing.remove(own_id(agenda, 'Choir'), only='2026-03-11')
    assert with_home.sent.pop()['recurrence_id'] == '20260311T200000'
    with pytest.raises(agenda.store.AgendaError, match='cannot change'):
        agenda.editing.update(own_id(agenda, 'Choir'), {'title': 'x'})
    agenda.editing.create({'title': 'Swim', 'date': '2026-03-12', 'repeat': 'weekly'})
    assert with_home.sent.pop()['event'] == {
        'summary': 'Swim', 'dtstart': '2026-03-12', 'dtend': '2026-03-13',
        'rrule': 'FREQ=WEEKLY',
    }  # fmt: skip


def test_reminders_of_a_home_assistant_series(with_home):
    agenda = with_home.agenda
    choir = own_id(agenda, 'Choir')
    agenda.editing.update(choir, {'remind': [30]})
    assert with_home.sent == []
    (event,) = agenda.feeds.events_between(
        datetime.fromisoformat('2026-03-11T00:00+01:00'),
        datetime.fromisoformat('2026-03-12T00:00+01:00'),
    )
    assert agenda.reminders.minutes_for(event['keys'], agenda.reminders.load()) == [30]


def test_home_assistant_says_what_is_possible(with_home):
    agenda, with_home.features = with_home.agenda, 1  # only adding, as with CalDAV
    agenda.feeds.refresh()
    assert agenda.editing.load() == []
    agenda.editing.create({'title': 'Swim', 'date': '2026-03-12'})
    assert with_home.sent


def test_home_assistant_over_its_websocket(agenda):
    """The real exchange of messages, with a stand-in for Home Assistant."""
    import asyncio

    aioweb = pytest.importorskip('aiohttp.web')

    got = []

    async def socket(request):
        ws = aioweb.WebSocketResponse()
        await ws.prepare(request)
        await ws.send_json({'type': 'auth_required'})
        ok = (await ws.receive_json())['access_token'] == 'tok'
        await ws.send_json({'type': 'auth_ok' if ok else 'auth_invalid'})
        if ok:
            got.append(await ws.receive_json())
            failed = got[-1]['type'].endswith('delete')
            error = {'code': 'not_supported', 'message': 'private text'}
            await ws.send_json({
                'id': 1, 'type': 'result', 'success': not failed, 'error': error,
            })  # fmt: skip
        return ws

    async def main():
        app = aioweb.Application()
        app.router.add_get('/api/websocket', socket)
        runner = aioweb.AppRunner(app)
        await runner.setup()
        site = aioweb.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        agenda.config.HA_HOST = f'http://127.0.0.1:{port}'
        agenda.config.HA_TOKEN = 'tok'
        send = agenda.homeassistant._send
        await asyncio.to_thread(send, {'type': 'calendar/event/create'})
        with pytest.raises(agenda.store.AgendaError, match='cannot do this'):
            await asyncio.to_thread(send, {'type': 'calendar/event/delete'})
        agenda.config.HA_TOKEN = 'other'
        with pytest.raises(agenda.store.AgendaError, match='refused the token'):
            await asyncio.to_thread(send, {'type': 'calendar/event/create'})
        await runner.cleanup()
        agenda.config.HA_HOST = f'http://127.0.0.1:{port}'
        with pytest.raises(agenda.store.AgendaError, match='could not be reached'):
            await asyncio.to_thread(send, {'type': 'calendar/event/create'})

    asyncio.run(main())
    assert got[0] == {'id': 1, 'type': 'calendar/event/create'}
