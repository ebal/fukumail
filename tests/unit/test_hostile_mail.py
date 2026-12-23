"""Mail made (or broken) to cause trouble: it must not stop its folder, freeze the server,
show a false sender or hide the phishing warnings."""
import json
import time

import pytest
from conftest import load_plugin
from test_sync import FakeConn, FakeServer, backend  # noqa: F401 - backend is a fixture

from fukumail import db
from fukumail.mail import cache, imap, parse

tracker = load_plugin("tracker-blocker")
phishing = load_plugin("phishing-check")


class OddConn(FakeConn):
    """Answers with these header lines for message 3."""

    odd = b""

    def uid(self, cmd, *args):
        typ, out = super().uid(cmd, *args)
        if cmd == "FETCH" and "HEADER" in args[1]:
            out = [(x[0], self.odd) if isinstance(x, tuple) and b"UID 3 " in x[0] else x for x in out]
        return typ, out


def sync_with(backend, odd):  # noqa: F811
    srv = FakeServer()
    for _ in range(5):
        srv.add()
    be = backend(srv)
    be.slot.conn = OddConn(srv)
    be.slot.conn.odd = odd
    return be, be.sync_folder("INBOX")


# --- one odd message, one folder ----------------------------------------------------

@pytest.mark.parametrize("odd", [
    b"From: a@example.org\r\nSubject: hi\r\nMessage-ID: <caf\xe9@x>\r\n\r\n",
    b'From: a@example.org\r\nSubject: hi\r\nContent-Type: text/plain; name="caf\xe9"\r\n\r\n',
    b"From: a@example.org\r\nSubject: =?utf-7?q?+2AA-?=\r\n\r\n",
    b"From: =?utf-7?q?+2AA-?= <a@example.org>\r\nTo: =?utf-7?q?+2AA-?= <b@example.org>\r\n\r\n",
], ids=["raw byte in Message-ID", "raw byte in Content-Type", "surrogate in Subject", "surrogate in names"])
def test_an_odd_message_does_not_stop_its_folder(backend, odd):  # noqa: F811
    be, res = sync_with(backend, odd)
    assert res["new"] == 5 and res["complete"]
    assert cache.count(1, "INBOX") == 5
    assert cache.get(1, "INBOX", [3])[3]["from_addr"] == "a@example.org"
    assert be.list("INBOX")["total"] == 5


def test_headers_that_cannot_be_read_get_a_placeholder(backend, monkeypatch):  # noqa: F811
    real = imap.summary_from_headers

    def fails(raw):
        if b"boom" in raw:
            raise RuntimeError("boom")
        return real(raw)
    monkeypatch.setattr(imap, "summary_from_headers", fails)
    _, res = sync_with(backend, b"Subject: boom\r\n\r\n")
    assert res["complete"] and cache.count(1, "INBOX") == 5
    assert "can't be read" in cache.get(1, "INBOX", [3])[3]["subject"]


def test_opened_message_has_no_lone_surrogates():
    raw = (b"From: a@example.org\r\nSubject: =?utf-7?q?+2AA-?=\r\nX-Odd: =?utf-7?q?+2AA-?=\r\n"
           b"Content-Type: text/html; charset=utf-7\r\n\r\n<p>+2AA-</p>\r\n")
    parsed = parse.parse_message(raw)
    json.dumps(parsed, ensure_ascii=False).encode()
    assert parsed["from"]["email"] == "a@example.org" and parsed["subject"]


# --- the sender ---------------------------------------------------------------------

@pytest.mark.parametrize(("header", "name", "email"), [
    ("=?utf-8?q?M=C3=BCller=2C_Hans?= <hans@example.org>", "Müller, Hans", "hans@example.org"),
    ("=?utf-8?b?TcO8bGxlciwgSGFucw==?= <hans@example.org>", "Müller, Hans", "hans@example.org"),
    ("=?utf-8?q?ceo=40bank=2Ecom=2C_CEO?= <evil@example.org>", "ceo@bank.com, CEO", "evil@example.org"),
    ("=?utf-8?q?ceo@bank.com,_CEO?= <evil@example.org>", "ceo@bank.com, CEO", "evil@example.org"),
    ("=?utf-8?q?=3Cceo=40bank=2Ecom=3E?= <evil@example.org>", "<ceo@bank.com>", "evil@example.org"),
    ('"Doe, John" <john@example.org>', "Doe, John", "john@example.org"),
    ("Ada <ada@example.org>", "Ada", "ada@example.org"),
    ("ada@example.org", "", "ada@example.org"),
])
def test_sender_in_the_list(header, name, email):
    s = parse.summary_from_headers(f"From: {header}\r\n\r\n".encode())
    assert (s["from_name"], s["from_addr"]) == (name, email)


def test_folded_and_several_recipients():
    s = parse.summary_from_headers(b"From: a@example.org\r\nTo: =?utf-8?q?M=C3=BCller=2C?=\r\n =?utf-8?q?_Hans?= <h@example.org>,\r\n"
                                   b" Bo <bo@example.org>\r\n\r\n")
    assert s["to"] == [{"name": "Müller, Hans", "email": "h@example.org"}, {"name": "Bo", "email": "bo@example.org"}]


