"""Junk report: what lands in your Junk folder and where it comes from.

Each person starts it with "Scan my Junk". A background thread then reads that person's
Junk folders, newest first (BODY.PEEK, so nothing is marked read), and records for each
message, once by Message-ID: the claimed sending domain and how it fared with SPF, DKIM
and DMARC (as the receiving server reported, read by the Sender trust plugin), the server
that handed it to your mail server (the first public address in the Received headers),
and the domains its links point to (never opened). Records stay after Junk is emptied, so
the numbers keep growing even when the server deletes old Junk.

"Maybe not spam" lists senders still in Junk who pass DKIM or DMARC and whom you know (you
wrote to them, or have mail from them outside Junk), with a Not junk button, and an "It's
junk" button that hides the sender from the list for good (until they are shown again).

The report can be shared: share() builds a copy with nothing personal in it (no addresses
of yours, no names, no subjects, no "maybe not spam"), as Markdown, CSV, JSON or a
blocklist, or as a public snapshot link the person can revoke.
"""
import csv
import html
import io
import ipaddress
import json
import logging
import re
import secrets
import threading
import time
from collections import Counter

from fastapi import Body, Depends, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, Response

from fukumail import db, service
from fukumail.mail import accounts, cache, parse
from fukumail.mail.imap import MessageGone
from fukumail.mail.sync import sync_and_notify
from fukumail.plugins import Storage, plugins
from fukumail.security import browser_user, current_user

log = logging.getLogger("fukumail.plugin.junk-stats")

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_junk_stats (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL,
    folder TEXT NOT NULL,
    msgid TEXT NOT NULL,
    date INTEGER NOT NULL DEFAULT 0,
    sender TEXT NOT NULL DEFAULT '',          -- the From address, lower case (as claimed)
    sender_name TEXT NOT NULL DEFAULT '',
    sender_domain TEXT NOT NULL DEFAULT '',   -- its registrable domain
    spf TEXT NOT NULL DEFAULT '',             -- pass, fail, softfail, none... '' = not reported
    dkim TEXT NOT NULL DEFAULT '',
    dmarc TEXT NOT NULL DEFAULT '',
    relay_host TEXT NOT NULL DEFAULT '',      -- the server that handed it over (its name, if it had one)
    relay_ip TEXT NOT NULL DEFAULT '',
    links INTEGER NOT NULL DEFAULT 0,         -- how many links
    link_domains TEXT NOT NULL DEFAULT '[]',  -- the registrable domains they point to, each once
    to_mine TEXT NOT NULL DEFAULT '[]',       -- which of your addresses it was sent to
    skipped INTEGER NOT NULL DEFAULT 0,       -- too big or unreadable
    checked INTEGER NOT NULL,
    PRIMARY KEY (user_id, account_id, msgid)
);
CREATE INDEX IF NOT EXISTS plugin_junk_stats_date ON plugin_junk_stats(user_id, date);
CREATE TABLE IF NOT EXISTS plugin_junk_stats_shared (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created INTEGER NOT NULL,
    period TEXT NOT NULL,
    data TEXT NOT NULL                        -- the shared report as it was then (share())
);
"""

MAX_SIZE = 2 * 1024 * 1024
BATCH = 50
PAUSE = 0.05
TOP = 15
PERIODS = {"7d": "Last 7 days", "30d": "Last 30 days", "12m": "Last 12 months", "all": "All time"}
FAILED = {"fail", "softfail", "permerror"}          # not "none": a sender that doesn't sign isn't faked, only unverified
MONTH = 30.44 * 86400
PRUNE_CHUNK = 500
FRESH = 60                # seconds: older than this, opening the page reads Junk again
SECOND_LEVEL = {"co", "com", "net", "org", "gov", "ac", "edu", "ltd", "plc", "or", "ne", "go"}
URL_RE = re.compile(r"https?://([^/\s\"'<>?#]+)", re.I)
RECEIVED_RE = re.compile(r"\(\s*([^\s()\[\]]*)\s*\[(?:IPv6:)?([0-9a-fA-F:.]+)\]")
BY_RE = re.compile(r"\bby\s+([a-z0-9.-]+\.[a-z]{2,})", re.I)
PUBLIC_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"

_api = None             # set by register(): the plugin's settings


def store(user_id):
    return Storage("junk-stats", user_id)


# --- reading one message ----------------------------------------------------------------

def registered(host):
    """mail.example.co.uk → example.co.uk. The Phishing check's version when it is on."""
    fn = plugins.exported("phishing-check").get("registered")
    if fn:
        return fn(host)
    labels = (host or "").lower().strip(".").split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def link_hosts(parsed):
    """The host of every web link in the message, from the HTML (the Phishing check's reader
    when it is on) and the plain text. Nothing is fetched."""
    hrefs = []
    fn = plugins.exported("phishing-check").get("links")
    body = parsed.get("html") or ""
    if body and fn:
        hrefs = [h for h, _text in fn(body)]
    elif body:
        hrefs = re.findall(r"""href\s*=\s*["']?([^"'\s>]+)""", body, re.I)
    hosts = []
    text = "" if body else parsed.get("text") or ""      # with HTML, the text is made from it: don't count twice
    found = [m.group(1) for m in (URL_RE.match(h.strip()) for h in hrefs) if m] + URL_RE.findall(text)
    for host in found:                                   # web links only: not mailto:, tel: or #anchors
        host = host.rsplit("@", 1)[-1].split(":")[0].lower().strip(".")
        if host and "." in host and not host.replace(".", "").isdigit():
            hosts.append(host)
    return hosts


