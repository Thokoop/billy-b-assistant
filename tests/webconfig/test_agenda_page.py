"""The agenda routes of the Brain page, with real storage in a temporary folder."""

import sys
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from conftest import ROOT
from flask import Flask


@pytest.fixture
def http(monkeypatch, tmp_path):
    monkeypatch.setitem(
        sys.modules,
        'core.persona_manager',
        SimpleNamespace(
            persona_manager=SimpleNamespace(
                get_available_personas=lambda: [
                    {'name': 'default', 'description': 'Default'}
                ]
            )
        ),
    )
    import importlib.util

    from core.agenda import events, feeds, store

    monkeypatch.setattr(store, 'PATH', tmp_path / 'agenda.json')
    monkeypatch.setattr(feeds, 'DIRECTORY', tmp_path)
    monkeypatch.setattr(events, 'PATH', tmp_path / 'events.json')
    monkeypatch.setattr(
        feeds, 'download', lambda url: 'BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n'
    )
    spec = importlib.util.spec_from_file_location(
        'agenda_routes', ROOT / 'application/webconfig/app/routes/agenda.py'
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    app = Flask(__name__)
    app.register_blueprint(module.bp)
    return app.test_client()


def test_an_alarm_from_the_page(http):
    fields = {'kind': 'alarm', 'time': '07:00', 'days': [0], 'prompt': 'Weather'}
    created = http.post('/agenda/entries', json=fields).json
    data = http.get('/agenda/data').json
    entry = data['entries'][0]
    assert (entry['id'], entry['prompt']) == (created['id'], 'Weather')
    assert entry['next'].endswith('T07:00')
    assert data['personas'] == [{'name': 'default', 'title': 'Default'}]

    url = f'/agenda/entries/{created["id"]}'
    assert http.post(f'{url}/test', json={}).status_code == 200
    assert http.patch(url, json={'enabled': False}).status_code == 200
    assert http.post(f'{url}/test', json={}).status_code == 400
    assert http.get('/agenda/data').json['entries'][0]['next'] is None
    assert http.delete(url, json={}).status_code == 200
    assert http.delete(url, json={}).status_code == 404


def test_a_mistake_is_explained(http):
    response = http.post('/agenda/entries', json={'time': 'late'})
    assert response.status_code == 400
    assert response.json['error'] == 'Enter a time as HH:MM.'


def test_another_website_cannot_post_a_form(http):
    response = http.post('/agenda/entries', data={'time': '07:00'})
    assert response.status_code == 415


def test_calendar_links_never_come_back(http):
    link = 'https://calendar.test/private-secret/basic.ics'
    assert (
        http.post('/agenda/feeds', json={'name': 'Home', 'url': link}).status_code
        == 200
    )
    response = http.get('/agenda/data')
    assert 'secret' not in response.text
    feed = response.json['feeds'][0]
    assert (feed['name'], feed['host']) == ('Home', 'calendar.test')
    again = http.post('/agenda/feeds', json={'name': 'Again', 'url': link})
    assert again.status_code == 400
    assert http.post('/agenda/feeds/refresh', json={}).json['failed'] == []
    assert http.delete(f'/agenda/feeds/{feed["id"]}', json={}).status_code == 200


def test_the_calendar_gets_the_events_of_the_days_on_screen(http, monkeypatch):
    from core.agenda import feeds

    monkeypatch.setattr(
        feeds,
        'download',
        lambda url: (
            'BEGIN:VCALENDAR\r\n'
            'BEGIN:VEVENT\r\nUID:1\r\nSUMMARY:Holiday\r\nDTSTART;VALUE=DATE:19990104\r\n'
            'DTEND;VALUE=DATE:19990106\r\nRRULE:FREQ=WEEKLY\r\nEND:VEVENT\r\n'
            'END:VCALENDAR\r\n'
        ),
    )
    for name in ('Home', 'Work'):
        http.post('/agenda/feeds', json={'name': name, 'url': f'https://{name}.test'})
    data = http.get('/agenda/data').json
    # Each calendar gets a colour of its own.
    assert [feed['colour'] for feed in data['feeds']] == [0, 1]
    assert data['first'] < data['today'] < data['last']
    today = date.fromisoformat(data['today'])
    monday = today - timedelta(days=today.weekday())
    url = f'/agenda/events?start={monday}&end={monday + timedelta(days=7)}'
    shown = http.get(url).json['events']
    keys = shown[0].pop('keys')
    assert len(keys) == 2  # the same event in two calendars
    assert shown == [
        {
            'title': 'Holiday',
            'location': '',
            'all_day': True,
            'start': monday.isoformat(),
            'end': (monday + timedelta(days=2)).isoformat(),
            'calendars': ['Home', 'Work'],
            'colour': 0,
            'own': None,
            'remind': [],
        }
    ]
    # A reminder also works for a calendar that can only be read, and once.
    body = {'keys': keys, 'remind': [1440, 0, 0]}
    assert http.post('/agenda/reminders', json=body).json['remind'] == [0, 1440]
    assert http.get(url).json['events'][0]['remind'] == [0, 1440]
    from core.agenda import reminders

    assert len(reminders.load()) == 1
    for bad in ({}, {'keys': ['../x']}, {'keys': 'a'}):
        assert http.post('/agenda/reminders', json=bad).status_code == 404
    bad = {'keys': keys, 'remind': [-900]}
    assert http.post('/agenda/reminders', json=bad).status_code == 400


def test_own_events_and_alarms_in_the_calendar(http):
    tomorrow = date.today() + timedelta(days=1)
    period = f'/agenda/events?start={tomorrow}&end={tomorrow + timedelta(days=7)}'
    made = http.post(
        '/agenda/events',
        json={
            'title': 'Swim',
            'date': f'{tomorrow}',
            'time': '09:00',
            'repeat': 'daily',
        },
    ).json
    http.post(
        '/agenda/entries', json={'time': '07:00', 'date': f'{tomorrow}', 'label': 'Up'}
    )
    shown = http.get(period).json
    assert len(shown['events']) == 7
    assert shown['events'][0]['own']['id'] == made['id']
    assert [(a['title'], a['start']) for a in shown['alarms']] == [
        ('Up', f'{tomorrow}T07:00')
    ]
    url = f'/agenda/events/{made["id"]}'
    assert http.patch(url, json={'title': 'Run'}).status_code == 200
    assert http.delete(url, json={'only': f'{tomorrow}'}).status_code == 200
    shown = http.get(period).json['events']
    assert (len(shown), shown[0]['title']) == (6, 'Run')
    assert http.patch(url, json={'title': ''}).status_code == 400
    assert http.delete(url, json={}).status_code == 200
    assert http.delete(url, json={}).status_code == 404


@pytest.mark.parametrize(
    'query',
    [
        '',
        '?start=2026-03-01&end=soon',
        '?start=2026-03-01&end=2026-03-01',
        '?start=2026-03-01&end=2026-06-01',
        '?start=0001-01-01&end=0001-01-02',
    ],
)
def test_an_odd_period_is_refused(http, query):
    assert http.get(f'/agenda/events{query}').status_code == 400


def test_alarms_stay_usable_when_home_assistant_answers():
    # They ring with every provider; only what needs Billy's own AI is dimmed.
    page = (ROOT / 'application/webconfig/templates/library.html').read_text()
    alarms = page.index('components/agenda-alarms.html')
    assert alarms < page.index('{% call handover')
    assert page.index('{% call handover') < page.index('agenda-calendars.html')


def test_linking_a_calendar_service_from_the_page(http, monkeypatch):
    from core.agenda.services import caldav

    calendars = [{'ref': 'https://x.test/secret/', 'name': 'Home', 'writable': True}]
    monkeypatch.setattr(caldav, 'calendars', lambda account: calendars)
    monkeypatch.setattr(caldav, 'fetch', lambda *args, **kwargs: ([], {}))
    fields = {'service': 'icloud', 'username': 'me', 'password': 'app-pass'}
    begun = http.post('/agenda/links', json=fields).json
    assert begun['calendars'] == [{'name': 'Home', 'writable': True}]
    url = f'/agenda/links/{begun["link"]}/calendars'
    assert http.post(url, json={'calendars': []}).status_code == 400
    assert http.post(url, json={'calendars': [3], 'write': 3}).status_code == 400
    assert http.post(url, json={'calendars': [0], 'write': 0}).json['added'] == 1
    assert http.post(url, json={'calendars': [0]}).status_code == 400  # used up
    response = http.get('/agenda/data')
    feed = response.json['feeds'][0]
    assert (feed['host'], feed['target']) == ('iCloud', True)
    made = []
    monkeypatch.setattr(caldav, 'create', lambda *args: made.append(args[1]['name']))
    event = {'title': 'x', 'date': '2026-03-10'}
    for calendar in ({}, {'calendar': feed['id']}, {'calendar': ''}):
        assert http.post('/agenda/events', json=event | calendar).status_code == 200
    assert made == ['Home', 'Home']
    wrong = event | {'calendar': 'other'}
    assert http.post('/agenda/events', json=wrong).status_code == 400
    assert 'app-pass' not in response.text and 'secret' not in response.text
    assert response.json['services'].keys() == {'homeassistant', 'google', 'microsoft'}
    assert http.post('/agenda/links', json={'service': 'other'}).status_code == 400
    assert http.post('/agenda/links', json={'service': 'google'}).status_code == 400


def test_a_timer_keeps_its_seconds_on_the_page(http):
    from core.agenda import store

    entry = store.create({'in_minutes': 5, 'kind': 'reminder'})
    if len(entry['time']) == 5:  # it happened to start at a whole minute
        entry = store.update(entry['id'], {'in_minutes': 5.5})
    data = http.get('/agenda/data').json
    (shown,) = data['entries']
    assert shown['next'][11:] == shown['time'] == entry['time']
    assert 280 < shown['seconds_left'] <= 330
    end = date.fromisoformat(data['today']) + timedelta(days=2)
    url = f'/agenda/events?start={data["today"]}&end={end}'
    assert http.get(url).json['alarms'][0]['start'] == shown['next']


def test_the_brain_page_has_its_own_address():
    from conftest import definitions
    from flask import Blueprint, redirect

    bp = Blueprint('pages', __name__)
    definitions(
        'application/webconfig/app/routes/system.py',
        ['brain_page', 'library_page'],
        {
            'bp': bp,
            'redirect': redirect,
            'render_template': lambda name, **context: f'{name} {context["page"]}',
            '_page_context': lambda page: {'page': page},
        },
    )
    app = Flask(__name__)
    app.register_blueprint(bp)
    client = app.test_client()
    assert client.get('/brain').text == 'library.html library'
    old = client.get('/library')
    assert old.status_code == 302
    assert old.headers['Location'] == '/brain'
    base = (ROOT / 'application/webconfig/templates/base.html').read_text()
    assert 'href="/brain"' in base
    assert 'href="/library"' not in base