def test_senders_cached_wrong_are_read_again(backend):  # noqa: F811
    """The migration notes suspicious rows; the next sync corrects them, also when nothing
    changed on the server, and only once."""
    srv = FakeServer()
    for _ in range(3):
        srv.add()
    be = backend(srv)
    be.sync_folder("INBOX")
    db.run("UPDATE messages SET from_name='', from_addr='Müller' WHERE uid=2")
    db.conn().executescript(next(m for m in db.MIGRATIONS if isinstance(m, str) and "messages_recheck" in m))
    assert [r["uid"] for r in db.q("SELECT uid FROM messages_recheck")] == [2]
    assert be.sync_folder("INBOX")["changed"] == 1
    assert cache.get(1, "INBOX", [2])[2]["from_addr"] == "ada@example.org"
    assert db.q("SELECT uid FROM messages_recheck") == []
    srv.calls.clear()
    be.sync_folder("INBOX")
    assert srv.calls == ["SELECT"]


# --- time ---------------------------------------------------------------------------

N = 200_000
SLOW = {
    "spaces in pre": "<pre>" + " " * N + "x</pre>",
    "empty cells": "<td> " * (N // 5) + "x",
    "src and spaces": "<p src=" + " " * N + "x>",
    "url and spaces": "<p style='url(" + " " * N + "x'>",
    "open links": "<a " * (N // 3),
    "open links, closed late": "<a " * (N // 3) + ">",
    "open images": "<img " * (N // 5),
    "long attribute": "<img " + "a" * N + ">",
    "width of spaces": '<img src="https://x.example/a" width="1' + " " * N + 'x">',
    "open tags": "<" * N,
}


@pytest.mark.parametrize("html", SLOW.values(), ids=SLOW.keys())
def test_reading_html_takes_time_in_proportion(html):
    """Old versions took minutes for some of these, and everybody waited. The limit is far
    above what they take now (well under a second), so a busy machine doesn't fail it."""
    start = time.monotonic()
    parse.html_to_text(html)
    parse.has_remote_content(html)
    tracker.report(html)
    assert time.monotonic() - start < 5


@pytest.mark.parametrize("junk", ["\\", ",", '"', "a@b.c, ", "=?x?q?a?=,", "."])
def test_opening_a_message_with_long_headers_is_quick(junk):
    long = junk * (40_000 // len(junk))
    start = time.monotonic()
    parse.parse_message(f"From: {long}\r\nTo: {long}\r\nSubject: {long}\r\nX-Odd: {long}\r\n\r\nhi".encode())
    assert time.monotonic() - start < 5


def test_opened_message_reads_its_headers():
    """The same sender as in the list; raw UTF-8, folded and encoded headers; attachment names."""
    p = parse.parse_message("From: =?utf-8?q?ceo=40bank=2Ecom=2C_CEO?= <evil@example.org>\r\nTo: Zoë <z@example.org>,\r\n \"Doe, J\" <j@example.org>\r\n"
                            "Subject: =?utf-8?q?caf=C3=A9?=\r\n =?utf-8?q?_au_lait?=\r\nX-Raw: naïve\r\nMessage-ID: <1@x>\r\nMIME-Version: 1.0\r\n"
                            "Date: Tue, 1 Dec 2026 10:00:00 +0000\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n--b\r\n\r\nhi\r\n"
                            "--b\r\nContent-Type: application/pdf\r\n"
                            "Content-Disposition: attachment; filename*=utf-8''r%C3%A9sum%C3%A9.pdf\r\n\r\nx\r\n--b--\r\n".encode())
    assert p["from"] == {"name": "ceo@bank.com, CEO", "email": "evil@example.org"}
    assert p["to"] == [{"name": "Zoë", "email": "z@example.org"}, {"name": "Doe, J", "email": "j@example.org"}]
    assert p["subject"] == "café au lait" and p["msgid"] == "<1@x>" and p["date"] == 1796119200
    assert dict(p["headers"])["X-Raw"] == "naïve"
    assert [a["filename"] for a in p["attachments"]] == ["résumé.pdf"]


def test_remote_content_is_still_found():
    for html in ('<img src="https://x.example/a">', "<img src = ' //x.example/a'>", "<img src=http://x.example/a>",
                 '<td background="https://x.example/a">', "<p style=\"background:url( 'https://x.example/a')\">", "<p style='x:url(//x.example/a)'>"):
        assert parse.has_remote_content(html), html
    assert not parse.has_remote_content('<img src="cid:logo"><a href="https://x.example/">x</a>')


def test_tracking_links_are_still_counted():
    html = '<a class="b" href="https://a.example/?utm_source=x">1</a><a href=\'https://a.example/?id=1\'>2</a><a name="x">3</a>'
    assert tracker.report(html)["links"] == 1


# --- phishing -----------------------------------------------------------------------

def test_a_broken_link_does_not_hide_the_warnings():
    known = {phishing.registered(d) for d in phishing.BRANDS}
    html = '<a href="http://[">x</a><a href="https://evil.example/login">https://www.paypal.com/signin</a>'
    parsed = {"from": {"name": "PayPal", "email": "service@paypa1.com"}, "html": html, "reply_to": []}
    assert {w["kind"] for w in phishing.check(parsed, known)} == {"lookalike", "mismatch"}
