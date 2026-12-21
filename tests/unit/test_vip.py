"""VIP senders: the list per person, its limits, the reader's answer, and push notifying only
about VIP mail when a person asks for that."""
import time
import types

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail import db
from fukumail.plugins import PluginAPI, PluginManager, Storage

vp = load_plugin("vip")
push = load_plugin("push")
NOW = int(time.time())
USER = types.SimpleNamespace(id=1, email="me@example.com", prefs={})
OTHER = types.SimpleNamespace(id=2, email="you@example.com", prefs={})


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.conn().executescript(vp.SCHEMA)
    db.conn().executescript(push.SCHEMA)
    for uid, email in ((1, "me@example.com"), (2, "you@example.com")):
        db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (?, ?, '', '{}')", (uid, email))
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES (5, 1, 'a5@example.com', 'a', 'imap', '{}', '{}', x'00')""")
    yield
    db._local.conn.close()
    db._local.conn = None


def test_add_and_remove(fresh):
    assert vp.set_vip(USER, "  Ann@Example.org ", name="Ann") == {"ok": True, "email": "ann@example.org", "vip": True}
    assert vp.vips(1) == {"ann@example.org"}
    assert vp.vips(1, ["ANN@example.org", "bob@example.org"]) == {"ann@example.org"}
    assert vp.listing(1)[0]["name"] == "Ann"
    vp.set_vip(USER, "ann@example.org")                     # again: still one, the name kept
    assert [v["name"] for v in vp.listing(1)] == ["Ann"]
    assert vp.set_vip(USER, "ann@example.org", vip=False)["vip"] is False
    assert vp.vips(1) == set()


def test_each_person_has_their_own(fresh):
    vp.set_vip(USER, "ann@example.org")
    assert vp.vips(2) == set()
    with pytest.raises(HTTPException) as e:
        vp.set_vip(OTHER, "ann@example.org", vip=False)
    assert e.value.status_code == 404


def test_bad_addresses_and_the_limit(fresh, monkeypatch):
    for bad in ("", "ann", "ann@", "a b@example.org", "<ann@example.org>", None):
        with pytest.raises(HTTPException) as e:
            vp.set_vip(USER, bad)
        assert e.value.status_code == 400
    monkeypatch.setattr(vp, "MAX_VIPS", 2)
    vp.set_vip(USER, "a@example.org")
    vp.set_vip(USER, "b@example.org")
    with pytest.raises(HTTPException) as e:
        vp.set_vip(USER, "c@example.org")
    assert e.value.status_code == 400 and "up to 2" in e.value.detail
    vp.set_vip(USER, "b@example.org", name="Bea")           # one already there is fine
    assert {v["email"]: v["name"] for v in vp.listing(1)}["b@example.org"] == "Bea"


def test_push_filter_only_when_asked(fresh):
    vp.set_vip(USER, "ann@example.org")
    rows = [{"from_addr": "Ann@Example.org"}, {"from_addr": "shop@example.org"}, {"from_addr": None}]
    assert vp.push_filter(1, rows) == rows                  # off: everyone notifies
    Storage("vip", 1).set("settings", {"push_only": True})
    assert vp.push_filter(1, rows) == [rows[0]]


def register():
    m = PluginManager()
    m.manifests["vip"] = {"id": "vip", "enabled_by_default": True}
    api = PluginAPI(m, m.manifests["vip"])
    vp.register(api)
    return m, api


def test_reader_routes_and_tools(fresh):
    m, api = register()
    assert {"/", "/set", "/settings"} <= {r.path for r in api.router.routes}
    assert {"list_vips", "set_vip"} <= set(m.mcp_tools)
    view = next(fn for pid, fn in m.hooks["message_view"] if pid == "vip")
    ctx = types.SimpleNamespace(user=USER)
    msg = {"account": 5, "folder": "INBOX", "uid": 1, "from": {"name": "Ann", "email": "Ann@example.org"}}
    assert view(ctx, None, msg) == {"email": "ann@example.org", "vip": False}
    vp.set_vip(USER, "ann@example.org")
    assert view(ctx, None, msg) == {"email": "ann@example.org", "vip": True}
    assert view(ctx, None, {"from": {}}) is None


def put(uid, sender, subject):
    db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date, flags, thread)
              VALUES (5, 'INBOX', ?, ?, ?, '', ?, '[]', ?, '', '')""", (uid, f"<m{uid}@x>", subject, sender, NOW))


def test_push_notifies_only_about_vips_when_asked(fresh, monkeypatch):
    m = PluginManager()
    m.manifests["push"] = {"id": "push", "enabled_by_default": True}
    push.register(PluginAPI(m, m.manifests["push"]))
    hook = next(fn for pid, fn in m.hooks["new_mail"] if pid == "push")
    db.run("INSERT INTO plugin_push_subs(user_id, endpoint, p256dh, auth, created) VALUES (1, 'https://p.example/1', 'k', 'a', 0)")
    sent = []

    class Now:
        def __init__(self, target, args, **kw):
            self.args = args

        def start(self):
            sent.append(self.args[1])
    monkeypatch.setattr(push.threading, "Thread", Now)
    monkeypatch.setattr(push.plugins, "exported", lambda pid: {"push_filter": vp.push_filter} if pid == "vip" else {})
    acc = types.SimpleNamespace(id=5, user_id=1, protocol="imap")
    vp.set_vip(USER, "ann@example.org")

    put(1, "shop@example.org", "Sale")
    hook(acc, "INBOX", 1)
    assert len(sent) == 1                                   # "only VIPs" is off
    Storage("vip", 1).set("settings", {"push_only": True})
    put(2, "shop@example.org", "Another sale")
    hook(acc, "INBOX", 1)
    assert len(sent) == 1                                   # not a VIP: quiet
    put(3, "ann@example.org", "Dinner?")
    hook(acc, "INBOX", 2)
    assert len(sent) == 2 and "Dinner?" in str(sent[1]) and "sale" not in str(sent[1]).lower()


def test_routes_and_tools_answer_for_the_signed_in_person(fresh):
    m, api = register()
    route = {(r.path, next(iter(r.methods))): r.endpoint for r in api.router.routes}
    assert route[("/set", "POST")](body={"email": "Ann@example.org", "name": "Ann"}, user=USER)["vip"] is True
    assert route[("/settings", "POST")](body={"push_only": 1}, user=USER) == {"ok": True, "push_only": True}
    assert route[("/settings", "POST")](body={}, user=USER) == {"ok": True, "push_only": True}     # unchanged
    got = route[("/", "GET")](user=USER)
    assert ([v["email"] for v in got["vips"]], got["max"], got["push_only"]) == (["ann@example.org"], vp.MAX_VIPS, True)
    assert route[("/", "GET")](user=OTHER) == {"vips": [], "max": vp.MAX_VIPS, "push_only": False}
    assert route[("/set", "POST")](body={"email": "ann@example.org", "vip": False}, user=USER)["vip"] is False
    assert m.mcp_tools["set_vip"]["fn"](USER, {"email": "bob@example.org"}) == {"ok": True, "email": "bob@example.org", "vip": True}
    assert [v["email"] for v in m.mcp_tools["list_vips"]["fn"](USER, {})] == ["bob@example.org"]
    assert m.mcp_tools["set_vip"]["fn"](USER, {"email": "bob@example.org", "vip": False})["vip"] is False
    assert vp.vips(1, [None, ""]) == set()
