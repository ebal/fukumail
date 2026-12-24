"""Screener: who counts as known, sorting new mail, decisions with Sieve rules, Undo."""
import json
import logging
import time
import types

import pytest
from conftest import hook, load_plugin, registered
from fastapi import HTTPException

from fukumail import db
from fukumail.plugins import PluginAPI, PluginManager, Storage

scr = load_plugin("screener")
NOW = int(time.time())


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.conn().executescript(scr.SCHEMA)
    db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (1, 'me@example.com', 'Me', '{}')")
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES (5, 1, 'me@example.com', 'me@example.com', 'imap', '{}', '{}', x'00')""")
    monkeypatch.setattr(scr.plugins, "call", lambda *a, **k: [])          # no address book
    monkeypatch.setattr(scr, "sync_and_notify", lambda *a, **k: None)
    yield
    db._local.conn.close()
    db._local.conn = None


USER = types.SimpleNamespace(id=1, email="me@example.com", prefs={"identities": [{"email": "Alias@Example.com"}]})
ACC = types.SimpleNamespace(id=5, user_id=1, protocol="imap")


def put(folder, uid, sender, to=(), flags="", date=NOW):
    db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date, flags)
              VALUES (5, ?, ?, ?, 'Hi', '', ?, ?, ?, ?)""",
           (folder, uid, f"<{folder}.{uid}@x>", sender, json.dumps([{"name": "", "email": t} for t in to]), date, flags))


class FakeBackend:
    def __init__(self, folders=("INBOX", "Junk")):
        self.ids = list(folders)
        self.created = []

    def folders(self):
        return [{"id": f, "name": f, "delim": "/", "role": "junk" if f == "Junk" else None} for f in self.ids]

    def create_folder(self, name):
        self.ids.append(name)
        self.created.append(name)
        return name

    def role_folder(self, role, create_name=None):
        return next((f["id"] for f in self.folders() if f["role"] == role), create_name)


def test_known_senders(fresh):
    own = scr.own_addresses(USER)
    assert {"me@example.com", "alias@example.com"} <= own
    assert scr.is_known(USER, ACC, "alias@example.com", own)
    assert not scr.is_known(USER, ACC, "new@else.org", own)
    put("Archive", 1, "Old@Friend.org")                        # mail from them before (any case)
    assert scr.is_known(USER, ACC, "old@friend.org", own)
    put("Sent", 2, "me@example.com", to=["Pal@Mate.net"])     # I wrote to them
    assert scr.is_known(USER, ACC, "pal@mate.net", own)
    assert not scr.is_known(USER, ACC, "mate.net", own)


def test_held_folders_and_the_new_mail_itself_dont_count(fresh):
    own = scr.own_addresses(USER)
    put("New senders", 1, "spam@x.org")
    put("Junk", 1, "spam@x.org")
    put("INBOX", 7, "spam@x.org")
    assert not scr.is_known(USER, ACC, "spam@x.org", own, skip=["New senders", "Junk"], new_uids=[7])
    assert scr.is_known(USER, ACC, "spam@x.org", own, skip=["New senders"], new_uids=[7])   # Junk counts unless skipped


def test_address_book_counts(fresh, monkeypatch):
    monkeypatch.setattr(scr.plugins, "call", lambda name, ctx, q, n: [("dav", [{"name": "Ann", "email": "Ann@Book.org"}])])
    assert scr.is_known(USER, ACC, "ann@book.org", scr.own_addresses(USER))


def test_screen_new_sorts_only_fresh_unread_mail(fresh, monkeypatch):
    moves = []
    monkeypatch.setattr(scr.service, "move", lambda user, aid, folder, uids, dest: moves.append((folder, sorted(uids), dest)))
    put("Archive", 1, "friend@ok.org")
    put("INBOX", 10, "friend@ok.org")                      # known
    put("INBOX", 11, "first@new.org")                      # held
    put("INBOX", 12, "first@new.org")                      # held, same sender
    put("INBOX", 13, "read@new.org", flags="\\Seen")       # already read elsewhere: left alone
    put("INBOX", 14, "old@new.org", date=NOW - 86400)      # older than turning it on: left alone
    put("INBOX", 15, "bad@spam.org")                       # screened out: Junk
    scr._save(USER, "bad@spam.org", "out")
    be = FakeBackend()
    res = scr.screen_new(USER, ACC, be, 6, since=NOW - 60)
    assert res == {"held": 2, "junked": 1}
    assert ("INBOX", [11, 12], "New senders") in moves and ("INBOX", [15], "Junk") in moves
    assert be.created == ["New senders"]
    assert scr.accounts_store(1).get("folder:5") == "New senders"


