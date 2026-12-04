"""Fast local full-text search.

A background thread walks every account's folders:
  1. completes the header cache (so lists, conversations and stats see everything),
  2. fetches messages not indexed yet (newest first, BODY.PEEK so nothing is marked read),
     and stores their text + attachment names in an FTS5 table.

Search uses it through the `fulltext_provider` hook: the core query engine ORs these
matches into every free-word / body: term, both for "All folders" and folder searches.
Rows are keyed by (account, folder, uid, Message-ID) and dropped when the message
leaves the header cache.
"""
import logging
import threading
import time

from fastapi import Depends

from halcyon import db
from halcyon.mail import accounts, cache, parse
from halcyon.security import current_user

log = logging.getLogger("halcyon.plugin.local-index")

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_bodies (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL,
    folder TEXT NOT NULL,
    uid INTEGER NOT NULL,
    msgid TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    indexed_at INTEGER NOT NULL DEFAULT 0,
    UNIQUE (account_id, folder, uid)
);
CREATE VIRTUAL TABLE IF NOT EXISTS plugin_bodies_fts USING fts5(
    body, content='plugin_bodies', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS plugin_bodies_ai AFTER INSERT ON plugin_bodies BEGIN
    INSERT INTO plugin_bodies_fts(rowid, body) VALUES (new.id, new.body);
END;
CREATE TRIGGER IF NOT EXISTS plugin_bodies_ad AFTER DELETE ON plugin_bodies BEGIN
    INSERT INTO plugin_bodies_fts(plugin_bodies_fts, rowid, body) VALUES ('delete', old.id, old.body);
END;
"""

MATCH_SQL = """SELECT m2.rowid FROM plugin_bodies b
    JOIN messages m2 ON m2.account_id=b.account_id AND m2.folder=b.folder AND m2.uid=b.uid
    WHERE b.id IN (SELECT rowid FROM plugin_bodies_fts WHERE plugin_bodies_fts MATCH ?)"""

PAGE = 200
CLEANUP_CHUNK = 100     # bodies removed per write in cleanup()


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
            parsed = parse.parse_message(raw)
            names = " ".join(a["filename"] for a in parsed["attachments"] if a.get("filename"))
            body = ((parsed["text"] or "")[:max_chars] + "\n" + names).strip()
            db.run("DELETE FROM plugin_bodies WHERE account_id=? AND folder=? AND uid=?", (acc.id, folder, r["uid"]))
            db.run("INSERT INTO plugin_bodies(account_id, folder, uid, msgid, body, indexed_at) VALUES(?,?,?,?,?,?)",
                   (acc.id, folder, r["uid"], r["msgid"], body, int(time.time())))
            if not r["snippet"]:
                files = [a for a in parsed["attachments"] if not a["inline"]]
                cache.set_snippet(acc.id, folder, r["uid"], parse.snippet(parsed["text"]), bool(files))
            done += 1
            self.state["indexed_last_run"] += 1
            time.sleep(0.02)
        return done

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
