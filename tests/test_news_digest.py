"""Headline requests without a search term still reach the default source."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from conftest import definitions


RSS = """<?xml version="1.0"?><rss><channel>
<item><title>Tankers hit mines</title><link>https://example.test/a</link></item>
<item><title>Astronaut launched</title><link>https://example.test/b</link></item>
</channel></rss>"""

GOOGLE = 'https://news.google.com/rss/search?q={{query}}&hl=en-US&gl=US&ceid=US:en'


@pytest.fixture
def news(isolated, monkeypatch):
    isolated.config.NEWS_REQUEST_TIMEOUT_SECONDS = 1
    monkeypatch.setitem(
        sys.modules,
        'isolated_core.news_manager',
        SimpleNamespace(
            load_news_sources=lambda: [
                {'name': 'Google News', 'url': GOOGLE, 'topics': ['general']}
            ]
        ),
    )
    get = Mock(return_value=SimpleNamespace(text=RSS, raise_for_status=lambda: None))
    monkeypatch.setitem(sys.modules, 'requests', SimpleNamespace(get=get))
    return isolated.load('news_digest'), get


def test_general_headlines_use_google_news_top_stories(news):
    module, get = news
    result = module.get_news_digest({
        'category': 'headlines',
        'subject': 'general',
        'max_items': 5,
    })
    assert result['ok'] is True
    assert [item['title'] for item in result['items']] == [
        'Tankers hit mines',
        'Astronaut launched',
    ]
    assert get.call_args.args[0] == (
        'https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en'
    )


def test_a_search_term_still_searches(news):
    module, get = news
    module.get_news_digest({'category': 'headlines', 'query': 'astronaut'})
    assert get.call_args.args[0].startswith(
        'https://news.google.com/rss/search?q=astronaut&'
    )


@pytest.mark.parametrize(
    ('url', 'expected'),
    [
        (GOOGLE, 'https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en'),
        (
            'https://news.google.com/rss/search?hl=nl&q={{query}}&gl=NL',
            'https://news.google.com/rss?hl=nl&gl=NL',
        ),
        ('https://example.test/search?q={{query}}', ''),  # nothing to fall back to
        ('https://example.test/feed.xml', 'https://example.test/feed.xml'),
    ],
)
def test_search_feeds_without_a_query(url, expected):
    from urllib.parse import quote_plus, urlparse

    module = definitions(
        'application/core/news_digest.py',
        ['_resolve_source_fetch_url', '_google_news_top_stories_url'],
        {'quote_plus': quote_plus, 'urlparse': urlparse},
    )
    assert module._resolve_source_fetch_url({'url': url}, '') == expected


def test_a_topic_no_source_covers_is_reported_not_filled_with_another_feed(
    isolated, monkeypatch
):
    releases = {
        'name': 'Billy Project Releases',
        'url': 'https://example.test/releases.atom',
        'topics': ['billy', 'release'],
    }
    general = {'name': 'Local paper', 'url': 'https://example.test/rss', 'topics': []}
    sources = [releases]
    monkeypatch.setitem(
        sys.modules,
        'isolated_core.news_manager',
        SimpleNamespace(load_news_sources=lambda: list(sources)),
    )
    get = Mock(return_value=SimpleNamespace(text=RSS, raise_for_status=lambda: None))
    monkeypatch.setitem(sys.modules, 'requests', SimpleNamespace(get=get))
    isolated.config.NEWS_REQUEST_TIMEOUT_SECONDS = 1
    module = isolated.load('news_digest')

    result = module.get_news_digest({
        'category': 'headlines',
        'subject': 'general news',
    })
    assert result['ok'] is False
    assert result['error'] == 'No news source for this topic'
    get.assert_not_called()
    # Asked without a topic, or for the source's own topic, it is still used.
    assert module.get_news_digest({'category': 'headlines'})['ok'] is True
    assert (
        module.get_news_digest({'category': 'headlines', 'subject': 'billy release'})[
            'ok'
        ]
        is True
    )
    # A source without topics counts as general news.
    sources.append(general)
    get.reset_mock()
    assert (
        module.get_news_digest({'category': 'headlines', 'subject': 'general news'})[
            'ok'
        ]
        is True
    )
    assert get.call_args.args[0] == 'https://example.test/rss'
