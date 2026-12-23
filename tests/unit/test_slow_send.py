"""Mail servers that are slow to take a message, or never say whether they did."""
import socketserver
import threading
import time
from types import SimpleNamespace

import pytest
from conftest import load_plugin
from fastapi import HTTPException
from test_send_id import MSG, out  # noqa: F401 - out is a fixture

from fukumail import db, service
from fukumail.config import DEFAULTS, config, deep_merge
from fukumail.mail import accounts, parse, smtp
from fukumail.mail.imap import MailError

ACC = SimpleNamespace(id=1, email="me@example.com", display_name="Me", tls_verify=False)
USER = SimpleNamespace(id=1, can_send=True, prefs={}, display_name="Me")
us, later = load_plugin("undo-send"), load_plugin("later")


class Handler(socketserver.StreamRequestHandler):
    """`mode`: slow (answers late), silent (takes it, no answer), and hang up at one step."""
    def handle(self):
        srv = self.server

        def w(s):
            self.wfile.write((s + "\r\n").encode())
        w("220 fake")
        while line := self.rfile.readline().decode().strip():
            up = line.upper().split()[0]
            if srv.mode == up:                         # hang up here
                return
            if up == "RCPT" and srv.mode == "later":
                w("451 greylisted, try later")
            elif up == "DATA":
                w("354 go on")
                while self.rfile.readline() not in (b".\r\n", b""):
                    pass
                srv.sent += 1
                if srv.mode == "silent":
                    return
                if srv.mode == "slow":
                    time.sleep(0.8)
                w("250 queued" if srv.mode != "refuse" else "554 spam")
            elif up == "QUIT":
                return w("221 bye")
            else:
                w("250 ok")


@pytest.fixture
def box(monkeypatch):
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads, srv.sent, srv.mode = True, 0, ""
    threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, {}))
    server = {"host": "127.0.0.1", "port": srv.server_address[1], "security": "none", "auth": False}
    monkeypatch.setattr(accounts, "outgoing", lambda *a, **k: (server, "", "", False))
    real_open = smtp._open
    monkeypatch.setattr(smtp, "_open", lambda s, verify=True, pin=None: real_open(s, verify, timeout=0.3, pin=pin))
    saved = {"INBOX": [], "Sent": [], "Drafts": []}
    be = SimpleNamespace(role_folder=lambda role, create_name=None: {"inbox": "INBOX", "sent": "Sent", "drafts": "Drafts"}[role],
                         append=lambda folder, raw, flags: saved[folder].append(raw) or 1)
    monkeypatch.setattr(service, "_backend", lambda user, acc: (ACC, be))
    monkeypatch.setattr(service.plugins, "call", lambda *a, **k: [])
    yield SimpleNamespace(srv=srv, be=be, saved=saved)
    srv.shutdown()
    srv.server_close()


def mail():
    return {"account": 1, "to": ["ok@example.org"], "subject": "Plans", "text": "x"}


def test_a_slow_answer_is_waited_for(box):
    """Longer than the limit for connecting (0.3 s here)."""
    box.srv.mode = "slow"
    res = service.send(USER, mail())
    assert res["ok"] and res["warning"] is None and len(box.saved["Sent"]) == 1


@pytest.mark.parametrize("mode", ["silent", "slow"])
def test_no_answer_is_not_called_failed(box, monkeypatch, mode):
    """It hung up, or took too long even so. The message is kept, and nobody sends it again."""
    box.srv.mode = mode
    monkeypatch.setattr(smtp, "DATA_TIMEOUT", 0.2)
    res = service.send(USER, mail(), [("a.txt", "text/plain", b"hello")])
    assert res["ok"] and res["unconfirmed"] and "may or may not" in res["warning"] and "Drafts" in res["warning"]
    draft, = box.saved["Drafts"]
    assert [a["filename"] for a in parse.parse_message(draft)["attachments"]] == ["a.txt"]
    note, = box.saved["INBOX"]
    assert parse.parse_message(note)["subject"] == "Maybe not sent: Plans"
    assert box.saved["Sent"] == [] and box.srv.sent == 1


