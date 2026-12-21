"""Tracker blocker: which images are pixels, the links it cleans in the shown HTML, the
admin's own tracking domains, and what the reader is told."""
import types

import pytest
from conftest import hook, load_plugin, registered

tb = load_plugin("tracker-blocker")


@pytest.mark.parametrize("img", [
    '<img src="https://cdn.example/a.png" style="max-width: 2px">',
    '<img src="https://cdn.example/a.png" style="opacity:0">',
    '<img src="https://cdn.example/a.png" height="0px">',
    '<img src="//cdn.example/a.png" width="1">',
])
def test_tiny_or_hidden_images_are_pixels(img):
    assert tb.find_trackers(img) == [(img, "cdn.example")]


def test_a_known_service_with_an_open_path():
    img = '<img src="https://u1.sendgrid.net/wf/open?upn=abc" width="600">'
    assert tb.find_trackers(img) == [(img, "SendGrid")]


def test_an_unknown_host_needs_an_open_path_and_a_long_id():
    pixel = '<img src="https://news.example/pixel/AbCdEfGhIjKlMnOpQrStUvWx12" width="600">'
    assert tb.find_trackers(pixel) == [(pixel, "news.example")]
    assert tb.find_trackers('<img src="https://news.example/pixel/short" width="600">') == []
    assert tb.find_trackers('<img src="https://news.example/photos/AbCdEfGhIjKlMnOpQrStUvWx12.jpg" width="600">') == []


def test_a_broken_address():
    img = '<img src="http://[::1/x.gif" width="1">'
    assert tb.find_trackers(img) == [(img, "unknown")]
    assert tb.clean_url("https://[::1/?utm_source=x") == "https://[::1/?utm_source=x"


TRACKED = ('<p>Hi</p><img src="https://open.mail.example/o/123" width="1" height="1">'
           '<a href="https://shop.example/sale?utm_source=news&amp;id=7">Sale</a>'
           "<a href='https://shop.example/?fbclid=x'>Home</a>")


@pytest.fixture
def plugin():
    settings = {}
    m, api = registered("tracker-blocker", tb, settings)
    return types.SimpleNamespace(settings=settings, api=api, transform=hook(m, "transform_html"), view=hook(m, "message_view"))


def test_shown_html_loses_pixels_and_tracking_parameters(plugin):
    assert plugin.transform(TRACKED, None, {}, {}) == (
        '<p>Hi</p><a href="https://shop.example/sale?id=7">Sale</a>'
        "<a href='https://shop.example/'>Home</a>")


def test_links_stay_when_cleaning_is_off(plugin):
    plugin.settings["clean_links"] = False
    assert plugin.transform(TRACKED, None, {}, {}) == TRACKED.replace(
        '<img src="https://open.mail.example/o/123" width="1" height="1">', "")


def test_the_admins_own_tracking_domains(plugin):
    img = '<img src="https://news.track.example/open/abc" width="600">'
    assert plugin.view(None, {"html": img}, {}) == {"count": 0, "who": []}
    rules = plugin.api.exports["rules"]()
    plugin.settings["extra_domains"] = ["@Track.Example"]
    assert plugin.view(None, {"html": img}, {}) == {"count": 1, "who": ["track.example"]}
    assert plugin.api.exports["report"](img) == {"pixels": [{"host": "news.track.example", "company": "track.example"}], "links": 0}
    assert plugin.api.exports["rules"]() != rules                   # tracker-stats then offers to check old mail again


def test_the_reader_hears_who_tracks(plugin):
    html = TRACKED + '<img src="https://x.list-manage.com/track/open.php?u=1" width="1">'
    assert plugin.view(None, {"html": html}, {}) == {"count": 2, "who": ["Mailchimp", "open.mail.example"]}
    assert plugin.view(None, {}, {}) == {"count": 0, "who": []}
