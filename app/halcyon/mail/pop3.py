"""POP3 backend. POP3 only offers an inbox, so messages are downloaded into SQLite
and folders (Drafts, Sent, Archive, Trash...) are kept locally."""
import poplib
import socket
import threading
import time

from .. import db
from . import cache, query
from .imap import MailError, server_pin, tls_context
from .parse import parse_message, snippet, summary_from_headers

LOCAL_FOLDERS = [
    ("INBOX", "Inbox", "inbox"), ("Drafts", "Drafts", "drafts"), ("Sent", "Sent", "sent"),
    ("Archive", "Archive", "archive"), ("Junk", "Junk", "junk"), ("Trash", "Trash", "trash"),
]
SYNC_INTERVAL = 60
_sync_locks = {}
_last_sync = {}


class _PinnedPOP3(poplib.POP3):
    """POP3 to `host`, connected to the address `pin` when one was checked."""

    def __init__(self, host, port, pin, timeout):
        self._pin = pin
        super().__init__(host, port, timeout)

    def _create_socket(self, timeout):
        return socket.create_connection((self._pin or self.host, self.port), timeout)


class _PinnedPOP3SSL(poplib.POP3_SSL):
    """POP3 over TLS: connected to `pin`, while the certificate is checked for `host`."""

    def __init__(self, host, port, pin, context, timeout):
        self._pin = pin
        super().__init__(host, port, timeout=timeout, context=context)

    def _create_socket(self, timeout):
        sock = socket.create_connection((self._pin or self.host, self.port), timeout)
        return self.context.wrap_socket(sock, server_hostname=self.host)


def open_connection(server, verify=True, timeout=20):
    host, port, sec = server.get("host"), int(server.get("port") or 995), server.get("security", "ssl")
    if not host:
        raise MailError("No POP3 server configured. Ask your administrator to finish setup.")
    pin = server_pin(server, port)
    try:
        if sec == "ssl":
            conn = _PinnedPOP3SSL(host, port, pin, tls_context(verify), timeout)
        else:
            conn = _PinnedPOP3(host, port, pin, timeout)
            if sec == "starttls":
                conn.stls(context=tls_context(verify))
    except (OSError, poplib.error_proto) as exc:
        raise MailError(f"Can't reach POP3 server {host}:{port} ({exc})") from exc
    return conn


def connect(server, username, password, verify=True):
    conn = open_connection(server, verify)
    try:
        conn.user(username)
        conn.pass_(password)
    except poplib.error_proto as exc:
        try:
            conn.quit()
        except Exception:
            pass
        raise MailError("Sign-in failed: wrong address or password") from exc
    return conn


def probe(server, verify=True):
    started = time.time()
    conn = open_connection(server, verify, timeout=10)
    try:
        try:
            caps = " ".join(conn.capa().keys())
        except poplib.error_proto:
            caps = ""
    finally:
        try:
            conn.quit()
        except Exception:
            pass
    return {"ok": True, "ms": int((time.time() - started) * 1000), "capabilities": caps}


