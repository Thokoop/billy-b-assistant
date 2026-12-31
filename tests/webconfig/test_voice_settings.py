"""Provider-aware controls must agree before and after JavaScript loads."""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from flask import Flask, render_template


ROOT = Path(__file__).parents[2]


class Controls(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.stack = []
        self.controls = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get('id'):
            self.controls[attrs['id']] = (attrs, list(self.stack))
        if tag not in {'input', 'img', 'br', 'hr', 'link', 'meta'}:
            self.stack.append((tag, attrs))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def available(self, name):
        _, parents = self.controls[name]
        return not any('hidden' in attrs for _, attrs in parents)


def render(config, category='voice', template='components/settings-form.html'):
    app = Flask(__name__, template_folder=str(ROOT / 'application/webconfig/templates'))
    with app.test_request_context('/settings'):
        return render_template(template, config=config, settings_category=category)


@pytest.mark.parametrize('provider', ['openai', 'xai', 'gpt-live', 'home-assistant'])
def test_only_applicable_conversation_controls_are_shown(provider):
    controls = Controls(render({'REALTIME_AI_PROVIDER': provider}))
    for name in [
        'FOLLOW_UP_RETRY_LIMIT',
        'AEC_BARGE_IN_SNR_DB',
    ]:
        assert controls.available(name) == (provider in {'openai', 'xai'})
        assert 'disabled' not in controls.controls[name][0]
    # GPT-Live 1.2 takes it as its speech eagerness.
    assert controls.available('TURN_EAGERNESS') == (provider != 'home-assistant')
    for name in [
        'OPENAI_LIVE_MODEL',
        'OPENAI_LIVE_BACKEND_MODEL',
        'LIVE_REASONING_EFFORT',
    ]:
        assert controls.available(name) == (provider == 'gpt-live')
    assert controls.available('OPENAI_MODEL') == (provider == 'openai')
    assert controls.available('XAI_MODEL') == (provider == 'xai')
    assert controls.available('OPENAI_API_KEY') == (provider in {'openai', 'gpt-live'})
    assert controls.available('XAI_API_KEY') == (provider == 'xai')
    # The same providers the assistant offers the web_search tool to.
    assert controls.available('WEB_SEARCH_ENABLED') == (
        provider in {'openai', 'gpt-live'}
    )
    # Voice interruption needs echo cancellation under every AI provider;
    # Home Assistant answers half-duplex and injects no mood.
    assert controls.available('AEC_ENABLED') == (provider != 'home-assistant')
    assert controls.available('MOOD_INSTRUCTIONS_ENABLED') == (
        provider != 'home-assistant'
    )
    # The satellite port is in the Home Assistant category, shown for its mode.
    ha_controls = Controls(render({'REALTIME_AI_PROVIDER': provider}, 'home-assistant'))
    assert ha_controls.available('HA_SATELLITE_PORT') == (provider == 'home-assistant')
    assert not controls.available('HA_SATELLITE_PORT')
    assert ('hidden' in controls.controls['ha-assist-voice-note'][0]) == (
        provider != 'home-assistant'
    )
    assert ('hidden' in controls.controls['mood-live-label'][0]) == (
        provider != 'gpt-live'
    )
    assert ('hidden' in controls.controls['mood-realtime-label'][0]) == (
        provider not in {'openai', 'xai'}
    )


@pytest.mark.parametrize('provider', ['openai', 'xai', 'gpt-live', 'home-assistant'])
def test_audio_settings_hide_only_what_live_never_uses(provider):
    controls = Controls(render({'REALTIME_AI_PROVIDER': provider}, 'audio'))
    # Live reads these itself: idle timeout and speech threshold.
    for name in ['MIC_TIMEOUT_SECONDS', 'SILENCE_THRESHOLD']:
        assert controls.available(name)
    # Live replaces the Realtime timeout loop that flaps the tail.
    assert controls.available('MIC_TIMEOUT_TAIL_FLAP') == (
        provider in {'openai', 'xai'}
    )
    assert 'disabled' not in controls.controls['MIC_TIMEOUT_TAIL_FLAP'][0]


def test_live_retains_hidden_realtime_values_and_selected_models():
    html = render({
        'REALTIME_AI_PROVIDER': 'gpt-live',
        'TURN_EAGERNESS': 'low',
        'FOLLOW_UP_RETRY_LIMIT': '4',
        'AEC_BARGE_IN_SNR_DB': '12',
        'WEB_SEARCH_ENABLED': 'true',
        'AEC_ENABLED': 'true',
        'OPENAI_LIVE_MODEL': 'custom-live',
        'OPENAI_LIVE_BACKEND_MODEL': 'gpt-6-sol',
    })
    assert '<option value="low" selected>' in html
    assert '<option value="12" selected>' in html
    assert Controls(html).controls['FOLLOW_UP_RETRY_LIMIT'][0]['value'] == '4'
    assert '<option value="custom-live" selected>' in html
    assert '<option value="gpt-6-sol" selected>' in html


@pytest.mark.parametrize(
    'saved, selected',
    [
        (None, 'gpt-live-1.2'),
        ('', 'gpt-live-1.2'),
        ('gpt-live-1.1', 'gpt-live-1.1'),
        ('gpt-live-1', 'gpt-live-1'),
    ],
)
def test_live_model_defaults_to_1_2_and_keeps_a_saved_model(saved, selected):
    config = {'REALTIME_AI_PROVIDER': 'gpt-live'}
    if saved is not None:
        config['OPENAI_LIVE_MODEL'] = saved
    html = render(config)
    options = re.findall(r'<option value="(gpt-live-[^"]*)"( selected)?', html)
    assert [value for value, _ in options] == [
        'gpt-live-1.2',
        'gpt-live-1.1',
        'gpt-live-1',
    ]
    assert [value for value, mark in options if mark] == [selected]


def test_hiding_web_search_does_not_disable_saving_its_value():
    controls = Controls(render({'REALTIME_AI_PROVIDER': 'xai'}))
    for name in ['WEB_SEARCH_ENABLED']:
        assert not controls.available(name)
        assert 'disabled' not in controls.controls[name][0]
        assert controls.controls[name][0]['name'] == name


@pytest.mark.parametrize('enabled', ['true', 'false'])
def test_live_mood_control_still_saves_its_value(enabled):
    controls = Controls(
        render({
            'REALTIME_AI_PROVIDER': 'gpt-live',
            'MOOD_INSTRUCTIONS_ENABLED': enabled,
        })
    )
    toggle, _ = controls.controls['MOOD_INSTRUCTIONS_ENABLED_toggle']
    assert ('checked' in toggle) == (enabled == 'true')
    assert toggle['aria-labelledby'] == 'mood-setting-label'
    assert (
        controls.controls['MOOD_INSTRUCTIONS_ENABLED'][0]['name']
        == 'MOOD_INSTRUCTIONS_ENABLED'
    )


@pytest.mark.parametrize('provider', ['openai', 'xai', 'gpt-live', 'home-assistant'])
def test_live_conversation_style_is_only_shown_for_gpt_live(provider):
    controls = Controls(render({'REALTIME_AI_PROVIDER': provider}))
    for name in ['LIVE_BACKCHANNELS', 'LIVE_IGNORE_BACKGROUND']:
        assert controls.available(name) == (provider == 'gpt-live')
        assert controls.controls[name][0]['name'] == name
    assert 'LIVE_REPLY_LENGTH' not in controls.controls
    assert 'LIVE_BACKCHANNELS-bar' in controls.controls


def test_live_conversation_style_shows_saved_values():
    html = render({
        'REALTIME_AI_PROVIDER': 'gpt-live',
        'LIVE_BACKCHANNELS': 'off',
        'LIVE_IGNORE_BACKGROUND': 'false',
    })
    assert '<option value="off" selected>' in html
    toggle, _ = Controls(html).controls['LIVE_IGNORE_BACKGROUND_toggle']
    assert 'checked' not in toggle


class VoiceDocs(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if 'data-voice-docs' in attrs:
            self.links[attrs['data-voice-docs']] = attrs


@pytest.mark.parametrize('provider', ['openai', 'xai', 'gpt-live', 'home-assistant'])
def test_voice_help_links_to_the_selected_providers_docs(provider):
    html = render(
        {'REALTIME_AI_PROVIDER': provider, 'VOICE_OPTIONS': ['marin']},
        template='components/persona-form.html',
    )
    links = VoiceDocs(html).links
    assert set(links) == {'openai', 'xai', 'gpt-live', 'home-assistant'}
    assert [name for name, attrs in links.items() if 'hidden' not in attrs] == [
        provider
    ]
    for name, attrs in links.items():
        if name == 'home-assistant':
            assert 'href' not in attrs  # a note: the voice is chosen in HA
            continue
        assert attrs['href'].startswith((
            'https://developers.openai.com/',
            'https://docs.x.ai/',
        ))
        assert attrs['target'] == '_blank'
        assert 'noopener' in attrs['rel']


@pytest.mark.parametrize('provider', ['openai', 'xai', 'gpt-live', 'home-assistant'])
def test_settings_form_divs_are_balanced(provider):
    # A stray </div> closes the settings panel early and moves the save bar
    # into the navigation column.
    html = render({'REALTIME_AI_PROVIDER': provider})
    assert html.count('<div') == html.count('</div>')
    _, parents = Controls(html).controls['settings-save-status']
    assert not any(attrs.get('data-settings-panel') is not None for _, attrs in parents)


def test_custom_voice_creation_panel_is_not_part_of_the_saved_settings():
    html = render({'REALTIME_AI_PROVIDER': 'gpt-live'})
    controls = Controls(html)
    toggle, _ = controls.controls['live-custom-voice-create-toggle']
    assert toggle['data-disclosure-target'] == 'live-custom-voice-create'
    assert toggle['aria-expanded'] == 'false'
    panel, _ = controls.controls['live-custom-voice-create']
    assert 'hidden' in panel and 'data-disclosure-panel' in panel
    for name in ['name', 'description', 'script']:
        # Unnamed: drafts, dirty tracking and /save leave them out.
        attrs, _ = controls.controls[f'live-custom-voice-create-{name}']
        assert 'name' not in attrs
    template = html.split('id="live-custom-voice-row"', 1)[1]
    assert 'data-custom-voice-description' in template


def custom_voice_app(monkeypatch, create, saved=()):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    from conftest import definitions
    from flask import Blueprint, jsonify, request

    class VoiceError(Exception):
        pass

    module = SimpleNamespace(MAX_VOICES=2, VoiceError=VoiceError, create=create)
    monkeypatch.setitem(sys.modules, 'core.live_voices', module)
    bp = Blueprint('voices', __name__)
    definitions(
        'application/webconfig/app/routes/system.py',
        ['create_custom_voice'],
        {
            'bp': bp,
            'jsonify': jsonify,
            'request': request,
            'logger': Mock(),
            '_custom_voices': lambda: list(saved),
            '_config_value_for_ui': lambda key: {'OPENAI_API_KEY': 'sk-test'}[key],
        },
    )
    app = Flask(__name__)
    app.register_blueprint(bp)
    return app.test_client(), VoiceError


def test_custom_voice_route_creates_with_the_saved_key(monkeypatch):
    from unittest.mock import Mock

    voice = {
        'name': 'Gil',
        'id': 'voice_gil1',
        'accent': '',
        'description': 'Gravelly.',
    }
    create = Mock(return_value=voice)
    client, _ = custom_voice_app(monkeypatch, create)
    response = client.post(
        '/voices/custom',
        json={'name': 'Gil', 'description': 'Gravelly.', 'script': 'Hi.'},
    )
    assert response.status_code == 200
    assert response.get_json() == {'voice': voice}
    create.assert_called_once_with('sk-test', 'Gil', 'Gravelly.', 'Hi.')


def test_custom_voice_route_rejects_forms_full_lists_and_reports_errors(monkeypatch):
    from unittest.mock import Mock

    create = Mock()
    client, error = custom_voice_app(monkeypatch, create)
    # A cross-site form post cannot send JSON without a CORS preflight.
    assert client.post('/voices/custom', data={'name': 'Gil'}).status_code == 415
    create.side_effect = error('OpenAI refused the API key')
    response = client.post('/voices/custom', json={'name': 'Gil'})
    assert response.status_code == 400
    assert response.get_json() == {'error': 'OpenAI refused the API key'}

    full = Mock()
    client, _ = custom_voice_app(monkeypatch, full, saved=[{}, {}])
    assert client.post('/voices/custom', json={'name': 'Gil'}).status_code == 400
    full.assert_not_called()


@pytest.mark.parametrize('provider', ['openai', 'xai', 'gpt-live'])
def test_voice_panel_groups_its_settings_in_section_cards(provider):
    # Like Device and Software: one card per group, the panel title in the first.
    controls = Controls(render({'REALTIME_AI_PROVIDER': provider}))

    def card(name):
        _, parents = controls.controls[name]
        cards = [
            attrs for _, attrs in parents if 'card' in attrs.get('class', '').split()
        ]
        assert len(cards) == 1, name
        return cards[0]

    panel, _ = controls.controls['section-voice']
    assert 'settings-card--sections' in panel['class']
    first = card('title-section-voice')
    assert card('REALTIME_AI_PROVIDER') is first
    assert card('OPENAI_LIVE_MODEL') is first
    custom = card('OPENAI_LIVE_CUSTOM_VOICES')
    assert custom is card('title-live-custom-voices') and custom is not first
    assert (custom['id'], custom['data-api-provider']) == (
        'live-custom-voices',
        'gpt-live',
    )
    assert controls.available('OPENAI_LIVE_CUSTOM_VOICES') == (provider == 'gpt-live')
    conversation = card('title-voice-conversation')
    for name in ['AEC_BARGE_IN_SNR_DB', 'LIVE_BACKCHANNELS', 'TURN_EAGERNESS']:
        assert card(name) is conversation
    assert len({id(first), id(custom), id(conversation)}) == 3


def test_ignore_background_talk_comes_before_listening_sounds():
    html = render({'REALTIME_AI_PROVIDER': 'gpt-live'})
    assert html.index('id="LIVE_IGNORE_BACKGROUND"') < html.index(
        'id="LIVE_BACKCHANNELS"'
    )


def test_custom_voice_rows_have_no_surface_of_their_own():
    # Design system 3.12: editable rows sit on the card, fields only.
    html = render({'REALTIME_AI_PROVIDER': 'gpt-live'})
    template = html.split('id="live-custom-voice-row"', 1)[1].split('</template>')[0]
    row = template.split('data-custom-voice-row', 1)[0]
    assert 'bg-' not in row and 'rounded' not in row


class ProviderBlocks(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.blocks = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if 'data-api-provider' in attrs:
            self.blocks.append(attrs)


@pytest.mark.parametrize('category', ['voice', 'audio'])
@pytest.mark.parametrize('provider', ['openai', 'xai', 'gpt-live', 'home-assistant'])
def test_server_rendering_matches_provider_script(provider, category):
    # settings-form.js shows exactly the blocks whose data-api-provider lists
    # the provider; the first render must agree so nothing flashes or hides.
    blocks = ProviderBlocks(render({'REALTIME_AI_PROVIDER': provider}, category)).blocks
    assert blocks
    for attrs in blocks:
        listed = attrs['data-api-provider'].split()
        assert ('hidden' in attrs) == (provider not in listed), attrs


def test_home_assistant_provider_explains_setup_with_this_devices_name():
    app = Flask(__name__, template_folder=str(ROOT / 'application/webconfig/templates'))
    with app.test_request_context('/settings'):
        html = render_template(
            'components/settings-form.html',
            config={
                'REALTIME_AI_PROVIDER': 'home-assistant',
                'HA_SATELLITE_PORT': '',
                'HA_TOKEN': 'synthetic',
            },
            settings_category='home-assistant',
            device_hostname='Kitchen-Fish.lan',
            device_name='Kitchen-fish',
        )
    assert (
        '<option value="home-assistant" data-needs-ha-token selected>'
        'Home Assistant Assist</option>' in html
    )
    controls = Controls(html)
    port, _ = controls.controls['HA_SATELLITE_PORT']
    assert port['value'] == '6053' and port['name'] == 'HA_SATELLITE_PORT'
    assert controls.available('ha-assist-setup')
    setup = html.split('id="ha-assist-setup"', 1)[1].split('</div>', 1)[0]
    assert '<strong>kitchen-fish</strong>' in setup
    assert '<span class="font-mono">kitchen-fish.local</span>' in setup
    # The keys of the AI providers stay in the form so switching back keeps them.
    assert controls.controls['OPENAI_API_KEY'][0]['name'] == 'OPENAI_API_KEY'


# ----- pages Billy's own assistant uses, in Home Assistant mode ---------------


HANDOVER_PAGES = {
    'personas': "Personas give Billyphone's own AI",
    'profiles': "Profiles and their memories are for Billyphone's own AI",
    'songs': 'Songs started from Home Assistant or MQTT, and Song mode, still play',
    'library': "Calendars and knowledge are for Billyphone's own AI",
}


@pytest.mark.parametrize('page', sorted(HANDOVER_PAGES))
@pytest.mark.parametrize('provider', ['home-assistant', 'gpt-live', 'openai'])
def test_pages_hand_over_to_home_assistant(page, provider):
    from jinja2 import ChoiceLoader, DictLoader, FileSystemLoader

    templates = ROOT / 'application/webconfig/templates'
    source = (templates / f'{page}.html').read_text()
    # Only the page's own <main>; base.html and its includes need the full app.
    main = source[source.index('<main') : source.index('</main>') + len('</main>')]
    imports = '\n'.join(
        line for line in source.splitlines() if line.startswith('{% from ')
    )
    app = Flask(__name__)
    app.jinja_env.loader = ChoiceLoader([
        DictLoader({'page': imports + '\n' + main}),
        FileSystemLoader(templates),
    ])
    with app.test_request_context(f'/{page}'):
        html = render_template(
            'page',
            config={'REALTIME_AI_PROVIDER': provider},
            device_name='Billyphone',
            current_page=page,
        )
    import html as html_lib

    html = html_lib.unescape(html)
    handed_over = provider == 'home-assistant'
    assert ('data-handover' in html) is handed_over
    assert (HANDOVER_PAGES[page] in html) is handed_over
    if handed_over:
        content = html.split('class="handover-content"', 1)[1].split('>', 1)[0]
        assert 'inert' in content and 'aria-hidden="true"' in content
        assert 'with no Billyphone AI in between' in html
        assert '{device}' not in html
        assert 'href="/settings/voice"' in html
    assert f'data-page="{page}"' in html


@pytest.mark.parametrize(
    ('provider', 'token', 'disabled', 'label'),
    [
        (
            'openai',
            '',
            True,
            'Home Assistant Assist (add a Home Assistant token first)',
        ),
        ('openai', 'synthetic', False, 'Home Assistant Assist'),
        # Already chosen: stays selectable, and the form asks for the token.
        (
            'home-assistant',
            '',
            False,
            'Home Assistant Assist (add a Home Assistant token first)',
        ),
    ],
)
def test_home_assistant_assist_needs_a_token_to_be_chosen(
    provider, token, disabled, label
):
    html = render({'REALTIME_AI_PROVIDER': provider, 'HA_TOKEN': token})
    match = re.search(r'<option value="home-assistant"([^>]*)>([^<]*)</option>', html)
    assert match
    assert (' disabled' in match[1]) is disabled
    assert match[2].strip() == label


@pytest.mark.parametrize('offered', [(), ('ha-greeting',)])
def test_greeting_setting_only_for_a_device_that_greets(offered):
    app = Flask(__name__, template_folder=str(ROOT / 'application/webconfig/templates'))
    with app.test_request_context('/settings'):
        html = render_template(
            'components/settings-form.html',
            config={'REALTIME_AI_PROVIDER': 'home-assistant', 'HA_TOKEN': 'synthetic'},
            settings_category='home-assistant',
            device_offered=set(offered),
        )
    shown = 'name="HA_SATELLITE_GREETING"' in html
    assert shown is bool(offered)
    if shown:
        assert 'value="Hello?"' in html  # the default, as in core.config


@pytest.mark.parametrize(
    'saved, selected',
    [
        (None, 'gpt-6-luna'),
        ('gpt-6.3-astra', 'gpt-6.3-astra'),
        ('gpt-6-sol', 'gpt-6-sol'),
    ],
)
def test_reasoning_models_offer_current_ones_and_keep_a_saved_one(saved, selected):
    config = {'REALTIME_AI_PROVIDER': 'gpt-live'}
    if saved is not None:
        config['OPENAI_LIVE_BACKEND_MODEL'] = saved
    html = render(config)
    options = re.findall(r'<option value="(gpt-6[^"]*)"( selected)?', html)
    assert [value for value, _ in options] == [
        'gpt-6-luna',
        'gpt-6.2-sol',
        'gpt-6.3-astra',
        'gpt-6-sol',
    ]
    assert [value for value, mark in options if mark] == [selected]


@pytest.mark.parametrize(
    'saved, selected, label',
    [(None, 'low', 'Low'), ('', 'low', 'Low'), ('medium', 'medium', 'Medium')],
)
def test_reasoning_effort_is_a_slider_defaulting_to_low(saved, selected, label):
    config = {'REALTIME_AI_PROVIDER': 'gpt-live'}
    if saved is not None:
        config['LIVE_REASONING_EFFORT'] = saved
    html = render(config)
    start = html.index('id="LIVE_REASONING_EFFORT"')
    block = html[start : html.index('</select>', start)]
    values = re.findall(r'<option value="([^"]*)"( selected)?', block)
    assert [value for value, _ in values] == ['low', 'medium', 'high']
    assert [value for value, mark in values if mark] == [selected]
    assert 'class="hidden"' in block
    assert re.search(rf'id="LIVE_REASONING_EFFORT-label"[^>]*>{label}<', html), (
        'the slider names the saved effort before the page script runs'
    )


@pytest.mark.parametrize(
    'saved, selected, label',
    [
        (None, 'medium', 'Balanced'),
        ('low', 'low', 'Patient'),
        ('high', 'high', 'Snappy'),
    ],
)
def test_turn_eagerness_is_a_slider_beside_listening_sounds(saved, selected, label):
    config = {'REALTIME_AI_PROVIDER': 'gpt-live'}
    if saved is not None:
        config['TURN_EAGERNESS'] = saved
    html = render(config)
    start = html.index('id="TURN_EAGERNESS"')
    block = html[start : html.index('</select>', start)]
    values = re.findall(r'<option value="([^"]*)"( selected)?', block)
    assert [value for value, _ in values] == ['low', 'medium', 'high']
    assert [value for value, mark in values if mark] == [selected]
    assert 'class="hidden"' in block
    assert re.search(rf'id="TURN_EAGERNESS-label"[^>]*>{label}<', html)
    # The two sliders share a row, after the toggles.
    assert (
        html.index('id="LIVE_IGNORE_BACKGROUND"')
        < html.index('id="TURN_EAGERNESS"')
        < html.index('id="LIVE_BACKCHANNELS"')
    )


@pytest.mark.parametrize(
    'config, hidden',
    [({}, False), ({'SHOW_SUPPORT': 'true'}, False), ({'SHOW_SUPPORT': 'false'}, True)],
)
def test_support_section_is_hidden_before_any_script_runs(config, hidden):
    tag = re.search(r'<div id="support-section"[^>]*>', render(config, 'software'))
    assert ('display:none' in tag.group()) == hidden
