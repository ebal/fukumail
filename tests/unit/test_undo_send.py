"""Undo send: the delay people may pick, holding a message, taking it back, sending it on
time, saving it to Drafts when sending fails, and never sending twice after a restart."""
import asyncio
import json
import logging
import time
import types

import pytest
from conftest import endpoint, hook, load_plugin, registered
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
    us._tries.clear()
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
    assert sent == [] and us.status(ME, hid)["status"] == "maybe" and "restarted" in us.status(ME, hid)["result"]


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


@pytest.fixture
def drafts(monkeypatch):
    """Drafts, on a mail server that can be down."""
    box = types.SimpleNamespace(up=True, saved=[], tried=0)

    def keep(user, payload, files, why=None, maybe=None):
        box.tried += 1
        if not box.up:
            raise HTTPException(502, "connection refused")
        box.saved.append((payload, files, why, maybe))
    monkeypatch.setattr(us.service, "keep_unsent", keep)
    monkeypatch.setattr(us.service, "save_draft", keep)
    return box


def stopped_while_sending(**extra):
    hid, send_at = us.hold(ME, {**MSG, **extra}, FILES, 5, now=1_000_000)
    db.run("UPDATE plugin_undo_send SET status='sending' WHERE id=?", (hid,))
    us.after_restart()
    return hid, send_at


def test_a_message_cut_off_by_a_restart_is_kept_until_it_is_in_drafts(fresh, drafts, monkeypatch):
    monkeypatch.setattr(us.service, "send", lambda *a: pytest.fail("sent again"))
    hid, now = stopped_while_sending(send_id="x" * 32)
    drafts.up = False
    for later in (0, 1, 59, us.KEEP + 60, us.KEEP + 61, 86400):          # long after finished ones are cleared
        us.send_due(log, now=now + later)
        us.save_unsent(log, now=now + later)
    assert drafts.tried == 3 and count("plugin_undo_send_files") == 2    # not at every check
    drafts.up = True
    us.save_unsent(log, now=now + 2 * 86400)
    us.save_unsent(log, now=now + 3 * 86400)
    (payload, files, why, maybe), = drafts.saved
    assert payload["subject"] == "Hi" and files == FILES and maybe and "may or may not" in why
    assert us.status(ME, hid)["status"] == "maybe" and count("plugin_undo_send_files") == 0
    assert us.service.claim_send(ME, "x" * 32, wait=0)["unconfirmed"]    # a repeat isn't sent either
    us.send_due(log, now=now + 3 * 86400)
    assert count() == 0


def test_a_message_known_to_be_sent_is_not_a_draft(fresh, drafts, monkeypatch):
    """It went out and that was written down, just not in this table yet."""
    hid, _ = us.hold(ME, {**MSG, "send_id": "y" * 32}, FILES, 5, now=1_000_000)
    us.service.finish_send(ME, "y" * 32, {"ok": True})
    db.run("UPDATE plugin_undo_send SET status='sending' WHERE id=?", (hid,))
    us.after_restart()
    us.save_unsent(log)
    assert us.status(ME, hid)["status"] == "sent" and drafts.tried == 0 and count("plugin_undo_send_files") == 0


@pytest.mark.parametrize("maybe", [False, True])
def test_neither_sent_nor_saved_is_kept(fresh, drafts, monkeypatch, maybe):
    def fail(*a):
        raise HTTPException(502, "no answer") from (us.smtp.Unconfirmed("x") if maybe else None)
    monkeypatch.setattr(us.service, "send", fail)
    drafts.up = False
    hid, _ = us.hold(ME, {**MSG, "send_id": "z" * 32}, FILES, 5)
    us.send_due(log, now=time.time() + 10)
    s = us.status(ME, hid)
    assert s["status"] == ("maybe" if maybe else "failed") and "keeps it" in s["result"]
    assert bool(us.service.claim_send(ME, "z" * 32, wait=0)) is maybe    # sent again only if it surely wasn't sent
    drafts.up = True
    us.save_unsent(log, now=time.time())
    assert drafts.saved == []                                           # a minute later, not at once
    us.save_unsent(log, now=time.time() + 61)
    (_, files, _, unsure), = drafts.saved
    assert files == FILES and unsure is maybe


def test_a_save_still_running_is_not_started_twice(fresh, drafts):
    _, now = stopped_while_sending()
    jobs = []
    for _ in range(3):
        us.save_unsent(log, now=now, run=lambda fn, *a: jobs.append((fn, a)))
    assert len(jobs) == 1


def test_an_account_gone_for_good_is_given_up(fresh, drafts):
    _, now = stopped_while_sending()
    drafts.up = False
    us.save_unsent(log, now=now + us.GIVE_UP + 1)
    assert count() == 0 and count("plugin_undo_send_files") == 0
