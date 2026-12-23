"""Junk report: reading a junk message, the scan, the numbers, maybe-not-spam and sharing."""
import json
import time
import types

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail import db
from fukumail.mail.imap import MessageGone

js = load_plugin("junk-stats")
phish = load_plugin("phishing-check")
trust = load_plugin("sender-trust")
NOW = int(time.time())
ACC = types.SimpleNamespace(id=5, user_id=1, protocol="imap", email="me@home.example")

SPAM_HTML = ('<p>You won!</p><a href="https://claim.prize-now.top/x?id=1">Claim</a>'
             '<a href="http://cdn.prize-now.top/img">more</a><a href="https://evil.example.ru/">go</a>'
             '<a href="mailto:x@y.z">mail</a><a href="https://home.example/unsub">unsubscribe</a>')


def raw(sender="Bank <alerts@bank-secure.example>", to="me@home.example", auth="mx.home.example; spf=fail; dkim=none; dmarc=fail (p=reject)",
        html=SPAM_HTML, received=None):
    received = received if received is not None else [
        "from mx2.home.example (mx2.home.example [10.0.0.2]) by mx.home.example",
        "from relay.home.example (relay.home.example [93.184.216.34]) by mx2.home.example",
        "from bad.host.example (bad.host.example [45.83.1.7]) by relay.home.example",
    ]
    head = "".join(f"Received: {r}\r\n" for r in received)
    return (f"{head}Authentication-Results: {auth}\r\nFrom: {sender}\r\nTo: {to}\r\nSubject: Prize\r\n"
            f"Message-ID: <x@y>\r\nMIME-Version: 1.0\r\nContent-Type: text/html; charset=utf-8\r\n\r\n{html}\r\n").encode()


@pytest.fixture
def helpers(monkeypatch):
    """The Phishing check's and Sender trust's helpers, as their plugins export them."""
    exported = {"phishing-check": {"links": phish.links, "registered": phish.registered},
                "sender-trust": {"auth": lambda parsed: trust._auth_results(parsed.get("auth_results") or [], [])}}
    monkeypatch.setattr(js.plugins, "exported", lambda pid: exported.get(pid, {}))


def test_examine_reads_auth_relay_links_and_recipient(helpers):
    f = js.examine(js.parse.parse_message(raw()), {"me@home.example"})
    assert (f["sender"], f["sender_domain"]) == ("alerts@bank-secure.example", "bank-secure.example")
    assert (f["spf"], f["dkim"], f["dmarc"]) == ("fail", "none", "fail")
    assert (f["relay_host"], f["relay_ip"]) == ("bad.host.example", "45.83.1.7")    # the provider's own hops are skipped
    assert f["link_domains"] == ["example.ru", "home.example", "prize-now.top"]        # each once; mailto isn't a link to a site
    assert f["links"] == 4
    assert f["to_mine"] == ["me@home.example"]


def test_examine_without_helper_plugins(monkeypatch):
    monkeypatch.setattr(js.plugins, "exported", lambda pid: {})
    f = js.examine(js.parse.parse_message(raw()), set())
    assert (f["spf"], f["dkim"], f["dmarc"]) == ("", "", "")                           # unknown, not "passed"
    assert "prize-now.top" in f["link_domains"]


def test_relay_without_public_hops():
    parsed = {"headers": [("Received", "from a (a [127.0.0.1]) by b.example"), ("Received", "from c (unknown [192.168.1.4])")]}
    assert js.relay(parsed) == ("", "")
    parsed = {"headers": [("Received", "from unknown (unknown [IPv6:2001:db8::1]) by mx.other.example"),
                          ("Received", "from x (x [8.8.8.8]) by y")]}
    assert js.relay(parsed) == ("", "8.8.8.8")                                         # documentation range isn't public


@pytest.fixture
def fresh(tmp_path, monkeypatch, helpers):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.conn().executescript(js.SCHEMA)
    db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (1, 'me@home.example', 'Me', ?)",
           (json.dumps({"identities": [{"email": "Alias@Home.example"}]}),))
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES (5, 1, 'me@home.example', 'me', 'imap', '{}', '{}', x'00')""")
    monkeypatch.setattr(js.accounts, "for_user", lambda uid: [ACC])
    js.store(1).set("junk:5", ["Junk"])
    yield
    db._local.conn.close()
    db._local.conn = None


def put(uid, sender, folder="Junk", date=NOW, size=5000, to="[]"):
    db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date, size)
              VALUES (5, ?, ?, ?, 'Hi', '', ?, ?, ?, ?)""", (folder, uid, f"<{uid}@x>", sender, to, date, size))


