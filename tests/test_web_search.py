"""The web search asks OpenAI for a quick answer: low reasoning effort."""

import sys
from types import ModuleType, SimpleNamespace

import pytest


@pytest.fixture
def search(isolated, monkeypatch):
    calls = []

    class Responses:
        def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(output_text='Two tankers hit mines.', output=[])

    class OpenAI:
        def __init__(self, api_key):
            self.responses = Responses()

    openai = ModuleType('openai')
    openai.OpenAI = OpenAI
    monkeypatch.setitem(sys.modules, 'openai', openai)
    config = isolated.config
    config.OPENAI_API_KEY = 'synthetic'
    config.WEB_SEARCH_CONTEXT_SIZE = 'low'
    config.WEB_SEARCH_MODEL = 'gpt-6-luna'
    config.WEB_SEARCH_TIMEOUT_SECONDS = 20

    def load(effort):
        config.WEB_SEARCH_REASONING_EFFORT = effort
        return isolated.load('web_search')

    return load, calls


def test_search_uses_the_configured_reasoning_effort(search):
    load, calls = search
    result = load('low').web_search({'query': 'news today'})
    assert result['ok'] is True
    assert calls[-1]['reasoning'] == {'effort': 'low'}
    assert calls[-1]['model'] == 'gpt-6-luna'


def test_empty_effort_leaves_the_models_default(search):
    load, calls = search
    load('').web_search({'query': 'news today'})
    assert 'reasoning' not in calls[-1]
