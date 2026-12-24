"""Mute a conversation: muting archives the thread's Inbox mail, new replies skip the
Inbox, Undo brings mail back, and push stays quiet for muted conversations."""
import threading
import time
import types

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail import db
from fukumail.plugins import PluginAPI, PluginManager

mu = load_plugin("mute")
push = load_plugin("push")
NOW = int(time.time())
USER = types.SimpleNamespace(id=1, email="me@example.com", prefs={})
OTHER = types.SimpleNamespace(id=2, email="you@example.com", prefs={})


def acc(aid, user_id=1):
    return types.SimpleNamespace(id=aid, user_id=user_id, protocol="imap")


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.conn().executescript(mu.SCHEMA)
    db.conn().executescript(push.SCHEMA)
    for uid, email in ((1, "me@example.com"), (2, "you@example.com")):
        db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (?, ?, '', '{}')", (uid, email))
    for aid, uid in ((5, 1), (6, 1), (7, 2)):
        db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
                  VALUES (?, ?, ?, 'a', 'imap', '{}', '{}', x'00')""", (aid, uid, f"a{aid}@example.com"))
    server = FakeServer()
    monkeypatch.setattr(mu, "sync_and_notify", lambda *a, **k: None)
    monkeypatch.setattr(mu.accounts, "backend", lambda a: server)
    monkeypatch.setattr(mu, "service", server)
    yield server
    db._local.conn.close()
    db._local.conn = None


class FakeServer:
    """Stands in for both the mail backend and service: a move gives the copies new UIDs,
    as IMAP does, and the cache follows at once (as the sync after a move would)."""

    def __init__(self):
        self.moves = []

    def action_folder(self, user, acc, be, role):
        return "Archive"

    def archive(self, user, account_id, folder, uids):
        return self.move(user, account_id, folder, uids, "Archive")

    def move(self, user, account_id, folder, uids, dest):
        self.moves.append((account_id, folder, sorted(uids), dest))
        top = db.one("SELECT MAX(uid) n FROM messages WHERE account_id=? AND folder=?", (account_id, dest))["n"] or 0
        for n, uid in enumerate(sorted(uids), 1):
            db.run("UPDATE messages SET folder=?, uid=? WHERE account_id=? AND folder=? AND uid=?",
                   (dest, top + 100 + n, account_id, folder, uid))
        return {"ok": True}


def put(aid, folder, uid, msgid, thread=None, subject="Plans", flags="", date=NOW):
    db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date, flags, thread)
              VALUES (?, ?, ?, ?, ?, '', 'ann@example.org', '[]', ?, ?, ?)""",
           (aid, folder, uid, msgid, subject, date, flags, thread or msgid))     # as the cache stores it


def where(aid, msgid):
    return db.one("SELECT folder FROM messages WHERE account_id=? AND msgid=?", (aid, msgid))["folder"]


def test_muting_archives_the_conversation_in_every_account(fresh):
    put(5, "INBOX", 1, "<root@x>")                          # the first message: its own id is the thread
    put(5, "INBOX", 2, "<r1@x>", "<root@x>")
    put(6, "INBOX", 3, "<r2@x>", "<root@x>")                # the same conversation in another account
    put(5, "INBOX", 4, "<other@x>", subject="Lunch")        # another conversation stays
    r = mu.mute(USER, 5, "INBOX", 2)
    assert r["thread"] == "<root@x>" and r["archived"] == 3 and r["subject"] == "Plans"
    assert [where(5, m) for m in ("<root@x>", "<r1@x>", "<other@x>")] == ["Archive", "Archive", "INBOX"]
    assert where(6, "<r2@x>") == "Archive"
    assert [m["subject"] for m in mu.listing(1)] == ["Plans"]
    assert mu.muted_threads(1, ["<root@x>", "<nope@x>"]) == {"<root@x>"}
    assert mu.muted_threads(2, ["<root@x>"]) == set()        # one person's mute is theirs alone


