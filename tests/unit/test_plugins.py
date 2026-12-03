"""Pure functions of the built-in plugins."""
from conftest import load_plugin

tracker = load_plugin("tracker-blocker")
trust = load_plugin("sender-trust")


def test_tracker_finds_pixels():
    html = ('<img src="https://shop.list-manage.com/track/open.php?u=1" width="1" height="1">'
            '<img src="https://cdn.example/x.png" style="display:none">'
            '<img src="https://picsum.photos/480/200" width="480" height="200">')
    found = tracker.find_trackers(html)
    assert len(found) == 2
    assert any("Mailchimp" in who for _, who in found)


def test_tracker_keeps_inline_and_data_images():
    assert tracker.find_trackers('<img src="cid:logo" width="1" height="1"><img src="data:image/png;base64,AA" width="1">') == []


def test_clean_url_drops_tracking_params_only():
    assert tracker.clean_url("https://a.example/p?utm_source=x&id=7&fbclid=y") == "https://a.example/p?id=7"
    assert tracker.clean_url("https://a.example/p") == "https://a.example/p"


def test_auth_score_and_levels():
    assert trust.auth_score({"spf": "pass", "dkim": "pass", "dmarc": "pass"}) == 100
    assert trust.auth_score({"spf": "softfail", "dkim": "none", "dmarc": "fail"}) == 10
    assert trust.auth_score({}) is None
    assert [trust.level(s) for s in (100, 80, 60, 40, 10, None)] == ["a", "b", "c", "d", "e", "none"]
