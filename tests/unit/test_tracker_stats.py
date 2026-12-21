"""Tracker stats: the tracker blocker's report, the Inbox scan and the numbers."""
import json
import logging
import threading
import time
import types

import pytest
from conftest import endpoint, hook, load_plugin, registered
from fastapi import HTTPException

from fukumail import db

blocker = load_plugin("tracker-blocker")
ts = load_plugin("tracker-stats")
NOW = int(time.time())
ACC = types.SimpleNamespace(id=5, user_id=1, protocol="imap")

PIXEL = '<img src="https://open.list-manage.com/track/open.php?u=1" width="1" height="1">'
OTHER = '<img src="//px.example.net/o/abc" style="display:none">'
TAGGED = '<a href="https://shop.example/?utm_source=news&id=3">Buy</a>'
PLAIN = '<a href="https://shop.example/?id=3">Buy</a><img src="https://cdn.example/logo.png" width="200">'


def test_report_names_hosts_companies_and_tagged_links():
    r = blocker.report(PIXEL + OTHER + TAGGED + PLAIN)
    assert r["pixels"] == [{"host": "open.list-manage.com", "company": "Mailchimp"},
                           {"host": "px.example.net", "company": None}]
    assert r["links"] == 1
    assert blocker.report(PLAIN) == {"pixels": [], "links": 0}
    assert blocker.report("") == {"pixels": [], "links": 0}


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.conn().executescript(ts.SCHEMA)
    db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (1, 'me@example.com', 'Me', '{}')")
    monkeypatch.setattr(ts.accounts, "for_user", lambda uid: [ACC])
    yield
    db._local.conn.close()
    db._local.conn = None


