"""send_id: a message that comes again after a lost connection is sent once, also while undo
send holds it; one that failed or was taken back can be sent again."""
import logging
import threading
import time
from types import SimpleNamespace

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail import db, service
from fukumail.errors import BadInput

us = load_plugin("undo-send")
log = logging.getLogger("test")
ME, YOU = SimpleNamespace(id=1, can_send=True), SimpleNamespace(id=2, can_send=True)
MSG = {"account": 5, "to": ["a@example.org"], "subject": "Hi", "text": "Hello", "send_id": "abcd-1234"}


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.conn().executescript(us.SCHEMA)
    for n in (1, 2):
        db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (?, ?, 'x', '{}')", (n, f"u{n}@example.com"))
    sent = []

    def _send(user, payload, uploads=()):
        sent.append(payload["subject"])
        return {"ok": True, "message_id": f"<{len(sent)}@x>", "warning": None, "refused": []}
    monkeypatch.setattr(service, "_send", _send)
    monkeypatch.setattr(service, "_backend", lambda user, account: (SimpleNamespace(id=5), None))
    monkeypatch.setattr(service, "identity", lambda user, acc, ident: {})
    monkeypatch.setattr(us.smtp, "build", lambda *a: object())
    monkeypatch.setattr(us, "_load_user", lambda uid, kind: SimpleNamespace(id=uid, can_send=True))
    yield sent
    db._local.conn.close()
    db._local.conn = None


def test_a_repeat_gets_the_first_answer(out):
    first = service.send(ME, MSG)
    assert service.send(ME, MSG) == first and out == ["Hi"]
    service.send(YOU, MSG)                                   # someone else's id is their own
    service.send(ME, {**MSG, "send_id": "another-id"})
    service.send(ME, {k: v for k, v in MSG.items() if k != "send_id"})
    assert len(out) == 4


def test_a_failed_send_can_be_tried_again(out, monkeypatch):
    real = service._send

    def fail(*a):
        raise HTTPException(502, "SMTP said no")
    monkeypatch.setattr(service, "_send", fail)
    with pytest.raises(HTTPException):
        service.send(ME, MSG)
    monkeypatch.setattr(service, "_send", real)
    assert service.send(ME, MSG)["ok"] and out == ["Hi"]


def test_a_repeat_waits_for_the_first(out, monkeypatch):
    real, started = service._send, threading.Event()

    def slow(*a):
        started.set()
        time.sleep(0.6)
        return real(*a)
    monkeypatch.setattr(service, "_send", slow)
    answers = []

    def first():
        answers.append(service.send(ME, MSG))
        db._local.conn.close()
    t = threading.Thread(target=first)
    t.start()
    assert started.wait(5)
    again = service.send(ME, MSG)
    t.join()
    assert out == ["Hi"] and again == answers[0]


def test_one_that_never_ends_is_not_sent_again(out, monkeypatch):
    db.run("INSERT INTO send_ids(user_id, send_id, at) VALUES (1, ?, ?)", (MSG["send_id"], int(time.time())))   # FukuMail stopped half-way
    monkeypatch.setattr(service.claim_send, "__defaults__", (0,))
    with pytest.raises(HTTPException) as e:
        service.send(ME, MSG)
    assert e.value.status_code == 409 and "Check Sent" in e.value.detail and out == []


def test_old_ids_are_forgotten(out):
    db.run("INSERT INTO send_ids(user_id, send_id, state, at) VALUES (2, 'old-old-old', 'sent', 5)")
    service.send(ME, MSG)
    assert [r["send_id"] for r in db.q("SELECT send_id FROM send_ids")] == [MSG["send_id"]]


@pytest.mark.parametrize("bad", ["short", "x" * 65, "has space 1", 12345678, ["abcdefgh"], ""])
def test_a_bad_id_is_refused(out, bad):
    with pytest.raises(BadInput, match="send_id"):
        service.send(ME, {**MSG, "send_id": bad})
    assert out == []


def test_a_held_message_is_not_sent_the_normal_way_too(out):
    _, send_at = us.hold(ME, MSG, [], 5, now=1_000_000)
    answers = []

    def repeat():
        answers.append(service.send(ME, MSG))
        db._local.conn.close()
    t = threading.Thread(target=repeat)
    t.start()
    time.sleep(0.4)
    assert out == [] and answers == []                       # waiting, like the held one
    us.send_due(log, now=send_at)
    t.join(5)
    assert out == ["Hi"] and answers[0]["message_id"] == "<1@x>"
    with pytest.raises(HTTPException) as e:
        us.hold(ME, MSG, [], 5)
    assert e.value.status_code == 409


def test_undo_frees_the_id(out):
    hid, _ = us.hold(ME, MSG, [], 5)
    assert not us.undo(YOU, hid)
    assert us.undo(ME, hid) and not us.undo(ME, hid)
    hid, send_at = us.hold(ME, MSG, [], 5, now=1_000_000)    # Send again, unchanged
    us.send_due(log, now=send_at)
    assert out == ["Hi"] and us.status(ME, hid)["status"] == "sent"


def test_a_held_message_that_fails_frees_the_id(out, monkeypatch):
    def fail(*a):
        raise HTTPException(502, "SMTP said no")
    monkeypatch.setattr(service, "_send", fail)
    monkeypatch.setattr(service, "save_draft", lambda *a: {"ok": True})
    hid, send_at = us.hold(ME, MSG, [], 5, now=1_000_000)
    us.send_due(log, now=send_at)
    assert us.status(ME, hid)["status"] == "failed" and db.q("SELECT * FROM send_ids") == []
