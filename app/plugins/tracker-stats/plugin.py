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

from fastapi import Body, Depends, HTTPException

from fukumail import db
from fukumail.mail import accounts, parse
from fukumail.mail.sync import sync_and_notify
from fukumail.plugins import Storage, plugins
from fukumail.security import browser_user, current_user

log = logging.getLogger("fukumail.plugin.tracker-stats")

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
SKIP_ROLES = {"sent", "drafts", "trash"}          # never checked: your own mail and the bin
SCOPES = {"inbox": "Inbox only", "all": "All folders except Sent, Drafts and Trash"}
MAX_SIZE = 2 * 1024 * 1024
BATCH = 50
PAUSE = 0.05
PERIODS = {"7d": "Last 7 days", "year": "This year", "12m": "Last 12 months", "all": "All time"}


def store(user_id):
    return Storage("tracker-stats", user_id)


def detector():
    return plugins.exported("tracker-blocker").get("report")


def rules():
    """The tracker blocker's rules fingerprint ('' when it has none)."""
    fn = plugins.exported("tracker-blocker").get("rules")
    return fn() if fn else ""


def again_from(user_id):
    """Records checked before this time are checked again (the person asked to)."""
    return int(store(user_id).get("again") or 0)


_api = None             # set by register(): the plugin's settings
MONTH = 30.44 * 86400
PRUNE_CHUNK = 500


def oldest(now=None):
    """Mail dated before this is neither checked nor kept (0: keep everything). Admin
    setting keep_months."""
    try:
        months = float((_api.settings.get("keep_months") if _api else 0) or 0)
    except (TypeError, ValueError):
        months = 0
    return int((now or time.time()) - months * MONTH) if months > 0 else 0


def prune(cutoff, chunk=PRUNE_CHUNK):
    """Forget records of mail older than `cutoff`, a few hundred at a time."""
    if not cutoff:
        return 0
    gone = 0
    while True:
        cur = db.run(f"""DELETE FROM plugin_tracker_stats WHERE rowid IN (
                            SELECT rowid FROM plugin_tracker_stats WHERE date < ? LIMIT {int(chunk)})""", (cutoff,))
        gone += cur.rowcount or 0
        if (cur.rowcount or 0) < chunk:
            return gone


def scope(user_id):
    return store(user_id).get("scope") or "inbox"


def folders_of(user_id, acc, be=None):
    """The folders checked for this account. With "all", the account's folder list is read
    (when a backend is given) and remembered, so the progress bar needn't ask the server."""
    if scope(user_id) == "inbox":
        return [FOLDER]
    st = store(user_id)
    if be is not None:
        st.set(f"folders:{acc.id}", [f["id"] for f in be.folders() if f.get("role") not in SKIP_ROLES])
    return st.get(f"folders:{acc.id}") or [FOLDER]


# --- scanning -------------------------------------------------------------------------

def _in(folders):
    return ",".join("?" * len(folders))


def pending(user_id, acc, limit, folders=(FOLDER,), cutoff=0):
    """Messages of this account in `folders` not checked yet, or checked before the person
    asked to check again (none older than `cutoff`), newest first."""
    folders = list(folders) or [FOLDER]
    return db.q(f"""SELECT m.folder, m.uid, m.msgid, m.date, m.from_addr, m.from_name, m.size FROM messages m
                    LEFT JOIN plugin_tracker_stats t ON t.user_id=? AND t.account_id=m.account_id AND t.msgid=m.msgid
                    WHERE m.account_id=? AND m.folder IN ({_in(folders)}) AND (t.msgid IS NULL OR t.checked < ?)
                    AND m.date >= ? ORDER BY m.date DESC LIMIT ?""",
                (user_id, acc.id, *folders, again_from(user_id), cutoff, limit))


def _folder(row):
    return row["folder"] if "folder" in row.keys() else FOLDER