def put(uid, sender, html, size=5000, date=NOW, folder="INBOX"):
    db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, date, size)
              VALUES (5, ?, ?, ?, 'Hi', ?, ?, ?, ?)""", (folder, uid, f"<{uid}@x>", sender.split("@")[0].title(), sender, date, size))
    return html


class FakeBackend:
    def __init__(self, bodies):
        self.bodies, self.fetched = bodies, []

    def fetch_raw(self, folder, uid):
        self.fetched.append(uid)
        if self.bodies[uid] is None:
            raise RuntimeError("gone")
        raw = f"From: x@y\r\nSubject: Hi\r\nMIME-Version: 1.0\r\nContent-Type: text/html; charset=utf-8\r\n\r\n{self.bodies[uid]}\r\n"
        return raw.encode(), ()


def test_scan_records_each_message_once_and_skips_big_ones(fresh):
    bodies = {1: put(1, "news@shop.example", PIXEL + TAGGED), 2: put(2, "friend@ok.org", PLAIN),
              3: put(3, "big@files.example", PIXEL, size=ts.MAX_SIZE + 1), 4: put(4, "gone@x.org", None),
              9: put(9, "elsewhere@x.org", PIXEL, folder="Archive")}
    be = FakeBackend(bodies)
    assert ts.scan_batch(1, ACC, be, blocker.report, limit=2, pause=0) == 2      # newest first, in batches
    assert ts.scan_batch(1, ACC, be, blocker.report, pause=0) == 2
    assert ts.scan_batch(1, ACC, be, blocker.report, pause=0) == 0               # nothing left: never twice
    assert sorted(be.fetched) == [1, 2, 4]                                        # the big one isn't downloaded, Archive isn't read
    rows = {r["sender"]: r for r in db.q("SELECT * FROM plugin_tracker_stats")}
    assert (rows["news@shop.example"]["pixels"], rows["news@shop.example"]["links"]) == (1, 1)
    assert json.loads(rows["news@shop.example"]["companies"]) == ["Mailchimp"]
    assert rows["friend@ok.org"]["pixels"] == 0 and not rows["friend@ok.org"]["skipped"]
    assert rows["big@files.example"]["skipped"] and rows["gone@x.org"]["skipped"]
    assert ts.progress(1) == {"done": 4, "total": 4}


def rec(msgid, sender, date, pixels=0, links=0, companies=(), hosts=(), skipped=0):
    db.run("""INSERT INTO plugin_tracker_stats(user_id, account_id, folder, msgid, date, sender, sender_name, pixels, links,
              companies, hosts, skipped, checked) VALUES (1, 5, 'INBOX', ?, ?, ?, '', ?, ?, ?, ?, ?, 0)""",
           (msgid, date, sender, pixels, links, json.dumps(list(companies)), json.dumps(list(hosts)), skipped))


def test_stats_add_up(fresh):
    rec("a", "news@shop.example", NOW, pixels=2, links=3, companies=["Mailchimp", "Mailchimp"], hosts=["h1", "h1"])
    rec("b", "news@shop.example", NOW, pixels=1, companies=["HubSpot"], hosts=["h2"])
    rec("c", "news@shop.example", NOW)
    rec("d", "friend@ok.org", NOW, links=1)
    rec("e", "big@x.org", NOW, skipped=1)                       # not counted
    rec("f", "old@x.org", NOW - 400 * 86400, pixels=1, hosts=["h3"])
    s = ts.stats(1, "12m")
    assert (s["checked"], s["tracked"], s["share"], s["pixels"], s["links"], s["linked"]) == (4, 2, 50, 3, 4, 2)
    assert sorted((c["name"], c["messages"], c["share"]) for c in s["companies"]) == [("HubSpot", 1, 50), ("Mailchimp", 1, 50)]
    assert sorted((h["host"], h["messages"], h["share"]) for h in s["hosts"]) == [("h1", 1, 50), ("h2", 1, 50)]
    assert sorted((h["host"], h["messages"]) for h in s["hosts"]) == [("h1", 1), ("h2", 1)]     # per message, not per pixel
    assert s["senders"] == [{"email": "news@shop.example", "name": "", "messages": 3, "tracked": 2}]
    assert sum(m["checked"] for m in s["months"]) == 4
    assert ts.stats(1, "all")["checked"] == 5
    with pytest.raises(HTTPException) as e:
        ts.stats(1, "forever")
    assert e.value.status_code == 400


def test_periods():
    jan_first = time.mktime((time.localtime().tm_year, 1, 1, 0, 0, 0, 0, 0, -1))
    assert ts.since("year") == int(jan_first)
    assert ts.bounds("2025")[:2] == (int(time.mktime((2025, 1, 1, 0, 0, 0, 0, 0, -1))), int(time.mktime((2026, 1, 1, 0, 0, 0, 0, 0, -1))))
    assert ts.since("all") == 0
    assert abs(ts.since("12m") - (time.time() - 365 * 86400)) < 5
    start = ts.since("7d")
    t = time.localtime(start)
    assert (t.tm_hour, t.tm_min) == (0, 0) and 6 * 86400 - 3700 < time.time() - start < 7 * 86400 + 3700


def test_all_folders_scope_reads_more_than_the_inbox(fresh):
    put(1, "a@x.org", None)
    put(2, "b@x.org", None, folder="Archive")
    put(3, "c@x.org", None, folder="Junk")
    assert [r["uid"] for r in ts.pending(1, ACC, 10)] == [1]                     # default: Inbox only
    ts.store(1).set("scope", "all")
    be = types.SimpleNamespace(folders=lambda: [{"id": "INBOX", "role": "inbox"}, {"id": "Archive", "role": "archive"},
                                                {"id": "Junk", "role": "junk"}, {"id": "Sent", "role": "sent"}])
    fs = ts.folders_of(1, ACC, be)
    assert fs == ["INBOX", "Archive", "Junk"]                                    # Sent, Drafts, Trash never
    assert ts.folders_of(1, ACC) == fs                                            # remembered for the progress bar
    assert sorted(r["uid"] for r in ts.pending(1, ACC, 10, fs)) == [1, 2, 3]
    assert ts.progress(1) == {"done": 0, "total": 3}


def test_years_as_periods(fresh):
    rec("a", "x@y.org", int(time.mktime((2025, 6, 1, 12, 0, 0, 0, 0, -1))), pixels=1)
    rec("b", "x@y.org", int(time.mktime((2024, 6, 1, 12, 0, 0, 0, 0, -1))), pixels=1)
    assert ts.stats(1, "2025")["checked"] == 1 and ts.stats(1, "2025")["label"] == "2025"
    assert ts.stats(1, "2023")["checked"] == 0
    for bad in ("1800", "20x5"):
        with pytest.raises(HTTPException):
            ts.stats(1, bad)


def test_messages_from_the_local_index_are_counted_once(fresh):
    put(7, "news@shop.example", None)
    parsed = {"html": PIXEL}
    assert not ts.indexed(ACC, "INBOX", 7, "<7@x>", parsed, blocker.report)     # not started: nothing kept
    ts.store(1).set("started", NOW)
    assert ts.indexed(ACC, "INBOX", 7, "<7@x>", parsed, blocker.report)
    assert not ts.indexed(ACC, "INBOX", 7, "<7@x>", parsed, blocker.report)     # never twice
    assert not ts.indexed(ACC, "Archive", 8, "<8@x>", parsed, blocker.report)   # outside the scope
    assert db.one("SELECT pixels FROM plugin_tracker_stats WHERE msgid='<7@x>'")["pixels"] == 1
    assert ts.pending(1, ACC, 10) == []                                          # the scan won't download it


def test_records_kept_for_a_set_time(fresh, monkeypatch):
    """keep_months: older mail is neither checked nor kept, and older records are forgotten."""
    old, new = NOW - 400 * 86400, NOW - 10 * 86400
    bodies = {1: put(1, "a@shop.example", PIXEL, date=old), 2: put(2, "b@shop.example", PIXEL, date=new)}
    be = FakeBackend(bodies)
    monkeypatch.setattr(ts, "_api", types.SimpleNamespace(settings={"keep_months": 0}))
    assert ts.oldest() == 0 and ts.progress(1)["total"] == 2
    ts.scan_batch(1, ACC, be, blocker.report, pause=0)
    assert sorted(be.fetched) == [1, 2]
    assert ts.stats(1, "all")["checked"] == 2
    ts._api.settings["keep_months"] = 12
    assert ts.progress(1) == {"done": 1, "total": 1}               # the old one no longer counts
    assert ts.stats(1, "all")["checked"] == 1                       # nor shows, even before it is forgotten
    assert ts.prune(ts.oldest(), chunk=1) == 1
    assert db.one("SELECT COUNT(*) n FROM plugin_tracker_stats")["n"] == 1
    be.fetched.clear()
    assert ts.scan_batch(1, ACC, be, blocker.report, pause=0) == 0  # and it isn't checked again
    assert be.fetched == []
    ts._api.settings["keep_months"] = "nonsense"
    assert ts.oldest() == 0


def test_rules_fingerprint_changes_with_the_rules(monkeypatch):
    first = blocker.rules_id()
    assert first == blocker.rules_id() and len(first) == 16
    assert blocker.rules_id(["news.example"]) != first                # the admin added a domain
    monkeypatch.setitem(blocker.KNOWN, "newtracker.example", "New Tracker")
    assert blocker.rules_id() != first                                # FukuMail learned a tracker


def test_check_again_redoes_every_message_in_place(fresh):
    bodies = {1: put(1, "a@shop.example", PIXEL), 2: put(2, "b@shop.example", PLAIN)}
    be = FakeBackend(bodies)
    ts.scan_batch(1, ACC, be, blocker.report, pause=0)
    assert ts.progress(1) == {"done": 2, "total": 2}
    db.run("UPDATE plugin_tracker_stats SET checked = checked - 10")
    ts.store(1).set("again", int(time.time()))
    assert ts.progress(1) == {"done": 0, "total": 2}
    assert ts.stats(1, "all")["tracked"] == 1                         # the old numbers stay meanwhile
    be.fetched.clear()
    bodies[2] = PIXEL                                                 # new rules: now it counts
    assert ts.scan_batch(1, ACC, be, blocker.report, pause=0) == 2
    assert sorted(be.fetched) == [1, 2]
    assert ts.progress(1) == {"done": 2, "total": 2}
    assert ts.stats(1, "all")["tracked"] == 2
    assert db.one("SELECT COUNT(*) n FROM plugin_tracker_stats")["n"] == 2


def test_last_7_days_has_a_bar_per_day(fresh):
    rec("a", "news@shop.example", NOW, pixels=1, companies=["Mailchimp"], hosts=["h1"])
    rec("b", "news@shop.example", NOW, pixels=0)
    rec("c", "old@shop.example", NOW - 10 * 86400, pixels=1, companies=["HubSpot"], hosts=["h2"])
    s = ts.stats(1, "7d")
    assert (s["label"], s["checked"], s["tracked"]) == ("Last 7 days", 2, 1)
    assert len(s["days"]) == 7 and s["days"][-1] == {"day": time.strftime("%Y-%m-%d"), "checked": 2, "tracked": 1}
    assert sum(d["checked"] for d in s["days"]) == 2
    assert ts.stats(1, "12m")["days"] == []                         # months for the longer periods


# --- the scanner, the routes and the hooks ------------------------------------------------------

POP = types.SimpleNamespace(id=6, user_id=1, protocol="pop3")
ME = types.SimpleNamespace(id=1)


@pytest.fixture
def plugin(fresh, monkeypatch):
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES (5, 1, 'me@example.com', 'me@example.com', 'imap', '{}', '{}', x'00')""")
    blocker_api = {"report": blocker.report, "rules": lambda: rules[0]}
    rules, on, synced, threads = ["r1"], {"tracker-stats": True, "blocker": True}, [], []
    server = FakeBackend({})
    server.folders = lambda: [{"id": "INBOX", "role": "inbox"}, {"id": "News", "role": None}, {"id": "Trash", "role": "trash"}]
    monkeypatch.setattr(ts.plugins, "exported", lambda pid: blocker_api if on["blocker"] and pid == "tracker-blocker" else {})
    monkeypatch.setattr(ts.accounts, "for_user", lambda uid: [POP, ACC])
    monkeypatch.setattr(ts.accounts, "backend", lambda acc: server)
    monkeypatch.setattr(ts, "sync_and_notify", lambda acc, folder, be: synced.append(folder))
    monkeypatch.setattr(ts, "time", types.SimpleNamespace(
        sleep=lambda s: None, **{n: getattr(time, n) for n in ("time", "localtime", "mktime", "strftime")}))
    monkeypatch.setattr(ts, "threading", types.SimpleNamespace(
        Event=threading.Event,
        Thread=lambda target, name, daemon: types.SimpleNamespace(start=lambda: threads.append(target), is_alive=lambda: True)))
    monkeypatch.setattr(ts, "_api", None)                # register() sets it; put back afterwards
    settings = {}
    manager, api = registered("tracker-stats", ts, settings)
    monkeypatch.setattr(manager, "is_enabled", lambda pid: on[pid])
    hook(manager, "startup")()
    scanner = threads[0].__self__

    def call(path, method="GET", **kwargs):
        return endpoint(api, path, method)(user=ME, **kwargs)
    return types.SimpleNamespace(server=server, synced=synced, on=on, rules=rules, settings=settings, manager=manager,
                                 scanner=scanner, call=call, tool=manager.mcp_tools["tracker_stats"]["fn"])