class FakeBackend:
    def __init__(self, bodies):
        self.bodies, self.fetched = bodies, []

    def fetch_raw(self, folder, uid):
        self.fetched.append(uid)
        if self.bodies.get(uid) is None:
            raise MessageGone("gone")
        return self.bodies[uid], ()


def test_own_addresses_include_identities(fresh):
    assert js.own_addresses(1) == {"me@home.example", "alias@home.example"}


def test_scan_records_junk_once_and_keeps_it_after_junk_is_emptied(fresh):
    put(1, "alerts@bank-secure.example")
    put(2, "x@spam.example", size=js.MAX_SIZE + 1)
    put(3, "gone@spam.example")
    put(4, "friend@ok.example", folder="INBOX")
    be = FakeBackend({1: raw()})
    assert js.scan_batch(1, ACC, be, pause=0, folders=["Junk"]) == 3
    assert js.scan_batch(1, ACC, be, pause=0, folders=["Junk"]) == 0                   # never twice
    assert be.fetched == [3, 1] or sorted(be.fetched) == [1, 3]                        # big one not downloaded, Inbox not read
    assert js.progress(1) == {"done": 3, "total": 3}
    db.run("DELETE FROM messages WHERE folder='Junk'")                                 # the server empties Junk
    s = js.stats(1, "7d")
    assert s["junk"] == 1 and s["spoofed"] == 1 and s["spoofed_share"] == 100
    assert [d["domain"] for d in s["link_domains"]][:1] in (["example.ru"], ["home.example"], ["prize-now.top"])
    assert {d["domain"]: d["yours"] for d in s["link_domains"]}["home.example"] is True
    assert s["sender_domains"] == [{"domain": "bank-secure.example", "messages": 1, "failed": 1, "verified": 0, "share": 100}]
    assert s["relays"][0]["server"] == "host.example" and s["relays"][0]["ips"] == ["45.83.1.7"]
    assert len(s["days"]) == 7 and s["days"][-1]["junk"] == 1


def test_a_lost_connection_does_not_skip_junk(fresh, monkeypatch):
    put(1, "alerts@bank-secure.example")

    class Down(FakeBackend):
        def fetch_raw(self, folder, uid):
            raise ConnectionResetError("the server went away")

    js.tries.clear()
    for _ in range(js.MAX_TRIES - 1):
        with pytest.raises(ConnectionResetError):
            js.scan_batch(1, ACC, Down({}), pause=0, folders=["Junk"])
    assert js.progress(1) == {"done": 0, "total": 1}
    assert js.scan_batch(1, ACC, FakeBackend({1: raw()}), pause=0, folders=["Junk"]) == 1
    assert js.stats(1, "7d")["junk"] == 1


def test_a_message_the_server_never_hands_over_is_skipped_in_the_end(fresh):
    put(1, "x@spam.example")
    be = FakeBackend({})
    be.fetch_raw = lambda folder, uid: 1 / 0
    js.tries.clear()
    for _ in range(js.MAX_TRIES - 1):
        with pytest.raises(ZeroDivisionError):
            js.scan_batch(1, ACC, be, pause=0, folders=["Junk"])
    assert js.scan_batch(1, ACC, be, pause=0, folders=["Junk"]) == 1
    assert js.progress(1) == {"done": 1, "total": 1}


def test_one_broken_account_does_not_stop_the_others(fresh, monkeypatch):
    accs = {1: types.SimpleNamespace(id=1, protocol="imap"), 2: types.SimpleNamespace(id=2, protocol="imap")}
    seen = []

    def backend(acc):
        if acc.id == 1:
            raise ConnectionRefusedError("down")
        return FakeBackend({})

    monkeypatch.setattr(js.Scanner, "users", lambda self: [1, 2])
    monkeypatch.setattr(js.accounts, "for_user", lambda uid: [accs[uid]])
    monkeypatch.setattr(js.accounts, "backend", backend)
    monkeypatch.setattr(js, "junk_folders", lambda *a: ["Junk"])
    monkeypatch.setattr(js, "sync_and_notify", lambda acc, folder, be: seen.append(acc.id))
    js.Scanner(types.SimpleNamespace(enabled=True)).round()
    assert seen == [2]


def test_periods(fresh):
    with pytest.raises(HTTPException):
        js.stats(1, "nonsense")
    assert len(js.stats(1, "30d")["days"]) == 30
    assert js.stats(1, "all")["days"] == []