def test_rows_cached_before_threading_use_their_own_id(fresh):
    put(5, "INBOX", 1, "<root@x>")
    db.run("UPDATE messages SET thread='' WHERE uid=1")       # the column's default for old rows
    r = mu.mute(USER, 5, "INBOX", 1)
    assert r["thread"] == "<root@x>" and r["archived"] == 1 and where(5, "<root@x>") == "Archive"


def test_muting_from_archive_mutes_without_moving(fresh):
    put(5, "Archive", 9, "<root@x>")
    r = mu.mute(USER, 5, "Archive", 9)
    assert r["archived"] == 0 and fresh.moves == [] and mu.has_muted(1)


def test_new_replies_skip_the_inbox(fresh):
    put(5, "Archive", 9, "<root@x>")
    mu.mute(USER, 5, "Archive", 9)
    put(5, "INBOX", 10, "<old@x>", subject="Older mail")
    put(5, "INBOX", 11, "<r3@x>", "<root@x>")
    put(5, "INBOX", 12, "<new@x>", subject="Hello")
    assert mu.skip_inbox(USER, acc(5), 2) == 1               # only the newest two are new
    assert where(5, "<r3@x>") == "Archive" and where(5, "<new@x>") == "INBOX" and where(5, "<old@x>") == "INBOX"
    # Still unread: muting files replies away, it doesn't read them for you.
    assert db.one("SELECT flags FROM messages WHERE msgid='<r3@x>'")["flags"] == ""
    assert mu.skip_inbox(USER, acc(5), 5) == 0               # nothing muted left in the Inbox


def test_undo_brings_back_what_muting_archived(fresh):
    put(5, "INBOX", 1, "<root@x>")
    put(5, "INBOX", 2, "<r1@x>", "<root@x>")
    put(5, "Archive", 3, "<r0@x>", "<root@x>")              # archived before: stays there
    mu.mute(USER, 5, "INBOX", 1)
    r = mu.unmute(USER, "<root@x>", undo=True)
    assert r["back"] == 2 and not mu.has_muted(1)
    assert [where(5, m) for m in ("<root@x>", "<r1@x>", "<r0@x>")] == ["INBOX", "INBOX", "Archive"]


def test_plain_unmute_moves_nothing(fresh):
    put(5, "INBOX", 1, "<root@x>")
    mu.mute(USER, 5, "INBOX", 1)
    moves = len(fresh.moves)
    assert mu.unmute(USER, "<root@x>")["back"] == 0 and len(fresh.moves) == moves
    with pytest.raises(HTTPException) as e:
        mu.unmute(USER, "<root@x>")
    assert e.value.status_code == 404


def test_refuses_other_peoples_accounts_and_missing_messages(fresh):
    put(7, "INBOX", 1, "<theirs@x>")
    with pytest.raises(HTTPException) as e:
        mu.mute(USER, 7, "INBOX", 1)
    assert e.value.status_code == 404 and not mu.has_muted(1)
    with pytest.raises(HTTPException) as e:
        mu.mute(USER, 5, "INBOX", 99)
    assert e.value.status_code == 404


def test_keeps_the_newest_mutes_only(fresh, monkeypatch):
    monkeypatch.setattr(mu, "MAX_MUTED", 2)
    for n in range(3):
        put(5, "Archive", n + 1, f"<t{n}@x>")
        db.run("UPDATE plugin_mute_threads SET muted=muted-10")         # each earlier mute is older
        mu.mute(USER, 5, "Archive", n + 1)
    assert mu.muted_threads(1, ["<t0@x>", "<t1@x>", "<t2@x>"]) == {"<t1@x>", "<t2@x>"}


def test_the_reader_knows_whether_it_is_muted(fresh):
    m = PluginManager()
    m.manifests["mute"] = {"id": "mute", "enabled_by_default": True}
    api = PluginAPI(m, m.manifests["mute"])
    mu.register(api)
    view = next(fn for pid, fn in m.hooks["message_view"] if pid == "mute")
    put(5, "INBOX", 1, "<root@x>")
    ctx = types.SimpleNamespace(user=USER)
    msg = {"account": 5, "folder": "INBOX", "uid": 1}
    assert view(ctx, None, msg) == {"thread": "<root@x>", "muted": False}
    mu.mute(USER, 5, "INBOX", 1)
    assert view(ctx, None, {"account": 5, "folder": "Archive", "uid": 101}) == {"thread": "<root@x>", "muted": True}
    assert view(ctx, None, {"account": 5, "folder": "INBOX", "uid": 55}) is None