def record(user_id, acc, row, found=None, skipped=False):
    found = found or {"pixels": [], "links": 0}
    db.run("""INSERT OR REPLACE INTO plugin_tracker_stats(user_id, account_id, folder, msgid, date, sender, sender_name,
                  pixels, links, companies, hosts, skipped, checked) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
           (user_id, acc.id, _folder(row), row["msgid"], row["date"] or 0, (row["from_addr"] or "").lower(), row["from_name"] or "",
            len(found["pixels"]), int(found["links"]),
            json.dumps([p["company"] for p in found["pixels"] if p.get("company")]),
            json.dumps([p["host"] for p in found["pixels"]]), 1 if skipped else 0, int(time.time())))


def scan_batch(user_id, acc, be, report, limit=BATCH, pause=PAUSE, should_stop=None, folders=(FOLDER,)):
    """Check up to `limit` unchecked messages in `folders`. Returns how many were recorded."""
    done = 0
    for row in pending(user_id, acc, limit, folders, oldest()):
        if should_stop and should_stop():
            break
        if (row["size"] or 0) > MAX_SIZE:
            record(user_id, acc, row, skipped=True)
            done += 1
            continue
        try:
            raw, _flags = be.fetch_raw(row["folder"], row["uid"])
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
    cutoff = oldest()
    for acc in accounts.for_user(user_id):
        if acc.protocol != "imap":
            continue
        fs = folders_of(user_id, acc)
        total += db.one(f"SELECT COUNT(*) n FROM messages WHERE account_id=? AND folder IN ({_in(fs)}) AND date >= ?",
                        (acc.id, *fs, cutoff))["n"]
        done += db.one(f"""SELECT COUNT(*) n FROM messages m JOIN plugin_tracker_stats t
                           ON t.user_id=? AND t.account_id=m.account_id AND t.msgid=m.msgid
                           WHERE m.account_id=? AND m.folder IN ({_in(fs)}) AND m.date >= ? AND t.checked >= ?""",
                       (user_id, acc.id, *fs, cutoff, again_from(user_id)))["n"]
    return {"done": done, "total": total}


def indexed(acc, folder, uid, msgid, parsed, report):
    """A message the local index just read: record it too, so the scan needn't download it again."""
    if not store(acc.user_id).get("started") or folder not in folders_of(acc.user_id, acc):
        return False
    if db.one("SELECT 1 FROM plugin_tracker_stats WHERE user_id=? AND account_id=? AND msgid=? AND checked >= ?",
              (acc.user_id, acc.id, msgid, again_from(acc.user_id))):
        return False
    row = db.one("SELECT folder, uid, msgid, date, from_addr, from_name, size FROM messages WHERE account_id=? AND folder=? AND uid=?",
                 (acc.id, folder, uid))
    if not row or (row["date"] or 0) < oldest():
        return False
    html = parsed.get("html") or ""
    record(acc.user_id, acc, row, report(html) if html else None)
    return True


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
        gone = prune(oldest())
        if gone:
            log.info("Tracker stats: forgot %d records older than the time they are kept", gone)
        busy = False
        for user_id in self.users():
            for acc in accounts.for_user(user_id):
                if acc.protocol != "imap":
                    continue
                be = accounts.backend(acc)
                st = store(user_id)
                fs = folders_of(user_id, acc, be)
                for f in fs:
                    if not st.get(f"synced:{acc.id}:{f}"):
                        sync_and_notify(acc, f, be)          # every header of the folder in the cache first
                        st.set(f"synced:{acc.id}:{f}", int(time.time()))
                self.running.add(user_id)
                try:
                    if scan_batch(user_id, acc, be, report, should_stop=lambda: not self.api.enabled, folders=fs):
                        busy = True
                finally:
                    self.running.discard(user_id)
        return busy


# --- the numbers ------------------------------------------------------------------------

def bounds(period, now=None):
    """(start, end, label) of a period: 7d (today and the 6 days before), year (this year),
    12m, all, or a year such as 2025."""
    now = now or time.time()
    if period == "7d":
        t = time.localtime(now - 6 * 86400)
        return int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))), None, PERIODS["7d"]
    if period == "all":
        return 0, None, PERIODS["all"]
    if period == "12m":
        return int(now - 365 * 86400), None, PERIODS["12m"]
    if period == "year":
        year = time.localtime(now).tm_year
        return int(time.mktime((year, 1, 1, 0, 0, 0, 0, 0, -1))), None, PERIODS["year"]
    if str(period).isdigit() and 1990 <= int(period) <= 2100:
        year = int(period)
        return (int(time.mktime((year, 1, 1, 0, 0, 0, 0, 0, -1))), int(time.mktime((year + 1, 1, 1, 0, 0, 0, 0, 0, -1))), str(year))
    raise HTTPException(400, "Period is 7d, year, 12m, all or a year such as 2025")


def since(period, now=None):
    return bounds(period, now)[0]