def test_let_in_is_remembered(fresh, monkeypatch):
    monkeypatch.setattr(scr.service, "move", lambda *a: pytest.fail("moved a let-in sender"))
    scr._save(USER, "pal@mate.net", "in")
    put("INBOX", 20, "pal@mate.net")
    assert scr.screen_new(USER, ACC, FakeBackend(), 1, since=0) == {"held": 0, "junked": 0}


def test_waiting_groups_by_sender(fresh, monkeypatch):
    scr.accounts_store(1).set("folder:5", "New senders")
    put("New senders", 1, "A@new.org", date=NOW - 10)
    put("New senders", 2, "a@new.org", flags="\\Seen", date=NOW)
    put("New senders", 3, "b@new.org", date=NOW - 100)
    monkeypatch.setattr(scr, "imap_accounts", lambda uid: [ACC])
    w = scr.waiting(USER, sync=False)
    assert [s["email"] for s in w] == ["a@new.org", "b@new.org"]
    assert (w[0]["count"], w[0]["unread"], w[0]["messages"][0]["uid"]) == (2, 1, 2)


class FakeSieve:
    def __init__(self, available=True, fail=None):
        self.model = {"rules": [{"id": "mine", "name": "Mine", "actions": [{"type": "flag"}]}], "vacation": {"enabled": False}}
        self.available, self.fail, self.writes = available, fail, 0

    def read(self, user, account):
        return {"available": self.available, "model": json.loads(json.dumps(self.model))}

    def write(self, user, model, account):
        if self.fail:
            raise self.fail
        self.writes += 1
        self.model = model


def test_rules_are_added_once_and_removed(fresh, monkeypatch):
    sieve = FakeSieve()
    monkeypatch.setattr(scr.plugins, "exported", lambda pid: {"read": sieve.read, "write": sieve.write})
    assert scr.add_rule(USER, 5, "bad@spam.org", "Junk") == ""
    assert scr.add_rule(USER, 5, "bad@spam.org", "Junk") == ""
    ours = [r for r in sieve.model["rules"] if r["id"] == scr.rule_id("bad@spam.org")]
    assert len(ours) == 1 and len(sieve.model["rules"]) == 2
    assert ours[0]["conditions"] == [{"field": "from", "op": "address_is", "value": "bad@spam.org"}]
    assert ours[0]["actions"] == [{"type": "move", "folder": "Junk"}]
    scr.remove_rule(USER, 5, "bad@spam.org")
    assert [r["id"] for r in sieve.model["rules"]] == ["mine"]


def test_without_filters_it_says_so(fresh, monkeypatch):
    monkeypatch.setattr(scr.plugins, "exported", lambda pid: {})
    assert "Filters are off" in scr.add_rule(USER, 5, "x@y.org", "Junk")
    sieve = FakeSieve(available=False)
    monkeypatch.setattr(scr.plugins, "exported", lambda pid: {"read": sieve.read, "write": sieve.write})
    assert "no filters" in scr.add_rule(USER, 5, "x@y.org", "Junk")
    sieve = FakeSieve(fail=HTTPException(403, "This token may not send"))
    monkeypatch.setattr(scr.plugins, "exported", lambda pid: {"read": sieve.read, "write": sieve.write})
    assert "This token may not send" in scr.add_rule(USER, 5, "x@y.org", "Junk")


def test_bad_addresses_are_refused(fresh):
    for bad in ("", "nobody", "a@b", None):
        with pytest.raises(HTTPException) as e:
            scr.let_in(USER, bad)
        assert e.value.status_code == 400


def test_forget_unknown_sender_is_404(fresh):
    with pytest.raises(HTTPException) as e:
        scr.forget(USER, "who@x.org")
    assert e.value.status_code == 404


