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


# --- a mail server that is down for a while -------------------------------------------

ME = types.SimpleNamespace(id=1, can_send=True)
LOG = types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None)


def _snooze(until=1000, status="snoozed", account=5, msgid="<m@x>"):
    return db.run("""INSERT INTO plugin_later_snoozes(user_id, account_id, folder, snoozed_in, msgid, until, status, created)
                     VALUES (1, ?, 'INBOX', 'Snoozed', ?, ?, ?, 0)""", (account, msgid, until, status)).lastrowid


@pytest.fixture
def server(fresh, monkeypatch):
    """The mail server: `up` or not, what was moved and sent, and how often it was asked."""
    srv = types.SimpleNamespace(up=True, moved=[], sent=[], asked=0, error=None)

    def reach(*a, **k):
        srv.asked += 1
        if not srv.up:
            raise later.smtp.MailError("Can't reach IMAP server")

    def send(user, payload, files):
        srv.asked += 1
        if srv.error:
            try:
                raise srv.error
            except Exception as exc:                 # as service.mail_errors does
                raise HTTPException(502, str(exc)) from exc
        srv.sent.append(payload["subject"])
        return {"ok": True}
    monkeypatch.setattr(later, "_load_user", lambda uid, via: ME)
    monkeypatch.setattr(later.accounts, "get", lambda uid, aid: types.SimpleNamespace(id=aid))
    monkeypatch.setattr(later.accounts, "backend", lambda acc: types.SimpleNamespace(folders=lambda: [{"id": "INBOX"}]))
    monkeypatch.setattr(later, "sync_and_notify", reach)
    monkeypatch.setattr(later, "find_uid", lambda *a: 7)
    monkeypatch.setattr(later.service, "set_flags", lambda *a, **k: None)
    monkeypatch.setattr(later.service, "move", lambda user, acc, folder, uids, dest: srv.moved.append((folder, uids, dest)))
    monkeypatch.setattr(later.service, "send", send)
    return srv


def test_a_snooze_comes_back_after_an_outage(server):
    _snooze()
    tries, server.up = later.Backoff(), False
    later.wake_due(LOG, tries, now=1000)
    assert later.items(1)["snoozes"][0]["error"]                 # shown on the Later page
    later.wake_due(LOG, tries, now=1020)
    assert server.asked == 1                                     # not at every check
    server.up = True
    later.wake_due(LOG, tries, now=1000 + later.RETRY_FIRST)
    assert server.moved == [("Snoozed", [7], "INBOX")] and later.items(1)["snoozes"] == []


def test_a_snooze_stuck_since_an_older_version_comes_back(server):
    _snooze(status="failed")
    later.wake_due(LOG, later.Backoff(), now=2000)
    assert len(server.moved) == 1 and later.items(1)["snoozes"] == []


def test_a_snooze_that_is_back_stays_back_when_the_inbox_cannot_sync(server, monkeypatch):
    def sync(acc, folder, be=None):
        if folder == "INBOX":
            raise later.smtp.MailError("gone again")
    monkeypatch.setattr(later, "sync_and_notify", sync)
    assert later.wake(ME, _snooze())["found"] and later.items(1)["snoozes"] == []


def test_retries_get_rarer_and_never_stop(server):
    _snooze()
    tries, server.up = later.Backoff(), False
    at = [t for t in range(1000, 1000 + 86400, later.TICK) if (n := server.asked, later.wake_due(LOG, tries, now=t), server.asked > n)[2]]
    gaps = [b - a for a, b in zip(at, at[1:], strict=False)]
    assert gaps[:4] == [60, 120, 240, 480] and gaps[-1] == later.RETRY_MOST


def test_one_account_that_is_down_does_not_hold_up_the_others(server, monkeypatch):
    for n in range(30):
        _snooze(until=n, msgid=f"<{n}@x>")
    _snooze(until=900, account=6, msgid="<other@x>")

    def sync(acc, folder, be=None):
        server.asked += 1
        if acc.id == 5:
            raise later.smtp.MailError("down")
    monkeypatch.setattr(later, "sync_and_notify", sync)
    tries = later.Backoff()
    for t in range(1000, 1000 + 40 * later.TICK, later.TICK):
        later.wake_due(LOG, tries, now=t)
    assert len(server.moved) == 1                                # account 6's


def test_a_scheduled_message_goes_out_after_an_outage(server):
    _store(1000)
    tries, server.error = later.Backoff(), later.smtp.NotSent("Can't reach SMTP server")
    later.send_due(LOG, tries, now=1000)
    row = later.items(1)["sends"][0]
    assert row["status"] == "waiting" and "reach" in row["error"]
    server.error = None
    later.send_due(LOG, tries, now=1000 + later.RETRY_FIRST)
    assert server.sent == ["Hi"] and later.items(1)["sends"] == []


def test_a_message_that_may_have_gone_out_is_never_sent_again(server):
    _store(1000)
    tries, server.error = later.Backoff(), later.smtp.MailError("Sending failed: connection lost")
    later.send_due(LOG, tries, now=1000)
    server.error = None
    later.send_due(LOG, tries, now=90000)
    assert server.sent == [] and later.items(1)["sends"][0]["status"] == "failed"


def test_a_scheduled_message_a_day_late_waits_for_the_person(server):
    _store(1000)
    server.error = later.smtp.NotSent("down")
    later.send_due(LOG, later.Backoff(), now=1000 + later.SEND_RETRY + 1)
    assert later.items(1)["sends"][0]["status"] == "failed"


def test_send_now_during_an_outage_keeps_the_schedule(server):
    sid = _store(5000)
    server.error = later.smtp.NotSent("down")
    with pytest.raises(HTTPException):
        later.send_one(ME, sid)
    assert later.items(1)["sends"][0]["status"] == "waiting"


def test_a_token_that_may_not_send_changes_nothing(server):
    routes = {}
    keep = lambda path, **k: (lambda fn: routes.setdefault(path, fn))   # noqa: E731
    api = types.SimpleNamespace(enabled=True, settings={}, log=LOG, hook=lambda name: (lambda fn: fn), mcp_tool=lambda *a, **k: (lambda fn: fn),
                                router=types.SimpleNamespace(get=keep, post=keep))
    later.register(api)
    sid = _store(5000)
    with pytest.raises(HTTPException) as e:
        routes["/send/{sid}/now"](sid, user=types.SimpleNamespace(id=1, can_send=False))
    assert e.value.status_code == 403 and later.items(1)["sends"][0]["status"] == "waiting"
