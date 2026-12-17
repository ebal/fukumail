"""One bad address among several: the message goes to the others, and the sender hears who
didn't get it, in the answer and as a notice in the Inbox."""
import socketserver
import threading
from types import SimpleNamespace

import pytest

from fukumail import service
from fukumail.config import DEFAULTS, config, deep_merge
from fukumail.mail import accounts, parse, smtp
from fukumail.mail.imap import MailError

ACC = SimpleNamespace(id=1, email="me@example.com", display_name="Me", tls_verify=False)
USER = SimpleNamespace(id=1, can_send=True, prefs={}, display_name="Me")


class _Handler(socketserver.StreamRequestHandler):
    """Refuses every address that starts with gone, over two lines."""
    def handle(self):
        def w(s):
            self.wfile.write((s + "\r\n").encode())
        w("220 fake")
        while line := self.rfile.readline().decode().strip():
            up = line.upper()
            if up.startswith("RCPT") and "<gone" in line:
                w("550-5.1.1 No such")
                w("550 5.1.1 user here")
            elif up == "DATA":
                w("354 go on")
                while self.rfile.readline() not in (b".\r\n", b""):
                    pass
                self.server.sent += 1
                w("250 queued")
            elif up == "QUIT":
                w("221 bye")
                return
            else:
                w("250 ok")


@pytest.fixture
def box(monkeypatch):
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Handler)
    srv.daemon_threads, srv.sent = True, 0
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, {}))
    server = {"host": "127.0.0.1", "port": srv.server_address[1], "security": "none", "auth": False}
    monkeypatch.setattr(accounts, "outgoing", lambda *a, **k: (server, "", "", False))
    saved = {"INBOX": [], "Sent": []}
    be = SimpleNamespace(role_folder=lambda role, create_name=None: {"inbox": "INBOX", "sent": "Sent"}[role],
                         append=lambda folder, raw, flags: saved[folder].append((raw, flags)))
    monkeypatch.setattr(service, "_backend", lambda user, acc: (ACC, be))
    monkeypatch.setattr(service.plugins, "call", lambda *a, **k: [])
    yield SimpleNamespace(srv=srv, be=be, saved=saved)
    srv.shutdown()
    srv.server_close()


def mail(*to):
    return {"account": 1, "to": list(to), "subject": "Plans", "text": "x"}


def test_the_sender_hears_who_was_refused(box):
    res = service.send(USER, mail("ok@example.org", "gone@example.org"))
    assert box.srv.sent == 1 and res["ok"]
    assert res["refused"] == [{"email": "gone@example.org", "reason": "550 5.1.1 No such 5.1.1 user here"}]
    assert res["warning"].startswith("Sent, but not to gone@example.org (550")
    assert len(box.saved["Sent"]) == 1
    (raw, flags), = box.saved["INBOX"]
    note = parse.parse_message(raw)
    assert note["subject"] == "Not delivered: Plans" and flags == ()             # unread
    assert "gone@example.org" in note["text"] and "No such" in note["text"] and "ok@example.org" not in note["text"]
    assert note["in_reply_to"] == res["message_id"]


def test_nothing_to_say_when_everyone_is_accepted(box):
    res = service.send(USER, mail("ok@example.org", "fine@example.org"))
    assert res["refused"] == [] and res["warning"] is None and box.saved["INBOX"] == []


def test_a_notice_that_cannot_be_saved_does_not_fail_the_send(box, monkeypatch):
    def full(folder, raw, flags):
        raise MailError("over quota")
    monkeypatch.setattr(box.be, "append", full)
    res = service.send(USER, mail("ok@example.org", "gone@example.org"))
    assert res["ok"] and "not to gone@example.org" in res["warning"] and "copy to Sent" in res["warning"]


def test_nothing_after_sending_makes_it_look_failed(box, monkeypatch):
    def broken(*a, **k):
        raise OSError("connection lost")
    monkeypatch.setattr(box.be, "append", broken)
    monkeypatch.setattr(box.be, "delete", broken, raising=False)
    monkeypatch.setattr(service, "set_flags", broken)
    res = service.send(USER, {**mail("ok@example.org"), "reply_of": {"account": 1, "folder": "INBOX", "uid": 5}, "draft_uid": 3})
    assert box.srv.sent == 1 and res["ok"] and "couldn't save a copy to Sent" in res["warning"]


def test_everyone_refused_is_an_error(box):
    with pytest.raises(Exception) as e:
        service.send(USER, mail("gone@example.org", "gone2@example.org"))
    assert "Every recipient was refused" in str(getattr(e.value, "detail", e.value))
    assert box.srv.sent == 0 and box.saved == {"INBOX": [], "Sent": []}


def test_reason_is_one_short_line():
    assert smtp._reason((550, b"no\r\n  such\xff user")) == "550 no such\ufffd user"
    assert len(smtp._reason((550, b"x" * 900))) == 200