def test_a_hold_that_cannot_be_kept_frees_its_send_id(fresh, monkeypatch):
    released = []
    monkeypatch.setattr(us.service, "claim_send", lambda user, sid, wait=0: False)
    monkeypatch.setattr(us.service, "release_send", lambda user, sid: released.append(sid))

    def full(*a):
        raise OSError("database or disk is full")
    monkeypatch.setattr(us, "_store", full)
    with pytest.raises(OSError):
        us.hold(ME, {**MSG, "send_id": "send-0001"}, [], 10)
    assert released == ["send-0001"]


def test_a_send_id_already_used(fresh, monkeypatch):
    monkeypatch.setattr(us.service, "claim_send", lambda user, sid, wait=0: {"ok": True})
    with pytest.raises(HTTPException) as e:
        us.hold(ME, {**MSG, "send_id": "send-0001"}, [], 10)
    assert e.value.status_code == 409 and count() == 0


def test_the_person_is_gone_when_it_is_due(fresh, monkeypatch):
    monkeypatch.setattr(us, "_load_user", lambda uid, kind: None)
    monkeypatch.setattr(us.service, "save_draft", lambda *a: pytest.fail("nobody to save it for"))
    hid, send_at = us.hold(ME, MSG, FILES, 5, now=1_000_000)
    us.send_due(log, now=send_at)
    assert us.status(ME, hid)["result"] == "the account is gone" and count("plugin_undo_send_files") == 0


def test_saving_the_draft_fails_too(fresh, monkeypatch):
    def fail(user, payload, files):
        raise HTTPException(502, "SMTP said no")

    def no_draft(user, payload, files):
        raise OSError()
    monkeypatch.setattr(us.service, "send", fail)
    monkeypatch.setattr(us.service, "save_draft", no_draft)
    hid, send_at = us.hold(ME, MSG, [], 5, now=1_000_000)
    us.send_due(log, now=send_at)
    assert us.status(ME, hid)["result"] == "SMTP said no. Saving it to Drafts failed too (OSError): FukuMail keeps it and tries again."


@pytest.fixture
def plugin(fresh, monkeypatch):
    settings = {"seconds": 20}
    m, api = registered("undo-send", us, settings)
    monkeypatch.setattr(m, "is_enabled", lambda pid: True)
    return types.SimpleNamespace(m=m, api=api, settings=settings)


def test_the_routes(plugin, monkeypatch):
    checked = []
    monkeypatch.setattr(us.service, "check_may_send", lambda user: checked.append(user.id))

    async def form(request):
        return dict(request), FILES
    monkeypatch.setattr(us, "_compose_form", form)
    hold = endpoint(plugin.api, "/hold", "POST")
    out = asyncio.run(hold(request={**MSG, "undo_seconds": 5}, user=ME))
    assert (out["ok"], out["seconds"], checked) == (True, 5, [1])
    assert out["send_at"] - time.time() <= 5 and count("plugin_undo_send_files") == 2
    assert "undo_seconds" not in json.loads(db.one("SELECT payload FROM plugin_undo_send WHERE id=?", (out["id"],))["payload"])
    assert asyncio.run(hold(request=MSG, user=ME))["seconds"] == 20                 # the admin's delay
    assert endpoint(plugin.api, "/{hid}")(hid=out["id"], user=ME)["status"] == "waiting"
    assert endpoint(plugin.api, "/{hid}/undo", "POST")(hid=out["id"], user=ME) == {"ok": True}
    with pytest.raises(HTTPException) as e:
        endpoint(plugin.api, "/{hid}/undo", "POST")(hid=out["id"], user=ME)
    assert e.value.status_code == 409


class Stop(Exception):
    pass


def run_loop(monkeypatch, plugin, seconds):
    """The background loop for `seconds` one-second rounds."""
    monkeypatch.setattr(us.service, "in_background", lambda fn, *args: fn(*args))
    started, waits = [], []
    monkeypatch.setattr(us.threading, "Thread", lambda target, **kw: types.SimpleNamespace(start=lambda: started.append(target)))

    def sleep(s):
        waits.append(s)
        if len(waits) == seconds:
            raise Stop
    monkeypatch.setattr(us.time, "sleep", sleep)
    hook(plugin.m, "startup")()
    with pytest.raises(Stop):
        started[0]()
    assert waits == [1] * seconds


def test_the_loop_sends_while_on_and_survives_a_failure(plugin, monkeypatch, caplog):
    rounds = []

    def send_due(log, run):
        rounds.append(1)
        if len(rounds) == 1:
            raise RuntimeError("database is locked")
    monkeypatch.setattr(us, "send_due", send_due)
    run_loop(monkeypatch, plugin, 2)
    assert rounds == [1, 1] and "Undo send: check failed" in caplog.text
    monkeypatch.setattr(plugin.m, "is_enabled", lambda pid: False)
    run_loop(monkeypatch, plugin, 2)
    assert rounds == [1, 1]                                     # off: nothing is sent
