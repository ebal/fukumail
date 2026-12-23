"""SQLite storage: one connection per thread, WAL mode.

Writes retry when the database stays busy past the 30-second wait, statements that hold it
for long are logged, and a background job keeps the write-ahead log (WAL) small.
"""
import json
import logging
import os
import sqlite3
import threading
import time

from . import legacy
from .timing import measure

log = logging.getLogger("fukumail.db")

DATA_DIR = os.environ.get("FUKUMAIL_DATA", "/data")
DB_PATH = os.path.join(DATA_DIR, "fukumail.db")

_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    prefs TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER,
    last_login INTEGER
);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    email TEXT NOT NULL,
    username TEXT NOT NULL,
    protocol TEXT NOT NULL,
    incoming TEXT NOT NULL,
    smtp TEXT NOT NULL,
    secret BLOB NOT NULL,
    created_at INTEGER,
    UNIQUE(user_id, email)
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER,
    kind TEXT NOT NULL DEFAULT 'user',
    created_at INTEGER,
    expires_at INTEGER,
    user_agent TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS api_tokens (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    prefix TEXT NOT NULL,
    created_at INTEGER,
    last_used INTEGER
);

CREATE TABLE IF NOT EXISTS tags (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    color INTEGER NOT NULL DEFAULT 0,
    UNIQUE(user_id, name)
);

CREATE TABLE IF NOT EXISTS message_tags (
    user_id INTEGER NOT NULL,
    tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    msgid TEXT NOT NULL,
    PRIMARY KEY (tag_id, msgid)
);
CREATE INDEX IF NOT EXISTS message_tags_msgid ON message_tags(msgid);

-- Header cache: the list index for IMAP folders.
CREATE TABLE IF NOT EXISTS messages (
    account_id INTEGER NOT NULL,
    folder TEXT NOT NULL,
    uid INTEGER NOT NULL,
    msgid TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL DEFAULT '',
    from_name TEXT NOT NULL DEFAULT '',
    from_addr TEXT NOT NULL DEFAULT '',
    to_addrs TEXT NOT NULL DEFAULT '[]',
    date INTEGER NOT NULL DEFAULT 0,
    flags TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    snippet TEXT NOT NULL DEFAULT '',
    has_attachments INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (account_id, folder, uid)
);
CREATE INDEX IF NOT EXISTS messages_msgid ON messages(msgid);
CREATE INDEX IF NOT EXISTS messages_date ON messages(account_id, folder, date);
CREATE INDEX IF NOT EXISTS messages_from ON messages(from_addr);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    subject, from_name, from_addr, snippet,
    content='messages', content_rowid='rowid'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, subject, from_name, from_addr, snippet)
    VALUES (new.rowid, new.subject, new.from_name, new.from_addr, new.snippet);
END;
CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, subject, from_name, from_addr, snippet)
    VALUES ('delete', old.rowid, old.subject, old.from_name, old.from_addr, old.snippet);
END;
CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, subject, from_name, from_addr, snippet)
    VALUES ('delete', old.rowid, old.subject, old.from_name, old.from_addr, old.snippet);
    INSERT INTO messages_fts(rowid, subject, from_name, from_addr, snippet)
    VALUES (new.rowid, new.subject, new.from_name, new.from_addr, new.snippet);
END;

CREATE TABLE IF NOT EXISTS folder_state (
    account_id INTEGER NOT NULL,
    folder TEXT NOT NULL,
    uidvalidity INTEGER,
    PRIMARY KEY (account_id, folder)
);