def test_maybe_not_spam_needs_a_pass_and_someone_you_know(fresh):
    good = raw(sender="Anna <anna@friend.example>", auth="mx.home.example; spf=pass; dkim=pass; dmarc=pass", html="<p>Lunch?</p>")
    stranger = raw(sender="Shop <deals@shop.example>", auth="mx.home.example; spf=pass; dkim=pass; dmarc=pass", html="<p>Sale</p>")
    faked = raw(sender="Bob <bob@friend2.example>")
    put(1, "anna@friend.example")
    put(2, "deals@shop.example")
    put(3, "bob@friend2.example")
    put(10, "anna@friend.example", folder="INBOX", date=NOW - 86400)                    # mail from Anna outside Junk
    put(11, "me@home.example", folder="Sent", to=json.dumps([{"name": "", "email": "bob@friend2.example"}]))
    js.scan_batch(1, ACC, FakeBackend({1: good, 2: stranger, 3: faked}), pause=0, folders=["Junk"])
    out = js.maybe_not_spam(1)
    assert [s["email"] for s in out] == ["anna@friend.example"]                        # Bob is known but failed; the shop is a stranger
    assert out[0]["latest"] == {"account": 5, "folder": "Junk", "uid": 1}
    db.run("DELETE FROM messages WHERE uid=1")                                         # moved out of Junk: gone from the list
    assert js.maybe_not_spam(1) == []


def test_its_junk_hides_a_sender_for_good(fresh):
    good = raw(sender="Anna <anna@friend.example>", auth="mx.home.example; spf=pass; dkim=pass; dmarc=pass", html="<p>Win</p>")
    put(1, "anna@friend.example")
    put(10, "anna@friend.example", folder="INBOX", date=NOW - 86400)
    js.scan_batch(1, ACC, FakeBackend({1: good}), pause=0, folders=["Junk"])
    assert [s["email"] for s in js.maybe_not_spam(1)] == ["anna@friend.example"]
    assert js.hide_sender(1, " Anna@Friend.example ", "Anna") == {"ok": True, "email": "anna@friend.example", "hidden": True}
    assert js.maybe_not_spam(1) == []
    assert db.one("SELECT folder FROM messages WHERE uid=1")["folder"] == "Junk"        # the mail stays in Junk
    later = raw(sender="Anna <anna@friend.example>", auth="mx.home.example; spf=pass; dkim=pass; dmarc=pass", html="<p>Again</p>")
    put(2, "anna@friend.example")
    js.scan_batch(1, ACC, FakeBackend({1: good, 2: later}), pause=0, folders=["Junk"])
    assert js.maybe_not_spam(1) == []                                                   # new junk from her: still not asked
    assert list(js.hidden_senders(1)) == ["anna@friend.example"]
    js.hide_sender(1, "anna@friend.example", hide=False)                                # Show again
    assert [s["email"] for s in js.maybe_not_spam(1)] == ["anna@friend.example"]
    with pytest.raises(HTTPException) as e:
        js.hide_sender(1, "anna@friend.example", hide=False)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException) as e:
        js.hide_sender(1, "not an address")
    assert e.value.status_code == 400
    assert js.hidden_senders(2) == {}                                                   # per person


def test_hidden_senders_are_capped(fresh, monkeypatch):
    monkeypatch.setattr(js, "MAX_HIDDEN", 2)
    for n in range(3):
        js.hide_sender(1, f"s{n}@x.example")
        js.store(1).set("hidden", {k: {**v, "at": i} for i, (k, v) in enumerate(js.hidden_senders(1).items())})
    assert set(js.hidden_senders(1)) == {"s1@x.example", "s2@x.example"}


def test_share_leaves_out_everything_personal(fresh):
    put(1, "alerts@bank-secure.example")
    put(2, "me@home.example")                                                          # spam forged as you
    js.scan_batch(1, ACC, FakeBackend({1: raw(), 2: raw(sender="me@home.example")}), pause=0, folders=["Junk"])
    r = js.share(1, "7d")
    text = json.dumps(r) + js.as_markdown(r) + js.as_csv(r) + js.as_blocklist(r) + js.as_html(r)
    assert "home.example" not in text and "me@" not in text and "Prize" not in text
    assert "prize-now.top" in js.as_blocklist(r) and "prize-now[.]top" in js.as_markdown(r)
    assert "prize-now.top\"" not in js.as_html(r) and "href" not in js.as_html(r)      # nothing clickable
    assert js.as_csv(r).splitlines()[0] == "kind,name,messages,share,detail"
    assert r["junk"] == 2


def test_html_escapes_what_spam_controls(fresh):
    r = {"title": "Junk mail report", "made_with": "FukuMail", "label": "x", "made": "2026-01-01", "junk": 1, "with_links": 1,
         "failed_share": 0, "link_domains": [{"domain": "<script>.example", "messages": 1, "share": 100}],
         "sender_domains": [], "relays": []}
    page = js.as_html(r)
    assert "<script>" not in page and "&lt;script&gt;" in page


