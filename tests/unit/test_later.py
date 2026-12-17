"""Send later and snooze: time checks, storing and sending a message, and safe restarts."""
import json
import time
import types

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail import db

later = load_plugin("later")


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.conn().executescript(later.SCHEMA)
    db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (1, 'me@example.com', 'Me', '{}')")
    yield
    db._local.conn.close()
    db._local.conn = None


def test_check_time():
    now = 1_000_000
    assert later.check_time(now + 3600, now) == now + 3600
    assert later.check_time(str(now + 10.7), now) == now + 10
    for bad in (None, "soon", now - 3600, now + 500 * 86400):
        with pytest.raises(HTTPException):
            later.check_time(bad, now)


def _store(send_at, payload=None, files=()):
    cur = db.run("INSERT INTO plugin_later_sends(user_id, account_id, send_at, payload, created) VALUES (1, 5, ?, ?, 0)",
                 (send_at, json.dumps(payload or {"account": 5, "to": ["a@example.org"], "subject": "Hi"})))
    db.many("INSERT INTO plugin_later_files(send_id, n, name, type, data) VALUES (?,?,?,?,?)",
            [(cur.lastrowid, n, f[0], f[1], f[2]) for n, f in enumerate(files)])
    return cur.lastrowid


def test_send_one_sends_with_files_and_forgets_it(fresh, monkeypatch):
    sid = _store(int(time.time()), files=[("a.txt", "text/plain", b"hello"), ("b.bin", "application/octet-stream", b"\x00\x01")])
    sent = []
    monkeypatch.setattr(later.service, "send", lambda user, payload, files: sent.append((payload, files)) or {"ok": True})
    user = types.SimpleNamespace(id=1)
    assert later.send_one(user, sid) == {"ok": True}
    assert sent[0][0]["subject"] == "Hi" and sent[0][1] == [("a.txt", "text/plain", b"hello"), ("b.bin", "application/octet-stream", b"\x00\x01")]
    assert db.one("SELECT COUNT(*) n FROM plugin_later_sends")["n"] == 0
    assert db.one("SELECT COUNT(*) n FROM plugin_later_files")["n"] == 0          # files went with it


def test_failed_send_is_kept_with_the_reason(fresh, monkeypatch):
    sid = _store(int(time.time()))

    def fail(user, payload, files):
        raise HTTPException(502, "SMTP said no")
    monkeypatch.setattr(later.service, "send", fail)
    with pytest.raises(HTTPException):
        later.send_one(types.SimpleNamespace(id=1), sid)
    row = db.one("SELECT status, error FROM plugin_later_sends WHERE id=?", (sid,))
    assert (row["status"], row["error"]) == ("failed", "SMTP said no")


def test_someone_elses_message_is_not_found(fresh):
    sid = _store(int(time.time()))
    with pytest.raises(HTTPException) as e:
        later.send_one(types.SimpleNamespace(id=2), sid)
    assert e.value.status_code == 404


def test_never_sent_twice(fresh, monkeypatch):
    sid = _store(int(time.time()))
    db.run("UPDATE plugin_later_sends SET status='sending' WHERE id=?", (sid,))
    monkeypatch.setattr(later.service, "send", lambda *a: pytest.fail("sent twice"))
    with pytest.raises(HTTPException) as e:
        later.send_one(types.SimpleNamespace(id=1), sid)
    assert e.value.status_code == 409


@pytest.mark.parametrize("status, words", [("sending", "Check Sent"), ("editing", "Check Drafts")])
def test_restart_marks_interrupted_sends_failed(fresh, status, words):
    sid = _store(int(time.time()))
    db.run("UPDATE plugin_later_sends SET status=? WHERE id=?", (status, sid))
    api = types.SimpleNamespace(enabled=True, settings={}, log=None, hook=lambda name: (lambda fn: fn), mcp_tool=lambda *a, **k: (lambda fn: fn),
                                router=types.SimpleNamespace(get=lambda *a, **k: (lambda fn: fn), post=lambda *a, **k: (lambda fn: fn)))
    later.register(api)
    row = db.one("SELECT status, error FROM plugin_later_sends WHERE id=?", (sid,))
    assert row["status"] == "failed" and words in row["error"]


def test_editing_takes_it_off_the_schedule_first(fresh, monkeypatch):
    sid, me, sent = _store(int(time.time())), types.SimpleNamespace(id=1), []
    monkeypatch.setattr(later.service, "send", lambda *a: sent.append(a))

    def save_draft(user, payload, files):         # its time comes while the draft is being saved
        with pytest.raises(HTTPException) as e:
            later.send_one(user, sid)
        assert e.value.status_code == 409
        with pytest.raises(HTTPException):
            later.unschedule(user, sid)           # and a second tap on Edit makes no second draft
        return {"ok": True}
    monkeypatch.setattr(later.service, "save_draft", save_draft)
    assert later.unschedule(me, sid) == {"ok": True}
    assert sent == [] and later.items(1)["sends"] == []


@pytest.mark.parametrize("status", ["waiting", "failed"])
def test_it_stays_scheduled_when_the_draft_cannot_be_saved(fresh, monkeypatch, status):
    sid = _store(int(time.time()))
    db.run("UPDATE plugin_later_sends SET status=?, error='why' WHERE id=?", (status, sid))

    def fail(*a):
        raise HTTPException(502, "no connection")
    monkeypatch.setattr(later.service, "save_draft", fail)
    with pytest.raises(HTTPException):
        later.unschedule(types.SimpleNamespace(id=1), sid)
    row = db.one("SELECT status, error FROM plugin_later_sends WHERE id=?", (sid,))
    assert (row["status"], row["error"]) == (status, "why")


def test_items_lists_both(fresh):
    _store(2_000_000_000, {"account": 5, "to": [{"email": "a@example.org"}], "cc": ["b@example.org"], "subject": "Later"}, files=[("x", "t", b"1")])
    db.run("""INSERT INTO plugin_later_snoozes(user_id, account_id, folder, snoozed_in, msgid, subject, sender, until, created)
              VALUES (1, 5, 'INBOX', 'Snoozed', '<m@x>', 'Bills', 'Bank', 2000000000, 0)""")
    out = later.items(1)
    assert out["sends"][0]["to"] == ["a@example.org", "b@example.org"] and out["sends"][0]["attachments"] == 1
    assert out["snoozes"][0]["subject"] == "Bills" and out["snoozes"][0]["folder"] == "INBOX"
    assert later.items(2) == {"sends": [], "snoozes": []}
