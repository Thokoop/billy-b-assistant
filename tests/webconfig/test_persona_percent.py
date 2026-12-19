"""A "%" in a persona's texts can be saved, uploaded and read back.

Persona files are read with configparser's default interpolation (also by older
releases), so a "%" is stored as "%%". Before, saving a persona with "50%" in
its instructions failed with a server error.
"""

import configparser
import io
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from conftest import definitions
from flask import Blueprint, Flask, jsonify, request


HELPERS = definitions(
    'application/core/persona_manager.py',
    ['ini_value', 'readable_persona_ini'],
    {'configparser': configparser, 'io': io},
)


def read(path):
    """The persona file as Billy's readers see it (default interpolation)."""
    config = configparser.ConfigParser()
    config.read(path)
    return {section: dict(config.items(section)) for section in config.sections()}


@pytest.fixture
def http(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'personas').mkdir()  # PersonaManager makes it at start
    monkeypatch.setitem(
        sys.modules,
        'core.persona_manager',
        SimpleNamespace(
            ini_value=HELPERS.ini_value,
            readable_persona_ini=HELPERS.readable_persona_ini,
            persona_manager=Mock(current_persona='default'),
        ),
    )
    bp = Blueprint('persona', __name__)
    namespace = {
        'bp': bp,
        'configparser': configparser,
        'jsonify': jsonify,
        'request': request,
        'logger': Mock(),
        'PERSONA_PATH': str(tmp_path / 'persona.ini'),
        'MOOD_PRESETS': {'calm', 'sleepy'},
    }
    definitions(
        'application/webconfig/app/routes/persona.py',
        [
            '_normalize_wakeup_moods',
            'save_persona',
            'save_single_wakeup_phrase',
            'import_persona',
        ],
        namespace,
    )
    app = Flask(__name__)
    app.register_blueprint(bp)
    return app.test_client()


def test_a_persona_with_percent_signs_is_saved_and_read_back(http, tmp_path):
    response = http.post(
        '/persona',
        json={
            'persona_name': 'sale',
            'PERSONALITY': {'humor': 50},
            'BACKSTORY': {'origin': '100% Dutch'},
            'META': {
                'name': 'Fifty % Fred',
                'description': 'Half off',
                'instructions': 'Say "50% off" and never %(name)s.\n\nTwo lines.',
                'voice': 'ballad',
            },
            'WAKEUP': {'1': {'text': 'Only 10% awake', 'moods': ['sleepy']}},
        },
    )
    assert response.status_code == 200
    persona = read(tmp_path / 'personas' / 'sale' / 'persona.ini')
    assert persona['META']['name'] == 'Fifty % Fred'
    assert persona['META']['instructions'] == (
        'Say "50% off" and never %(name)s.\n\nTwo lines.'
    )
    assert persona['BACKSTORY'] == {'origin': '100% Dutch'}
    assert persona['WAKEUP'] == {'1': 'Only 10% awake'}
    assert persona['WAKEUP_MOODS'] == {'1': 'sleepy'}

    # Saving one wake-up phrase keeps the others readable.
    response = http.post(
        '/persona/wakeup', json={'index': 2, 'phrase': '99% sure', 'persona': 'sale'}
    )
    assert response.status_code == 200
    persona = read(tmp_path / 'personas' / 'sale' / 'persona.ini')
    assert persona['WAKEUP'] == {'1': 'Only 10% awake', '2': '99% sure'}
    assert persona['META']['name'] == 'Fifty % Fred'


def test_an_upload_written_by_billy_is_kept_as_it_is(http, tmp_path):
    written = (
        '[PERSONALITY]\nhumor = 50\n\n[META]\nname = Zoë 100%% Test\n'
        'instructions = Line one with 50%% off.\n\t\n\tLine three\n\n'
    )
    response = http.post('/persona/import', json={'ini': written})
    assert response.status_code == 200
    assert (tmp_path / 'persona.ini').read_text() == written
    meta = read(tmp_path / 'persona.ini')['META']
    assert meta['name'] == 'Zoë 100% Test'
    assert meta['instructions'] == 'Line one with 50% off.\n\nLine three'


def test_an_upload_written_by_hand_with_single_percent_signs_becomes_readable(
    http, tmp_path
):
    by_hand = (
        '[PERSONALITY]\nhumor = 50\n\n[META]\nname = Fred\ninstructions = 50% off\n'
    )
    response = http.post('/persona/import', json={'ini': by_hand})
    assert response.status_code == 200
    persona = read(tmp_path / 'persona.ini')
    assert persona['META'] == {'name': 'Fred', 'instructions': '50% off'}
    assert persona['PERSONALITY'] == {'humor': '50'}


def test_an_upload_that_is_no_ini_file_is_refused_and_nothing_is_written(
    http, tmp_path
):
    response = http.post(
        '/persona/import', json={'ini': '[PERSONALITY]\nhumor = 1\n[PERSONALITY]\n'}
    )
    assert response.status_code == 400
    assert not (tmp_path / 'persona.ini').exists()