def test_exported_only_while_enabled(monkeypatch):
    m = PluginManager()
    m.manifests["a"] = {"id": "a", "enabled_by_default": True}
    api = PluginAPI(m, m.manifests["a"])
    m.apis["a"] = api
    api.export(read=len)
    assert m.exported("a") == {"read": len}
    monkeypatch.setattr(m, "is_enabled", lambda pid: False)
    assert m.exported("a") == {} and m.exported("missing") == {}


def test_let_in_then_undo_moves_the_same_mail_back(fresh, monkeypatch):
    def move(user, aid, folder, uids, dest):        # like a server: new UIDs in the new folder
        top = db.one("SELECT MAX(uid) n FROM messages WHERE account_id=5 AND folder=?", (dest,))["n"] or 0
        for n, uid in enumerate(sorted(uids), 1):
            db.run("UPDATE messages SET folder=?, uid=? WHERE account_id=5 AND folder=? AND uid=?", (dest, top + 100 + n, folder, uid))
    monkeypatch.setattr(scr.service, "move", move)
    monkeypatch.setattr(scr, "imap_accounts", lambda uid: [ACC])
    monkeypatch.setattr(scr.accounts, "backend", lambda acc: FakeBackend(("INBOX", "Junk", "New senders")))
    monkeypatch.setattr(scr.accounts, "get", lambda uid, aid: ACC)
    scr.accounts_store(1).set("folder:5", "New senders")
    put("INBOX", 3, "new@x.org")                       # theirs, already in the Inbox: Undo must leave it
    put("New senders", 1, "new@x.org")
    put("New senders", 2, "New@X.org")
    assert scr.let_in(USER, "new@x.org")["moved"] == 2
    assert scr.decision(1, "new@x.org") == "in"
    assert db.one("SELECT COUNT(*) n FROM messages WHERE folder='INBOX'")["n"] == 3
    assert scr.forget(USER, "new@x.org", undo=True) == {"ok": True, "back": 2}
    assert scr.decision(1, "new@x.org") is None
    assert [r["uid"] for r in db.q("SELECT uid FROM messages WHERE folder='INBOX'")] == [3]
    assert db.one("SELECT COUNT(*) n FROM messages WHERE folder='New senders'")["n"] == 2


def test_older_rules_become_exact(fresh, monkeypatch):
    """Rules from before 0.31 matched "contains" (xbad@spam.org for bad@spam.org): the next
    write turns them into an address match. Other rules are left alone."""
    sieve = FakeSieve()
    sieve.model["rules"].append({"id": scr.rule_id("old@spam.org"), "name": "Screened out: old@spam.org", "match": "all",
                                 "conditions": [{"field": "from", "op": "contains", "value": "old@spam.org"}],
                                 "actions": [{"type": "move", "folder": "Junk"}]})
    sieve.model["rules"][0]["conditions"] = [{"field": "from", "op": "contains", "value": "boss@work.org"}]
    monkeypatch.setattr(scr.plugins, "exported", lambda pid: {"read": sieve.read, "write": sieve.write})
    assert scr.add_rule(USER, 5, "new@spam.org", "Junk") == ""
    ops = {r["id"]: r["conditions"][0]["op"] for r in sieve.model["rules"]}
    assert ops == {"mine": "contains", scr.rule_id("old@spam.org"): "address_is", scr.rule_id("new@spam.org"): "address_is"}


