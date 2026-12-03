"""SQLite storage: one connection per thread, WAL mode."""
import json
import os
import sqlite3
import threading

DATA_DIR = os.environ.get("HALCYON_DATA", "/data")
DB_PATH = os.path.join(DATA_DIR, "halcyon.db")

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

-- Header cache: the list index for IMAP folders and the only index for POP3.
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

-- Message store for POP3 accounts (POP3 has no folders, so they live here).
CREATE TABLE IF NOT EXISTS local_messages (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL,
    folder TEXT NOT NULL,
    uidl TEXT,
    raw BLOB NOT NULL,
    flags TEXT NOT NULL DEFAULT '',
    internal_date INTEGER
);
CREATE INDEX IF NOT EXISTS local_messages_folder ON local_messages(account_id, folder);
CREATE UNIQUE INDEX IF NOT EXISTS local_messages_uidl ON local_messages(account_id, uidl) WHERE uidl IS NOT NULL;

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
        _local.conn = c
    return c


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
]


def init():
    c = conn()
    c.executescript(SCHEMA)
    version = c.execute("PRAGMA user_version").fetchone()[0]
    for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
        c.executescript(sql)
        c.execute(f"PRAGMA user_version = {i}")


def q(sql, params=()):
    return conn().execute(sql, params).fetchall()


def one(sql, params=()):
    return conn().execute(sql, params).fetchone()


def run(sql, params=()):
    return conn().execute(sql, params)


def many(sql, rows):
    c = conn()
    c.execute("BEGIN")
    try:
        c.executemany(sql, rows)
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise


def kv_get(key, default=None):
    row = one("SELECT value FROM kv WHERE key=?", (key,))
    return json.loads(row["value"]) if row else default


def kv_set(key, value):
    run(
        "INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(value)),
    )