CREATE TABLE IF NOT EXISTS plugin_data (
    plugin TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (plugin, user_id, key)
);
"""


def conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    if c is None:
        os.makedirs(DATA_DIR, exist_ok=True)
        c = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA synchronous=NORMAL")
        # After a checkpoint empties the WAL, cut the file back to this size instead of
        # leaving it at its largest.
        c.execute(f"PRAGMA journal_size_limit={WAL_LIMIT}")
        _local.conn = c
    return c


WAL_LIMIT = 8 * 1024 * 1024          # bytes the WAL file is cut back to
WAL_TRUNCATE_AT = 32 * 1024 * 1024   # above this, try a full checkpoint that empties it
RETRIES = 3                          # extra tries for a write after the 30-second busy wait
SLOW = 5.0                           # seconds: a statement taking longer is logged


def _locked(exc):
    return isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()


def _write(fn, sql):
    """Run a write, retrying a few times when the database stays locked. Logs slow ones."""
    for attempt in range(RETRIES + 1):
        start = time.monotonic()
        try:
            out = fn()
        except sqlite3.OperationalError as exc:
            if not _locked(exc) or attempt == RETRIES:
                raise
            log.warning("Database busy, retrying (%d/%d): %s", attempt + 1, RETRIES, _head(sql))
            time.sleep(0.5 * 2 ** attempt)
            continue
        took = time.monotonic() - start
        if took > SLOW:
            log.warning("Slow database write (%.1fs, thread %s): %s", took, threading.current_thread().name, _head(sql))
        return out
    return None


def _head(sql):
    return " ".join(str(sql).split())[:120]


def _is_write(sql):
    return str(sql).lstrip()[:7].upper().startswith(("INSERT", "UPDATE", "DELETE", "REPLACE", "CREATE", "DROP", "ALTER"))


def checkpoint():
    """Copy the WAL into the database file. A PASSIVE checkpoint never makes anyone wait; when
    the WAL file has grown large anyway, try once to empty it (TRUNCATE) with a short wait."""
    c = sqlite3.connect(DB_PATH, timeout=2, isolation_level=None)
    try:
        busy, frames, done = c.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        try:
            size = os.path.getsize(DB_PATH + "-wal")
        except OSError:
            size = 0
        if size > WAL_TRUNCATE_AT:
            busy, frames, done = c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            after = os.path.getsize(DB_PATH + "-wal") if os.path.exists(DB_PATH + "-wal") else 0
            log.info("WAL was %d MB, now %d MB%s", size >> 20, after >> 20, " (readers busy: next time)" if busy else "")
        return {"busy": busy, "frames": frames, "checkpointed": done}
    except sqlite3.OperationalError as exc:
        log.info("Checkpoint skipped: %s", exc)
        return None
    finally:
        c.close()


def start_maintenance(every=120):
    """Checkpoint the WAL every couple of minutes in the background."""
    def loop():
        time.sleep(30)
        while True:
            try:
                checkpoint()
            except Exception:  # keep the thread alive whatever happens
                log.exception("WAL checkpoint failed")
            time.sleep(every)
    threading.Thread(target=loop, name="db-maintenance", daemon=True).start()


# Schema changes after 0.1.0, applied once each (PRAGMA user_version counts them).
MIGRATIONS = [
    # 1: conversation key for threading (root Message-ID); '' = not computed yet
    """ALTER TABLE messages ADD COLUMN thread TEXT NOT NULL DEFAULT '';
       CREATE INDEX IF NOT EXISTS messages_thread ON messages(thread);""",
    # 2: incremental sync. `complete` = the header cache holds every message of the folder,
    # as of uidnext/modseq/exists_count, so lists can be served from it.
    """ALTER TABLE folder_state ADD COLUMN uidnext INTEGER;
       ALTER TABLE folder_state ADD COLUMN modseq INTEGER;
       ALTER TABLE folder_state ADD COLUMN exists_count INTEGER;
       ALTER TABLE folder_state ADD COLUMN synced_at INTEGER NOT NULL DEFAULT 0;
       ALTER TABLE folder_state ADD COLUMN complete INTEGER NOT NULL DEFAULT 0;""",
    # 3: sending. The account's own SMTP server may use its own username and password
    # (smtp_secret NULL = the mail password), people may add more SMTP servers, and pick
    # a default (smtp_default 0 = the account's own server).
    """ALTER TABLE accounts ADD COLUMN smtp_username TEXT NOT NULL DEFAULT '';
       ALTER TABLE accounts ADD COLUMN smtp_secret BLOB;
       ALTER TABLE accounts ADD COLUMN smtp_default INTEGER NOT NULL DEFAULT 0;
       CREATE TABLE IF NOT EXISTS smtp_servers (
           id INTEGER PRIMARY KEY,
           account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
           label TEXT NOT NULL,
           host TEXT NOT NULL,
           port INTEGER NOT NULL,
           security TEXT NOT NULL,
           auth INTEGER NOT NULL DEFAULT 1,
           username TEXT NOT NULL DEFAULT '',
           secret BLOB,
           created_at INTEGER
       );
       CREATE INDEX IF NOT EXISTS smtp_servers_account ON smtp_servers(account_id);""",
    # 4: an API token may send mail (directly, scheduled, or through filters and the vacation
    # reply) only when it was created to. Tokens made before this can't.
    """ALTER TABLE api_tokens ADD COLUMN can_send INTEGER NOT NULL DEFAULT 0;""",
    # 5: token levels (counts | read | change | send, see tokens.py) and lifetimes. Existing
    # tokens keep what they could do (send if they could send, else change) and get 90 days
    # from the upgrade; `migrated` marks them so the token list can say so. can_send stays
    # in step with the level, for an older FukuMail on the same database.
    """ALTER TABLE api_tokens ADD COLUMN access TEXT NOT NULL DEFAULT 'change';
       UPDATE api_tokens SET access = 'send' WHERE can_send = 1;
       ALTER TABLE api_tokens ADD COLUMN expires_at INTEGER;
       UPDATE api_tokens SET expires_at = CAST(strftime('%s', 'now') AS INTEGER) + 90 * 86400;
       ALTER TABLE api_tokens ADD COLUMN migrated INTEGER NOT NULL DEFAULT 0;
       UPDATE api_tokens SET migrated = 1;""",
    # 6: the made-up Message-ID of mail without one moves to FukuMail's name, in every
    # table that keeps one (plugin tables too). Built when it runs: see legacy.msgid_sql.
    legacy.msgid_sql,
    # 7: what agents and scripts did with API tokens (service.record_activity), shown in
    # Settings → API & agents. The token's name is copied, so a revoked token's rows still read.
    """CREATE TABLE IF NOT EXISTS agent_activity (
           id INTEGER PRIMARY KEY,
           user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
           token_id INTEGER,
           token_name TEXT NOT NULL DEFAULT '',
           at INTEGER NOT NULL,
           kind TEXT NOT NULL,
           action TEXT NOT NULL,
           target TEXT NOT NULL DEFAULT '',
           ok INTEGER NOT NULL,
           detail TEXT NOT NULL DEFAULT '');
       CREATE INDEX IF NOT EXISTS agent_activity_user ON agent_activity(user_id, at);
       CREATE INDEX IF NOT EXISTS agent_activity_at ON agent_activity(at);""",
    # 8: failed sign-ins (security.RateLimiter with a name), so a restart doesn't reset the
    # count. A row lives one limiter window (15 minutes) and goes as new ones come in.
    """CREATE TABLE IF NOT EXISTS login_failures (
           limiter TEXT NOT NULL,
           key TEXT NOT NULL,
           at REAL NOT NULL);
       CREATE INDEX IF NOT EXISTS login_failures_at ON login_failures(limiter, at);
       CREATE INDEX IF NOT EXISTS login_failures_key ON login_failures(limiter, key);""",
    # 9: messages sent with a send_id (service.claim_send), so one that comes again after a
    # lost connection isn't sent twice. state: sending | sent; result: the answer, as JSON.
    """CREATE TABLE IF NOT EXISTS send_ids (
           user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
           send_id TEXT NOT NULL,
           state TEXT NOT NULL DEFAULT 'sending',
           result TEXT NOT NULL DEFAULT '',
           at INTEGER NOT NULL,
           PRIMARY KEY (user_id, send_id));
       CREATE INDEX IF NOT EXISTS send_ids_at ON send_ids(at);""",
    # 10: messages whose headers are read once more (ImapBackend._recheck). Before 0.44.1 an
    # encoded sender with a comma in the name was cached as a wrong address without a name.
    """CREATE TABLE IF NOT EXISTS messages_recheck (
           account_id INTEGER NOT NULL,
           folder TEXT NOT NULL,
           uid INTEGER NOT NULL,
           PRIMARY KEY (account_id, folder, uid)) WITHOUT ROWID;
       INSERT OR IGNORE INTO messages_recheck
           SELECT account_id, folder, uid FROM messages WHERE from_name = '' AND from_addr != '';""",
]


def migrate(c, number, sql):
    """Apply migration `number` and record it in one transaction. If it fails or the process
    stops half-way, the database stays as it was, and the next start tries again from there
    (instead of finding half of its columns already added).

    executescript() commits any open transaction before it runs, so the transaction has to
    be inside the script itself."""
    try:
        c.executescript(f"BEGIN IMMEDIATE;\n{sql};\nPRAGMA user_version = {int(number)};\nCOMMIT;")
    except Exception:
        if c.in_transaction:
            c.execute("ROLLBACK")
        log.exception("Migration %s failed; the database is unchanged", number)
        raise


def check_data_dir() -> None:
    """Fail fast, with the fix in the message, when the data folder can't be written.

    Docker creates a missing ./data as root, and FukuMail runs as PUID:PGID.
    """
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
    except OSError:
        pass
    if not os.access(DATA_DIR, os.W_OK | os.X_OK):
        uid, gid = os.getuid(), os.getgid()
        try:
            st = os.stat(DATA_DIR)
            owner, group = st.st_uid, st.st_gid
        except OSError:
            owner = group = 0
        if owner:   # a person's folder: run as them
            fix = f"it belongs to {owner}:{group}, so set PUID={owner} and PGID={group} in .env (your `id -u` and `id -g`)"
        else:       # made by Docker as root
            fix = f"run on the host, next to docker-compose.yml: sudo chown -R {uid}:{gid} data"
        raise RuntimeError(
            f"FukuMail can't write to its data folder {DATA_DIR}: it runs as {uid}:{gid} (PUID and PGID in .env), and {fix}. Then start it again."
        )


def make_private() -> None:
    """Only FukuMail's own user may read its data: the database holds mail headers, message
    bodies (the local-index plugin) and the encrypted passwords. Fixes older installs, where
    the folder and the database were readable by every user on the host."""
    paths = [(DATA_DIR, 0o700), (os.path.join(DATA_DIR, "backups"), 0o700)]
    paths += [(DB_PATH + suffix, 0o600) for suffix in ("", "-wal", "-shm")]
    for path, mode in paths:
        try:
            st = os.stat(path)
            if st.st_uid == os.getuid() and (st.st_mode & 0o777) != mode:
                os.chmod(path, mode)
        except OSError:
            pass            # not there yet, or not ours: nothing to tighten


def init():
    check_data_dir()
    legacy.move_files(DATA_DIR, DB_PATH)
    c = conn()
    make_private()
    c.executescript(SCHEMA)
    version = c.execute("PRAGMA user_version").fetchone()[0]
    for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
        migrate(c, i, sql(c) if callable(sql) else sql)


def q(sql, params=()):
    with measure("db"):
        return conn().execute(sql, params).fetchall()


def one(sql, params=()):
    with measure("db"):
        cur = conn().execute(sql, params)
        try:
            return cur.fetchone()
        finally:
            cur.close()   # end the read at once, so it doesn't keep an old snapshot (and the WAL) alive


def run(sql, params=()):
    with measure("db"):
        if not _is_write(sql):
            return conn().execute(sql, params)
        return _write(lambda: conn().execute(sql, params), sql)


def many(sql, rows):
    with measure("db"):
        return _many(sql, rows)


def _many(sql, rows):
    rows = list(rows)

    def tx():
        c = conn()
        c.execute("BEGIN IMMEDIATE")   # take the write lock up front (waits like any write)
        try:
            c.executemany(sql, rows)
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
    return _write(tx, sql)


def kv_get(key, default=None):
    row = one("SELECT value FROM kv WHERE key=?", (key,))
    return json.loads(row["value"]) if row else default


def kv_set(key, value):
    run(
        "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value)),
    )
