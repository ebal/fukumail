"""Send later and snooze: time checks, storing and sending a message, and safe restarts."""
import asyncio
import json
import logging
import time
import types

import pytest
from conftest import hook, load_plugin, registered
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
ME = types.SimpleNamespace(id=1)


class Server:
    """The account's mail server: folders, and moves that give the copy a new UID."""

    def __init__(self, folders=("INBOX", "Drafts", "Archive")):
        self.ids, self.deleted, self.flags = list(folders), [], []

    def folders(self):
        return [{"id": f, "name": f.split("/")[-1], "delim": "/"} for f in self.ids]

    def create_folder(self, name):
        self.ids.append(name)
        return name

    def role_folder(self, role):
        return "Drafts" if role == "drafts" and "Drafts" in self.ids else None

    def delete(self, folder, uids, trash=None):
        self.deleted.append((folder, uids))


@pytest.fixture
def mail(fresh, monkeypatch):
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES (5, 1, 'me@example.com', 'me', 'imap', '{}', '{}', x'00')""")
    db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (2, 'gone@example.com', '', '{}')")
    server = Server()
    checked = []
    monkeypatch.setattr(later.service, "_backend", lambda user, account: (later.accounts.get(1, 5), server))
    monkeypatch.setattr(later.accounts, "backend", lambda a: server)
    monkeypatch.setattr(later.service, "check_may_send", lambda user, what="send mail": checked.append(what))
    monkeypatch.setattr(later.service, "identity", lambda user, acc, ident: {})
    monkeypatch.setattr(later.smtp, "build", lambda acc, ident, payload, files: object())
    monkeypatch.setattr(later.service, "_forwarded_attachments", lambda user, ref: [("fwd.pdf", "application/pdf", b"%PDF")])
    monkeypatch.setattr(later, "sync_and_notify", lambda *a, **k: None)

    def move(user, aid, folder, uids, dest):
        top = db.one("SELECT MAX(uid) n FROM messages WHERE account_id=? AND folder=?", (aid, dest))["n"] or 0
        for n, uid in enumerate(sorted(uids), 1):
            db.run("UPDATE messages SET folder=?, uid=? WHERE account_id=? AND folder=? AND uid=?", (dest, top + 100 + n, aid, folder, uid))
    monkeypatch.setattr(later.service, "move", move)
    monkeypatch.setattr(later.service, "set_flags", lambda user, aid, folder, uids, add=(), remove=(): server.flags.append((folder, uids, remove)))
    server.checked = checked
    return server


MSG = {"account": 5, "to": ["a@example.org"], "subject": "Hi", "text": "Hello"}


def files_of(sid):
    return [(r["name"], r["data"]) for r in db.q("SELECT name, data FROM plugin_later_files WHERE send_id=? ORDER BY n", (sid,))]


def test_schedule_keeps_the_message_and_copies_forwarded_files(mail):
    sid = later.schedule(ME, {**MSG, "forward_of": {"account": 5, "folder": "INBOX", "uid": 3}, "draft_uid": "12"},
                         [("a.txt", "text/plain", b"one")], 2_000_000_000)
    row = db.one("SELECT * FROM plugin_later_sends WHERE id=?", (sid,))
    payload = json.loads(row["payload"])
    assert (row["send_at"], row["status"], payload["include_attachments"], "draft_uid" in payload) == (2_000_000_000, "waiting", False, False)
    assert files_of(sid) == [("a.txt", b"one"), ("fwd.pdf", b"%PDF")]
    assert mail.deleted == [("Drafts", [12])] and mail.checked == ["schedule mail"]   # the draft became this message


def test_schedule_without_forwarded_files_or_a_drafts_folder(mail):
    mail.ids.remove("Drafts")
    fwd = {"account": 5, "folder": "INBOX", "uid": 3}
    sid = later.schedule(ME, {**MSG, "forward_of": fwd, "include_attachments": False, "draft_uid": 12}, [], 2_000_000_000)
    assert files_of(sid) == [] and mail.deleted == []


def test_a_draft_that_cannot_be_removed_still_schedules(mail):
    def down(*a, **k):
        raise OSError("connection reset")
    mail.delete = down
    assert later.schedule(ME, {**MSG, "draft_uid": 12}, [], 2_000_000_000)


def test_schedule_refuses(mail, monkeypatch):
    with pytest.raises(HTTPException, match="at least one recipient"):
        later.schedule(ME, {**MSG, "to": []}, [], 2_000_000_000)
    monkeypatch.setattr(later.config, "get", lambda key, default=None: 1 if key == "app.max_attachment_mb" else default)
    with pytest.raises(HTTPException) as e:
        later.schedule(ME, MSG, [("big.bin", "application/octet-stream", b"x" * (1024 * 1024 + 1))], 2_000_000_000)
    assert e.value.status_code == 413 and "1 MB" in e.value.detail
    assert db.one("SELECT COUNT(*) n FROM plugin_later_sends")["n"] == 0


def put(folder, uid, msgid="<m1@x>", sender="Bank"):
    db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date, flags, thread)
              VALUES (5, ?, ?, ?, 'Bills', ?, 'bank@x', '[]', 0, '\\Seen', '')""", (folder, uid, msgid, sender))