def test_push_stays_quiet_for_muted_conversations(fresh, monkeypatch):
    m = PluginManager()
    m.manifests["push"] = {"id": "push", "enabled_by_default": True}
    push.register(PluginAPI(m, m.manifests["push"]))
    hook = next(fn for pid, fn in m.hooks["new_mail"] if pid == "push")
    db.run("INSERT INTO plugin_push_subs(user_id, endpoint, p256dh, auth, created) VALUES (1, 'https://p.example/1', 'k', 'a', 0)")
    sent = []

    class Now:
        def __init__(self, target, args, **kw):
            self.target, self.args = target, args

        def start(self):
            sent.append(self.args[1])
    monkeypatch.setattr(push.threading, "Thread", Now)
    monkeypatch.setattr(push.plugins, "exported", lambda pid: {"muted_threads": mu.muted_threads} if pid == "mute" else {})
    put(5, "Archive", 9, "<root@x>")
    mu.mute(USER, 5, "Archive", 9)

    put(5, "INBOX", 10, "<r1@x>", "<root@x>")
    hook(acc(5), "INBOX", 1)
    assert sent == []                                        # only a muted reply: no notification
    put(5, "INBOX", 11, "<hi@x>", subject="Hello there")
    hook(acc(5), "INBOX", 2)
    assert len(sent) == 1 and "Hello there" in str(sent[0]) and "Plans" not in str(sent[0])


def test_one_persons_slow_mail_server_does_not_hold_up_the_others(fresh, monkeypatch):
    put(7, "INBOX", 1, "<y1@x>")
    stuck, go = threading.Event(), threading.Event()

    def slow(user, a, thread, uids=None):
        if user.id == 1:
            stuck.set()
            go.wait(5)
        return []

    put(5, "INBOX", 1, "<m1@x>")
    monkeypatch.setattr(mu, "archive_thread", slow)
    t = threading.Thread(target=lambda: mu.mute(types.SimpleNamespace(id=1), 5, "INBOX", 1), daemon=True)
    t.start()
    assert stuck.wait(3)
    done = threading.Event()
    threading.Thread(target=lambda: (mu.mute(types.SimpleNamespace(id=2), 7, "INBOX", 1), done.set()), daemon=True).start()
    waited = done.wait(2)
    go.set()
    t.join(5)
    assert waited
def registered_mute(monkeypatch):
    m = PluginManager()
    m.manifests["mute"] = {"id": "mute", "enabled_by_default": True}
    api = PluginAPI(m, m.manifests["mute"])
    mu.register(api)

    class Now:                                               # the background run, at once
        def __init__(self, target, args, **kw):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)
    monkeypatch.setattr(mu.threading, "Thread", Now)
    monkeypatch.setattr(mu, "_load_user", lambda uid, why: {1: USER, 2: OTHER}.get(uid))
    return m, api


def test_new_inbox_mail_is_archived_after_a_sync(fresh, monkeypatch):
    m, _ = registered_mute(monkeypatch)
    new_mail = next(fn for pid, fn in m.hooks["new_mail"] if pid == "mute")
    put(5, "INBOX", 10, "<r1@x>", "<root@x>")
    new_mail(acc(5), "INBOX", 1)
    assert where(5, "<r1@x>") == "INBOX" and fresh.moves == []    # nothing muted: not even looked at
    put(5, "Archive", 9, "<root@x>")
    mu.mute(USER, 5, "Archive", 9)
    fresh.moves.clear()
    new_mail(acc(5), "Sent", 1)
    new_mail(types.SimpleNamespace(id=5, user_id=1, protocol="pop3"), "INBOX", 1)
    new_mail(acc(5, user_id=9), "INBOX", 1)                  # nobody to act for
    assert fresh.moves == []
    new_mail(acc(5), "inbox", 1)
    assert where(5, "<r1@x>") == "Archive"


