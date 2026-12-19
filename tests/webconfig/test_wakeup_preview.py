"""Wake-up sound previews: the fish plays them itself, other devices in the browser.

A phone's speaker is its handset, so a preview played there is only heard with
the handset already lifted. On such devices the web page plays the clip.
"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from conftest import definitions
from flask import Blueprint, Flask, jsonify, request, send_file


@pytest.fixture
def http(monkeypatch, tmp_path):
    monkeypatch.setitem(
        sys.modules,
        'core.persona_manager',
        SimpleNamespace(persona_manager=Mock(current_persona='zora')),
    )
    for folder in ('personas/zora/wakeup', 'sounds/wake-up/custom'):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / 'personas/zora/wakeup/1.wav').write_bytes(b'RIFFzora')
    (tmp_path / 'sounds/wake-up/custom/2.wav').write_bytes(b'RIFFcustom')
    (tmp_path / 'secret.wav').write_bytes(b'RIFFsecret')
    bp = Blueprint('audio', __name__)
    definitions(
        'application/webconfig/app/routes/audio.py',
        ['_wakeup_clip_path', 'wakeup_clip_audio'],
        {
            'bp': bp,
            'os': os,
            'jsonify': jsonify,
            'request': request,
            'send_file': send_file,
            'PROJECT_ROOT': str(tmp_path),
        },
    )
    app = Flask(__name__)
    app.register_blueprint(bp)
    return app.test_client()


def test_the_browser_gets_the_personas_clip(http):
    response = http.get('/wakeup/audio?index=1&persona=zora')
    assert response.status_code == 200
    assert response.mimetype == 'audio/wav'
    assert response.data == b'RIFFzora'


def test_without_a_persona_the_current_one_is_used(http):
    assert http.get('/wakeup/audio?index=1').data == b'RIFFzora'


def test_a_persona_without_the_clip_falls_back_to_the_custom_clips(http):
    assert http.get('/wakeup/audio?index=2&persona=zora').data == b'RIFFcustom'


@pytest.mark.parametrize(
    'query',
    [
        'index=3&persona=zora',
        'index=0&persona=zora',
        'index=x&persona=zora',
        'index=1&persona=..',
        'index=1&persona=../personas/zora',
    ],
)
def test_missing_invalid_or_outside_clips_are_refused(http, query):
    assert http.get(f'/wakeup/audio?{query}').status_code in {400, 404}


def test_only_the_fish_previews_wake_up_sounds_itself():
    template = Path(
        'application/webconfig/templates/components/persona-form.html'
    ).read_text()
    assert (
        'data-preview="{{ \'device\' if config.get(\'IS_FISH\', True) else \'browser\' }}"'
        in template
    )
    source = Path('application/webconfig/app/routes/system.py').read_text()
    assert '"IS_FISH": getattr(core_config, "BILLY_DEVICE", "fish") == "fish"' in source
    script = Path('application/webconfig/static/js/wakeup-clips.js').read_text()
    assert 'wakeupSoundList.dataset.preview === "browser"' in script
    assert '/wakeup/audio?' in script


def test_mouth_articulation_is_hidden_without_motors():
    """The phone hides "motors": it has no mouth to articulate."""
    persona = Path('application/webconfig/templates/components/persona-form.html')
    assert (
        '<!-- Mouth Articulation Slider (hidden without motors; still in\n'
        '                             the form, so a saved value is kept) -->\n'
        '                        <div {% if "motors" in device_hidden %}hidden{% endif %}>'
    ) in persona.read_text()