def where(msgid="<m1@x>"):
    return db.one("SELECT folder, uid FROM messages WHERE msgid=?", (msgid,))


def test_snooze_and_wake(mail):
    put("Archive", 4)
    zid = later.snooze(ME, 5, "Archive", 4, 2_000_000_000)
    assert "Snoozed" in mail.ids and where()["folder"] == "Snoozed"           # made on first use
    z = later.items(1)["snoozes"][0]
    assert (z["id"], z["folder"], z["subject"], z["sender"], z["status"]) == (zid, "Archive", "Bills", "Bank", "snoozed")
    assert later.wake(ME, zid) == {"ok": True, "found": True, "folder": "Archive"}
    assert where()["folder"] == "Archive" and mail.flags == [("Snoozed", [101], ["\\Seen"])]      # back unread
    assert later.items(1)["snoozes"] == []


def test_wake_into_the_inbox_when_its_folder_is_gone(mail):
    put("Old", 4)
    mail.ids.append("Old")
    zid = later.snooze(ME, 5, "Old", 4, 2_000_000_000)
    mail.ids.remove("Old")
    assert later.wake(ME, zid)["folder"] == "INBOX" and where()["folder"] == "INBOX"


def test_wake_when_it_was_moved_by_hand(mail):
    put("INBOX", 4)
    zid = later.snooze(ME, 5, "INBOX", 4, 2_000_000_000)
    db.run("DELETE FROM messages")
    assert later.wake(ME, zid) == {"ok": True, "found": False} and later.items(1)["snoozes"] == []


def test_a_wake_that_fails_is_kept_with_the_reason(mail, monkeypatch):
    put("INBOX", 4)
    zid = later.snooze(ME, 5, "INBOX", 4, 2_000_000_000)

    def down(*a, **k):
        raise HTTPException(503, "The mail server is busy")
    monkeypatch.setattr(later.service, "move", down)
    with pytest.raises(HTTPException):
        later.wake(ME, zid)
    z = later.items(1)["snoozes"][0]
    assert (z["status"], z["error"]) == ("failed", "The mail server is busy")
    with pytest.raises(HTTPException) as e:
        later.wake(types.SimpleNamespace(id=2), zid)
    assert e.value.status_code == 404


def test_what_cannot_be_snoozed(mail):
    mail.ids.append("INBOX/Snoozed")                                         # found by its last name
    put("INBOX/Snoozed", 1)
    put("INBOX", 2, msgid="")
    with pytest.raises(HTTPException, match="already snoozed"):
        later.snooze(ME, 5, "INBOX/Snoozed", 1, 2_000_000_000)
    with pytest.raises(HTTPException, match="no Message-ID"):
        later.snooze(ME, 5, "INBOX", 2, 2_000_000_000)
    with pytest.raises(HTTPException, match="no Message-ID"):
        later.snooze(ME, 5, "INBOX", 99, 2_000_000_000)
    db.run("UPDATE accounts SET protocol='pop3'")
    with pytest.raises(HTTPException, match="needs an IMAP account"):
        later.snooze(ME, 5, "INBOX", 1, 2_000_000_000)


@pytest.fixture
def plugin(mail, monkeypatch):
    m, api = registered("later", later)
    monkeypatch.setattr(m, "is_enabled", lambda pid: True)
    monkeypatch.setattr(later, "_load_user", lambda uid, why: ME if uid == 1 else None)
    route = {(r.path, next(iter(r.methods))): r.endpoint for r in api.router.routes}
    return types.SimpleNamespace(m=m, route=route, server=mail)


class Stop(Exception):
    pass