def stats(user_id, period="12m", top=10):
    start, end, label = bounds(period)
    rows = db.q("""SELECT sender, sender_name, date, pixels, links, companies, hosts FROM plugin_tracker_stats
                   WHERE user_id=? AND skipped=0 AND date>=? AND date<?""",
                (user_id, max(start, oldest()), end if end is not None else 2**62))
    companies, hosts, months, days = Counter(), Counter(), {}, {}
    if period == "7d":                       # a bar per day, empty days too
        for i in range(7):
            day = time.strftime("%Y-%m-%d", time.localtime(start + i * 86400 + 43200))
            days[day] = {"day": day, "checked": 0, "tracked": 0}
    senders = {}
    tracked = pixels = links = linked = 0
    for r in rows:
        month = time.strftime("%Y-%m", time.localtime(r["date"] or 0))
        m = months.setdefault(month, {"month": month, "checked": 0, "tracked": 0})
        m["checked"] += 1
        d = days.get(time.strftime("%Y-%m-%d", time.localtime(r["date"] or 0)))
        if d:
            d["checked"] += 1
        s = senders.setdefault(r["sender"], {"email": r["sender"], "name": r["sender_name"], "messages": 0, "tracked": 0})
        s["messages"] += 1
        if r["links"]:
            linked += 1
            links += r["links"]
        if r["pixels"]:
            tracked += 1
            pixels += r["pixels"]
            m["tracked"] += 1
            if d:
                d["tracked"] += 1
            s["tracked"] += 1
            companies.update(set(json.loads(r["companies"])))     # per message, not per pixel
            hosts.update(set(json.loads(r["hosts"])))
    checked = len(rows)
    top_senders = sorted((s for s in senders.values() if s["tracked"]), key=lambda s: (-s["tracked"], s["email"]))[:top]
    return {
        "period": period, "label": label, "checked": checked, "tracked": tracked,
        "share": round(100 * tracked / checked) if checked else 0, "pixels": pixels,
        "links": links, "linked": linked,
        "companies": [{"name": k, "messages": v, "share": round(100 * v / tracked) if tracked else 0}
                      for k, v in companies.most_common(top)],
        "hosts": [{"host": k, "messages": v, "share": round(100 * v / tracked) if tracked else 0}
                  for k, v in hosts.most_common(top)],
        "senders": top_senders,
        "months": [months[k] for k in sorted(months)][-24:],
        "days": [days[k] for k in sorted(days)],
    }


def register(api):
    global _api
    _api = api
    db.conn().executescript(SCHEMA)
    scanner = Scanner(api)

    def state(user):
        st = store(user.id)
        started = bool(st.get("started"))
        p = progress(user.id) if started else {"done": 0, "total": 0}
        now_rules = rules()
        if started and not st.get("rules") and now_rules:
            st.set("rules", now_rules)          # scanned before rules were remembered: assume these
        return {"blocker": bool(detector()), "started": started, "progress": p,
                "scanning": started and p["done"] < p["total"], "scope": scope(user.id), "scopes": SCOPES,
                "new_rules": bool(started and now_rules and st.get("rules") != now_rules)}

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
            st.set("rules", rules())
        scanner.start()
        scanner.wake.set()
        return state(user)

    @api.router.post("/again")
    def check_again(user=Depends(current_user)):
        """Check every message again with today's rules. The numbers stay until each is redone."""
        st = store(user.id)
        if not st.get("started"):
            raise HTTPException(400, "Start a scan first")
        if not detector():
            raise HTTPException(400, "Turn on the Tracker blocker plugin first: tracker stats use its rules")
        st.set("again", int(time.time()) + 1)
        st.set("rules", rules())
        scanner.start()
        scanner.wake.set()
        return state(user)

    @api.hook("message_indexed")
    def from_index(acc, folder, uid, msgid, parsed):
        report = detector()
        if report and acc.protocol == "imap":
            indexed(acc, folder, uid, msgid, parsed, report)

    @api.router.get("/stats")
    def get_stats(period: str = "12m", user=Depends(current_user)):
        return {**stats(user.id, period), **state(user)}

    @api.router.put("/scope")
    def put_scope(body: dict = Body(...), user=Depends(browser_user)):
        if body.get("scope") not in SCOPES:
            raise HTTPException(400, "Scope is inbox or all")
        store(user.id).set("scope", body["scope"])
        scanner.wake.set()
        return state(user)

    @api.router.get("/latest")
    def latest(email: str, user=Depends(current_user)):
        """The newest message from a sender (for Unsubscribe and Open)."""
        row = db.one("""SELECT m.account_id account, m.folder, m.uid FROM messages m JOIN accounts a ON a.id=m.account_id
                        WHERE a.user_id=? AND m.from_addr=? COLLATE NOCASE ORDER BY m.date DESC LIMIT 1""", (user.id, email.strip()))
        if not row:
            raise HTTPException(404, "No message from that sender any more")
        return dict(row)

    @api.mcp_tool("tracker_stats", "How much of the user's mail tracks them: share of messages with tracking pixels, "
                  "the tracking companies and servers, the senders that track most, links with tracking tags.",
                  {"type": "object", "properties": {"period": {"type": "string", "description": "7d, year, 12m, all or a year such as 2025"}}}, access="read")
    def mcp_stats(user, args):
        return {**stats(user.id, str(args.get("period") or "12m")), **state(user)}