def test_unsigned_mail_is_unverified_not_faked(fresh):
    put(1, "a@unsigned.example")
    put(2, "b@softfail.example")
    bodies = {1: raw(sender="a@unsigned.example", auth="mx.home.example; spf=none; dkim=none; dmarc=none"),
              2: raw(sender="b@softfail.example", auth="mx.home.example; spf=softfail; dkim=fail; dmarc=none")}
    js.scan_batch(1, ACC, FakeBackend(bodies), pause=0, folders=["Junk"])
    s = js.stats(1, "7d")
    assert (s["reported"], s["spoofed"]) == (2, 1)
    assert {d["domain"]: d["failed"] for d in s["sender_domains"]} == {"unsigned.example": 0, "softfail.example": 1}


def test_share_leaves_out_people_you_know(fresh):
    good = raw(sender="Anna <anna@friend.example>", auth="mx.home.example; spf=pass; dkim=pass; dmarc=pass",
               html='<a href="https://docs.friend.example/x">doc</a>')
    put(1, "anna@friend.example")
    put(2, "alerts@bank-secure.example")
    put(10, "anna@friend.example", folder="INBOX")
    js.scan_batch(1, ACC, FakeBackend({1: good, 2: raw()}), pause=0, folders=["Junk"])
    assert js.stats(1, "7d")["junk"] == 2                                              # you still see it
    r = js.share(1, "7d")
    assert r["junk"] == 1 and "friend.example" not in json.dumps(r)                    # others don't


def test_addresses_that_get_spam(fresh):
    put(1, "a@spam.example")
    put(2, "b@spam.example")
    bodies = {1: raw(sender="a@spam.example", to="me@home.example"), 2: raw(sender="b@spam.example", to="list@lists.example")}
    js.scan_batch(1, ACC, FakeBackend(bodies), pause=0, folders=["Junk"])
    s = js.stats(1, "7d")
    assert s["addresses"] == [{"address": "me@home.example", "messages": 1, "share": 50}] and s["not_to_you"] == 1
    assert "me@home.example" not in json.dumps(js.share(1, "7d"))


def test_spam_links_for_the_phishing_check(fresh, monkeypatch):
    js._spam_cache.clear()
    for uid in (1, 2):
        put(uid, f"x{uid}@spam.example")
    js.scan_batch(1, ACC, FakeBackend({1: raw(), 2: raw()}), pause=0, folders=["Junk"])
    assert js.spam_links(1, 5, "INBOX", {"prize-now.top"}) == []                      # not started yet
    js.store(1).set("started", 1)
    js._spam_cache.clear()
    assert js.spam_links(1, 5, "INBOX", {"prize-now.top", "home.example", "ok.example"}) == [("prize-now.top", 2)]   # yours left out
    assert js.spam_links(1, 5, "Junk", {"prize-now.top"}) == []                       # nothing to warn about in Junk itself


def test_rule_only_for_domains_that_really_sent_the_spam(fresh, monkeypatch):
    put(1, "alerts@bank-secure.example")
    put(2, "win@moonbag.example")
    put(3, "anna@friend.example")
    put(10, "anna@friend.example", folder="INBOX")
    passed = "mx.home.example; spf=pass; dkim=pass; dmarc=pass"
    js.scan_batch(1, ACC, FakeBackend({1: raw(), 2: raw(sender="win@moonbag.example", auth=passed),
                                        3: raw(sender="anna@friend.example", auth=passed)}), pause=0, folders=["Junk"])
    for domain, why in (("bank-secure.example", "pretend"), ("friend.example", "know people"), ("nothing.example", "No junk"),
                        ("not a domain", "isn't a domain")):
        with pytest.raises(HTTPException) as err:
            js.check_rule_domain(1, domain)
        assert why in err.value.detail
    assert js.check_rule_domain(1, " Moonbag.example ") == "moonbag.example"
    written = []
    sieve = {"read": lambda user, acc: {"available": True, "model": {"rules": [{"id": "mine"}], "vacation": {}}},
             "write": lambda user, model, acc: written.append(model)}
    monkeypatch.setattr(js.plugins, "exported", lambda pid: sieve if pid == "sieve" else {})
    user = types.SimpleNamespace(id=1)
    assert js.set_rule(user, "moonbag.example", True) == 1
    rule = written[-1]["rules"][-1]
    assert written[-1]["rules"][0] == {"id": "mine"}                                   # other filters kept
    assert rule["conditions"] == [{"field": "from", "op": "domain_is", "value": "moonbag.example"}]
    assert rule["actions"] == [{"type": "move", "folder": "Junk"}]
    assert js.stats(1, "7d")["rules"] == ["moonbag.example"]
    js.set_rule(user, "moonbag.example", False)
    assert js.stats(1, "7d")["rules"] == []
