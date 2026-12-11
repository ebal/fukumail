"""Tracker stats: how much of your mail tracks you, and who does it.

Each person starts it with "Scan my Inbox". A background thread then reads that person's
Inbox, newest first (BODY.PEEK, so nothing is marked read), and checks each message with
the tracker blocker's own rules: tracking pixels (the server they load from and, when
known, the company behind it) and links carrying tracking parameters. Each message is
recorded once by Message-ID, also when nothing was found, so the scan resumes after a
restart and never counts twice. New Inbox mail is checked as it arrives.

Messages over MAX_SIZE are skipped (attachments; trackers sit in small HTML mails).
Needs the tracker-blocker plugin; without it the page says so.
"""
import json
import logging
import threading
import time
from collections import Counter

from fastapi import Depends, HTTPException

from halcyon import db
from halcyon.mail import accounts, parse
from halcyon.mail.sync import sync_and_notify
from halcyon.plugins import Storage, plugins
from halcyon.security import current_user

log = logging.getLogger("halcyon.plugin.tracker-stats")

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_tracker_stats (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL,
    folder TEXT NOT NULL,
    msgid TEXT NOT NULL,
    date INTEGER NOT NULL DEFAULT 0,
    sender TEXT NOT NULL DEFAULT '',
    sender_name TEXT NOT NULL DEFAULT '',
    pixels INTEGER NOT NULL DEFAULT 0,
    links INTEGER NOT NULL DEFAULT 0,
    companies TEXT NOT NULL DEFAULT '[]',     -- one entry per pixel with a known company
    hosts TEXT NOT NULL DEFAULT '[]',         -- one entry per pixel: the server it loads from
    skipped INTEGER NOT NULL DEFAULT 0,       -- too big to check
    checked INTEGER NOT NULL,
    PRIMARY KEY (user_id, account_id, msgid)
);
CREATE INDEX IF NOT EXISTS plugin_tracker_stats_date ON plugin_tracker_stats(user_id, date);
"""

FOLDER = "INBOX"
MAX_SIZE = 2 * 1024 * 1024
BATCH = 50
PAUSE = 0.05
PERIODS = {"year": "This year", "12m": "Last 12 months", "all": "All time"}


def store(user_id):
    return Storage("tracker-stats", user_id)


def detector():
    return plugins.exported("tracker-blocker").get("report")


# --- scanning -------------------------------------------------------------------------

def pending(user_id, acc, limit):
    """Inbox messages of this account not checked yet, newest first."""
    return db.q("""SELECT m.uid, m.msgid, m.date, m.from_addr, m.from_name, m.size FROM messages m
                   LEFT JOIN plugin_tracker_stats t ON t.user_id=? AND t.account_id=m.account_id AND t.msgid=m.msgid
                   WHERE m.account_id=? AND m.folder=? AND t.msgid IS NULL
                   ORDER BY m.date DESC LIMIT ?""", (user_id, acc.id, FOLDER, limit))


def record(user_id, acc, row, found=None, skipped=False):
    found = found or {"pixels": [], "links": 0}
    db.run("""INSERT OR REPLACE INTO plugin_tracker_stats(user_id, account_id, folder, msgid, date, sender, sender_name,
                  pixels, links, companies, hosts, skipped, checked) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
           (user_id, acc.id, FOLDER, row["msgid"], row["date"] or 0, (row["from_addr"] or "").lower(), row["from_name"] or "",
            len(found["pixels"]), int(found["links"]),
            json.dumps([p["company"] for p in found["pixels"] if p.get("company")]),
            json.dumps([p["host"] for p in found["pixels"]]), 1 if skipped else 0, int(time.time())))


def scan_batch(user_id, acc, be, report, limit=BATCH, pause=PAUSE, should_stop=None):
    """Check up to `limit` unchecked Inbox messages. Returns how many were recorded."""
    done = 0
    for row in pending(user_id, acc, limit):
        if should_stop and should_stop():
            break
        if (row["size"] or 0) > MAX_SIZE:
            record(user_id, acc, row, skipped=True)
            done += 1
            continue
        try:
            raw, _flags = be.fetch_raw(FOLDER, row["uid"])
            html = parse.parse_message(raw).get("html") or ""
            record(user_id, acc, row, report(html) if html else None)
        except Exception as exc:  # noqa: BLE001 - moved or deleted meanwhile, or unparsable: skip it
            log.info("Tracker stats: message %s/%s not checked: %s", acc.id, row["uid"], exc)
            record(user_id, acc, row, skipped=True)
        done += 1
        if pause:
            time.sleep(pause)
    return done


def progress(user_id):
    total = done = 0
    for acc in accounts.for_user(user_id):
        total += db.one("SELECT COUNT(*) n FROM messages WHERE account_id=? AND folder=?", (acc.id, FOLDER))["n"]
        done += db.one("""SELECT COUNT(*) n FROM messages m JOIN plugin_tracker_stats t
                          ON t.user_id=? AND t.account_id=m.account_id AND t.msgid=m.msgid
                          WHERE m.account_id=? AND m.folder=?""", (user_id, acc.id, FOLDER))["n"]
    return {"done": done, "total": total}


