"""Triage: tags new inbox mail as Action needed, Personal, Newsletter, Promotion,
Notification, Scam or Spam.

Each person turns it on for themselves. New mail (the new_mail hook) goes into a queue that
one background thread works through, so the sync never waits. For each message the rules
in triagelib.py look at the headers first. What they settle is tagged at once; the rest goes
to the language model when the administrator turned one on, and stays untagged otherwise.

Every decision is stored in plugin_triage_seen, so a message is sorted once, and a tag the
person removed is never put back. The tags are ordinary tags: search `tag:Newsletter`,
rename them, or remove them.
"""
import importlib.util
import os
import queue
import threading
import time

from fastapi import Body, Depends, HTTPException

from fukumail import db, service
from fukumail.mail import accounts, cache, parse
from fukumail.security import User, browser_user, current_user

_spec = importlib.util.spec_from_file_location("fukumail_triage_lib", os.path.join(os.path.dirname(__file__), "triagelib.py"))
lib = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lib)

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_triage_seen (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    msgid TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',       -- rule, model, or '' (left untagged)
    at INTEGER NOT NULL,
    PRIMARY KEY (user_id, msgid)
);
"""
MAX_PER_BATCH = 50          # newest messages looked at for one new_mail call
QUEUE_SIZE = 500
FOLDERS = ("INBOX",)


def decide(rule_label, sure, ask_model):
    """The label to tag with, and where it came from. ask_model() returns a label, or None,
    or raises OSError; it's None itself when no model is set up."""
    if sure:
        return rule_label, "rule"
    if ask_model is None:
        return "", ""
    try:
        label = ask_model()
    except OSError:
        label = None
    if rule_label == "Scam" and label in ("Action needed", "Personal"):
        # Phishing is written to look urgent or friendly, and its text can talk to the model:
        # a scam phrase beats "do something now" and "just a person".
        return "Scam", "rule"
    if label:
        return label, "model"
    # No usable answer: keep the rules' guess, except "Personal", which is only a default.
    return ("", "") if rule_label == "Personal" else (rule_label, "rule")