def test_starting_and_checking_again(plugin, monkeypatch):
    state = plugin.call("/state")
    assert (state["blocker"], state["started"], state["scanning"], state["new_rules"]) == (True, False, False, False)
    with pytest.raises(HTTPException, match="Start a scan first"):
        plugin.call("/again", "POST")
    plugin.on["blocker"] = False
    with pytest.raises(HTTPException, match="Turn on the Tracker blocker"):
        plugin.call("/scan", "POST")
    plugin.on["blocker"] = True
    monkeypatch.setattr(ts.accounts, "for_user", lambda uid: [POP])
    with pytest.raises(HTTPException, match="need an IMAP account"):
        plugin.call("/scan", "POST")
    monkeypatch.setattr(ts.accounts, "for_user", lambda uid: [POP, ACC])
    put(1, "news@shop.example", PIXEL)
    state = plugin.call("/scan", "POST")
    assert (state["started"], state["progress"], state["scanning"]) == (True, {"done": 0, "total": 1}, True)
    assert plugin.scanner.wake.is_set() and ts.store(1).get("rules") == "r1"
    plugin.rules[0] = "r2"                                 # the blocker learned new trackers
    assert plugin.call("/state")["new_rules"] is True
    plugin.on["blocker"] = False
    with pytest.raises(HTTPException, match="Turn on the Tracker blocker"):
        plugin.call("/again", "POST")
    plugin.on["blocker"] = True
    plugin.scanner.wake.clear()
    assert plugin.call("/again", "POST")["new_rules"] is False and plugin.scanner.wake.is_set()


