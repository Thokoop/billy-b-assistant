"""Hostname rendering must use the device, not the browser URL."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from conftest import definitions
from jinja2 import Environment, FileSystemLoader, select_autoescape


def test_context_uses_os_hostname(monkeypatch):
    from billy_runtime import theme

    monkeypatch.setattr(theme, 'load', lambda: dict(theme.DEFAULTS))
    monkeypatch.setattr(theme, 'background', lambda: None)
    monkeypatch.setattr(theme, 'palette_css', lambda: None)
    system = SimpleNamespace(
        uname=Mock(return_value=SimpleNamespace(nodename='billy-kitchen'))
    )
    context = definitions(
        'application/webconfig/app/__init__.py', ['header_context'], {'os': system}
    )
    assert context.header_context() == {
        'device_hostname': 'billy-kitchen',
        'device_name': 'Billy-kitchen',
        'product_name': 'Billy Bassistant',
        'persona_icon': 'set_meal',
        'page_background': None,
        'page_palette': None,
    }


@pytest.mark.parametrize('background', [None, ['#4c0519'] * 6])
def test_page_background_sets_the_gradient_colours(background):
    templates = Path(__file__).parents[2] / 'application/webconfig/templates'
    env = Environment(
        loader=FileSystemLoader(templates), autoescape=select_autoescape()
    )
    env.globals['url_for'] = lambda *args, **kwargs: '/'
    html = env.get_template('base.html').render(page_background=background)
    body = html[html.index('<body') : html.index('>', html.index('<body'))]
    if background is None:
        assert 'style=' not in body  # the stylesheet's ocean
    else:
        assert 'style="' + '--page-bg-1: #4c0519;' in body
        assert '--page-bg-6: #4c0519;' in body


@pytest.mark.parametrize(
    'palette',
    [None, ':root { --color-emerald-500: #c99a3e; --ui-emerald-500: #c99a3e; }'],
)
def test_page_palette_follows_the_stylesheet(palette):
    templates = Path(__file__).parents[2] / 'application/webconfig/templates'
    env = Environment(
        loader=FileSystemLoader(templates), autoescape=select_autoescape()
    )
    env.globals['url_for'] = lambda *args, **kwargs: '/'
    html = env.get_template('base.html').render(page_palette=palette)
    head = html[: html.index('</head>')]
    if palette is None:
        assert '<style>' not in head
    else:
        # After Billy's stylesheet, so its custom properties win.
        assert head.index('styles.css') < head.index('<style>' + palette + '</style>')


@pytest.mark.parametrize(
    'hostname,expected',
    [
        ('billy', 'Billy'),
        ('billy-kitchen', 'Billy-kitchen'),
        ('bILLY', 'BILLY'),
        ('', 'Billy'),
        ('<fish>', '&lt;fish&gt;'),
    ],
)
def test_header_name_capitalizes_first_letter_and_escapes(hostname, expected):
    templates = Path(__file__).parents[2] / 'application/webconfig/templates'
    env = Environment(
        loader=FileSystemLoader(templates), autoescape=select_autoescape()
    )
    html = env.get_template('components/header.html').render(device_hostname=hostname)
    assert f'title="{expected}">{expected}</span>' in html
    assert f'aria-label="{expected} home"' in html
    assert f'data-device-name="{expected}"' in html
    assert f'<span class="live-caption-speaker">{expected}</span>' in html
    assert (
        html.index('billy-brand-name')
        < html.index('id="header-bluetooth"')
        < html.index('billy-state-line')
    )