class Pop3Backend:
    protocol = "pop3"

    def __init__(self, account):
        self.account = account

    def _store(self, folder, raw, uidl=None, flags=(), date=None):
        summary = summary_from_headers(raw)
        cur = db.run(
            "INSERT OR IGNORE INTO local_messages(account_id, folder, uidl, raw, flags, internal_date) "
            "VALUES(?,?,?,?,?,?)",
            (self.account.id, folder, uidl, raw, " ".join(flags), date or summary["date"] or int(time.time())),
        )
        if not cur.rowcount:
            return None
        uid = cur.lastrowid
        cache.upsert(self.account.id, folder, uid, summary, flags, len(raw))
        try:
            parsed = parse_message(raw)
            cache.set_snippet(self.account.id, folder, uid, snippet(parsed["text"]),
                              bool([a for a in parsed["attachments"] if not a["inline"]]))
        except Exception:
            pass
        return uid

    def sync(self, force=False):
        acc = self.account
        lock = _sync_locks.setdefault(acc.id, threading.Lock())
        if not force and time.time() - _last_sync.get(acc.id, 0) < SYNC_INTERVAL:
            return
        if not lock.acquire(blocking=False):
            return
        try:
            conn = connect(acc.incoming, acc.username, acc.password, acc.tls_verify)
            try:
                known = {r["uidl"] for r in db.q(
                    "SELECT uidl FROM local_messages WHERE account_id=? AND uidl IS NOT NULL", (acc.id,))}
                known |= set(db.kv_get(f"pop3_deleted:{acc.id}", []))
                resp, listing, _ = conn.uidl()
                for line in listing:
                    num, uidl = line.decode().split(" ", 1)
                    if uidl in known:
                        continue
                    resp, lines, _ = conn.retr(int(num))
                    self._store("INBOX", b"\r\n".join(lines) + b"\r\n", uidl=uidl)
                    if not acc.incoming.get("leave_on_server", True):
                        conn.dele(int(num))
            finally:
                conn.quit()
            _last_sync[acc.id] = time.time()
        except poplib.error_proto as exc:
            raise MailError(f"POP3 error: {exc}") from exc
        finally:
            lock.release()

    def folders(self):
        self.sync()
        extra = db.kv_get(f"pop3_folders:{self.account.id}", [])
        defs = LOCAL_FOLDERS + [(n, n, None) for n in extra]
        out = []
        for fid, name, role in defs:
            row = db.one(
                "SELECT COUNT(*) AS total, SUM(CASE WHEN flags NOT LIKE '%\\Seen%' THEN 1 ELSE 0 END) AS unread "
                "FROM local_messages WHERE account_id=? AND folder=?", (self.account.id, fid))
            out.append({"id": fid, "name": name, "path": name, "depth": 0, "role": role,
                        "unread": row["unread"] or 0, "total": row["total"] or 0})
        return out

    def role_folder(self, role, create_name=None):
        for fid, _, r in LOCAL_FOLDERS:
            if r == role:
                return fid
        return None

    def create_folder(self, name, parent=None, delim="/"):
        name = (parent + delim if parent else "") + name
        extra = db.kv_get(f"pop3_folders:{self.account.id}", [])
        if name not in extra and name not in [f[0] for f in LOCAL_FOLDERS]:
            extra.append(name)
            db.kv_set(f"pop3_folders:{self.account.id}", extra)
        return name

    def rename_folder(self, folder, new_id, delim="/"):
        key = f"pop3_folders:{self.account.id}"
        extra = db.kv_get(key, [])
        if folder not in extra:
            raise MailError("Only folders you created can be renamed")
        db.kv_set(key, [new_id if f == folder else f for f in extra])
        db.run("UPDATE local_messages SET folder=? WHERE account_id=? AND folder=?", (new_id, self.account.id, folder))
        cache.rename_folder(self.account.id, folder, new_id, delim)

    def delete_folder(self, folder, trash=None):
        key = f"pop3_folders:{self.account.id}"
        extra = db.kv_get(key, [])
        if folder not in extra:
            raise MailError("Only folders you created can be deleted")
        n = db.one("SELECT COUNT(*) AS n FROM local_messages WHERE account_id=? AND folder=?",
                   (self.account.id, folder))["n"]
        db.run("UPDATE local_messages SET folder=? WHERE account_id=? AND folder=?",
               (trash or "Trash", self.account.id, folder))
        db.kv_set(key, [f for f in extra if f != folder])
        cache.drop_folder(self.account.id, folder)
        return n

    def _backfill_threads(self, folder):
        rows = db.q("SELECT m.uid, l.raw FROM messages m JOIN local_messages l ON l.id=m.uid AND l.account_id=m.account_id "
                    "WHERE m.account_id=? AND m.folder=? AND m.thread='' LIMIT 500", (self.account.id, folder))
        for r in rows:
            head = bytes(r["raw"]).split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0]
            thread = summary_from_headers(head)["thread"]
            if thread:
                db.run("UPDATE messages SET thread=? WHERE account_id=? AND folder=? AND uid=?",
                       (thread, self.account.id, folder, r["uid"]))

    def list(self, folder, offset=0, limit=50, q="", fulltext=None, deep=False):
        if folder == "INBOX":
            self.sync()
        self._backfill_threads(folder)
        where, params = query.sql_where(query.parse(q), user_id=self.account.user_id, fulltext=fulltext)
        base = f"FROM messages m WHERE m.account_id=? AND m.folder=? AND {where}"
        total = db.one(f"SELECT COUNT(*) AS n {base}", (self.account.id, folder, *params))["n"]
        rows = db.q(f"SELECT m.* {base} ORDER BY m.date DESC LIMIT ? OFFSET ?",
                    (self.account.id, folder, *params, limit, offset))
        return {"total": total, "items": [cache.row_to_item(r, self.account.id) for r in rows]}

    def fetch_raw(self, folder, uid):
        row = db.one("SELECT raw, flags FROM local_messages WHERE id=? AND account_id=?", (uid, self.account.id))
        if not row:
            raise MailError("Message not found")
        return bytes(row["raw"]), (row["flags"] or "").split()

    def set_flags(self, folder, uids, add=(), remove=()):
        for uid in uids:
            row = db.one("SELECT flags FROM local_messages WHERE id=? AND account_id=?", (uid, self.account.id))
            if not row:
                continue
            flags = (set((row["flags"] or "").split()) | set(add)) - set(remove)
            db.run("UPDATE local_messages SET flags=? WHERE id=?", (" ".join(sorted(flags)), uid))
            cache.set_flags(self.account.id, folder, uid, flags)

    def move(self, folder, uids, dest):
        for uid in uids:
            db.run("UPDATE local_messages SET folder=? WHERE id=? AND account_id=?", (dest, uid, self.account.id))
            db.run("UPDATE messages SET folder=? WHERE account_id=? AND folder=? AND uid=?",
                   (dest, self.account.id, folder, uid))

    def delete(self, folder, uids, trash=None):
        if folder != "Trash" and trash != folder:
            return self.move(folder, uids, "Trash")
        deleted = db.kv_get(f"pop3_deleted:{self.account.id}", [])
        for uid in uids:
            row = db.one("SELECT uidl FROM local_messages WHERE id=? AND account_id=?", (uid, self.account.id))
            if row and row["uidl"]:
                deleted.append(row["uidl"])
            db.run("DELETE FROM local_messages WHERE id=? AND account_id=?", (uid, self.account.id))
        db.kv_set(f"pop3_deleted:{self.account.id}", deleted[-5000:])
        cache.forget(self.account.id, folder, uids)

    def empty(self, folder):
        """Delete every message in a folder for good. Returns how many were removed."""
        ids = [r["id"] for r in db.q("SELECT id FROM local_messages WHERE account_id=? AND folder=?",
                                     (self.account.id, folder))]
        if ids:
            self.delete(folder, ids, trash=folder)
        cache.forget(self.account.id, folder)
        return len(ids)

    def append(self, folder, raw, flags=("\\Seen",)):
        return self._store(folder, raw, flags=flags)

