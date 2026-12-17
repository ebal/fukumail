"""Undo send: the delay people may pick, holding a message, taking it back, sending it on
time, saving it to Drafts when sending fails, and never sending twice after a restart."""
import json
import logging
import time
import types

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail import db

us = load_plugin("undo-send")
log = logging.getLogger("test")
ME = types.SimpleNamespace(id=1)
FILES = [("a.txt", "text/plain", b"hello"), ("b.bin", "application/octet-stream", b"\x00\x01")]
MSG = {"account": 5, "to": ["a@example.org"], "subject": "Hi", "text": "Hello"}


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.conn().executescript(us.SCHEMA)
    db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (1, 'me@example.com', 'Me', '{}')")
    db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (2, 'you@example.com', 'You', '{}')")
    # Building the message is the mail library's job; here it only has to not fail.
    monkeypatch.setattr(us.service, "_backend", lambda user, account: (types.SimpleNamespace(id=5), None))
    monkeypatch.setattr(us.service, "identity", lambda user, acc, ident: {})
    monkeypatch.setattr(us.smtp, "build", lambda acc, ident, payload, files: object())
    monkeypatch.setattr(us, "_load_user", lambda uid, kind: types.SimpleNamespace(id=uid))
    yield
    db._local.conn.close()
    db._local.conn = None


def count(table="plugin_undo_send"):
    return db.one(f"SELECT COUNT(*) n FROM {table}")["n"]


def test_delay_is_one_of_the_choices():
    assert us.delay(5, 10) == 5 and us.delay("30", 10) == 30
    for bad in (None, "", "soon", 0, 7, 3600, -10):
        assert us.delay(bad, 10) == 10


def test_hold_keeps_the_message_and_its_files(fresh):
    hid, send_at = us.hold(ME, MSG, FILES, 10, now=1_000_000)
    assert send_at == 1_000_010
    row = db.one("SELECT * FROM plugin_undo_send WHERE id=?", (hid,))
    assert row["status"] == "waiting" and json.loads(row["payload"])["subject"] == "Hi"
    assert count("plugin_undo_send_files") == 2


def test_hold_refuses_a_message_without_recipients(fresh):
    with pytest.raises(HTTPException) as e:
        us.hold(ME, {**MSG, "to": []}, [], 10)
    assert e.value.status_code == 400 and count() == 0


def test_undo_takes_it_back_before_it_goes(fresh, monkeypatch):
    sent = []
    monkeypatch.setattr(us.service, "send", lambda user, payload, files: sent.append(payload) or {"ok": True})
    hid, _ = us.hold(ME, MSG, FILES, 10)
    assert not us.undo(types.SimpleNamespace(id=2), hid)          # not someone else's
    assert us.undo(ME, hid)
    assert count() == 0 and count("plugin_undo_send_files") == 0  # files go with it
    us.send_due(log, now=time.time() + 60)
    assert sent == []


def test_waits_until_its_time_then_sends_once(fresh, monkeypatch):
    sent = []
    monkeypatch.setattr(us.service, "send", lambda user, payload, files: sent.append((payload, files)) or {"ok": True})
    hid, send_at = us.hold(ME, MSG, FILES, 10, now=1_000_000)
    assert us.send_due(log, now=send_at - 1) == 0 and sent == []
    us.send_due(log, now=send_at)
    us.send_due(log, now=send_at + 1)
    assert len(sent) == 1 and sent[0][1] == FILES
    assert us.status(ME, hid)["status"] == "sent"
    assert count("plugin_undo_send_files") == 0                   # attachments aren't kept after sending
    assert not us.undo(ME, hid)                                   # too late now


def test_a_warning_from_sending_is_kept(fresh, monkeypatch):
    monkeypatch.setattr(us.service, "send", lambda u, p, f: {"ok": True, "warning": "Sent, but couldn't save a copy to Sent"})
    hid, send_at = us.hold(ME, MSG, [], 5, now=1_000_000)
    us.send_due(log, now=send_at)
    assert us.status(ME, hid) == {"status": "sent", "result": "Sent, but couldn't save a copy to Sent", "send_at": send_at}


def test_a_failed_send_is_saved_to_drafts(fresh, monkeypatch):
    drafts = []

    def fail(user, payload, files):
        raise HTTPException(502, "SMTP said no")
    monkeypatch.setattr(us.service, "send", fail)
    monkeypatch.setattr(us.service, "save_draft", lambda user, payload, files: drafts.append((payload, files)))
    hid, send_at = us.hold(ME, MSG, FILES, 5, now=1_000_000)
    us.send_due(log, now=send_at)
    s = us.status(ME, hid)
    assert s["status"] == "failed" and "SMTP said no" in s["result"] and "Drafts" in s["result"]
    assert drafts[0][0]["subject"] == "Hi" and drafts[0][1] == FILES


def test_finished_entries_are_cleared_later(fresh, monkeypatch):
    monkeypatch.setattr(us.service, "send", lambda u, p, f: {"ok": True})
    hid, send_at = us.hold(ME, MSG, [], 5, now=1_000_000)
    us.send_due(log, now=send_at)
    us.send_due(log, now=send_at + us.KEEP + 1)
    with pytest.raises(HTTPException):
        us.status(ME, hid)


def test_status_is_private(fresh):
    hid, _ = us.hold(ME, MSG, [], 5)
    with pytest.raises(HTTPException) as e:
        us.status(types.SimpleNamespace(id=2), hid)
    assert e.value.status_code == 404


def test_restart_never_sends_twice(fresh, monkeypatch):
    sent = []
    monkeypatch.setattr(us.service, "send", lambda user, payload, files: sent.append(payload) or {"ok": True})
    hid, send_at = us.hold(ME, MSG, [], 5, now=1_000_000)
    db.run("UPDATE plugin_undo_send SET status='sending' WHERE id=?", (hid,))      # FukuMail stopped mid-send
    api = types.SimpleNamespace(hook=lambda name: (lambda fn: fn), router=types.SimpleNamespace(
        post=lambda path: (lambda fn: fn), get=lambda path: (lambda fn: fn)), settings={}, enabled=True, log=log)
    us.register(api)
    us.send_due(log, now=send_at + 5)
    assert sent == [] and us.status(ME, hid)["status"] == "failed" and "restarted" in us.status(ME, hid)["result"]


def test_a_sent_message_never_becomes_a_draft(fresh, monkeypatch):
    real = us.db.run

    def run(sql, params=()):
        if "status='sent'" in sql:
            raise RuntimeError("database is locked")
        return real(sql, params)
    monkeypatch.setattr(us.service, "send", lambda u, p, f: {"ok": True})
    monkeypatch.setattr(us.service, "save_draft", lambda *a: pytest.fail("a sent message was saved as a draft"))
    hid, send_at = us.hold(ME, MSG, [], 5, now=1_000_000)
    monkeypatch.setattr(us.db, "run", run)
    with pytest.raises(RuntimeError):
        us.send_due(log, now=send_at)
    monkeypatch.setattr(us.db, "run", real)
    assert us.status(ME, hid)["status"] == "sending"         # not waiting: it is never sent again
