"""Formatted mail from the composer: the HTML is cleaned before it is sent or saved, a
plain-text part always goes with it, and a quoted message can't bring styles or images."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from fukumail import mcp, service
from fukumail.mail import parse, smtp

ACC = SimpleNamespace(id=1, email="me@example.com", display_name="Me")


def test_composer_html_keeps_simple_formatting_only():
    dirty = ('<div style="color:#eee;background:#111" class="x" id="y" onclick="go()">Hi <b>there</b> <i>you</i>'
             '<img src="https://tracker.example/p.gif"><a href="javascript:alert(1)">bad</a>'
             '<a href="https://ok.example/" target="_blank">good</a><a href="mailto:a@b.example">mail</a>'
             '<style>body{display:none}</style><script>alert(1)</script>'
             '<ul><li>one</li></ul><blockquote>quoted</blockquote><table><tr><td colspan="2">cell</td></tr></table></div>')
    clean = parse.sanitize_compose(dirty)
    for gone in ("style", "class=", "id=", "onclick", "<img", "javascript", "display:none", "alert", "target="):
        assert gone not in clean
    for kept in ("<b>there</b>", "<i>you</i>", '<a href="https://ok.example/">good</a>', 'href="mailto:a@b.example"',
                 "<ul><li>one</li></ul>", "<blockquote>quoted</blockquote>", '<td colspan="2">cell</td>'):
        assert kept in clean


def test_outgoing_html_is_a_small_document_with_marked_quotes():
    out = parse.outgoing_html("<div>Hi</div><blockquote>old</blockquote>")
    assert out.startswith("<!DOCTYPE html>") and "<body>" in out
    assert '<blockquote style="margin:0 0 0 .8ex;border-left:2px solid #ccc;padding-left:1ex">old</blockquote>' in out
    assert "color" not in out.replace("#ccc", "")                  # no theme colours go out


def test_with_html_adds_text_and_drops_empty_html():
    p = service._with_html({"html": "<div>Hi <b>Ada</b></div><ul><li>one</li></ul>", "text": ""})
    assert p["html"].startswith("<!DOCTYPE html>")
    assert "Hi Ada" in p["text"] and "one" in p["text"]             # made from the HTML when none was sent
    assert service._with_html({"html": "<b>x</b>", "text": "mine"})["text"] == "mine"
    for nothing in (None, "", "<script>alert(1)</script>", "<img src=x>"):
        assert service._with_html({"html": nothing, "text": "t"})["html"] is None
    with pytest.raises(HTTPException):
        service._with_html({"html": ["not", "text"]})


def test_formatted_message_has_both_parts():
    payload = service._with_html({"to": ["ada@example.org"], "subject": "Hi", "text": "Hi **Ada**",
                                  "html": "<div>Hi <b>Ada</b></div>"})
    msg = smtp.build(ACC, "Me", payload)
    assert msg.get_content_type() == "multipart/alternative"
    kinds = [p.get_content_type() for p in msg.iter_parts()]
    assert kinds == ["text/plain", "text/html"]
    assert "Hi <b>Ada</b>" in msg.get_body(("html",)).get_content()
    plain = smtp.build(ACC, "Me", service._with_html({"to": ["ada@example.org"], "text": "just text"}))
    assert plain.get_content_type() == "text/plain"                 # no formatting: plain text only


def test_send_and_drafts_clean_the_html(monkeypatch):
    built = []

    def build(acc, sender, payload, files=()):
        built.append(payload)
        raise RuntimeError("stop here")
    monkeypatch.setattr(service, "_backend", lambda user, acc: (ACC, None))
    monkeypatch.setattr(service, "identity", lambda *a: {"name": "Me", "email": ACC.email})
    monkeypatch.setattr(service.smtp, "build", build)
    user = SimpleNamespace(id=1, can_send=True)
    for fn in (service.send, service.save_draft):
        with pytest.raises(RuntimeError):
            fn(user, {"account": 1, "to": ["a@b.example"], "html": '<p onclick="x">Hi<img src="https://t.example/x"></p>'})
    assert len(built) == 2
    for payload in built:
        assert "onclick" not in payload["html"] and "<img" not in payload["html"] and "<p>Hi</p>" in payload["html"]
        assert payload["text"] == "Hi"


def test_mcp_passes_html_through(monkeypatch):
    payload = mcp._compose_payload(SimpleNamespace(id=1), {"account": 1, "body": "Hi", "html": "<b>Hi</b>"})
    assert payload["html"] == "<b>Hi</b>" and payload["text"] == "Hi"
    assert mcp._compose_payload(SimpleNamespace(id=1), {"account": 1, "body": "Hi"})["html"] is None
    schema = mcp.TOOLS["send_message"][2]["properties"]
    assert "html" in schema and "html" in mcp.TOOLS["create_draft"][2]["properties"]


def test_quoting_a_message_drops_styles_and_images(monkeypatch):
    raw = (b"From: Ada <ada@example.org>\r\nTo: me@example.com\r\nSubject: News\r\nMIME-Version: 1.0\r\n"
           b"Content-Type: text/html; charset=utf-8\r\n\r\n"
           b'<html><head><style>body{background:red}</style></head><body><div style="color:white">'
           b'<h1>Big news</h1><p>Read <a href="https://news.example/a">this</a></p>'
           b'<img src="https://tracker.example/open.gif"></div></body></html>')
    monkeypatch.setattr(service, "_backend", lambda user, acc: (ACC, None))
    monkeypatch.setattr(service, "_raw", lambda acc, be, folder, uid: (raw, ()))
    html = service.message_for_compose(SimpleNamespace(id=1), 1, "INBOX", 7)["html"]
    assert "<h1>Big news</h1>" in html and '<a href="https://news.example/a">this</a>' in html
    for gone in ("style", "background", "color", "<img", "tracker"):
        assert gone not in html
    monkeypatch.setattr(service, "_raw", lambda acc, be, folder, uid: (b"Subject: x\r\n\r\njust text", ()))
    assert service.message_for_compose(SimpleNamespace(id=1), 1, "INBOX", 7)["html"] == ""
