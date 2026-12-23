"""Undo send: hold a sent message on the server for a few seconds, so it can be taken back.

The browser posts the finished message to /hold instead of /api/send. It waits here (with
its attachments) until its time, then goes out through the normal send path. Holding it
on the server, not in the browser, means it still goes out when the tab closes or the
phone locks right after Send (iOS pauses a page's timers in the background).

- Undo works while the message is still waiting; once it is being sent, it is too late.
- A message that can't be sent is saved to Drafts, so nothing is lost even if the page
  that sent it is gone. When Drafts can't be reached either, it stays here, and that is
  tried again until it works. The same goes for one that was being sent when FukuMail
  stopped: it may have gone out, so it is never sent again without asking.
- A background thread checks every second. Finished entries are kept 10 minutes, so the
  page can read the result, then removed.
"""
import json
import threading
import time

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from fukumail import db, service
from fukumail.api import _compose_form
from fukumail.mail import smtp
from fukumail.security import _load_user, current_user

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_undo_send (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    send_at INTEGER NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'waiting',      -- waiting | sending | sent | failed | maybe; still to be saved to Drafts: unsaved | unsure
    result TEXT NOT NULL DEFAULT '',             -- a warning when sent, the error when failed
    created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS plugin_undo_send_due ON plugin_undo_send(status, send_at);
CREATE TABLE IF NOT EXISTS plugin_undo_send_files (
    hold_id INTEGER NOT NULL REFERENCES plugin_undo_send(id) ON DELETE CASCADE,
    n INTEGER NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    data BLOB NOT NULL,
    PRIMARY KEY (hold_id, n)
);
"""

CHOICES = (5, 10, 20, 30)   # seconds people can pick
KEEP = 600                  # seconds a finished entry stays readable
RETRY_FIRST, RETRY_MOST = 60, 3600      # seconds between tries to save to Drafts: doubles each time
GIVE_UP = 30 * 86400        # by then its mail account is gone for good
RESTARTED = "FukuMail restarted while sending your message, so it may or may not have been sent."
_tries = {}                 # hold id -> (failed tries to save it, not before); a restart tries at once


def delay(value, default):
    """The seconds to wait: a person's choice if it is one of CHOICES, else the default."""
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = 0
    return value if value in CHOICES else default


def hold(user, payload, uploads, seconds, now=None):
    """Keep a finished message for `seconds`; returns its id and when it goes out. Checks
    it can be built now, so a mistake shows at once rather than after the delay."""
    if not smtp.recipients_present(payload):
        raise HTTPException(400, "Add at least one recipient")
    acc, _ = service._backend(user, payload.get("account"))
    smtp.build(acc, service.identity(user, acc, payload.get("identity")), payload, list(uploads))
    # The id is claimed while the message is held: when the answer to this request is lost, the
    # browser sends the message the normal way, and that waits for this one instead.
    send_id = payload.get("send_id")
    if send_id and service.claim_send(user, send_id, wait=0):
        raise HTTPException(409, "This message was already sent")
    try:
        return _store(user, payload, uploads, int((now or time.time()) + seconds))
    except Exception:
        if send_id:
            service.release_send(user, send_id)
        raise


def _store(user, payload, uploads, send_at):
    cur = db.run("INSERT INTO plugin_undo_send(user_id, send_at, payload, created) VALUES (?,?,?,?)",
                 (user.id, send_at, json.dumps(payload), int(time.time())))
    hid = cur.lastrowid
    db.many("INSERT INTO plugin_undo_send_files(hold_id, n, name, type, data) VALUES (?,?,?,?,?)",
            [(hid, n, f[0], f[1], bytes(f[2])) for n, f in enumerate(uploads)])
    return hid, send_at


def undo(user, hid):
    """Take a waiting message back. False when it is already being sent (or gone)."""
    row = db.one("SELECT payload FROM plugin_undo_send WHERE id=? AND user_id=?", (hid, user.id))
    taken = db.run("DELETE FROM plugin_undo_send WHERE id=? AND user_id=? AND status='waiting'", (hid, user.id))
    if not taken.rowcount:
        return False
    send_id = json.loads(row["payload"]).get("send_id")
    if send_id:
        service.release_send(user, send_id)
    return True


def status(user, hid):
    row = db.one("SELECT status, result, send_at FROM plugin_undo_send WHERE id=? AND user_id=?", (hid, user.id))
    if not row:
        raise HTTPException(404, "That message is no longer held")
    state = {"unsaved": "failed", "unsure": "maybe"}.get(row["status"], row["status"])
    return {"status": state, "result": row["result"], "send_at": row["send_at"]}


def _detail(exc):
    return str(getattr(exc, "detail", None) or exc) or type(exc).__name__


def _now(fn, *args):
    fn(*args)


def send_due(log, now=None, run=_now):
    """Send every message whose time has come, each through run(). Returns how many it tried."""
    now = int(now or time.time())
    rows = db.q("SELECT id, user_id FROM plugin_undo_send WHERE status='waiting' AND send_at<=? ORDER BY send_at LIMIT 20", (now,))
    for r in rows:
        if not db.run("UPDATE plugin_undo_send SET status='sending' WHERE id=? AND status='waiting'", (r["id"],)).rowcount:
            continue                                            # taken back a moment ago
        run(_send_held, log, r)
    db.run("DELETE FROM plugin_undo_send WHERE status IN ('sent', 'failed', 'maybe') AND send_at<?", (now - KEEP,))
    return len(rows)


def _files(hid):
    return [(f["name"], f["type"], f["data"]) for f in
            db.q("SELECT name, type, data FROM plugin_undo_send_files WHERE hold_id=? ORDER BY n", (hid,))]


def _unconfirmed(exc):
    """True when this failed send may have gone out all the same."""
    while exc:
        if isinstance(exc, smtp.Unconfirmed):
            return True
        exc = exc.__cause__
    return False


def _send_held(log, r):
    """Send one held message, already marked as being sent."""
    row = db.one("SELECT payload FROM plugin_undo_send WHERE id=?", (r["id"],))
    payload = json.loads(row["payload"])
    send_id = payload.pop("send_id", None)                  # claimed in hold()
    files = _files(r["id"])
    user = _load_user(r["user_id"], "plugin")
    try:
        if not user:
            raise RuntimeError("the account is gone")
        res = service.send(user, payload, files) or {}
    except Exception as exc:
        error, maybe = _detail(exc), _unconfirmed(exc)
        state = "maybe" if maybe else "failed"
        try:
            if user:
                service.save_draft(user, payload, files)
                error += ". It's saved in Drafts."
        except Exception as draft_exc:
            error += f". Saving it to Drafts failed too ({_detail(draft_exc)}): FukuMail keeps it and tries again."
            state = "unsure" if maybe else "unsaved"
            _tries[r["id"]] = (1, time.time() + RETRY_FIRST)
        db.run("UPDATE plugin_undo_send SET status=?, result=? WHERE id=?", (state, error[:500], r["id"]))
        log.warning("Held message %s wasn't sent: %s", r["id"], error)
        if send_id and user:
            if maybe:
                service.finish_send(user, send_id, {"ok": True, "unconfirmed": True, "refused": [], "warning": error})
            else:
                service.release_send(user, send_id)
        if state in ("unsaved", "unsure"):
            return                                          # its files are still needed
    else:       # outside the try: a problem writing this down must not turn a sent message into a draft
        if send_id:
            service.finish_send(user, send_id, res)
        db.run("UPDATE plugin_undo_send SET status='sent', result=? WHERE id=?", ((res.get("warning") or "")[:500], r["id"]))
    db.run("DELETE FROM plugin_undo_send_files WHERE hold_id=?", (r["id"],))


def save_unsent(log, now=None, run=_now):
    """Save what couldn't be sent, nor saved to Drafts yet, each through run()."""
    now = now or time.time()
    db.run("DELETE FROM plugin_undo_send WHERE status IN ('unsaved', 'unsure') AND send_at<?", (int(now - GIVE_UP),))
    for r in db.q("SELECT id, user_id, status, result FROM plugin_undo_send WHERE status IN ('unsaved', 'unsure') ORDER BY send_at"):
        failures, not_before = _tries.get(r["id"], (0, 0))
        if not_before <= now:
            _tries[r["id"]] = (failures, float("inf"))      # one at a time
            run(_save_unsent, log, r, now)


def _save_unsent(log, r, now):
    failures = _tries[r["id"]][0]
    maybe = r["status"] == "unsure"
    try:
        payload = json.loads(db.one("SELECT payload FROM plugin_undo_send WHERE id=?", (r["id"],))["payload"])
        send_id = payload.pop("send_id", None)
        user = _load_user(r["user_id"], "plugin")
        if not user:
            raise RuntimeError("the account is gone")
        why = RESTARTED if r["result"] == RESTARTED else (
            "The mail server didn't confirm your message, so it may or may not have been sent." if maybe else "Your message couldn't be sent.")
        service.keep_unsent(user, payload, _files(r["id"]), why, maybe)
    except Exception as exc:
        _tries[r["id"]] = (failures + 1, now + min(RETRY_MOST, RETRY_FIRST * 2 ** min(failures, 10)))
        log.warning("Held message %s isn't in Drafts yet: %s", r["id"], _detail(exc))
        return
    result = f"{why} It's saved in Drafts."
    db.run("UPDATE plugin_undo_send SET status=?, result=? WHERE id=?", ("maybe" if maybe else "failed", result, r["id"]))
    db.run("DELETE FROM plugin_undo_send_files WHERE hold_id=?", (r["id"],))
    _tries.pop(r["id"], None)
    if maybe and send_id:                                   # the browser may still ask how it went
        service.finish_send(user, send_id, {"ok": True, "unconfirmed": True, "refused": [], "warning": result})
    log.info("Held message %s is saved in Drafts", r["id"])


def after_restart():
    """What was being sent when FukuMail stopped may or may not have gone out: never send it
    twice, but keep it (save_unsent). Waiting ones are sent by the next check, a little late."""
    for r in db.q("SELECT id, user_id, payload FROM plugin_undo_send WHERE status='sending'"):
        send_id = json.loads(r["payload"]).get("send_id")
        known = send_id and db.one("SELECT 1 FROM send_ids WHERE user_id=? AND send_id=? AND state='sent'", (r["user_id"], send_id))
        if known:                                           # it went out, only this entry wasn't updated
            db.run("UPDATE plugin_undo_send SET status='sent' WHERE id=?", (r["id"],))
            db.run("DELETE FROM plugin_undo_send_files WHERE hold_id=?", (r["id"],))
        else:
            db.run("UPDATE plugin_undo_send SET status='unsure', result=? WHERE id=?", (RESTARTED, r["id"]))


def register(api):
    db.conn().executescript(SCHEMA)
    after_restart()

    def loop():
        while True:
            if api.enabled:
                try:
                    send_due(api.log, run=service.in_background)
                    save_unsent(api.log, run=service.in_background)
                except Exception:
                    api.log.exception("Undo send: check failed")
            time.sleep(1)

    @api.hook("startup")
    def start():
        threading.Thread(target=loop, name="undo-send", daemon=True).start()

    @api.router.post("/hold")                          # → POST /api/plugins/undo-send/hold
    async def hold_route(request: Request, user=Depends(current_user)):
        service.check_may_send(user)
        payload, uploads = await _compose_form(request)
        seconds = delay(payload.pop("undo_seconds", None), delay(api.settings.get("seconds"), 10))
        hid, send_at = await run_in_threadpool(hold, user, payload, uploads, seconds)
        return {"ok": True, "id": hid, "send_at": send_at, "seconds": seconds}

    @api.router.post("/{hid}/undo")
    def undo_route(hid: int, user=Depends(current_user)):
        if not undo(user, hid):
            raise HTTPException(409, "Too late: it's already on its way")
        return {"ok": True}

    @api.router.get("/{hid}")
    def status_route(hid: int, user=Depends(current_user)):
        return status(user, hid)