def relay(parsed):
    """(name, address) of the server that handed the message to your mail server: the first
    public address in the Received headers, newest first, that isn't one of the receiving
    provider's own servers (same domain as the server that added the newest header).
    ('', '') when there is none."""
    received = [v or "" for k, v in parsed.get("headers") or [] if k.lower() == "received"]
    by = BY_RE.search(received[0]) if received else None
    home = registered(by.group(1)) if by else ""
    for value in received:
        for name, ip in RECEIVED_RE.findall(value):
            try:
                if not ipaddress.ip_address(ip).is_global:
                    continue
            except ValueError:
                continue
            name = name.lower().strip(".")
            if not name or "." not in name or name in ("unknown", "localhost"):
                name = ""
            if name and home and registered(name) == home:
                continue                                     # a hop inside your own provider
            return name, ip
    return "", ""


def auth_of(parsed):
    fn = plugins.exported("sender-trust").get("auth")
    try:
        return fn(parsed) if fn else {}
    except Exception:  # noqa: BLE001 - a header it can't read: unknown
        return {}


def examine(parsed, own):
    """What a Junk message tells: the numbers to record."""
    sender = ((parsed.get("from") or {}).get("email") or "").lower()
    auth = auth_of(parsed)
    host, ip = relay(parsed)
    hosts = link_hosts(parsed)
    recipients = {a["email"].lower() for a in (parsed.get("to") or []) + (parsed.get("cc") or []) if a.get("email")}
    for key, value in parsed.get("headers") or []:
        if key.lower() in ("delivered-to", "x-original-to"):
            recipients.add(str(value).strip().strip("<>").lower())
    return {
        "sender": sender, "sender_name": (parsed.get("from") or {}).get("name") or "",
        "sender_domain": registered(sender.rsplit("@", 1)[-1]) if "@" in sender else "",
        "spf": auth.get("spf", ""), "dkim": auth.get("dkim", ""), "dmarc": auth.get("dmarc", ""),
        "relay_host": host, "relay_ip": ip, "links": len(hosts),
        "link_domains": sorted({registered(h) for h in hosts}),
        "to_mine": sorted(recipients & own),
    }


# --- whose and which folders ------------------------------------------------------------

def own_addresses(user_id):
    out = {a.email.lower() for a in accounts.for_user(user_id)}
    row = db.one("SELECT prefs FROM users WHERE id=?", (user_id,))
    try:
        for ident in json.loads(row["prefs"] or "{}").get("identities") or []:
            email = ident.get("email") if isinstance(ident, dict) else None
            if email:
                out.add(email.lower())
    except (TypeError, ValueError):
        pass
    return out


def own_domains(user_id):
    return {registered(a.rsplit("@", 1)[-1]) for a in own_addresses(user_id) if "@" in a}


def junk_folders(user_id, acc, be=None):
    """The account's Junk folder (as its role says). Read from the server when a backend is
    given, and remembered, so the page needn't ask."""
    st = store(user_id)
    if be is not None:
        st.set(f"junk:{acc.id}", [f["id"] for f in be.folders() if f.get("role") == "junk"])
    return st.get(f"junk:{acc.id}") or []


def oldest(now=None):
    """Mail dated before this is neither checked nor kept (0: keep everything)."""
    try:
        months = float((_api.settings.get("keep_months") if _api else 0) or 0)
    except (TypeError, ValueError):
        months = 0
    return int((now or time.time()) - months * MONTH) if months > 0 else 0


def prune(cutoff, chunk=PRUNE_CHUNK):
    if not cutoff:
        return 0
    gone = 0
    while True:
        cur = db.run(f"""DELETE FROM plugin_junk_stats WHERE rowid IN (
                            SELECT rowid FROM plugin_junk_stats WHERE date < ? LIMIT {int(chunk)})""", (cutoff,))
        gone += cur.rowcount or 0
        if (cur.rowcount or 0) < chunk:
            return gone


# --- scanning ---------------------------------------------------------------------------

def _in(items):
    return ",".join("?" * len(items))


def pending(user_id, acc, limit, folders, cutoff=0):
    if not folders:
        return []
    return db.q(f"""SELECT m.folder, m.uid, m.msgid, m.date, m.size FROM messages m
                    LEFT JOIN plugin_junk_stats j ON j.user_id=? AND j.account_id=m.account_id AND j.msgid=m.msgid
                    WHERE m.account_id=? AND m.folder IN ({_in(folders)}) AND j.msgid IS NULL AND m.date >= ?
                    ORDER BY m.date DESC LIMIT ?""", (user_id, acc.id, *folders, cutoff, limit))