def run_loop(monkeypatch, plugin, rounds):
    """The background loop for `rounds` checks (and its first wait)."""
    monkeypatch.setattr(later.service, "in_background", lambda fn, *args: fn(*args))
    started, waits = [], []
    monkeypatch.setattr(later.threading, "Thread", lambda target, **kw: types.SimpleNamespace(start=lambda: started.append(target)))

    def sleep(s):
        waits.append(s)
        if len(waits) > rounds:
            raise Stop
    monkeypatch.setattr(later.time, "sleep", sleep)
    hook(plugin.m, "startup")()
    with pytest.raises(Stop):
        started[0]()
    assert waits == [15] + [later.TICK] * rounds


def test_the_loop_sends_and_wakes_what_is_due(plugin, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    sent = []
    monkeypatch.setattr(later.service, "send", lambda user, payload, files: sent.append(payload["subject"]) or {"ok": True})
    due = _store(1)
    db.run("UPDATE plugin_later_sends SET user_id=2 WHERE id=?", (_store(1, {**MSG, "subject": "Gone"}),))   # nobody to send for
    later_one = _store(2_000_000_000, {**MSG, "subject": "Not yet"})
    put("INBOX", 4)
    later.snooze(ME, 5, "INBOX", 4, 1)
    run_loop(monkeypatch, plugin, 1)
    assert sent == ["Hi"] and f"Sent scheduled message {due}" in caplog.text
    assert where()["folder"] == "INBOX" and [s["id"] for s in later.items(1)["sends"]] == [later_one]


def test_the_loop_reports_what_failed(plugin, monkeypatch, caplog):
    def fail(*args):
        raise HTTPException(502, "SMTP said no")
    monkeypatch.setattr(later.service, "send", fail)
    monkeypatch.setattr(later.service, "move", fail)
    sid = _store(1)
    put("INBOX", 4)
    db.run("""INSERT INTO plugin_later_snoozes(user_id, account_id, folder, snoozed_in, msgid, until, created)
              VALUES (1, 5, 'INBOX', 'INBOX', '<m1@x>', 1, 0), (2, 5, 'INBOX', 'INBOX', '<m1@x>', 1, 0)""")
    run_loop(monkeypatch, plugin, 1)
    assert f"Scheduled message {sid} failed: SMTP said no" in caplog.text
    assert "couldn't come back: SMTP said no" in caplog.text


def test_the_loop_survives_a_failed_round_and_waits_while_off(plugin, monkeypatch, caplog):
    def busy(*a, **k):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(later.db, "q", busy)
    run_loop(monkeypatch, plugin, 1)
    assert "Later: check failed" in caplog.text
    monkeypatch.setattr(plugin.m, "is_enabled", lambda pid: False)
    monkeypatch.setattr(later.db, "q", lambda *a, **k: pytest.fail("checked while off"))
    run_loop(monkeypatch, plugin, 1)


def test_routes(plugin, monkeypatch):
    route = plugin.route

    async def form(request):
        return dict(request), []
    monkeypatch.setattr(later, "_compose_form", form)
    at = int(time.time()) + 3600
    out = asyncio.run(route[("/send", "POST")](request={**MSG, "send_at": at}, user=ME))
    assert (out["ok"], out["send_at"]) == (True, at)
    sid = out["id"]
    assert [s["subject"] for s in route[("/items", "GET")](user=ME)["sends"]] == ["Hi"]
    assert plugin.m.mcp_tools["list_scheduled"]["fn"](ME, {}) == later.items(1)
    db.run("UPDATE plugin_later_sends SET status='failed', error='x' WHERE id=?", (sid,))
    assert route[("/send/{sid}/retry", "POST")](sid=sid, body={"send_at": at + 60}, user=ME) == {"ok": True}
    row = db.one("SELECT status, error, send_at FROM plugin_later_sends WHERE id=?", (sid,))
    assert tuple(row) == ("waiting", "", at + 60)
    route[("/send/{sid}/retry", "POST")](sid=sid, body={}, user=ME)                     # not failed: left as it is
    assert db.one("SELECT send_at FROM plugin_later_sends WHERE id=?", (sid,))["send_at"] == at + 60
    monkeypatch.setattr(later.service, "save_draft", lambda user, payload, files: {"ok": True, "draft": 1})
    assert route[("/send/{sid}/edit", "POST")](sid=sid, user=ME) == {"ok": True, "draft": 1}
    sid = _store(at)
    monkeypatch.setattr(later.service, "send", lambda user, payload, files: {"ok": True})
    assert route[("/send/{sid}/now", "POST")](sid=sid, user=ME) == {"ok": True}
    put("INBOX", 4)
    z = route[("/snooze", "POST")](body={"account": 5, "folder": "INBOX", "uid": 4, "until": at}, user=ME)
    assert route[("/snooze/{zid}/wake", "POST")](zid=z["id"], user=ME)["found"] is True