def test_let_in_a_whole_domain(fresh, monkeypatch):
    def move(user, aid, folder, uids, dest):
        top = db.one("SELECT MAX(uid) n FROM messages WHERE account_id=5 AND folder=?", (dest,))["n"] or 0
        for n, uid in enumerate(sorted(uids), 1):
            db.run("UPDATE messages SET folder=?, uid=? WHERE account_id=5 AND folder=? AND uid=?", (dest, top + 100 + n, folder, uid))
    monkeypatch.setattr(scr.service, "move", move)
    monkeypatch.setattr(scr, "imap_accounts", lambda uid: [ACC])
    monkeypatch.setattr(scr.accounts, "backend", lambda acc: FakeBackend(("INBOX", "Junk", "New senders")))
    monkeypatch.setattr(scr.accounts, "get", lambda uid, aid: ACC)
    scr.accounts_store(1).set("folder:5", "New senders")
    put("New senders", 1, "ana@work.example")
    put("New senders", 2, "Bob@Work.example")
    put("New senders", 3, "eve@notwork.example")          # ends in "work.example", but isn't at it
    put("New senders", 4, "zed@mail.work.example")        # a subdomain is another domain
    assert [s["domain"] for s in scr.waiting(USER, sync=False) if s["email"] == "ana@work.example"] == ["work.example"]
    assert scr.let_in(USER, "@Work.example")["moved"] == 2
    left = sorted(r["from_addr"] for r in db.q("SELECT from_addr FROM messages WHERE folder='New senders'"))
    assert left == ["eve@notwork.example", "zed@mail.work.example"]
    assert scr.decision(1, "new.person@work.example") == "in"      # later mail from anyone there
    assert scr.decision(1, "eve@notwork.example") is None
    scr._save(USER, "pest@work.example", "out")                      # one address of it can still be out
    assert scr.decision(1, "pest@work.example") == "out"
    assert scr.forget(USER, "@work.example", undo=True) == {"ok": True, "back": 2}
    assert scr.decision(1, "new.person@work.example") is None


def test_domains_that_cant_be_let_in(fresh):
    for bad, why in (("@gmail.com", "nearly everyone"), ("@nodot", "isn't a domain"), ("@a b.org", "isn't a domain")):
        with pytest.raises(HTTPException, match=why):
            scr.let_in(USER, bad)
    with pytest.raises(HTTPException, match="one address at a time"):
        scr.screen_out(USER, "@work.example")
    assert scr.domain_of("someone@GMAIL.com") == "" and scr.domain_of("a@work.example") == "work.example"


@pytest.fixture
def world(fresh, monkeypatch):
    """One IMAP account on a server with Inbox, Junk and New senders, Sieve filters, and moves
    that give the copies new UIDs, as a server does."""
    def move(user, aid, folder, uids, dest):
        top = db.one("SELECT MAX(uid) n FROM messages WHERE account_id=? AND folder=?", (aid, dest))["n"] or 0
        for n, uid in enumerate(sorted(uids), 1):
            db.run("UPDATE messages SET folder=?, uid=? WHERE account_id=? AND folder=? AND uid=?", (dest, top + 100 + n, aid, folder, uid))
    monkeypatch.setattr(scr.service, "move", move)
    server = FakeBackend(("INBOX", "Junk", "New senders"))
    monkeypatch.setattr(scr.accounts, "backend", lambda acc: server)
    sieve = FakeSieve()
    monkeypatch.setattr(scr.plugins, "exported", lambda pid: {"read": sieve.read, "write": sieve.write} if pid == "sieve" else {})
    scr.accounts_store(1).set("folder:5", "New senders")
    return sieve


def count(folder):
    return db.one("SELECT COUNT(*) n FROM messages WHERE folder=?", (folder,))["n"]


def test_screen_out_filters_and_junks_then_undo(world):
    put("New senders", 1, "bad@spam.org")
    put("New senders", 2, "Bad@spam.org")
    assert scr.screen_out(USER, "Bad@Spam.org") == {"ok": True, "moved": 2, "filter": True, "note": ""}
    assert scr.rule_id("bad@spam.org") in [r["id"] for r in world.model["rules"]]
    assert scr.decided(1)[0]["filters"] == [5] and (count("Junk"), count("New senders")) == (2, 0)
    assert scr.forget(USER, "bad@spam.org", undo=True) == {"ok": True, "back": 2}
    assert [r["id"] for r in world.model["rules"]] == ["mine"] and count("New senders") == 2


def test_letting_in_someone_screened_out_drops_their_filter(world):
    put("New senders", 1, "maybe@ok.org")
    scr.screen_out(USER, "maybe@ok.org")
    assert scr.let_in(USER, "maybe@ok.org") == {"ok": True, "moved": 0}      # their mail is in Junk now, not waiting
    assert [r["id"] for r in world.model["rules"]] == ["mine"] and scr.decision(1, "maybe@ok.org") == "in"


