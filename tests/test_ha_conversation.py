"""Which Home Assistant assistant gets Billy's smart-home commands."""

import pytest
from conftest import definitions


ha = definitions(
    'application/core/ha.py',
    ['conversation_requests', 'handled'],
    {'HOME_ASSISTANT_AGENT': 'conversation.home_assistant'},
)

LLM = 'conversation.openai'
LOCAL = 'conversation.home_assistant'


def agents(configured, pipeline):
    requests = ha.conversation_requests(
        'Set Bureau Thom to purple', 'en', configured, pipeline
    )
    for request in requests:
        assert request['text'] == 'Set Bureau Thom to purple'
        assert request['language'] == 'en'
    return [request.get('agent_id') for request in requests]


def test_preferring_local_commands_tries_the_built_in_agent_first():
    pipeline = {'conversation_engine': LLM, 'prefer_local_intents': True}
    assert agents('', pipeline) == [LOCAL, LLM]
    assert agents('auto', pipeline) == [LOCAL, LLM]


@pytest.mark.parametrize(
    'pipeline',
    [
        {'conversation_engine': LLM, 'prefer_local_intents': False},
        {'conversation_engine': LLM},  # Home Assistant before the setting existed
    ],
)
def test_without_the_preference_the_preferred_agent_answers_alone(pipeline):
    assert agents('', pipeline) == [LLM]


def test_the_built_in_agent_is_not_asked_twice():
    assert agents('', {'conversation_engine': LOCAL, 'prefer_local_intents': True}) == [
        LOCAL
    ]


def test_a_chosen_assistant_is_used_as_it_is():
    pipeline = {'conversation_engine': LLM, 'prefer_local_intents': True}
    assert agents('conversation.claude', pipeline) == ['conversation.claude']


def test_an_unreadable_pipeline_leaves_the_choice_to_home_assistant():
    assert agents('', {}) == [None]


def test_only_a_non_error_response_counts_as_handled():
    assert ha.handled({'response_type': 'action_done', 'speech': {}})
    assert ha.handled({'response_type': 'query_answer'})
    assert not ha.handled({
        'response_type': 'error',
        'data': {'code': 'no_intent_match'},
    })
    assert not ha.handled('')
    assert not ha.handled(None)
