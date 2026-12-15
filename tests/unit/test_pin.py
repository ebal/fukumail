"""Pin to top: pins follow a message by its Message-ID, stay per folder and per person,
are hidden once the message leaves, and are forgotten when the folder is fully cached."""
import time
import types

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail import db
from fukumail.plugins import PluginAPI, PluginManager

pn = load_plugin("pin")
NOW = int(time.time())
USER = types.SimpleNamespace(id=1, email="me@example.com", prefs={})
OTHER = types.SimpleNamespace(id=2, email="you@example.com", prefs={})


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.conn().executescript(pn.SCHEMA)
    for uid, email in ((1, "me@example.com"), (2, "you@example.com")):
        db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (?, ?, '', '{}')", (uid, email))
    for aid, uid in ((5, 1), (7, 2)):
        db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
                  VALUES (?, ?, ?, 'a', 'imap', '{}', '{}', x'00')""", (aid, uid, f"a{aid}@example.com"))
    complete = set()
    monkeypatch.setattr(pn.imap, "folder_complete", lambda aid, folder: (aid, folder) in complete)
    yield complete
    db._local.conn.close()
    db._local.conn = None


def put(aid, folder, uid, msgid, subject="Plans", flags=""):
    db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date, flags, thread)
              VALUES (?, ?, ?, ?, ?, '', 'ann@example.org', '[]', ?, ?, ?)""",
           (aid, folder, uid, msgid, subject, NOW - uid, flags, msgid))


def listed(user=USER, aid=5, folder="INBOX"):
    return [i["uid"] for i in pn.pinned_items(user, aid, folder)]


def test_pin_and_unpin(fresh):
    put(5, "INBOX", 1, "<a@x>")
    put(5, "INBOX", 2, "<b@x>")
    assert pn.pin(USER, 5, "INBOX", 1) == {"ok": True, "pinned": True}
    assert pn.is_pinned(1, 5, "INBOX", 1) and not pn.is_pinned(1, 5, "INBOX", 2)
    pn.pin(USER, 5, "INBOX", 2)
    assert listed() == [2, 1]                          # the newest pin first
    assert pn.pin(USER, 5, "INBOX", 2, pinned=False) == {"ok": True, "pinned": False}
    assert listed() == [1]
    pn.pin(USER, 5, "INBOX", 1)                        # pinning again is fine
    assert listed() == [1]


def test_items_look_like_list_items(fresh):
    put(5, "INBOX", 3, "<a@x>", subject="Visa", flags="\\Seen \\Flagged")
    pn.pin(USER, 5, "INBOX", 3)
    item = pn.pinned_items(USER, 5, "INBOX")[0]
    assert item["account"] == 5 and item["folder"] == "INBOX" and item["uid"] == 3
    assert item["subject"] == "Visa" and item["seen"] and item["flagged"] and item["tags"] == []


def test_a_pin_follows_the_message_id_when_uids_change(fresh):
    put(5, "INBOX", 1, "<a@x>")
    pn.pin(USER, 5, "INBOX", 1)
    db.run("UPDATE messages SET uid=41 WHERE account_id=5 AND uid=1")     # the server renumbered the folder
    assert listed() == [41]
    assert pn.is_pinned(1, 5, "INBOX", 41)


def test_a_message_without_an_id_is_pinned_by_uid(fresh):
    put(5, "INBOX", 9, "")
    pn.pin(USER, 5, "INBOX", 9)
    assert listed() == [9]


def test_pins_belong_to_one_folder(fresh):
    put(5, "INBOX", 1, "<a@x>")
    put(5, "Archive", 1, "<a@x>")                      # a copy elsewhere isn't pinned
    pn.pin(USER, 5, "INBOX", 1)
    assert listed(folder="Archive") == []
    assert not pn.is_pinned(1, 5, "Archive", 1)


def test_a_message_that_left_is_hidden_then_forgotten(fresh):
    put(5, "INBOX", 1, "<a@x>")
    pn.pin(USER, 5, "INBOX", 1)
    db.run("DELETE FROM messages WHERE account_id=5 AND uid=1")           # archived elsewhere
    assert listed() == []
    assert db.one("SELECT COUNT(*) n FROM plugin_pin_messages")["n"] == 1   # the cache may not have it yet
    fresh.add((5, "INBOX"))
    assert listed() == []
    assert db.one("SELECT COUNT(*) n FROM plugin_pin_messages")["n"] == 0   # the whole folder is cached: gone


def test_only_your_own(fresh):
    put(7, "INBOX", 1, "<a@x>")
    with pytest.raises(HTTPException) as e:
        pn.pin(USER, 7, "INBOX", 1)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        pn.pinned_items(USER, 7, "INBOX")
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        pn.pin(USER, 5, "INBOX", 99)                   # not here
    assert e.value.status_code == 404 and "isn't here" in e.value.detail


def test_too_many_pins_forget_the_oldest(fresh, monkeypatch):
    monkeypatch.setattr(pn, "MAX_PINS", 3)
    for uid in range(1, 6):
        put(5, "INBOX", uid, f"<m{uid}@x>")
        pn.pin(USER, 5, "INBOX", uid)
    assert listed() == [5, 4, 3]


def test_routes_and_tools(fresh):
    put(5, "INBOX", 1, "<a@x>")
    mgr = PluginManager()
    mgr.manifests["pin"] = {"id": "pin", "enabled_by_default": True}
    api = PluginAPI(mgr, mgr.manifests["pin"])
    pn.register(api)
    paths = {r.path for r in api.router.routes}
    assert {"/pinned", "/pin"} <= paths
    view = next(fn for pid, fn in mgr.hooks["message_view"] if pid == "pin")
    ctx = types.SimpleNamespace(user=USER)
    assert view(ctx, None, {"account": 5, "folder": "INBOX", "uid": 1}) == {"pinned": False}
    pn.pin(USER, 5, "INBOX", 1)
    assert view(ctx, None, {"account": 5, "folder": "INBOX", "uid": 1}) == {"pinned": True}
    assert {"pin_message", "list_pinned"} <= set(mgr.mcp_tools)
    with pytest.raises(HTTPException) as e:
        pn._which({"account": 5, "folder": "INBOX"})
    assert e.value.status_code == 400