def test_screen_out_without_filters_says_so(world, monkeypatch):
    monkeypatch.setattr(scr.plugins, "exported", lambda pid: {})
    res = scr.screen_out(USER, "bad@spam.org")
    assert (res["filter"], res["moved"]) == (False, 0) and "Filters are off" in res["note"]


def test_screen_out_needs_an_imap_account(world):
    db.run("UPDATE accounts SET protocol='pop3'")
    with pytest.raises(HTTPException, match="needs an IMAP account"):
        scr.screen_out(USER, "bad@spam.org")


def test_undo_skips_an_account_removed_since(world):
    put("New senders", 1, "bad@spam.org")
    scr.screen_out(USER, "bad@spam.org")
    db.run("DELETE FROM accounts WHERE id=5")
    assert scr.forget(USER, "bad@spam.org", undo=True) == {"ok": True, "back": 0}


def test_removing_a_rule_when_filters_cannot_be_read_or_written(world, monkeypatch):
    scr.add_rule(USER, 5, "bad@spam.org", "Junk")
    world.fail = HTTPException(503, "ManageSieve is down")
    scr.remove_rule(USER, 5, "bad@spam.org")                                 # quietly: the decision still goes
    world.available, world.fail = False, None
    scr.remove_rule(USER, 5, "bad@spam.org")
    monkeypatch.setattr(scr.plugins, "exported", lambda pid: {})
    scr.remove_rule(USER, 5, "bad@spam.org")
    assert world.writes == 1