class Scanner:
    """One thread for everyone: works through the Inbox of each person who started a scan."""

    def __init__(self, api):
        self.api, self.wake, self.thread = api, threading.Event(), None
        self.running = set()           # user ids being scanned right now

    def start(self):
        if not self.thread or not self.thread.is_alive():
            self.thread = threading.Thread(target=self.loop, name="tracker-stats", daemon=True)
            self.thread.start()

    def loop(self):
        while True:
            try:
                busy = self.round() if self.api.enabled else False
            except Exception:
                log.exception("Tracker stats: scan round failed")
                busy = False
            self.wake.wait(1 if busy else 300)
            self.wake.clear()

    def users(self):
        return [r["user_id"] for r in db.q("SELECT DISTINCT user_id FROM plugin_data WHERE plugin='tracker-stats' AND key='started'")]

    def round(self):
        """One batch per account of every person who started. True while work is left."""
        report = detector()
        if not report:
            return False
        busy = False
        for user_id in self.users():
            for acc in accounts.for_user(user_id):
                if acc.protocol != "imap":
                    continue
                be = accounts.backend(acc)
                st = store(user_id)
                if not st.get(f"synced:{acc.id}"):
                    sync_and_notify(acc, FOLDER, be)        # every Inbox header in the cache first
                    st.set(f"synced:{acc.id}", int(time.time()))
                self.running.add(user_id)
                try:
                    if scan_batch(user_id, acc, be, report, should_stop=lambda: not self.api.enabled):
                        busy = True
                finally:
                    self.running.discard(user_id)
        return busy


# --- the numbers ------------------------------------------------------------------------

def since(period, now=None):
    now = now or time.time()
    if period == "all":
        return 0
    if period == "12m":
        return int(now - 365 * 86400)
    t = time.localtime(now)
    return int(time.mktime((t.tm_year, 1, 1, 0, 0, 0, 0, 0, -1)))


def stats(user_id, period="12m", top=10):
    if period not in PERIODS:
        raise HTTPException(400, "Period is year, 12m or all")
    rows = db.q("""SELECT sender, sender_name, date, pixels, links, companies, hosts FROM plugin_tracker_stats
                   WHERE user_id=? AND skipped=0 AND date>=?""", (user_id, since(period)))
    companies, hosts, months = Counter(), Counter(), {}
    senders = {}
    tracked = pixels = links = linked = 0
    for r in rows:
        month = time.strftime("%Y-%m", time.localtime(r["date"] or 0))
        m = months.setdefault(month, {"month": month, "checked": 0, "tracked": 0})
        m["checked"] += 1
        s = senders.setdefault(r["sender"], {"email": r["sender"], "name": r["sender_name"], "messages": 0, "tracked": 0})
        s["messages"] += 1
        if r["links"]:
            linked += 1
            links += r["links"]
        if r["pixels"]:
            tracked += 1
            pixels += r["pixels"]
            m["tracked"] += 1
            s["tracked"] += 1
            companies.update(set(json.loads(r["companies"])))     # per message, not per pixel
            hosts.update(set(json.loads(r["hosts"])))
    checked = len(rows)
    top_senders = sorted((s for s in senders.values() if s["tracked"]), key=lambda s: (-s["tracked"], s["email"]))[:top]
    return {
        "period": period, "label": PERIODS[period], "checked": checked, "tracked": tracked,
        "share": round(100 * tracked / checked) if checked else 0, "pixels": pixels,
        "links": links, "linked": linked,
        "companies": [{"name": k, "messages": v, "share": round(100 * v / tracked) if tracked else 0}
                      for k, v in companies.most_common(top)],
        "hosts": [{"host": k, "messages": v} for k, v in hosts.most_common(top)],
        "senders": top_senders,
        "months": [months[k] for k in sorted(months)][-24:],
    }


def register(api):
    db.conn().executescript(SCHEMA)
    scanner = Scanner(api)

    def state(user):
        started = bool(store(user.id).get("started"))
        p = progress(user.id) if started else {"done": 0, "total": 0}
        return {"blocker": bool(detector()), "started": started, "progress": p,
                "scanning": started and p["done"] < p["total"]}

    @api.hook("startup")
    def startup():
        scanner.start()

    @api.hook("new_mail")
    def new_mail(acc, folder, count):
        if folder.upper() == FOLDER and store(acc.user_id).get("started"):
            scanner.wake.set()

    @api.router.get("/state")                     # → GET /api/plugins/tracker-stats/state
    def get_state(user=Depends(current_user)):
        return state(user)

    @api.router.post("/scan")
    def start_scan(user=Depends(current_user)):
        if not detector():
            raise HTTPException(400, "Turn on the Tracker blocker plugin first: tracker stats use its rules")
        if not any(a.protocol == "imap" for a in accounts.for_user(user.id)):
            raise HTTPException(400, "Tracker stats need an IMAP account")
        st = store(user.id)
        if not st.get("started"):
            st.set("started", int(time.time()))
        scanner.start()
        scanner.wake.set()
        return state(user)

    @api.router.get("/stats")
    def get_stats(period: str = "12m", user=Depends(current_user)):
        return {**stats(user.id, period), **state(user)}