def record(user_id, acc, row, found=None, skipped=False):
    f = found or {}
    db.run("""INSERT OR REPLACE INTO plugin_junk_stats(user_id, account_id, folder, msgid, date, sender, sender_name,
                  sender_domain, spf, dkim, dmarc, relay_host, relay_ip, links, link_domains, to_mine, skipped, checked)
              VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
           (user_id, acc.id, row["folder"], row["msgid"], row["date"] or 0, f.get("sender", ""), f.get("sender_name", "")[:200],
            f.get("sender_domain", ""), f.get("spf", ""), f.get("dkim", ""), f.get("dmarc", ""), f.get("relay_host", ""),
            f.get("relay_ip", ""), int(f.get("links", 0)), json.dumps(f.get("link_domains", [])), json.dumps(f.get("to_mine", [])),
            1 if skipped else 0, int(time.time())))


tries = Counter()           # (account, message) → how often the server didn't hand it over
MAX_TRIES = 3


def scan_batch(user_id, acc, be, limit=BATCH, pause=PAUSE, should_stop=None, folders=()):
    done = 0
    own = own_addresses(user_id)
    for row in pending(user_id, acc, limit, list(folders), oldest()):
        if should_stop and should_stop():
            break
        if (row["size"] or 0) > MAX_SIZE:
            record(user_id, acc, row, skipped=True)
        else:
            try:
                raw, _flags = be.fetch_raw(row["folder"], row["uid"])
            except Exception as exc:
                # Moved or deleted meanwhile: skip it. Any other error is the server's: the round
                # stops and the message is tried again, but not for ever.
                key = (acc.id, row["msgid"])
                tries[key] += 1
                if not isinstance(exc, MessageGone) and tries[key] < MAX_TRIES:
                    raise
                tries.pop(key, None)
                log.info("Junk report: message %s/%s not checked: %s", acc.id, row["uid"], exc)
                record(user_id, acc, row, skipped=True)
                done += 1
                continue
            try:
                record(user_id, acc, row, examine(parse.parse_message(raw), own))
            except Exception as exc:  # noqa: BLE001 - unparsable: skip it
                log.info("Junk report: message %s/%s not checked: %s", acc.id, row["uid"], exc)
                record(user_id, acc, row, skipped=True)
        done += 1
        if pause:
            time.sleep(pause)
    return done


def progress(user_id):
    total = done = 0
    cutoff = oldest()
    for acc in accounts.for_user(user_id):
        fs = junk_folders(user_id, acc)
        if acc.protocol != "imap" or not fs:
            continue
        total += db.one(f"SELECT COUNT(*) n FROM messages WHERE account_id=? AND folder IN ({_in(fs)}) AND date >= ?",
                        (acc.id, *fs, cutoff))["n"]
        done += db.one(f"""SELECT COUNT(*) n FROM messages m JOIN plugin_junk_stats j
                           ON j.user_id=? AND j.account_id=m.account_id AND j.msgid=m.msgid
                           WHERE m.account_id=? AND m.folder IN ({_in(fs)}) AND m.date >= ?""",
                       (user_id, acc.id, *fs, cutoff))["n"]
    return {"done": done, "total": total}


class Scanner:
    """One thread for everyone: works through the Junk of each person who started."""

    def __init__(self, api):
        self.api, self.wake, self.thread = api, threading.Event(), None

    def start(self):
        if not self.thread or not self.thread.is_alive():
            self.thread = threading.Thread(target=self.loop, name="junk-stats", daemon=True)
            self.thread.start()

    def loop(self):
        while True:
            try:
                busy = self.round() if self.api.enabled else False
            except Exception:
                log.exception("Junk report: scan round failed")
                busy = False
            self.wake.wait(1 if busy else 300)
            self.wake.clear()

    def users(self):
        return [r["user_id"] for r in db.q("SELECT DISTINCT user_id FROM plugin_data WHERE plugin='junk-stats' AND key='started'")]

    def round(self):
        gone = prune(oldest())
        if gone:
            log.info("Junk report: forgot %d records older than the time they are kept", gone)
        busy = False
        for user_id in self.users():
            for acc in accounts.for_user(user_id):
                if acc.protocol != "imap":
                    continue
                try:
                    be = accounts.backend(acc)
                    fs = junk_folders(user_id, acc, be)
                    for f in fs:
                        sync_and_notify(acc, f, be)          # Junk changes all the time: its headers first
                    store(user_id).set(f"synced:{acc.id}", int(time.time()))
                    if fs and scan_batch(user_id, acc, be, should_stop=lambda: not self.api.enabled, folders=fs):
                        busy = True
                except Exception as exc:  # noqa: BLE001 - this server doesn't answer: the others still get their turn
                    log.warning("Junk report: account %s not scanned this time: %s", acc.id, exc)
        return busy


# --- the numbers ------------------------------------------------------------------------

def bounds(period, now=None):
    now = now or time.time()
    if period == "7d":
        t = time.localtime(now - 6 * 86400)
        return int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))), PERIODS["7d"]
    if period == "30d":
        t = time.localtime(now - 29 * 86400)
        return int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1))), PERIODS["30d"]
    if period == "12m":
        return int(now - 365 * 86400), PERIODS["12m"]
    if period == "all":
        return 0, PERIODS["all"]
    raise HTTPException(400, "Period is 7d, 30d, 12m or all")


def _share(n, of):
    return round(100 * n / of) if of else 0


def failed(value):
    return (value or "").lower() in FAILED


def stats(user_id, period="30d", top=TOP, leave_out=()):
    """The report for one person: everything, including what is only for them. Mail from the
    senders in `leave_out` isn't counted."""
    start, label = bounds(period)
    rows = db.q("""SELECT * FROM plugin_junk_stats WHERE user_id=? AND skipped=0 AND date>=?""",
                (user_id, max(start, oldest())))
    if leave_out:
        rows = [r for r in rows if r["sender"] not in leave_out]
    mine = own_domains(user_id)
    links, senders, relays, months, days = Counter(), {}, {}, {}, {}
    if period in ("7d", "30d"):                      # a bar per day, empty days too
        for i in range(7 if period == "7d" else 30):
            day = time.strftime("%Y-%m-%d", time.localtime(start + i * 86400 + 43200))
            days[day] = {"day": day, "junk": 0, "failed": 0}
    linked = spoofed = dmarc_fail = spf_fail = dkim_fail = reported = not_to_you = 0
    addresses = Counter()
    for r in rows:
        bad = failed(r["dmarc"]) or (failed(r["spf"]) and failed(r["dkim"]))
        month = time.strftime("%Y-%m", time.localtime(r["date"] or 0))
        m = months.setdefault(month, {"month": month, "junk": 0, "failed": 0})
        m["junk"] += 1
        m["failed"] += bad
        d = days.get(time.strftime("%Y-%m-%d", time.localtime(r["date"] or 0)))
        if d:
            d["junk"] += 1
            d["failed"] += bad
        if r["spf"] or r["dkim"] or r["dmarc"]:
            reported += 1
        spoofed += bad
        dmarc_fail += failed(r["dmarc"])
        spf_fail += failed(r["spf"])
        dkim_fail += failed(r["dkim"])
        domains = json.loads(r["link_domains"] or "[]")
        if domains:
            linked += 1
            links.update(domains)
        to = json.loads(r["to_mine"] or "[]")
        addresses.update(to)
        not_to_you += not to
        if r["sender_domain"]:
            s = senders.setdefault(r["sender_domain"], {"domain": r["sender_domain"], "messages": 0, "failed": 0, "verified": 0})
            s["messages"] += 1
            s["failed"] += bad
            s["verified"] += r["dkim"] == "pass" or r["dmarc"] == "pass"
        if r["relay_ip"]:
            key = registered(r["relay_host"]) if r["relay_host"] else r["relay_ip"]
            if key not in mine:
                x = relays.setdefault(key, {"server": key, "messages": 0, "ips": []})
                x["messages"] += 1
                if r["relay_ip"] not in x["ips"] and len(x["ips"]) < 3:
                    x["ips"].append(r["relay_ip"])
    total = len(rows)
    return {
        "period": period, "label": label, "junk": total, "linked": linked,
        "reported": reported, "spoofed": spoofed, "spoofed_share": _share(spoofed, reported),
        "auth": {"dmarc_fail": dmarc_fail, "spf_fail": spf_fail, "dkim_fail": dkim_fail, "reported": reported},
        "link_domains": [{"domain": k, "messages": v, "share": _share(v, total), "yours": k in mine}
                         for k, v in links.most_common(top)],
        "sender_domains": [dict(s, share=_share(s["messages"], total)) for s in
                           sorted(senders.values(), key=lambda s: (-s["messages"], s["domain"]))[:top]],
        "relays": [dict(x, share=_share(x["messages"], total)) for x in
                   sorted(relays.values(), key=lambda x: (-x["messages"], x["server"]))[:top]],
        "addresses": [{"address": k, "messages": v, "share": _share(v, total)} for k, v in addresses.most_common(top)],
        "not_to_you": not_to_you,
        "rules": sorted(store(user_id).get("rules") or {}),
        "months": [months[k] for k in sorted(months)][-24:],
        "days": [days[k] for k in sorted(days)],
    }


MAX_HIDDEN = 500          # senders someone said "It's junk" to; the oldest are forgotten past this


def hidden_senders(user_id):
    """{email: {name, at}}: senders this person said "It's junk" to."""
    return store(user_id).get("hidden") or {}


def hide_sender(user_id, email, name="", hide=True):
    """ "It's junk" (hide=True) or "Show again" (hide=False) for one sender."""
    email = str(email or "").strip().lower()
    if "@" not in email or len(email) > 254:
        raise HTTPException(400, "Say which sender: an email address")
    mine = dict(hidden_senders(user_id))
    if hide:
        mine[email] = {"name": str(name or "")[:120], "at": int(time.time())}
        if len(mine) > MAX_HIDDEN:
            mine = dict(sorted(mine.items(), key=lambda kv: kv[1].get("at", 0))[-MAX_HIDDEN:])
    elif mine.pop(email, None) is None:
        raise HTTPException(404, "That sender isn't hidden")
    store(user_id).set("hidden", mine)
    return {"ok": True, "email": email, "hidden": hide}


def maybe_not_spam(user_id, limit=20):
    """Senders still in Junk who pass DKIM or DMARC and whom you know: you wrote to them, or
    have mail from them outside Junk. Newest first, with their latest message in Junk.
    Senders you said "It's junk" to are left out."""
    own = own_addresses(user_id)
    gone = set(hidden_senders(user_id))
    out = []
    for acc in accounts.for_user(user_id):
        fs = junk_folders(user_id, acc)
        if not fs:
            continue
        rows = db.q(f"""SELECT j.sender, j.sender_name, m.folder, m.uid, m.date FROM plugin_junk_stats j
                        JOIN messages m ON m.account_id=j.account_id AND m.msgid=j.msgid AND m.folder IN ({_in(fs)})
                        WHERE j.user_id=? AND j.account_id=? AND j.sender != '' AND (j.dkim='pass' OR j.dmarc='pass')
                        ORDER BY m.date DESC""", (*fs, user_id, acc.id))
        seen = {}
        for r in rows:
            if r["sender"] in own or r["sender"].lower() in gone:
                continue
            s = seen.get(r["sender"])
            if s:
                s["messages"] += 1
                continue
            seen[r["sender"]] = {"email": r["sender"], "name": r["sender_name"], "messages": 1,
                                 "latest": {"account": acc.id, "folder": r["folder"], "uid": r["uid"]}, "date": r["date"]}
        for s in seen.values():
            if known(user_id, s["email"], own, fs):
                out.append(s)
    return sorted(out, key=lambda s: -(s["date"] or 0))[:limit]


def known(user_id, email, own, junk):
    """You have mail from them outside Junk, or wrote to them."""
    if db.one(f"""SELECT 1 FROM messages m JOIN accounts a ON a.id=m.account_id
                  WHERE a.user_id=? AND m.from_addr=? COLLATE NOCASE AND m.folder NOT IN ({_in(junk)}) LIMIT 1""",
              (user_id, email, *junk)):
        return True
    mine = sorted(own)
    pattern = '%"' + email.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + '"%'
    return bool(mine and db.one(f"""SELECT 1 FROM messages m JOIN accounts a ON a.id=m.account_id
                                    WHERE a.user_id=? AND lower(m.from_addr) IN ({_in(mine)})
                                      AND m.to_addrs LIKE ? ESCAPE '\\' LIMIT 1""", (user_id, *mine, pattern)))


# --- for the Phishing check: links to sites your spam links to ---------------------------

MIN_SPAM = 2              # a domain counts once this many junk messages linked to it
SPAM_TTL = 600
_spam_cache = {}


def common_domains():
    fn = plugins.exported("phishing-check").get("common")
    return fn() if fn else set()


def spam_domains(user_id):
    """{domain: junk messages that linked to it}, left out: your own domains, those of people
    you know and well-known services (spam links to real sites too). Ten minutes old at most."""
    hit = _spam_cache.get(user_id)
    if hit and time.time() - hit[0] < SPAM_TTL:
        return hit[1]
    counts = Counter()
    for r in db.q("SELECT link_domains FROM plugin_junk_stats WHERE user_id=? AND skipped=0 AND date>=?", (user_id, oldest())):
        counts.update(json.loads(r["link_domains"] or "[]"))
    skip = own_domains(user_id) | {registered(e.rsplit("@", 1)[-1]) for e in people_you_know(user_id) if "@" in e} | common_domains()
    out = {d: n for d, n in counts.items() if n >= MIN_SPAM and d not in skip}
    _spam_cache[user_id] = (time.time(), out)
    return out


def spam_links(user_id, account_id, folder, domains):
    """Which of these registrable domains your junk linked to: [(domain, messages)], most first.
    Nothing for mail in Junk itself, or before the person started the Junk report."""
    st = store(user_id)
    if not st.get("started") or folder in (st.get(f"junk:{account_id}") or []):
        return []
    known = spam_domains(user_id)
    return sorted(((d, known[d]) for d in set(domains) if d in known), key=lambda x: -x[1])


# --- a server filter for a sending domain --------------------------------------------------

def check_rule_domain(user_id, domain):
    """A domain we may send to Junk: its spam really came from it (passed DKIM or DMARC), and
    it isn't yours, a mail provider's or that of someone you know."""
    domain = (domain or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", domain):
        raise HTTPException(400, "That isn't a domain")
    row = db.one("""SELECT COUNT(*) n, SUM(dkim='pass' OR dmarc='pass') ok FROM plugin_junk_stats
                    WHERE user_id=? AND sender_domain=?""", (user_id, domain))
    if not row["n"]:
        raise HTTPException(400, f"No junk from {domain}")
    if not row["ok"]:
        raise HTTPException(400, f"Spammers only pretend to be {domain}: a filter would send its real mail to Junk too")
    fn = plugins.exported("phishing-check").get("free_mail")
    if domain in own_domains(user_id) or (fn and domain in fn()):
        raise HTTPException(400, f"Everyone at {domain} would go to Junk: block single senders instead")
    if domain in {registered(e.rsplit("@", 1)[-1]) for e in people_you_know(user_id) if "@" in e}:
        raise HTTPException(400, f"You know people at {domain}: their mail would go to Junk too")
    return domain


def rule_id(domain):
    return "junk-report-" + re.sub(r"[^a-z0-9]+", "-", domain)


def set_rule(user, domain, on):
    """Add or remove the "{domain} to Junk" filter on each account that got junk from it."""
    sieve = plugins.exported("sieve")
    if not sieve:
        raise HTTPException(400, "Turn on the Filters plugin first: the rule lives on your mail server")
    accs = {a.id: a for a in accounts.for_user(user.id)}
    ids = [r["account_id"] for r in db.q("SELECT DISTINCT account_id FROM plugin_junk_stats WHERE user_id=? AND sender_domain=?",
                                         (user.id, domain))] if on else list(accs)
    done = 0
    for acc_id in ids:
        acc, junk = accs.get(acc_id), (store(user.id).get(f"junk:{acc_id}") or [None])[0]
        if not acc or not junk:
            continue
        state = sieve["read"](user, acc_id)
        if not state.get("available"):
            if on:
                raise HTTPException(400, "Your mail server has no filters")
            continue
        model = state["model"]
        rules = [r for r in model["rules"] if r.get("id") != rule_id(domain)]
        for r in rules:                 # made before 0.44.10: "@shop.co" also caught "@shop.com"
            if str(r.get("id", "")).startswith("junk-report-"):
                for c in r.get("conditions") or []:
                    if c.get("op") == "contains" and str(c.get("value", "")).startswith("@"):
                        c.update(op="domain_is", value=c["value"][1:])
        if on:
            rules.append({"id": rule_id(domain), "name": f"Junk report: mail from {domain} to Junk", "enabled": True, "match": "all",
                          "conditions": [{"field": "from", "op": "domain_is", "value": domain}],
                          "actions": [{"type": "move", "folder": junk}], "stop": True})
        if on or len(rules) != len(model["rules"]):
            sieve["write"](user, {"rules": rules, "vacation": model["vacation"]}, acc_id)
            done += 1
    st = store(user.id)
    kept = dict(st.get("rules") or {})
    if on:
        kept[domain] = int(time.time())
    else:
        kept.pop(domain, None)
    st.set("rules", kept)
    return done


# --- sharing ------------------------------------------------------------------------------

def people_you_know(user_id):
    """Everyone with mail from them outside Junk, and everyone you wrote to (lower case)."""
    junk = sorted({f for a in accounts.for_user(user_id) for f in junk_folders(user_id, a)}) or [""]
    out = {r["e"] for r in db.q(f"""SELECT DISTINCT lower(m.from_addr) e FROM messages m JOIN accounts a ON a.id=m.account_id
                                    WHERE a.user_id=? AND m.folder NOT IN ({_in(junk)})""", (user_id, *junk))}
    own = sorted(own_addresses(user_id))
    if own:
        for r in db.q(f"""SELECT m.to_addrs FROM messages m JOIN accounts a ON a.id=m.account_id
                          WHERE a.user_id=? AND lower(m.from_addr) IN ({_in(own)})""", (user_id, *own)):
            try:
                out.update((x.get("email") or "").lower() for x in json.loads(r["to_addrs"] or "[]") if isinstance(x, dict))
            except (TypeError, ValueError):
                pass
    return out - {""}


def share(user_id, period="30d", top=TOP):
    """The report with nothing personal in it, to show others: spam domains, the servers that
    sent it and the counts. Left out: your addresses and domains, names, subjects, and all
    mail from people you know (good mail filed as Junk by mistake mustn't be shown as spam)."""
    s = stats(user_id, period, top, leave_out=people_you_know(user_id))
    return {
        "title": "Junk mail report", "made_with": "FukuMail", "period": s["period"], "label": s["label"],
        "made": time.strftime("%Y-%m-%d", time.gmtime()),
        "junk": s["junk"], "with_links": s["linked"], "checked_by_server": s["reported"],
        "failed_checks": s["spoofed"], "failed_share": s["spoofed_share"],
        "link_domains": [{k: d[k] for k in ("domain", "messages", "share")} for d in s["link_domains"] if not d["yours"]],
        "sender_domains": [{k: d[k] for k in ("domain", "messages", "failed", "share")} for d in s["sender_domains"]
                           if d["domain"] not in own_domains(user_id)],
        "relays": s["relays"],
        "days": s["days"], "months": s["months"],
    }


def defang(domain):
    return domain.replace(".", "[.]")


def as_markdown(r):
    lines = [f"## {r['title']}: {r['label']}", "",
             f"{r['junk']:,} junk messages. {r['failed_share']}% of those the mail server checked failed SPF, DKIM or DMARC "
             f"(the sender was faked). {r['with_links']:,} had links.", ""]
    if r["link_domains"]:
        lines += ["**Where the links point** (don't visit these):", ""]
        lines += [f"- `{defang(d['domain'])}`: {d['messages']:,} messages" for d in r["link_domains"]] + [""]
    if r["sender_domains"]:
        lines += ["**Sending domains** (as claimed; many are faked):", ""]
        lines += [f"- `{defang(d['domain'])}`: {d['messages']:,} messages, {d['failed']:,} failed checks" for d in r["sender_domains"]] + [""]
    if r["relays"]:
        lines += ["**Servers that delivered it:**", ""]
        lines += [f"- `{defang(x['server'])}` ({', '.join(x['ips'])}): {x['messages']:,} messages" for x in r["relays"]] + [""]
    lines.append(f"_Made {r['made']} with {r['made_with']}. Nothing in it identifies the person who received the mail._")
    return "\n".join(lines)


def as_csv(r):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["kind", "name", "messages", "share", "detail"])
    for d in r["link_domains"]:
        w.writerow(["link_domain", d["domain"], d["messages"], d["share"], ""])
    for d in r["sender_domains"]:
        w.writerow(["sender_domain", d["domain"], d["messages"], d["share"], f"{d['failed']} failed checks"])
    for x in r["relays"]:
        w.writerow(["relay", x["server"], x["messages"], x["share"], " ".join(x["ips"])])
    return out.getvalue()


def as_blocklist(r):
    head = [f"# Domains linked from junk mail: {r['label']}, made {r['made']} with {r['made_with']}.",
            "# One per line. Check before you block: a few may be ordinary services spam also links to."]
    return "\n".join(head + [d["domain"] for d in r["link_domains"]]) + "\n"


PUBLIC_STYLE = """
:root { color-scheme: light dark; --bg: #f7f5f2; --fg: #2b2a33; --muted: #6b6878; --line: #e4e0da; --accent: #6c5ce7; --bar: #ded9f7; }
@media (prefers-color-scheme: dark) { :root { --bg: #1b1a22; --fg: #ecebf3; --muted: #a9a6b8; --line: #34323f; --accent: #a99cf5; --bar: #3a3560; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg); font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }
main { max-width: 52rem; margin: 0 auto; padding: 2rem 1.2rem 3rem; }
h1 { font-size: 1.7rem; margin: 0 0 .2rem; } h2 { font-size: 1.05rem; margin: 2rem 0 .6rem; }
.muted { color: var(--muted); }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr)); gap: .7rem; margin: 1.2rem 0; }
.card { border: 1px solid var(--line); border-radius: 12px; padding: .8rem 1rem; }
.big { font-size: 1.7rem; font-weight: 650; color: var(--accent); }
table { width: 100%; border-collapse: collapse; font-size: .92rem; }
th, td { text-align: left; padding: .4rem .5rem; border-bottom: 1px solid var(--line); vertical-align: top; }
th { color: var(--muted); font-weight: 500; } td.n { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
code { font-size: .9em; overflow-wrap: anywhere; }
.bar { height: .45rem; background: var(--bar); border-radius: 99px; min-width: 2px; }
footer { margin-top: 2.5rem; font-size: .85rem; }
"""


def as_html(r):
    e = html.escape

    def table(title, head, rows):
        if not rows:
            return ""
        return (f"<h2>{e(title)}</h2><table><tr>{''.join(f'<th>{e(h)}</th>' for h in head)}</tr>"
                + "".join("<tr>" + "".join(rows_i) + "</tr>" for rows_i in rows) + "</table>")

    def n(v):
        return f'<td class="n">{int(v):,}</td>'

    links = [[f"<td>{i}</td>", f"<td><code>{e(defang(d['domain']))}</code></td>", n(d["messages"]),
              f'<td style="width:30%"><div class="bar" style="width:{max(2, d["share"])}%"></div></td>']
             for i, d in enumerate(r["link_domains"], 1)]
    senders = [[f"<td>{i}</td>", f"<td><code>{e(defang(d['domain']))}</code></td>", n(d["messages"]), n(d["failed"])]
               for i, d in enumerate(r["sender_domains"], 1)]
    def server(x):
        return '<td class="muted">no name</td>' if x["server"] in x["ips"] else f"<td><code>{e(defang(x['server']))}</code></td>"

    relays = [[f"<td>{i}</td>", server(x), f"<td><code>{e(', '.join(x['ips']))}</code></td>",
               n(x["messages"])] for i, x in enumerate(r["relays"], 1)]
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">
<title>{e(r['title'])}: {e(r['label'])}</title><style>{PUBLIC_STYLE}</style></head><body><main>
<h1>{e(r['title'])}</h1><p class="muted">{e(r['label'])}, made {e(r['made'])}. Shared to help others spot the same spam.
Domains are written with [.] so they can't be clicked: don't visit them.</p>
<div class="cards"><div class="card"><div class="muted">Junk messages</div><div class="big">{r['junk']:,}</div></div>
<div class="card"><div class="muted">Faked sender</div><div class="big">{r['failed_share']}%</div><div class="muted">failed SPF, DKIM or DMARC</div></div>
<div class="card"><div class="muted">With links</div><div class="big">{r['with_links']:,}</div></div></div>
{table("Where the links point", ["A/A", "Domain", "Messages", ""], links)}
{table("Sending domains (as claimed; many are faked)", ["A/A", "Domain", "Messages", "Failed checks"], senders)}
{table("Servers that delivered it", ["A/A", "Server", "Addresses", "Messages"], relays)}
<footer class="muted">Made with {e(r['made_with'])}. Nothing in this report identifies the person who received the mail.</footer>
</main></body></html>"""


def public_on():
    return bool(_api.settings.get("public_links", True)) if _api else False


def snapshots(user_id):
    return [{"token": r["token"], "created": r["created"], "period": r["period"], "label": PERIODS.get(r["period"], r["period"])}
            for r in db.q("SELECT token, created, period FROM plugin_junk_stats_shared WHERE user_id=? ORDER BY created DESC", (user_id,))]


def register(api):
    global _api
    _api = api
    db.conn().executescript(SCHEMA)
    scanner = Scanner(api)

    def state(user):
        started = bool(store(user.id).get("started"))
        p = progress(user.id) if started else {"done": 0, "total": 0}
        accs = [a for a in accounts.for_user(user.id) if a.protocol == "imap" and junk_folders(user.id, a)]
        has_junk = bool(accs)
        first = started and any(not store(user.id).get(f"synced:{a.id}") for a in accs)   # Junk not read yet
        # Stale numbers are not refreshed here: this state is served to GET routes and to
        # read-level agent tools, which must stay read-only. The web app posts /scan for that.
        stale = started and any(time.time() - (store(user.id).get(f"synced:{a.id}") or 0) > FRESH for a in accs)
        return {"started": started, "progress": p, "scanning": started and (first or p["done"] < p["total"]), "refreshing": stale,
                "junk_folder": has_junk or not started, "auth_known": bool(plugins.exported("sender-trust").get("auth")),
                "public_links": public_on(), "periods": PERIODS}

    @api.hook("startup")
    def startup():
        scanner.start()

    @api.hook("new_mail")
    def new_mail(acc, folder, count):
        if store(acc.user_id).get("started") and folder in junk_folders(acc.user_id, acc):
            scanner.wake.set()

    @api.router.get("/stats")                     # → GET /api/plugins/junk-stats/stats
    def get_stats(period: str = "30d", user=Depends(current_user)):
        st = state(user)
        hidden = [{"email": e, **v} for e, v in sorted(hidden_senders(user.id).items(), key=lambda kv: -kv[1].get("at", 0))]
        return {**stats(user.id, period), "maybe_not_spam": maybe_not_spam(user.id) if st["started"] else [],
                "maybe_hidden": hidden if st["started"] else [], **st}

    @api.router.post("/scan")
    def start_scan(user=Depends(current_user)):
        imap = [a for a in accounts.for_user(user.id) if a.protocol == "imap"]
        if not imap:
            raise HTTPException(400, "The Junk report needs an IMAP account")
        if not any(junk_folders(user.id, a, accounts.backend(a)) for a in imap):
            raise HTTPException(400, "Your mail server has no Junk folder (none is marked as Junk)")
        st = store(user.id)
        if not st.get("started"):
            st.set("started", int(time.time()))
        scanner.start()
        scanner.wake.set()
        return state(user)

    @api.router.post("/notjunk")
    def not_junk(body: dict = Body(...), user=Depends(current_user)):
        """Not junk for a "maybe not spam" message: back to the Inbox, and off this list at once."""
        try:
            account, folder, uid = int(body["account"]), str(body["folder"]), int(body["uid"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(400, "Say which message: account, folder and uid") from None
        out = service.junk(user, account, folder, [uid], False)      # checks the account is theirs
        cache.forget(account, folder, [uid])
        return out

    @api.router.post("/hide")
    def hide(body: dict = Body(...), user=Depends(current_user)):
        """ "It's junk" for a "maybe not spam" sender: off this list for good; hide: false shows them again.
        The message stays in Junk."""
        return hide_sender(user.id, body.get("email"), body.get("name") or "", body.get("hide", True) is not False)

    @api.router.post("/rule")
    def add_rule(body: dict = Body(...), user=Depends(browser_user)):
        """A server filter: mail from this domain goes straight to Junk."""
        domain = check_rule_domain(user.id, body.get("domain"))
        set_rule(user, domain, True)
        return {"ok": True, "domain": domain, "rules": sorted(store(user.id).get("rules") or {})}

    @api.router.delete("/rule/{domain}")
    def remove_rule(domain: str, user=Depends(browser_user)):
        set_rule(user, domain.strip().lower(), False)
        return {"ok": True, "rules": sorted(store(user.id).get("rules") or {})}

    api.export(spam_links=spam_links)          # for the Phishing check

    @api.router.get("/share")
    def get_share(period: str = "30d", format: str = "json", user=Depends(current_user)):
        """The report without anything personal: json, md (Markdown), csv or txt (a blocklist)."""
        r = share(user.id, period)
        name = f"junk-report-{r['made']}-{period}"
        if format == "json":
            return JSONResponse(r, headers={"Content-Disposition": f'attachment; filename="{name}.json"'})
        if format == "md":
            return Response(as_markdown(r), media_type="text/markdown; charset=utf-8")
        if format == "csv":
            return Response(as_csv(r), media_type="text/csv; charset=utf-8",
                            headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})
        if format == "txt":
            return Response(as_blocklist(r), media_type="text/plain; charset=utf-8",
                            headers={"Content-Disposition": f'attachment; filename="{name}-domains.txt"'})
        raise HTTPException(400, "Format is json, md, csv or txt")

    @api.router.get("/shared")
    def list_shared(user=Depends(current_user)):
        return {"links": snapshots(user.id), "public_links": public_on()}

    @api.router.post("/shared")
    def make_shared(body: dict = Body(default={}), user=Depends(browser_user)):
        """A public link to the report as it is now. It doesn't change later; revoke it any time."""
        if not public_on():
            raise HTTPException(403, "Your administrator turned public report links off")
        period = str(body.get("period") or "30d")
        r = share(user.id, period)
        if not r["junk"]:
            raise HTTPException(400, "Nothing to share yet: no junk in this period")
        if db.one("SELECT COUNT(*) n FROM plugin_junk_stats_shared WHERE user_id=?", (user.id,))["n"] >= 20:
            raise HTTPException(400, "You have 20 shared links: revoke one first")
        token = secrets.token_urlsafe(18)
        db.run("INSERT INTO plugin_junk_stats_shared(token, user_id, created, period, data) VALUES(?,?,?,?,?)",
               (token, user.id, int(time.time()), period, json.dumps(r)))
        return {"token": token, "links": snapshots(user.id)}

    @api.router.delete("/shared/{token}")
    def revoke_shared(token: str, user=Depends(browser_user)):
        db.run("DELETE FROM plugin_junk_stats_shared WHERE token=? AND user_id=?", (token, user.id))
        return {"ok": True, "links": snapshots(user.id)}

    @api.router.get("/public/{token}", include_in_schema=False)
    def public(token: str, format: str = "html"):
        """A shared report, for anyone with the link. Nothing personal is in it."""
        row = db.one("SELECT data FROM plugin_junk_stats_shared WHERE token=?", (token,)) if public_on() else None
        if not row:
            return HTMLResponse("<!DOCTYPE html><title>Not found</title><p>This report isn't shared any more.</p>", status_code=404)
        r = json.loads(row["data"])
        headers = {"Cache-Control": "public, max-age=300", "X-Robots-Tag": "noindex", "Content-Security-Policy": PUBLIC_CSP,
                   "Referrer-Policy": "no-referrer"}
        if format == "json":
            return JSONResponse(r, headers=headers)
        return HTMLResponse(as_html(r), headers=headers)

    @api.mcp_tool("junk_stats", "What lands in the user's Junk folder: the domains spam links point to, the claimed "
                  "sending domains and how many failed SPF/DKIM/DMARC, the servers that delivered it, per day or month.",
                  {"type": "object", "properties": {"period": {"type": "string", "description": "7d, 30d, 12m or all"}}}, access="read")
    def mcp_stats(user, args):
        return {**stats(user.id, str(args.get("period") or "30d")), **state(user)}