def test_mail_that_comes_in_before_the_first_is_looked_at_hides_nothing(fresh, monkeypatch):
    m, _ = registered_mute(monkeypatch)
    new_mail = next(fn for pid, fn in m.hooks["new_mail"] if pid == "mute")
    put(5, "INBOX", 1, "<before@x>", subject="Older mail")
    put(5, "Archive", 9, "<root@x>")
    mu.mute(USER, 5, "Archive", 9)
    put(5, "INBOX", 10, "<r1@x>", "<root@x>")                # synced alone: count is 1...
    put(5, "INBOX", 11, "<hello@x>", subject="Hello")        # ...but this came before the thread ran
    new_mail(acc(5), "INBOX", 1)
    new_mail(acc(5), "INBOX", 1)
    assert where(5, "<r1@x>") == "Archive" and where(5, "<hello@x>") == "INBOX" and where(5, "<before@x>") == "INBOX"


def test_a_failed_archive_leaves_the_mail_in_the_inbox(fresh, monkeypatch, caplog):
    m, _ = registered_mute(monkeypatch)
    new_mail = next(fn for pid, fn in m.hooks["new_mail"] if pid == "mute")
    put(5, "Archive", 9, "<root@x>")
    mu.mute(USER, 5, "Archive", 9)
    put(5, "INBOX", 10, "<r1@x>", "<root@x>")

    def down(*a):
        raise OSError("connection reset")
    monkeypatch.setattr(fresh, "archive", down)
    new_mail(acc(5), "INBOX", 1)
    assert where(5, "<r1@x>") == "INBOX" and "archiving new mail failed" in caplog.text


def test_undo_skips_an_account_removed_since(fresh):
    put(5, "INBOX", 1, "<root@x>")
    put(6, "INBOX", 2, "<r1@x>", "<root@x>")
    mu.mute(USER, 5, "INBOX", 1)
    db.run("DELETE FROM accounts WHERE id=6")
    assert mu.unmute(USER, "<root@x>", undo=True)["back"] == 1
    assert mu.muted_threads(1, []) == set() and mu.muted_threads(1, [None, ""]) == set()


def test_routes(fresh, monkeypatch):
    _, api = registered_mute(monkeypatch)
    route = {r.path: r.endpoint for r in api.router.routes}
    put(5, "INBOX", 1, "<root@x>")
    for bad in ({}, {"account": "five", "folder": "INBOX", "uid": 1}, {"account": 5, "folder": "INBOX", "uid": None}):
        with pytest.raises(HTTPException) as e:
            route["/mute"](body=bad, user=USER)
        assert e.value.status_code == 400
    assert route["/mute"](body={"account": "5", "folder": "INBOX", "uid": "1"}, user=USER)["archived"] == 1
    assert [(t["thread"], t["subject"]) for t in route["/muted"](user=USER)["muted"]] == [("<root@x>", "Plans")]
    assert route["/muted"](user=OTHER) == {"muted": []}
    assert route["/unmute"](body={"thread": "<root@x>", "undo": 1}, user=USER) == {"ok": True, "back": 1}
    assert where(5, "<root@x>") == "INBOX"


def test_tool(fresh, monkeypatch):
    m, _ = registered_mute(monkeypatch)
    tool = m.mcp_tools["mute_conversation"]["fn"]
    put(5, "INBOX", 1, "<root@x>")
    put(7, "INBOX", 1, "<theirs@x>")
    with pytest.raises(HTTPException) as e:
        tool(USER, {"account": 5, "folder": "INBOX"})
    assert e.value.status_code == 400
    assert tool(USER, {"account": 5, "folder": "INBOX", "uid": 1})["archived"] == 1
    uid = db.one("SELECT uid FROM messages WHERE msgid='<root@x>'")["uid"]
    assert tool(USER, {"account": 5, "folder": "Archive", "uid": uid, "mute": False}) == {"ok": True, "back": 0}
    for args in ({"account": 5, "folder": "INBOX", "uid": 77, "mute": False}, {"account": 7, "folder": "INBOX", "uid": 1, "mute": False}):
        with pytest.raises(HTTPException) as e:
            tool(USER, args)
        assert e.value.status_code == 404
