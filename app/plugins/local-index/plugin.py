"""Fast local full-text search.

A background thread walks every account's folders:
  1. completes the header cache (so lists, conversations and stats see everything),
  2. fetches messages not indexed yet (newest first, BODY.PEEK so nothing is marked read),
     and adds their text + attachment names to an FTS5 word index.

The index keeps only the words, not a copy of the text ("contentless", SQLite 3.43+):
search needs nothing more, and the text was most of the database. Older installs kept
the text in plugin_bodies.body; convert() moves those rows over once, in the background.
Backups leave the index out (backup_copy hook): it can be rebuilt from the mail server.

Search uses it through the `fulltext_provider` hook: the core query engine ORs these
matches into every free-word / body: term, both for "All folders" and folder searches.
Rows are keyed by (account, folder, uid, Message-ID) and dropped when the message
leaves the header cache.
"""
import logging
import threading
import time

from fastapi import Depends

from fukumail import db
from fukumail.mail import accounts, cache, parse
from fukumail.plugins import plugins
from fukumail.security import current_user

log = logging.getLogger("fukumail.plugin.local-index")

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_bodies (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL,
    folder TEXT NOT NULL,
    uid INTEGER NOT NULL,
    msgid TEXT NOT NULL DEFAULT '',
    indexed_at INTEGER NOT NULL DEFAULT 0,
    UNIQUE (account_id, folder, uid)
);
CREATE VIRTUAL TABLE IF NOT EXISTS plugin_bodies_words USING fts5(
    body, content='', contentless_delete=1, tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS plugin_bodies_wd AFTER DELETE ON plugin_bodies BEGIN
    DELETE FROM plugin_bodies_words WHERE rowid = old.id;
END;
"""

# The layout before 0.30: the text in plugin_bodies.body, an external-content index over it.
OLD = ("DROP TRIGGER IF EXISTS plugin_bodies_ai", "DROP TRIGGER IF EXISTS plugin_bodies_ad",
       "DROP TABLE IF EXISTS plugin_bodies_fts")

MATCH_SQL = """SELECT m2.rowid FROM plugin_bodies b
    JOIN messages m2 ON m2.account_id=b.account_id AND m2.folder=b.folder AND m2.uid=b.uid
    WHERE b.id IN (SELECT rowid FROM plugin_bodies_words WHERE plugin_bodies_words MATCH ?)"""

PAGE = 200
CLEANUP_CHUNK = 100     # bodies removed per write in cleanup()
CONVERT_CHUNK = 500     # old rows moved per write in convert()


def tx(work, label):
    """Run work(connection) in one write transaction (retried like any write)."""
    def go():
        c = db.conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            out = work(c)
            c.execute("COMMIT")
            return out
        except Exception:
            c.execute("ROLLBACK")
            raise
    return db._write(go, label)


def has_text_column():
    return any(r["name"] == "body" for r in db.q("PRAGMA table_info(plugin_bodies)"))


def add(acc_id, folder, uid, msgid, body):
    """Index one message: its row and its words, together."""
    def work(c):
        c.execute("DELETE FROM plugin_bodies WHERE account_id=? AND folder=? AND uid=?", (acc_id, folder, uid))
        rid = c.execute("INSERT INTO plugin_bodies(account_id, folder, uid, msgid, indexed_at) VALUES(?,?,?,?,?)",
                        (acc_id, folder, uid, msgid, int(time.time()))).lastrowid
        c.execute("INSERT INTO plugin_bodies_words(rowid, body) VALUES(?,?)", (rid, body))
    tx(work, "INSERT INTO plugin_bodies")


def leave_out_of_backup(c):
    """A backup copy: drop the index, which can be rebuilt from the mail server."""
    names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='plugin_bodies'")]
    for name in names:
        c.execute(f'DROP TRIGGER "{name}"')
    c.execute("DROP TABLE IF EXISTS plugin_bodies_words")
    c.execute("DROP TABLE IF EXISTS plugin_bodies_fts")
    if c.execute("SELECT 1 FROM sqlite_master WHERE name='plugin_bodies'").fetchone():
        c.execute("DELETE FROM plugin_bodies")


class Indexer:
    def __init__(self, api):
        self.api = api
        self.wake = threading.Event()
        self.state = {"running": False, "last_run": 0, "last_error": None, "indexed_last_run": 0}

    def setting(self, key, default):
        v = self.api.settings.get(key)
        return default if v in (None, "") else v

    def loop(self):
        time.sleep(15)  # let the app finish starting
        while True:
            if self.api.enabled:
                try:
                    self.convert()
                    self.run_once()
                except Exception as exc:  # keep the thread alive whatever happens
                    log.exception("Indexing round failed")
                    self.state["last_error"] = str(exc)
            self.wake.wait(max(1.0, float(self.setting("interval_minutes", 15))) * 60)
            self.wake.clear()

    def run_once(self):
        self.state.update(running=True, indexed_last_run=0, last_error=None)
        try:
            for row in db.q("SELECT id FROM users"):
                for acc in accounts.for_user(row["id"]):
                    if not self.api.enabled:
                        return
                    self.index_account(acc)
            self.cleanup()
        finally:
            self.state.update(running=False, last_run=int(time.time()))

    def index_account(self, acc):
        be = accounts.backend(acc)
        try:
            folders = be.folders()
        except Exception as exc:  # noqa: BLE001 - server down, bad password: try next time
            log.info("Skipping %s: %s", acc.email, exc)
            return
        skip = {r.lower() for r in self.setting("skip_roles", ["trash", "junk"]) or []}
        limit = int(self.setting("max_per_folder", 5000))
        budget = int(self.setting("batch", 400))
        max_chars = int(self.setting("max_body_kb", 64)) * 1024
        for f in folders:
            if (f.get("role") or "") in skip:
                continue
            self.complete_headers(acc, be, f, limit)
        for f in folders:
            if budget <= 0 or not self.api.enabled:
                break
            if (f.get("role") or "") in skip:
                continue
            budget -= self.index_bodies(acc, be, f["id"], budget, max_chars)

    def complete_headers(self, acc, be, f, limit):
        total = min(int(f.get("total") or 0), limit)
        have = db.one("SELECT COUNT(*) AS n FROM messages WHERE account_id=? AND folder=?", (acc.id, f["id"]))["n"]
        if have >= total:
            return
        for offset in range(0, total, PAGE):
            try:
                be.list(f["id"], offset, PAGE, "")
            except Exception:  # noqa: BLE001
                return
            time.sleep(0.05)

    def index_bodies(self, acc, be, folder, budget, max_chars):
        rows = db.q("""SELECT m.uid, m.msgid, m.snippet FROM messages m
                       LEFT JOIN plugin_bodies b ON b.account_id=m.account_id AND b.folder=m.folder
                            AND b.uid=m.uid AND b.msgid=m.msgid
                       WHERE m.account_id=? AND m.folder=? AND b.id IS NULL
                       ORDER BY m.date DESC LIMIT ?""", (acc.id, folder, budget))
        done = 0
        for r in rows:
            if not self.api.enabled:
                break
            try:
                raw, _ = be.fetch_raw(folder, r["uid"])
            except Exception:  # noqa: BLE001 - deleted meanwhile, etc.
                continue
            try:
                parsed = parse.parse_message(raw)
            except Exception:  # noqa: BLE001 - one hostile message must not stall the folder
                log.warning("Not indexing uid %s in %s: it can't be read", r["uid"], folder, exc_info=True)
                add(acc.id, folder, r["uid"], r["msgid"], "")    # marked done: never fetched again
                continue
            names = " ".join(a["filename"] for a in parsed["attachments"] if a.get("filename"))
            body = ((parsed["text"] or "")[:max_chars] + "\n" + names).strip()
            add(acc.id, folder, r["uid"], r["msgid"], body)
            plugins.call("message_indexed", acc, folder, r["uid"], r["msgid"], parsed)   # tracker-stats counts from it
            if not r["snippet"]:
                files = [a for a in parsed["attachments"] if not a["inline"]]
                cache.set_snippet(acc.id, folder, r["uid"], parse.snippet(parsed["text"]), bool(files))
            done += 1
            self.state["indexed_last_run"] += 1
            time.sleep(0.02)
        return done

    def convert(self, chunk=CONVERT_CHUNK, pause=0.05):
        """Move an index made before 0.30 (text kept in plugin_bodies.body) to the word-only
        index, without fetching anything again. Small batches, so the write lock is only held
        for a moment at a time; a batch is one transaction, so a restart just carries on."""
        if not has_text_column():
            return 0
        # SQLite here is built with SECURE_DELETE: every freed page is overwritten with zeros,
        # which doubled the writes and held the lock for minutes on a disk (DROP TABLE alone:
        # 150 s). Off for this connection while converting. The freed pages may still hold
        # old text until they are reused or the file is compacted; it is the same text the
        # mail server and the backups hold.
        c = db.conn()
        secure = c.execute("PRAGMA secure_delete").fetchone()[0]
        c.execute("PRAGMA secure_delete=OFF")
        try:
            return self._convert(chunk, pause)
        finally:
            c.execute(f"PRAGMA secure_delete={int(secure)}")

    def _convert(self, chunk, pause):
        start, moved = time.monotonic(), 0
        for sql in OLD:                          # the old index would go wrong once the text is gone
            db.run(sql)
        while True:
            if not self.api.enabled:
                return moved                     # turned off: carry on next time
            rows = db.q("SELECT id, body FROM plugin_bodies WHERE body != '' LIMIT ?", (chunk,))
            if not rows:
                break

            def work(c, rows=rows):
                c.executemany("INSERT INTO plugin_bodies_words(rowid, body) VALUES(?,?)", [(r["id"], r["body"]) for r in rows])
                c.executemany("UPDATE plugin_bodies SET body='' WHERE id=?", [(r["id"],) for r in rows])
            tx(work, "UPDATE plugin_bodies (convert)")
            moved += len(rows)
            self.state["converted"] = moved
            time.sleep(pause)
        db.run("ALTER TABLE plugin_bodies DROP COLUMN body")
        log.info("Search index: moved %d messages to the word-only index in %.0fs", moved, time.monotonic() - start)
        # The file keeps its size: SQLite reuses the freed pages, and backups (VACUUM INTO)
        # are small at once. Compacting the live database here held the lock for 8 minutes
        # on a hard disk and made mail sync fail, so that is left to the admin (README).
        free = db.one("PRAGMA freelist_count")[0] * db.one("PRAGMA page_size")[0]
        log.info("%d MB of the database file is now free space; see 'Data and backups' in the README to give it back",
                 free >> 20)
        return moved

    def cleanup(self, chunk=CLEANUP_CHUNK, pause=0.05):
        """Forget bodies of messages that left the header cache (moved, deleted).

        Finding them is a read, which never blocks anyone. Deleting them also removes them
        from the full-text index, which is slow, so it goes in small batches: the write lock
        is only held for a moment at a time (one big DELETE once held it for 50 seconds and
        made the mail sync fail with "database is locked")."""
        ids = [r["id"] for r in db.q("""SELECT b.id FROM plugin_bodies b WHERE NOT EXISTS (
                    SELECT 1 FROM messages m WHERE m.account_id=b.account_id
                    AND m.folder=b.folder AND m.uid=b.uid AND m.msgid=b.msgid)""")]
        for i in range(0, len(ids), chunk):
            if not self.api.enabled:
                break
            part = ids[i:i + chunk]
            db.run(f"DELETE FROM plugin_bodies WHERE id IN ({','.join('?' * len(part))})", part)
            time.sleep(pause)
        if ids:
            log.info("Forgot %d indexed messages that left the cache", len(ids))
        return len(ids)


def register(api):
    db.conn().executescript(SCHEMA)
    indexer = Indexer(api)

    @api.hook("startup")
    def start():
        threading.Thread(target=indexer.loop, name="local-index", daemon=True).start()

    @api.hook("backup_copy")
    def backup_copy(c):
        leave_out_of_backup(c)

    @api.hook("user_removed")
    def removed(user_id, account_ids):
        # A later account can get the same id: its mail must not match this one's words.
        for aid in account_ids:
            db.run("DELETE FROM plugin_bodies WHERE account_id=?", (int(aid),))

    @api.hook("fulltext_provider")
    def provider(ctx):
        return lambda fts: (MATCH_SQL, [fts])

    @api.hook("fulltext_missing")
    def missing(ctx, account_id, folder, limit):
        """Cached messages of a folder whose text isn't indexed yet, so a folder search can
        ask the mail server about just those. Folders the indexer skips count as unknown."""
        if not any(a.id == int(account_id) for a in accounts.for_user(ctx.user.id)):
            return None
        rows = db.q("""SELECT m.uid FROM messages m
                       LEFT JOIN plugin_bodies b ON b.account_id=m.account_id AND b.folder=m.folder
                            AND b.uid=m.uid AND b.msgid=m.msgid
                       WHERE m.account_id=? AND m.folder=? AND b.id IS NULL
                       ORDER BY m.uid DESC LIMIT ?""", (account_id, folder, int(limit)))
        return [r["uid"] for r in rows]

    @api.router.get("/status")
    def status(user=Depends(current_user)):
        ids = [a.id for a in accounts.for_user(user.id)]
        if not ids:
            return {**indexer.state, "indexed": 0, "cached": 0, "folders": []}
        marks = ",".join("?" * len(ids))
        rows = db.q(f"""SELECT m.folder, COUNT(*) AS cached, COUNT(b.id) AS indexed FROM messages m
                        LEFT JOIN plugin_bodies b ON b.account_id=m.account_id AND b.folder=m.folder
                             AND b.uid=m.uid AND b.msgid=m.msgid
                        WHERE m.account_id IN ({marks}) GROUP BY m.account_id, m.folder ORDER BY m.folder""", ids)
        folders = [dict(r) for r in rows]
        return {**indexer.state, "indexed": sum(f["indexed"] for f in folders),
                "cached": sum(f["cached"] for f in folders), "folders": folders}

    @api.router.post("/run")
    def run_now(user=Depends(current_user)):
        indexer.wake.set()
        return {"ok": True}

    @api.router.post("/rebuild")
    def rebuild(user=Depends(current_user)):
        ids = [a.id for a in accounts.for_user(user.id)]
        for aid in ids:
            db.run("DELETE FROM plugin_bodies WHERE account_id=?", (aid,))
        indexer.wake.set()
        return {"ok": True}