def test_rules_remembered_for_a_scan_started_before_there_were_any(plugin):
    ts.store(1).set("started", NOW)
    assert plugin.call("/state")["new_rules"] is False
    assert ts.store(1).get("rules") == "r1"


def test_a_round_syncs_each_folder_once_then_scans_in_batches(plugin):
    plugin.server.bodies.update({1: put(1, "news@shop.example", PIXEL), 2: put(2, "a@b.example", PLAIN, folder="News")})
    assert plugin.scanner.round() is False                 # nobody started
    ts.store(1).set("started", NOW)
    ts.store(1).set("scope", "all")
    assert plugin.scanner.round() is True
    assert plugin.synced == ["INBOX", "News"] and sorted(plugin.server.fetched) == [1, 2]
    assert plugin.scanner.round() is False and plugin.synced == ["INBOX", "News"]       # done, and synced once
    plugin.on["blocker"] = False
    assert plugin.scanner.round() is False


def test_a_round_forgets_old_records_and_stops_when_turned_off(plugin, caplog):
    caplog.set_level(logging.INFO)
    plugin.settings["keep_months"] = 1
    rec("old", "a@shop.example", NOW - 90 * 86400, pixels=1)
    ts.store(1).set("started", NOW)
    plugin.server.bodies.update({1: put(1, "a@shop.example", PIXEL), 2: put(2, "b@shop.example", PIXEL)})
    real = plugin.server.fetch_raw

    def then_off(folder, uid):
        plugin.on["tracker-stats"] = False
        return real(folder, uid)
    plugin.server.fetch_raw = then_off
    plugin.scanner.round()
    assert "forgot 1 records older than the time they are kept" in caplog.text
    assert len(plugin.server.fetched) == 1                 # the batch stopped after the first message