def test_no_answer_and_no_draft_is_an_error_that_says_so(box, monkeypatch):
    def full(*a):
        raise MailError("over quota")
    box.srv.mode = "silent"
    monkeypatch.setattr(box.be, "append", full)
    with pytest.raises(HTTPException) as e:
        service.send(USER, mail())
    assert "may have been sent" in e.value.detail and not later.not_sent(e.value)


@pytest.mark.parametrize(("mode", "again"), [("MAIL", True), ("RCPT", True), ("DATA", True), ("later", True), ("refuse", False)])
def test_what_certainly_did_not_go_out(box, mode, again):
    """Hanging up before the message was handed over, or "try later": safe to try again."""
    box.srv.mode = mode
    with pytest.raises(HTTPException) as e:
        service.send(USER, mail())
    assert later.not_sent(e.value) is again
    assert box.saved == {"INBOX": [], "Sent": [], "Drafts": []}


def test_a_repeat_of_an_unconfirmed_message_is_not_sent(out, monkeypatch):  # noqa: F811
    sent = []
    monkeypatch.setattr(service, "_send", lambda *a: sent.append(1) or {"ok": True, "unconfirmed": True, "warning": "maybe"})
    assert service.send(USER, MSG) == service.send(USER, MSG) and sent == [1]


def wait_for(check):
    end = time.monotonic() + 5
    while not check():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.02)


def test_a_slow_server_holds_up_nobody_else(out, monkeypatch):  # noqa: F811
    """Held and scheduled messages: the quick one goes out while the slow one still waits."""
    db.conn().executescript(later.SCHEMA)
    go, done = threading.Event(), []

    def send(user, payload, files=()):
        if payload["subject"] == "slow":
            assert go.wait(5)
        done.append(payload["subject"])
        return {"ok": True}
    monkeypatch.setattr(service, "send", send)
    monkeypatch.setattr(later, "_load_user", lambda uid, kind: USER)
    log = SimpleNamespace(info=lambda *a: None, warning=lambda *a: None)
    try:
        for n, subject in enumerate(("slow", "quick"), 1):
            us.hold(USER, {"account": n, "to": ["a@example.org"], "subject": subject}, [], 5, now=1000)
        us.send_due(log, now=2000, run=service.in_background)
        wait_for(lambda: done == ["quick"])
        for n, subject in enumerate(("slow", "quick"), 1):
            db.run("INSERT INTO plugin_later_sends(user_id, account_id, send_at, payload, created) VALUES (1, ?, 1000, ?, 0)",
                   (n, f'{{"account": {n}, "subject": "{subject}"}}'))
        busy, tries = set(), later.Backoff()
        for _ in range(3):                                   # later checks don't start it twice
            later.send_due(log, tries, now=2000, run=service.in_background, busy=busy)
            time.sleep(0.05)
        wait_for(lambda: done == ["quick", "quick"] and busy == {1})
    finally:
        go.set()
    wait_for(lambda: sorted(done) == ["quick", "quick", "slow", "slow"] and not busy)
    wait_for(lambda: db.one("SELECT COUNT(*) n FROM plugin_undo_send WHERE status='sent'")["n"] == 2)


@pytest.mark.parametrize("maybe", [True, False])
def test_a_message_that_was_not_sent_is_kept_with_a_notice(box, maybe):
    service.keep_unsent(USER, mail(), [("a.txt", "text/plain", b"hello")], "It broke.", maybe)
    draft, = box.saved["Drafts"]
    assert [a["filename"] for a in parse.parse_message(draft)["attachments"]] == ["a.txt"]
    note = parse.parse_message(box.saved["INBOX"][0])
    assert note["subject"] == ("Maybe not sent: Plans" if maybe else "Not sent: Plans")
    assert "It broke." in note["text"] and "Drafts" in note["text"] and ("Ask the recipient" in note["text"]) is maybe
