"""The local header cache shared by every backend (list index, offline search, stats)."""
import json

from .. import db


def stable_msgid(account_id, folder, uid, msgid):
    """Tags are keyed by Message-ID so they follow a message between folders. The rare
    message without one gets a local id."""
    return msgid or f"<{account_id}.{folder}.{uid}@fukumail.local>"


def upsert(account_id, folder, uid, summary, flags, size):
    summary = dict(summary, msgid=stable_msgid(account_id, folder, uid, summary.get("msgid")))
    thread = summary.get("thread") or summary["msgid"]
    db.run(
        """INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs,
                                date, flags, size, has_attachments, thread)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(account_id, folder, uid) DO UPDATE SET
               msgid=excluded.msgid, subject=excluded.subject, from_name=excluded.from_name,
               from_addr=excluded.from_addr, to_addrs=excluded.to_addrs, date=excluded.date,
               flags=excluded.flags, size=excluded.size, has_attachments=excluded.has_attachments,
               thread=excluded.thread""",
        (account_id, folder, uid, summary["msgid"], summary["subject"], summary["from_name"],
         summary["from_addr"], json.dumps(summary["to"]), summary["date"], " ".join(flags), size,
         1 if summary["has_attachments"] else 0, thread),
    )


def set_snippet(account_id, folder, uid, snippet, has_attachments=None):
    if has_attachments is None:
        db.run("UPDATE messages SET snippet=? WHERE account_id=? AND folder=? AND uid=?",
               (snippet, account_id, folder, uid))
    else:
        db.run("UPDATE messages SET snippet=?, has_attachments=? WHERE account_id=? AND folder=? AND uid=?",
               (snippet, 1 if has_attachments else 0, account_id, folder, uid))


def set_flags(account_id, folder, uid, flags):
    db.run("UPDATE messages SET flags=? WHERE account_id=? AND folder=? AND uid=?",
           (" ".join(sorted(set(flags))), account_id, folder, uid))


def get(account_id, folder, uids):
    if not uids:
        return {}
    marks = ",".join("?" * len(uids))
    rows = db.q(f"SELECT * FROM messages WHERE account_id=? AND folder=? AND uid IN ({marks})",
                (account_id, folder, *uids))
    return {r["uid"]: r for r in rows}


def forget(account_id, folder, uids=None):
    if uids is None:
        db.run("DELETE FROM messages WHERE account_id=? AND folder=?", (account_id, folder))
        return
    for chunk in _chunks(list(uids), 500):
        marks = ",".join("?" * len(chunk))
        db.run(f"DELETE FROM messages WHERE account_id=? AND folder=? AND uid IN ({marks})",
               (account_id, folder, *chunk))


def cached_uids(account_id, folder):
    return {r["uid"] for r in db.q("SELECT uid FROM messages WHERE account_id=? AND folder=?",
                                    (account_id, folder))}


def _like(prefix):
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def rename_folder(account_id, old, new, delim="/"):
    """A folder (and its subfolders) was renamed on the server: move the cached rows
    along, so nothing has to be fetched again."""
    pattern = _like(old + delim)
    where = "account_id=? AND (folder=? OR folder LIKE ? ESCAPE '\\')"
    args = (account_id, old, pattern)
    for table in ("messages", "folder_state", "messages_recheck", "plugin_bodies"):
        try:
            db.run(f"UPDATE {table} SET folder=? || substr(folder, ?) WHERE {where}", (new, len(old) + 1, *args))
        except Exception as exc:  # noqa: BLE001 - plugin_bodies exists only with local-index
            if "no such table" not in str(exc):
                raise


def drop_folder(account_id, folder):
    """A folder is gone: forget its cached headers and sync state. The headers go in batches,
    so a big folder doesn't hold the write lock (the search index is updated row by row); the
    sync state goes last, so if this stops halfway the sync finds the folder again."""
    forget(account_id, folder, cached_uids(account_id, folder))
    db.run("DELETE FROM folder_state WHERE account_id=? AND folder=?", (account_id, folder))
    db.run("DELETE FROM messages_recheck WHERE account_id=? AND folder=?", (account_id, folder))


def count(account_id, folder):
    return db.one("SELECT COUNT(*) AS n FROM messages WHERE account_id=? AND folder=?", (account_id, folder))["n"]


def page(account_id, folder, offset, limit):
    """A list page straight from the cache (newest UID first), like ImapBackend.list."""
    rows = db.q("SELECT * FROM messages WHERE account_id=? AND folder=? ORDER BY uid DESC LIMIT ? OFFSET ?",
                (account_id, folder, int(limit), int(offset)))
    return {"total": count(account_id, folder), "items": [row_to_item(r, account_id) for r in rows]}


def row_to_item(row, account_id=None):
    flags = (row["flags"] or "").split()
    return {
        "account": account_id if account_id is not None else row["account_id"],
        "folder": row["folder"],
        "uid": row["uid"],
        "msgid": row["msgid"],
        "subject": row["subject"],
        "from": {"name": row["from_name"], "email": row["from_addr"]},
        "to": json.loads(row["to_addrs"] or "[]"),
        "date": row["date"],
        "flags": flags,
        "seen": "\\Seen" in flags,
        "flagged": "\\Flagged" in flags,
        "answered": "\\Answered" in flags,
        "draft": "\\Draft" in flags,
        "size": row["size"],
        "snippet": row["snippet"],
        "has_attachments": bool(row["has_attachments"]),
        "thread": row["thread"] or row["msgid"],
    }


def _chunks(items, n):
    for i in range(0, len(items), n):
        yield items[i:i + n]


# --- which messages are new, for plugins that look at them a moment after the sync ----

def _seen_key(account_id, folder):
    return f"looked_at:{account_id}:{folder}"


def mark_looked_at(store, account_id, folder):
    """Everything cached in this folder now is old news to the plugin that owns `store`."""
    top = db.one("SELECT MAX(uid) n FROM messages WHERE account_id=? AND folder=?", (account_id, folder))["n"] or 0
    store.set(_seen_key(account_id, folder), top)


def first_new_uid(store, account_id, folder, count):
    """The lowest UID a plugin must look at after its `new_mail` hook got `count`; the messages
    from there up are then marked as looked at. `count` alone isn't enough for work done in a
    thread: more mail may have come in since, and "the newest `count`" would miss the first."""
    seen = store.get(_seen_key(account_id, folder))
    newest = [r["uid"] for r in db.q("SELECT uid FROM messages WHERE account_id=? AND folder=? ORDER BY uid DESC LIMIT ?",
                                     (account_id, folder, max(1, int(count))))]
    if not newest:
        return 1
    store.set(_seen_key(account_id, folder), newest[0])
    return newest[-1] if seen is None else min(newest[-1], int(seen) + 1)