def test_the_scanner_loop(plugin, monkeypatch, caplog):
    results, waits = [RuntimeError("database is locked"), True], []

    def round_():
        out = results.pop(0)
        if isinstance(out, Exception):
            raise out
        return out
    monkeypatch.setattr(plugin.scanner, "round", round_)

    class Wake:
        def wait(self, seconds):
            waits.append(seconds)
            plugin.on["tracker-stats"] = len(waits) < 2
            if len(waits) == 3:
                raise StopIteration

        def clear(self):
            pass
    plugin.scanner.wake = Wake()
    with pytest.raises(StopIteration):
        plugin.scanner.loop()
    assert waits == [300, 1, 300] and "scan round failed" in caplog.text     # soon again while work is left


def test_hooks_routes_and_the_agent_tool(plugin):
    ts.store(1).set("started", NOW)
    put(1, "News@Shop.example", None)
    put(2, "old@shop.example", None, date=NOW - 90 * 86400)
    plugin.settings["keep_months"] = 1
    new_mail = hook(plugin.manager, "new_mail")
    new_mail(ACC, "Archive", 1)
    assert not plugin.scanner.wake.is_set()
    new_mail(ACC, "inbox", 1)
    assert plugin.scanner.wake.is_set()
    indexed = hook(plugin.manager, "message_indexed")
    indexed(ACC, "INBOX", 1, "<1@x>", {"html": PIXEL})
    indexed(ACC, "INBOX", 2, "<2@x>", {"html": PIXEL})     # older than the records are kept
    indexed(POP, "INBOX", 1, "<1@x>", {"html": PIXEL})
    assert [r["msgid"] for r in db.q("SELECT msgid FROM plugin_tracker_stats")] == ["<1@x>"]
    assert plugin.call("/stats", period="all")["tracked"] == 1
    assert plugin.tool(ME, {"period": "all"})["tracked"] == 1 and plugin.tool(ME, {})["label"] == "Last 12 months"
    with pytest.raises(HTTPException, match="Scope is inbox or all"):
        plugin.call("/scope", "PUT", body={"scope": "everything"})
    assert plugin.call("/scope", "PUT", body={"scope": "all"})["scope"] == "all"
    assert plugin.call("/latest", email=" news@shop.example ") == {"account": 5, "folder": "INBOX", "uid": 1}
    with pytest.raises(HTTPException) as gone:
        plugin.call("/latest", email="nobody@x.org")
    assert gone.value.status_code == 404
