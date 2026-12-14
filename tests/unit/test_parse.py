"""Header parsing and conversation keys (app/fukumail/mail/parse.py)."""
from fukumail.mail import parse


def test_thread_key_prefers_references_root():
    assert parse.thread_key("<c@x>", "<b@x>", "<a@x> <b@x>") == "<a@x>"


def test_thread_key_falls_back():
    assert parse.thread_key("<c@x>", "<b@x>", None) == "<b@x>"
    assert parse.thread_key("<c@x>") == "<c@x>"
    assert parse.thread_key(None) == ""


def test_parse_message_headers_and_text():
    raw = (b"From: Ada <ada@example.org>\r\nTo: me@example.com\r\nSubject: =?utf-8?q?caf=C3=A9?=\r\n"
           b"Message-ID: <1@x>\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nHello\r\n")
    p = parse.parse_message(raw)
    assert "Hello" in p["text"]
    assert ("Subject", "café") in [tuple(h) for h in p["headers"]]


def test_sanitize_strips_scripts():
    out = parse.sanitize_html('<p onclick="x()">hi</p><script>alert(1)</script>')
    assert "script" not in out and "onclick" not in out and "hi" in out


def test_cid_rewritten_in_tags_only():
    url = lambda cid: f"/att/{cid}"   # noqa: E731
    html = ('<p>Ref cid:abc and <img src="cid:abc" alt="x"></p>'
            '<table background="cid:bg"><tr><td style="background:url(cid:bg)">x</td></tr></table>')
    out = parse.sanitize_html(html, url)
    assert "Ref cid:abc and" in out
    assert 'src="/att/abc"' in out
    assert 'background="/att/bg"' in out
    assert "url(/att/bg)" in out
