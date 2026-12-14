"""Tracker stats: the tracker blocker's report, the Inbox scan and the numbers."""
import json
import time
import types

import pytest
from conftest import load_plugin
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
