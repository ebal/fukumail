"""Mute a conversation: its Inbox messages are archived, and new replies skip the Inbox
(archived, still unread) without a push notification. A conversation is its thread key
(messages.thread: the first Message-ID in References, else In-Reply-To, else its own),
so muting works across accounts and folders.
"""
import json
import threading
import time

from fastapi import Body, Depends, HTTPException

from fukumail import db, service
from fukumail.mail import accounts, cache
from fukumail.mail.sync import sync_and_notify
from fukumail.plugins import Storage
from fukumail.security import _load_user, current_user

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_mute_threads (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    thread TEXT NOT NULL,
    subject TEXT NOT NULL DEFAULT '',
    muted INTEGER NOT NULL,
    moved TEXT NOT NULL DEFAULT '[]',          -- [[account, folder, uid]] muting archived, for Undo
    PRIMARY KEY (user_id, thread)
);
"""
MAX_MUTED = 1000          # the oldest are forgotten past this
MAX_BATCH = 200           # newest Inbox messages looked at after a sync
INBOX = "INBOX"
_locks, _locks_lock = {}, threading.Lock()


def _lock(user_id):
    """One change at a time for each person. Not one for everybody: the work under it talks to
    their mail server, and a slow one must not keep the others waiting."""
    with _locks_lock:
        return _locks.setdefault(user_id, threading.RLock())


def imap_accounts(user_id):
    return [a for a in accounts.for_user(user_id) if a.protocol == "imap"]


def thread_of(account_id, folder, uid):
    """(thread, subject) of a cached message, or None."""
    row = db.one("SELECT thread, msgid, subject FROM messages WHERE account_id=? AND folder=? AND uid=?",
                 (int(account_id), folder, int(uid)))
    if not row or not (row["thread"] or row["msgid"]):
        return None
    return row["thread"] or row["msgid"], row["subject"] or ""


def muted_threads(user_id, threads):
    """Which of these thread keys this person muted."""
    threads = [t for t in set(threads) if t]
    if not threads:
        return set()
    marks = ",".join("?" * len(threads))
    rows = db.q(f"SELECT thread FROM plugin_mute_threads WHERE user_id=? AND thread IN ({marks})", (user_id, *threads))
    return {r["thread"] for r in rows}


def has_muted(user_id):
    return db.one("SELECT 1 FROM plugin_mute_threads WHERE user_id=? LIMIT 1", (user_id,)) is not None


def _uids(acc_id, folder, thread):
    return [r["uid"] for r in db.q("""SELECT uid FROM messages WHERE account_id=? AND folder=?
                                      AND COALESCE(NULLIF(thread, ''), msgid)=?""", (acc_id, folder, thread))]


def _top_uid(acc_id, folder):
    return db.one("SELECT MAX(uid) n FROM messages WHERE account_id=? AND folder=?", (acc_id, folder))["n"] or 0


def archive_thread(user, acc, thread, uids=None):
    """Archive this conversation's Inbox messages in one account (or just `uids`).
    Returns [[account, folder, uid]] of the archived copies, for Undo."""
    uids = _uids(acc.id, INBOX, thread) if uids is None else uids
    if not uids:
        return []
    be = accounts.backend(acc)
    dest = service.action_folder(user, acc, be, "archive")
    sync_and_notify(acc, dest, be)
    top = _top_uid(acc.id, dest)                  # the archived copies get UIDs above this
    service.archive(user, acc.id, INBOX, uids)
    sync_and_notify(acc, INBOX, be)
    sync_and_notify(acc, dest, be)
    return [[acc.id, dest, uid] for uid in _uids(acc.id, dest, thread) if uid > top]


def mute(user, account_id, folder, uid):
    """Mute the conversation of one message and archive its Inbox messages."""
    accounts.get(user.id, int(account_id))           # 404 for an account that isn't theirs
    found = thread_of(account_id, folder, uid)
    if not found:
        raise HTTPException(404, "That message isn't here any more. Refresh and try again")
    thread, subject = found
    with _lock(user.id):
        first = not has_muted(user.id)
        db.run("""INSERT INTO plugin_mute_threads(user_id, thread, subject, muted) VALUES (?,?,?,?)
                  ON CONFLICT(user_id, thread) DO UPDATE SET muted=excluded.muted""",
               (user.id, thread, subject[:300], int(time.time())))
        db.run("""DELETE FROM plugin_mute_threads WHERE user_id=? AND thread NOT IN
                  (SELECT thread FROM plugin_mute_threads WHERE user_id=? ORDER BY muted DESC LIMIT ?)""",
               (user.id, user.id, MAX_MUTED))
        moved = []
        for acc in imap_accounts(user.id):
            moved += archive_thread(user, acc, thread)
            if first:                              # new mail wasn't looked at until now
                cache.mark_looked_at(Storage("mute", user.id), acc.id, INBOX)
        db.run("UPDATE plugin_mute_threads SET moved=? WHERE user_id=? AND thread=?", (json.dumps(moved), user.id, thread))
    return {"ok": True, "thread": thread, "subject": subject, "archived": len(moved)}


def unmute(user, thread, undo=False):
    """Unmute a conversation. With undo, what muting archived goes back to the Inbox."""
    with _lock(user.id):
        row = db.one("SELECT * FROM plugin_mute_threads WHERE user_id=? AND thread=?", (user.id, str(thread or "")))
        if not row:
            raise HTTPException(404, "That conversation isn't muted")
        db.run("DELETE FROM plugin_mute_threads WHERE user_id=? AND thread=?", (user.id, row["thread"]))
        back = 0
        if undo:
            by = {}
            for aid, folder, uid in json.loads(row["moved"]):
                by.setdefault((aid, folder), []).append(int(uid))
            for (aid, folder), uids in by.items():
                try:
                    acc = accounts.get(user.id, aid)
                except HTTPException:
                    continue
                be = accounts.backend(acc)
                sync_and_notify(acc, folder, be)
                still = sorted(set(_uids(aid, folder, row["thread"])) & set(uids))    # not moved or deleted since
                if still:
                    service.move(user, aid, folder, still, INBOX)
                    sync_and_notify(acc, folder, be)
                    sync_and_notify(acc, INBOX, be)
                    back += len(still)
    return {"ok": True, "back": back}


def listing(user_id):
    return [{"thread": r["thread"], "subject": r["subject"], "muted": r["muted"]} for r in db.q(
        "SELECT thread, subject, muted FROM plugin_mute_threads WHERE user_id=? ORDER BY muted DESC", (user_id,))]


def skip_inbox(user, acc, count):
    """After a sync: archive new Inbox messages of muted conversations. Returns how many."""
    first = cache.first_new_uid(Storage("mute", user.id), acc.id, INBOX, count)
    rows = db.q("""SELECT uid, COALESCE(NULLIF(thread, ''), msgid) thread FROM messages WHERE account_id=? AND folder=?
                   AND uid>=? ORDER BY uid DESC LIMIT ?""", (acc.id, INBOX, first, MAX_BATCH))
    muted = muted_threads(user.id, [r["thread"] for r in rows])
    uids = [r["uid"] for r in rows if r["thread"] in muted]
    if uids:
        archive_thread(user, acc, None, uids)
    return len(uids)


def register(api):
    db.conn().executescript(SCHEMA)
    api.export(muted_threads=muted_threads)       # push leaves muted conversations out

    def run_skip(acc, count):
        try:
            with _lock(acc.user_id):
                user = _load_user(acc.user_id, "mute")
                if user:
                    n = skip_inbox(user, acc, count)
                    if n:
                        api.log.info("Mute: archived %s new message(s) of muted conversations in account %s", n, acc.id)
        except Exception:  # noqa: BLE001 - a mail server error: the messages stay in the Inbox
            api.log.exception("Mute: archiving new mail failed")

    @api.hook("new_mail")
    def new_mail(acc, folder, count):
        if folder.upper() == INBOX and acc.protocol == "imap" and has_muted(acc.user_id):
            threading.Thread(target=run_skip, args=(acc, count), name="mute", daemon=True).start()

    @api.hook("message_view")
    def view(ctx, parsed, msg):
        found = thread_of(msg["account"], msg["folder"], msg["uid"])
        if not found:
            return None
        return {"thread": found[0], "muted": bool(muted_threads(ctx.user.id, [found[0]]))}

    @api.router.get("/muted")                     # → GET /api/plugins/mute/muted
    def get_muted(user=Depends(current_user)):
        return {"muted": listing(user.id)}

    @api.router.post("/mute")
    def post_mute(body: dict = Body(...), user=Depends(current_user)):
        try:
            account, folder, uid = int(body["account"]), str(body["folder"]), int(body["uid"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(400, "Say which message: account, folder and uid") from exc
        return mute(user, account, folder, uid)

    @api.router.post("/unmute")
    def post_unmute(body: dict = Body(...), user=Depends(current_user)):
        return unmute(user, body.get("thread"), undo=bool(body.get("undo")))

    @api.mcp_tool("mute_conversation", "Mute or unmute the conversation a message belongs to. Muting archives "
                  "its Inbox messages, and new replies then skip the Inbox (archived, unread) without a "
                  "notification.",
                  {"type": "object", "properties": {"account": {"type": "integer"}, "folder": {"type": "string"},
                                                    "uid": {"type": "integer"},
                                                    "mute": {"type": "boolean", "default": True}},
                   "required": ["account", "folder", "uid"]})
    def mcp_mute(user, args):
        try:
            account, folder, uid = int(args["account"]), str(args["folder"]), int(args["uid"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(400, "Say which message: account, folder and uid") from exc
        if args.get("mute", True):
            return mute(user, account, folder, uid)
        accounts.get(user.id, account)
        found = thread_of(account, folder, uid)
        if not found:
            raise HTTPException(404, "That message isn't here any more")
        return unmute(user, found[0])
