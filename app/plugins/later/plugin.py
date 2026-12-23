"""Later: send a message at a chosen time, and snooze a message until a chosen time.

- Send later stores the finished message (with its attachments) in FukuMail's database
  and sends it through the normal send path when the time comes. Forwarded attachments
  are copied when it is scheduled, so it still works if the original is deleted.
- Snooze moves a message into a "Snoozed" folder on the mail server (so it disappears
  from the Inbox on every device) and moves it back, unread, when the time comes. It is
  found again by its Message-ID, because the server gives it a new UID when it moves.

A background thread checks every 20 seconds. IMAP accounts only for snoozing. When the mail
server is down it tries again, less and less often: a snooze until the message is back, a
scheduled message for a day and only when it certainly wasn't sent.
"""
import json
import threading
import time

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from fukumail import db, service
from fukumail.api import _compose_form
from fukumail.config import config
from fukumail.mail import accounts, smtp
from fukumail.mail.sync import sync_and_notify
from fukumail.security import _load_user, current_user

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_later_sends (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL,
    send_at INTEGER NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',      -- waiting | sending | editing | failed
    error TEXT NOT NULL DEFAULT '',
    created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS plugin_later_sends_due ON plugin_later_sends(status, send_at);
CREATE TABLE IF NOT EXISTS plugin_later_files (
    send_id INTEGER NOT NULL REFERENCES plugin_later_sends(id) ON DELETE CASCADE,
    n INTEGER NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    data BLOB NOT NULL,
    PRIMARY KEY (send_id, n)
);
CREATE TABLE IF NOT EXISTS plugin_later_snoozes (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL,
    folder TEXT NOT NULL,                        -- where it goes back to
    snoozed_in TEXT NOT NULL,                    -- the Snoozed folder's id
    msgid TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    sender TEXT NOT NULL DEFAULT '',
    until INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'snoozed',      -- snoozed | failed
    error TEXT NOT NULL DEFAULT '',
    created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS plugin_later_snoozes_due ON plugin_later_snoozes(status, until);
"""

TICK = 20                      # seconds between checks
MAX_AHEAD = 400 * 86400        # furthest a message can be scheduled
SNOOZED = "Snoozed"
RETRY_FIRST, RETRY_MOST = 60, 3600      # seconds until the next try: doubles each time
SEND_RETRY = 86400             # how late a scheduled message may still go out by itself
BUSY = "It's being sent or moved to Drafts right now"


def check_time(ts, now=None):
    now = now or time.time()
    try:
        ts = int(float(ts))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "Choose a time") from exc
    if ts < now - 60:
        raise HTTPException(400, "That time has already passed")
    if ts > now + MAX_AHEAD:
        raise HTTPException(400, "That's too far ahead (a year at most)")
    return ts


def _detail(exc):
    return str(getattr(exc, "detail", None) or exc) or type(exc).__name__


def not_sent(exc):
    """True when this failed send certainly didn't go out, and may work later."""
    while exc:
        if isinstance(exc, smtp.NotSent):
            return True
        exc = exc.__cause__
    return False


class Backoff:
    """When to try again what failed. Kept in memory: a restart tries everything at once."""

    def __init__(self):
        self._tries = {}                         # key -> (failures, not before)
        self._lock = threading.Lock()

    def ready(self, key, now):
        return self._tries.get(key, (0, 0))[1] <= now

    def failures(self, key):
        return self._tries.get(key, (0, 0))[0]

    def failed(self, key, now):
        with self._lock:
            n = self.failures(key) + 1
            self._tries[key] = (n, now + min(RETRY_MOST, RETRY_FIRST * 2 ** min(n - 1, 10)))

    def keep(self, keys):
        """Forget everything else: it worked, or was removed."""
        with self._lock:
            self._tries = {k: v for k, v in self._tries.items() if k in keys}


def snoozed_folder(be):
    """The Snoozed folder's id, made if missing."""
    for f in be.folders():
        last = (f.get("name") or f["id"]).split(f.get("delim") or "/")[-1]
        if last.lower() == SNOOZED.lower() or f["id"].lower() == SNOOZED.lower():
            return f["id"]
    return be.create_folder(SNOOZED)


def find_uid(account_id, folder, msgid):
    row = db.one("SELECT uid FROM messages WHERE account_id=? AND folder=? AND msgid=? ORDER BY uid DESC LIMIT 1",
                 (account_id, folder, msgid))
    return row["uid"] if row else None


# --- scheduling ---------------------------------------------------------------------

def schedule(user, payload, uploads, send_at):
    """Store a message to send at `send_at`; returns its id."""
    service.check_may_send(user, "schedule mail")
    smtp.check_payload(payload)
    acc, be = service._backend(user, payload.get("account"))
    if not smtp.recipients_present(payload):
        raise HTTPException(400, "Add at least one recipient")
    files = list(uploads)
    fwd = payload.get("forward_of")
    if fwd and payload.get("include_attachments", True):
        files += service._forwarded_attachments(user, fwd)     # copy them now: the original may be gone later
    payload = {**payload, "account": acc.id, "include_attachments": False}
    limit = int(config.get("app.max_attachment_mb", 25)) * 1024 * 1024
    if sum(len(f[2]) for f in files) > limit:
        raise HTTPException(413, f"Attachments are larger than {limit // 1048576} MB")
    smtp.build(acc, service.identity(user, acc, payload.get("identity")), payload, files)   # fails now, not at send time
    draft = payload.pop("draft_uid", None)
    cur = db.run("INSERT INTO plugin_later_sends(user_id, account_id, send_at, payload, created) VALUES (?,?,?,?,?)",
                 (user.id, acc.id, send_at, json.dumps(payload), int(time.time())))
    sid = cur.lastrowid
    db.many("INSERT INTO plugin_later_files(send_id, n, name, type, data) VALUES (?,?,?,?,?)",
            [(sid, n, f[0], f[1], bytes(f[2])) for n, f in enumerate(files)])
    if draft:
        try:                                     # the draft became this scheduled message
            drafts = be.role_folder("drafts")
            if drafts:
                be.delete(drafts, [int(draft)], trash=drafts)
        except Exception:
            pass
    return sid


def _load_send(user_id, sid):
    row = db.one("SELECT * FROM plugin_later_sends WHERE id=? AND user_id=?", (sid, user_id))
    if not row:
        raise HTTPException(404, "That scheduled message is gone")
    files = [(f["name"], f["type"], f["data"]) for f in
             db.q("SELECT name, type, data FROM plugin_later_files WHERE send_id=? ORDER BY n", (sid,))]
    return row, json.loads(row["payload"]), files


def send_one(user, sid):
    """Send a stored message now. Removes it when sent. When it certainly didn't go out it stays
    as it was, with the reason; otherwise it is marked failed, for the person to decide."""
    row, payload, files = _load_send(user.id, sid)
    claimed = db.run("UPDATE plugin_later_sends SET status='sending' WHERE id=? AND status IN ('waiting', 'failed')", (sid,))
    if not claimed.rowcount:
        raise HTTPException(409, BUSY)
    try:
        res = service.send(user, payload, files)
    except Exception as exc:
        status = row["status"] if not_sent(exc) else "failed"
        db.run("UPDATE plugin_later_sends SET status=?, error=? WHERE id=?", (status, _detail(exc)[:500], sid))
        raise
    db.run("DELETE FROM plugin_later_sends WHERE id=?", (sid,))
    return res


def unschedule(user, sid):
    """Take a scheduled message back: it becomes a draft again."""
    row, payload, files = _load_send(user.id, sid)
    # Claim it before the slow part, so its time can't come while the draft is being saved.
    if not db.run("UPDATE plugin_later_sends SET status='editing' WHERE id=? AND status IN ('waiting', 'failed')", (sid,)).rowcount:
        raise HTTPException(409, BUSY)
    try:
        res = service.save_draft(user, payload, files)
    except Exception:
        db.run("UPDATE plugin_later_sends SET status=? WHERE id=?", (row["status"], sid))     # as it was
        raise
    db.run("DELETE FROM plugin_later_sends WHERE id=?", (sid,))
    return res


# --- snoozing -----------------------------------------------------------------------

def snooze(user, account_id, folder, uid, until):
    acc, be = service._backend(user, account_id)
    if acc.protocol != "imap":
        raise HTTPException(400, "Snoozing needs an IMAP account")
    row = db.one("SELECT msgid, subject, from_name, from_addr FROM messages WHERE account_id=? AND folder=? AND uid=?",
                 (acc.id, folder, int(uid)))
    if not row or not row["msgid"]:
        raise HTTPException(400, "This message can't be snoozed (it has no Message-ID)")
    target = snoozed_folder(be)
    if folder == target:
        raise HTTPException(400, "It's already snoozed")
    service.move(user, acc.id, folder, [int(uid)], target)
    cur = db.run("""INSERT INTO plugin_later_snoozes(user_id, account_id, folder, snoozed_in, msgid, subject, sender, until, created)
                    VALUES (?,?,?,?,?,?,?,?,?)""",
                 (user.id, acc.id, folder, target, row["msgid"], row["subject"] or "", row["from_name"] or row["from_addr"] or "",
                  until, int(time.time())))
    return cur.lastrowid


def wake(user, zid):
    """Move a snoozed message back where it was, unread."""
    z = db.one("SELECT * FROM plugin_later_snoozes WHERE id=? AND user_id=?", (zid, user.id))
    if not z:
        raise HTTPException(404, "That snooze is gone")
    acc = accounts.get(user.id, z["account_id"])
    be = accounts.backend(acc)
    try:
        sync_and_notify(acc, z["snoozed_in"], be)
        uid = find_uid(acc.id, z["snoozed_in"], z["msgid"])
        if uid is None:              # moved or deleted by hand meanwhile: nothing to bring back
            db.run("DELETE FROM plugin_later_snoozes WHERE id=?", (zid,))
            return {"ok": True, "found": False}
        dest = z["folder"]
        if dest not in {f["id"] for f in be.folders()}:
            dest = "INBOX"
        service.set_flags(user, acc.id, z["snoozed_in"], [uid], remove=["\\Seen"])
        service.move(user, acc.id, z["snoozed_in"], [uid], dest)
        db.run("DELETE FROM plugin_later_snoozes WHERE id=?", (zid,))
    except Exception as exc:
        db.run("UPDATE plugin_later_snoozes SET status='failed', error=? WHERE id=?", (_detail(exc)[:500], zid))
        raise
    try:
        sync_and_notify(acc, dest, be)
    except Exception:                            # it is back; the next sync shows it
        pass
    return {"ok": True, "found": True, "folder": dest}


def send_due(log, backoff, now=None, run=None, busy=None):
    """Send the scheduled messages whose time has come: each account's one after the other,
    through run(), so a slow server holds up only its own. `busy`: accounts still at it."""
    now = int(now or time.time())
    busy = set() if busy is None else busy
    rows = db.q("SELECT id, user_id, account_id, send_at, status FROM plugin_later_sends "
                "WHERE status IN ('waiting', 'sending') AND send_at<=? ORDER BY send_at", (now,))
    backoff.keep({r["id"] for r in rows})
    due = {}
    for r in sorted((r for r in rows if r["status"] == "waiting" and backoff.ready(r["id"], now)), key=lambda r: backoff.failures(r["id"])):
        due.setdefault(r["account_id"], []).append(r)
    for account_id, mine in due.items():
        if account_id in busy:
            continue
        busy.add(account_id)
        if run:
            run(_send_account, log, backoff, now, busy, account_id, mine)
        else:
            _send_account(log, backoff, now, busy, account_id, mine)


def _send_account(log, backoff, now, busy, account_id, rows):
    try:
        for r in rows:
            user = _load_user(r["user_id"], "plugin")
            if not user:
                continue
            try:
                send_one(user, r["id"])
                log.info("Sent scheduled message %s", r["id"])
            except Exception as exc:
                log.warning("Scheduled message %s failed: %s", r["id"], _detail(exc))
                if not not_sent(exc):
                    continue
                backoff.failed(r["id"], now)
                if now - r["send_at"] > SEND_RETRY:       # too late to go out without asking
                    db.run("UPDATE plugin_later_sends SET status='failed' WHERE id=? AND status='waiting'", (r["id"],))
                return                                    # its server is down: don't wait for it again now
    finally:
        busy.discard(account_id)


def wake_due(log, backoff, now=None):
    """Bring back the snoozed messages whose time has come, and those that couldn't before."""
    now = int(now or time.time())
    rows = db.q("SELECT id, user_id, account_id FROM plugin_later_snoozes WHERE status IN ('snoozed', 'failed') AND until<=? ORDER BY until", (now,))
    backoff.keep({r["id"] for r in rows})
    down = set()
    for r in sorted((r for r in rows if backoff.ready(r["id"], now)), key=lambda r: backoff.failures(r["id"]))[:20]:
        user = _load_user(r["user_id"], "plugin")
        if not user or r["account_id"] in down:
            continue
        try:
            wake(user, r["id"])
        except Exception as exc:
            log.warning("Snoozed message %s couldn't come back: %s", r["id"], _detail(exc))
            down.add(r["account_id"])
            backoff.failed(r["id"], now)


def items(user_id):
    sends = []
    for r in db.q("SELECT id, account_id, send_at, payload, status, error FROM plugin_later_sends WHERE user_id=? ORDER BY send_at", (user_id,)):
        p = json.loads(r["payload"])
        n = db.one("SELECT COUNT(*) n FROM plugin_later_files WHERE send_id=?", (r["id"],))["n"]
        sends.append({"id": r["id"], "account": r["account_id"], "send_at": r["send_at"], "status": r["status"], "error": r["error"],
                      "to": [a.get("email") if isinstance(a, dict) else a for a in (p.get("to") or []) + (p.get("cc") or []) + (p.get("bcc") or [])],
                      "subject": p.get("subject") or "", "attachments": n})
    snoozes = [dict(r) for r in db.q("""SELECT id, account_id account, folder, subject, sender, until, status, error
                                        FROM plugin_later_snoozes WHERE user_id=? ORDER BY until""", (user_id,))]
    return {"sends": sends, "snoozes": snoozes}


def register(api):
    db.conn().executescript(SCHEMA)
    # A send that was running when FukuMail stopped may or may not have gone out: never retry it blindly.
    db.run("UPDATE plugin_later_sends SET status='failed', error='FukuMail restarted while sending it. Check Sent before sending again.' "
           "WHERE status='sending'")
    db.run("UPDATE plugin_later_sends SET status='failed', error='FukuMail restarted while moving it to Drafts. Check Drafts before sending it.' "
           "WHERE status='editing'")

    sends, snoozes, busy = Backoff(), Backoff(), set()

    def loop():
        time.sleep(15)
        while True:
            if api.enabled:
                try:
                    send_due(api.log, sends, run=service.in_background, busy=busy)
                    wake_due(api.log, snoozes)
                except Exception:
                    api.log.exception("Later: check failed")
            time.sleep(TICK)

    @api.hook("startup")
    def start():
        threading.Thread(target=loop, name="later", daemon=True).start()

    @api.router.get("/items")                         # → GET /api/plugins/later/items
    def list_items(user=Depends(current_user)):
        return items(user.id)

    @api.router.post("/send")
    async def schedule_send(request: Request, user=Depends(current_user)):
        payload, uploads = await _compose_form(request)
        send_at = check_time(payload.pop("send_at", None))
        sid = await run_in_threadpool(schedule, user, payload, uploads, send_at)
        return {"ok": True, "id": sid, "send_at": send_at}

    @api.router.post("/send/{sid}/now")
    def send_now(sid: int, user=Depends(current_user)):
        service.check_may_send(user)             # before it is claimed: a refusal must not mark it failed
        return send_one(user, sid)

    @api.router.post("/send/{sid}/edit")
    def edit(sid: int, user=Depends(current_user)):
        return unschedule(user, sid)

    @api.router.post("/send/{sid}/retry")
    def retry(sid: int, body: dict, user=Depends(current_user)):
        service.check_may_send(user, "schedule mail")
        _load_send(user.id, sid)
        at = check_time(body.get("send_at") or time.time())
        db.run("UPDATE plugin_later_sends SET status='waiting', error='', send_at=? WHERE id=? AND user_id=? AND status='failed'",
               (at, sid, user.id))
        return {"ok": True}

    @api.router.post("/snooze")
    def snooze_route(body: dict, user=Depends(current_user)):
        until = check_time(body.get("until"))
        zid = snooze(user, body.get("account"), body.get("folder") or "", body.get("uid"), until)
        return {"ok": True, "id": zid, "until": until}

    @api.router.post("/snooze/{zid}/wake")
    def wake_route(zid: int, user=Depends(current_user)):
        return wake(user, zid)

    @api.mcp_tool("list_scheduled", "List messages scheduled to be sent later and messages snoozed until later.", access="read")
    def mcp_list(user, args):
        return items(user.id)