def test_waiting_when_the_server_is_away(world, monkeypatch):
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES (6, 1, 'two@example.com', 'two', 'imap', '{}', '{}', x'00')""")      # never screened: no folder
    put("New senders", 1, "new@x.org")

    def down(*a, **k):
        raise OSError("connection refused")
    monkeypatch.setattr(scr, "sync_and_notify", down)
    assert [s["email"] for s in scr.waiting(USER)] == ["new@x.org"]


def test_nothing_fresh_to_sort(world):
    put("INBOX", 1, "new@x.org", flags="\\Seen")
    assert scr.screen_new(USER, ACC, FakeBackend(), 5, since=0) == {"held": 0, "junked": 0}


def test_an_address_book_that_is_down_knows_nobody(fresh, monkeypatch):
    def down(*a):
        raise TimeoutError()
    monkeypatch.setattr(scr.plugins, "call", down)
    assert not scr.is_known(USER, ACC, "ann@book.org", scr.own_addresses(USER))


def test_checks_for_a_waiting_message(fresh, monkeypatch):
    found = {"sender-trust": {"auth_level": "a", "auth": {"spf": "pass"}, "domain": {"name": "x.org", "grade": "A", "level": "a"}},
             "phishing-check": {"level": "warn", "warnings": [{"text": f"w{n}"} for n in range(5)]}}
    monkeypatch.setattr(scr.service, "get_message", lambda user, aid, folder, uid: {"plugins": found})
    monkeypatch.setattr(scr.plugins, "is_enabled", lambda pid: True)
    assert scr.checks(USER, 5, "New senders", 1) == {
        "auth_level": "a", "auth": {"spf": "pass"}, "domain": "x.org", "grade": "A", "domain_level": "a",
        "phishing_checked": True, "phishing": {"level": "warn", "warnings": ["w0", "w1", "w2"]}}
    found.clear()
    out = scr.checks(USER, 5, "New senders", 1)
    assert (out["auth"], out["domain"], out["phishing"]) == ({}, None, None)


@pytest.fixture
def plugin(world, monkeypatch):
    m, api = registered("screener", scr)

    class Now:
        def __init__(self, target, args, **kw):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)
    monkeypatch.setattr(scr.threading, "Thread", Now)
    monkeypatch.setattr(scr, "_load_user", lambda uid, why: USER if uid == 1 else None)
    route = {(r.path, next(iter(r.methods))): r.endpoint for r in api.router.routes}
    return types.SimpleNamespace(m=m, route=route, sieve=world)


def test_turning_it_on_and_off(plugin):
    me = plugin.route[("/me", "PUT")]
    with pytest.raises(HTTPException, match="on: true or false"):
        me(body={"on": "yes"}, user=USER)
    state = me(body={"on": True}, user=USER)
    assert (state["on"], state["imap"], state["filters"], state["waiting"]) == (True, True, True, [])
    since = Storage("screener", 1).get("since")
    assert since > NOW - 60 and plugin.route[("/state", "GET")](user=USER)["on"] is True
    assert me(body={"on": False}, user=USER)["on"] is False
    me(body={"on": True}, user=USER)
    assert Storage("screener", 1).get("since") >= since                    # from when it was turned on again
    db.run("UPDATE accounts SET protocol='pop3'")
    with pytest.raises(HTTPException, match="needs an IMAP account"):
        me(body={"on": True}, user=USER)


def test_new_mail_is_sorted_while_on(plugin, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    new_mail = hook(plugin.m, "new_mail")
    put("INBOX", 11, "first@new.org")
    new_mail(ACC, "INBOX", 1)
    assert count("New senders") == 0                                        # off
    plugin.route[("/me", "PUT")](body={"on": True}, user=USER)
    new_mail(types.SimpleNamespace(id=5, user_id=1, protocol="pop3"), "INBOX", 1)
    new_mail(ACC, "Sent", 1)
    assert count("New senders") == 0
    new_mail(ACC, "inbox", 1)
    assert count("New senders") == 1 and "held 1" in caplog.text
    put("INBOX", 12, "second@new.org")
    monkeypatch.setattr(scr.accounts, "backend", None)                      # the next round breaks
    new_mail(ACC, "INBOX", 1)
    assert "sorting new mail failed" in caplog.text and count("INBOX") == 1


def test_mail_that_comes_in_before_the_first_is_looked_at_hides_nothing(plugin):
    new_mail = hook(plugin.m, "new_mail")
    put("INBOX", 3, "early@bird.org")                                       # from before it was turned on
    plugin.route[("/me", "PUT")](body={"on": True}, user=USER)
    put("INBOX", 11, "first@new.org")                                       # synced alone: count is 1...
    put("INBOX", 12, "early@bird.org")                                      # ...but this came before the thread ran
    new_mail(ACC, "INBOX", 1)
    new_mail(ACC, "INBOX", 1)
    assert count("New senders") == 1 and count("INBOX") == 2                # early@bird.org was already known


def test_decide_forget_and_check_routes(plugin, monkeypatch):
    put("New senders", 1, "pal@ok.org")
    with pytest.raises(HTTPException, match="in or out"):
        plugin.route[("/decide", "POST")](body={"email": "pal@ok.org", "decision": "maybe"}, user=USER)
    assert plugin.route[("/decide", "POST")](body={"email": "pal@ok.org", "decision": "in"}, user=USER) == {"ok": True, "moved": 1}
    assert plugin.route[("/decide", "POST")](body={"email": "bad@spam.org", "decision": "out"}, user=USER)["filter"] is True
    assert plugin.route[("/forget", "POST")](body={"email": "pal@ok.org", "undo": True}, user=USER) == {"ok": True, "back": 1}
    monkeypatch.setattr(scr.service, "get_message", lambda user, aid, folder, uid: {"plugins": {}})
    assert plugin.route[("/check", "GET")](account=5, folder="New senders", uid=1, user=USER)["phishing"] is None


def test_agent_tools(plugin):
    tools = plugin.m.mcp_tools
    assert tools["list_new_senders"]["fn"](USER, {}) == {"on": False, "waiting": []}
    plugin.route[("/me", "PUT")](body={"on": True}, user=USER)
    put("New senders", 1, "pal@ok.org")
    assert [s["email"] for s in tools["list_new_senders"]["fn"](USER, {})["waiting"]] == ["pal@ok.org"]
    with pytest.raises(HTTPException, match="in or out"):
        tools["screen_sender"]["fn"](USER, {"email": "pal@ok.org"})
    assert tools["screen_sender"]["fn"](USER, {"email": "pal@ok.org", "decision": "in"})["moved"] == 1
    assert tools["screen_sender"]["fn"](USER, {"email": "bad@spam.org", "decision": "out"})["filter"] is True