def register(api):
    db.conn().executescript(SCHEMA)
    store = api.storage
    # One waiting job per (user, account, folder): more new mail there only raises its count,
    # so nobody can fill the queue and push other people's mail out.
    jobs = queue.Queue(maxsize=QUEUE_SIZE)
    waiting, waiting_lock = {}, threading.Lock()
    state = {"model_error": "", "sorted": 0}

    def enqueue(user_id, account_id, folder, count):
        key = (user_id, account_id, folder)
        with waiting_lock:
            if key in waiting:
                waiting[key] = min(MAX_PER_BATCH, waiting[key] + int(count))
                return True
            try:
                jobs.put_nowait(key)
            except queue.Full:
                return False
            waiting[key] = min(MAX_PER_BATCH, max(1, int(count)))
            return True

    def is_on(user_id):
        return bool(store(user_id).get("on", False))

    def model_asker(row, parsed):
        if not api.settings.get("use_model"):
            return None
        url = str(api.settings.get("model_url") or "").strip()
        if not url:
            return None

        def ask():
            try:
                label = lib.ask(url, str(api.settings.get("model") or ""), float(api.settings.get("timeout") or 30),
                                row["from_name"], row["from_addr"], row["subject"], parsed.get("text") or "")
                state["model_error"] = ""
                return label
            except OSError as exc:
                if state["model_error"] != str(exc):
                    api.log.warning("Triage: %s", exc)
                state["model_error"] = str(exc)
                raise
        return ask

    def sort_one(user, acc, be, folder, row):
        msgid = cache.stable_msgid(acc.id, folder, row["uid"], row["msgid"])
        if db.one("SELECT 1 FROM plugin_triage_seen WHERE user_id=? AND msgid=?", (user.id, msgid)):
            return None
        raw, _flags = service._raw(acc, be, folder, row["uid"])
        parsed = parse.parse_message(raw)
        # Only the topmost Authentication-Results is your own server's; the sender can write the rest.
        rule, sure = lib.classify(parsed.get("headers") or [], row["from_addr"], row["subject"],
                                  parsed.get("text") or "", (parsed.get("auth_results") or [])[:1])
        label, source = decide(rule, sure, model_asker(row, parsed))
        db.run("INSERT OR IGNORE INTO plugin_triage_seen(user_id, msgid, label, source, at) VALUES(?,?,?,?,?)",
               (user.id, msgid, label, source, int(time.time())))
        if label:
            service.tag_messages(user, acc.id, folder, [row["uid"]], add=[label])
            state["sorted"] += 1
        return label

    def run(user_id, account_id, folder, count):
        u = db.one("SELECT id, email FROM users WHERE id=?", (user_id,))
        if not u or not is_on(user_id):
            return []
        user = User(id=u["id"], email=u["email"], display_name="")
        acc = accounts.get(user_id, account_id)
        be = accounts.backend(acc)
        first = cache.first_new_uid(store(user_id), acc.id, folder, count)
        rows = db.q("SELECT uid, msgid, subject, from_name, from_addr FROM messages WHERE account_id=? AND folder=? "
                    "AND uid>=? ORDER BY uid DESC LIMIT ?", (acc.id, folder, first, MAX_PER_BATCH))
        out = []
        for row in rows:
            if not api.enabled:
                break
            try:
                out.append(sort_one(user, acc, be, folder, row))
            except Exception:                # one odd message must not stop the rest
                api.log.exception("Triage: couldn't sort message %s in %s", row["uid"], folder)
        return out

    def worker():
        while True:
            key = jobs.get()
            with waiting_lock:
                count = waiting.pop(key, 0)
            try:
                if api.enabled and count:
                    run(*key, count)
            except Exception:
                api.log.exception("Triage: a batch failed")
            finally:
                jobs.task_done()

    @api.hook("startup")
    def start():
        threading.Thread(target=worker, name="triage", daemon=True).start()

    @api.hook("new_mail")
    def new_mail(acc, folder, count):
        if folder.upper() not in FOLDERS or not is_on(acc.user_id):
            return
        if not enqueue(acc.user_id, acc.id, folder, count):
            api.log.warning("Triage: the queue is full; skipping %s new messages", count)

    r = api.router

    @r.get("/status")
    def status(user=Depends(current_user)):
        counts = {row["label"]: row["n"] for row in db.q(
            "SELECT label, COUNT(*) n FROM plugin_triage_seen WHERE user_id=? AND label<>'' GROUP BY label", (user.id,))}
        return {"on": is_on(user.id), "labels": list(lib.LABELS), "counts": counts,
                "model": bool(api.settings.get("use_model")), "model_down": bool(state["model_error"]),
                "waiting": sum(1 for k in list(waiting) if k[0] == user.id)}

    @r.put("/me")
    def set_on(body: dict = Body(...), user=Depends(browser_user)):
        on = bool(body.get("on"))
        if on and not is_on(user.id):
            for acc in accounts.for_user(user.id):
                for folder in FOLDERS:
                    cache.mark_looked_at(store(user.id), acc.id, folder)     # only what comes from now on
        store(user.id).set("on", on)
        return status(user)

    @r.post("/sort-inbox")
    def sort_inbox(body: dict = Body(default={}), user=Depends(current_user)):
        """Sort the newest messages of each inbox now (up to 50), for trying it out."""
        if not is_on(user.id):
            raise HTTPException(400, "Turn on triage first")
        n = body.get("count", MAX_PER_BATCH)
        try:
            n = max(1, min(int(n), MAX_PER_BATCH))
        except (TypeError, ValueError):
            raise HTTPException(400, "count must be a number from 1 to 50") from None
        queued = 0
        for acc in accounts.for_user(user.id):
            for folder in FOLDERS:
                if not enqueue(user.id, acc.id, folder, n):
                    raise HTTPException(429, "Triage is busy. Try again in a minute.")
                queued += 1
        return {"queued": queued}

    @r.post("/forget")
    def forget(user=Depends(current_user)):
        """Forget which messages were sorted, so they're looked at again. Tags stay."""
        db.run("DELETE FROM plugin_triage_seen WHERE user_id=?", (user.id,))
        return {"ok": True}
