"""Header parsing and conversation keys (app/fukumail/mail/parse.py)."""
import threading

import pytest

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


def _nested(depth):
    """Parts inside parts, `depth` levels deep, with "hi" at the bottom."""
    body = ""
    for i in range(depth):
        body += f'Content-Type: multipart/mixed; boundary="b{i}"\r\n\r\n--b{i}\r\n'
    body += "Content-Type: text/plain\r\n\r\nhi\r\n"
    for i in reversed(range(depth)):
        body += f"--b{i}--\r\n"
    return ("From: Mallory <m@example.com>\r\nSubject: nest\r\nMIME-Version: 1.0\r\n" + body).encode()


def test_nesting_up_to_the_limit_reads_as_usual():
    raw = _nested(parse.MAX_DEPTH)
    assert parse.parse_message(raw)["text"].strip() == "hi"
    assert parse.get_part(raw, 0) is not None


@pytest.mark.parametrize("depth", [parse.MAX_DEPTH + 1, 20000])
def test_deeper_nesting_shows_the_headers_and_a_notice(depth):
    """A hostile message nested thousands of levels deep used to raise RecursionError:
    a 500 when opened, and the local index stuck on it. It is checked in a thread, as
    the app runs it, where the stack is shallower than the main one."""
    out = {}

    def work():
        out["parsed"] = parse.parse_message(_nested(depth))
        out["part"] = parse.get_part(_nested(depth), 0)
    t = threading.Thread(target=work)
    t.start()
    t.join()
    parsed = out["parsed"]
    assert parsed["text"] == parse.TOO_DEEP and parsed["html"] is None and parsed["attachments"] == []
    assert parsed["subject"] == "nest" and parsed["from"]["email"] == "m@example.com"
    assert out["part"] is None


def test_a_parameter_with_a_star_and_no_value_still_opens():
    """`filename*` with nothing after it made Python's header parser raise IndexError (still
    so in 3.15): opening, replying to or forwarding such a message was a 500. The parameter
    is dropped and the others are kept."""
    raw = (b'From: Mallory <m@example.com>\r\nSubject: star\r\nMIME-Version: 1.0\r\n'
           b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n'
           b'--b\r\nContent-Type: text/plain; charset*; format=flowed\r\n\r\nhello\r\n'
           b'--b\r\nContent-Type: application/pdf; name*\r\nContent-Disposition: attachment; filename*; size=3\r\n\r\nPDF\r\n'
           b'--b--\r\n')
    parsed = parse.parse_message(raw)
    assert parsed["text"].strip() == "hello" and parsed["subject"] == "star"
    assert [(a["content_type"], a["size"]) for a in parsed["attachments"]] == [("application/pdf", 3)]
    assert parse.get_part(raw, parsed["attachments"][0]["part"])["data"] == b"PDF"
