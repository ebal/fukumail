"""Local search index: cleanup works in small batches, the index reports which cached
messages it hasn't read yet (so folder searches can stay local), it keeps only words, an
old index with the text is converted in place, and backups leave it out."""
import sqlite3
import types

import pytest
from conftest import load_plugin

from fukumail import db

li = load_plugin("local-index")


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.conn().executescript(li.SCHEMA)
    yield
    db._local.conn.close()
    db._local.conn = None


def _msg(uid, folder="INBOX"):
    db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date, flags, size)
              VALUES (1, ?, ?, ?, 's', '', '', '[]', 0, '', 0)""", (folder, uid, f"<{uid}@x>"))


def _body(uid, folder="INBOX", text="hello world"):
    li.add(1, folder, uid, f"<{uid}@x>", text)


def _hits(word):
    return db.one("SELECT COUNT(*) n FROM plugin_bodies_words WHERE plugin_bodies_words MATCH ?", (word,))["n"]


def _indexer():
    return li.Indexer(types.SimpleNamespace(enabled=True, settings={}))


def test_cleanup_removes_only_orphans_in_batches(fresh, monkeypatch):
    for u in range(1, 6):
        _msg(u)
        _body(u)
    for u in range(100, 350):                       # 250 bodies whose messages left the cache
        _body(u)
    deletes = []
    real_run = db.run

    def counting(sql, params=()):
        if sql.startswith("DELETE FROM plugin_bodies WHERE id IN"):
            deletes.append(len(params))
        return real_run(sql, params)
    monkeypatch.setattr(li.db, "run", counting)
    assert _indexer().cleanup(chunk=100, pause=0) == 250
    assert deletes == [100, 100, 50]
    assert db.one("SELECT COUNT(*) n FROM plugin_bodies")["n"] == 5
    # the full-text index forgot them too
    assert _hits("hello") == 5


def test_cleanup_with_nothing_to_do(fresh):
    _msg(1)
    _body(1)
    assert _indexer().cleanup(pause=0) == 0


def test_missing_lists_unindexed_cached_messages(fresh, monkeypatch):
    for u in range(1, 6):
        _msg(u)
    _body(2)
    _body(4)
    hooks = {}
    api = types.SimpleNamespace(
        enabled=True, settings={},
        hook=lambda name: (lambda fn: hooks.setdefault(name, fn)),
        router=types.SimpleNamespace(get=lambda *a, **k: (lambda fn: fn), post=lambda *a, **k: (lambda fn: fn)))
    li.register(api)
    monkeypatch.setattr(li.accounts, "for_user", lambda user_id: [types.SimpleNamespace(id=1)])
    ctx = types.SimpleNamespace(user=types.SimpleNamespace(id=1))
    assert hooks["fulltext_missing"](ctx, 1, "INBOX", 10) == [5, 3, 1]
    assert hooks["fulltext_missing"](ctx, 1, "INBOX", 2) == [5, 3]
    assert hooks["fulltext_missing"](ctx, 2, "INBOX", 10) is None          # not this person's account


def test_index_keeps_words_not_text(fresh):
    _msg(1)
    _body(1, text="Café opening on Friday")
    assert "body" not in {r["name"] for r in db.q("PRAGMA table_info(plugin_bodies)")}
    assert _hits("cafe") == 1 and _hits("friday") == 1
    assert db.one("SELECT body FROM plugin_bodies_words")["body"] is None       # no copy of the text
    _body(1, text="something else")                                               # read again: replaced
    assert _hits("friday") == 0 and _hits("else") == 1
    assert db.one("SELECT COUNT(*) n FROM plugin_bodies")["n"] == 1
    hits = db.q(li.MATCH_SQL, ("else",))
    assert len(hits) == 1


OLD_SCHEMA = """
CREATE TABLE plugin_bodies (
    id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, folder TEXT NOT NULL, uid INTEGER NOT NULL,
    msgid TEXT NOT NULL DEFAULT '', body TEXT NOT NULL DEFAULT '', indexed_at INTEGER NOT NULL DEFAULT 0,
    UNIQUE (account_id, folder, uid));
CREATE VIRTUAL TABLE plugin_bodies_fts USING fts5(
    body, content='plugin_bodies', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER plugin_bodies_ai AFTER INSERT ON plugin_bodies BEGIN
    INSERT INTO plugin_bodies_fts(rowid, body) VALUES (new.id, new.body); END;
CREATE TRIGGER plugin_bodies_ad AFTER DELETE ON plugin_bodies BEGIN
    INSERT INTO plugin_bodies_fts(plugin_bodies_fts, rowid, body) VALUES ('delete', old.id, old.body); END;
"""


@pytest.fixture
def old(tmp_path, monkeypatch):
    """A database indexed before 0.30, with the text kept next to the index."""
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.conn().executescript(OLD_SCHEMA)
    for u in range(1, 1201):
        _msg(u)
        db.run("INSERT INTO plugin_bodies(account_id, folder, uid, msgid, body) VALUES (1, 'INBOX', ?, ?, ?)",
               (u, f"<{u}@x>", f"invoice number{u} " + ("paid" if u % 2 else "open")))
    db.conn().executescript(li.SCHEMA)            # what register() runs on start
    yield
    db._local.conn.close()
    db._local.conn = None


def test_old_index_converted_in_place(old):
    ix = _indexer()
    secure = db.one("PRAGMA secure_delete")[0]
    db.run("DELETE FROM plugin_bodies WHERE uid=7")    # before the conversion: both triggers run, nothing breaks
    assert ix.convert(chunk=500, pause=0) == 1199
    assert "body" not in {r["name"] for r in db.q("PRAGMA table_info(plugin_bodies)")}
    assert not db.one("SELECT 1 FROM sqlite_master WHERE name IN ('plugin_bodies_fts', 'plugin_bodies_ai', 'plugin_bodies_ad')")
    assert _hits("invoice") == 1199 and _hits("paid") == 599 and _hits("number42") == 1 and _hits("number7") == 0
    assert ix.state["converted"] == 1199
    assert ix.convert(pause=0) == 0                    # done once
    assert db.one("PRAGMA secure_delete")[0] == secure  # put back as it was
    assert _indexer().cleanup(pause=0) == 0            # every row still matches a cached message
    db.run("DELETE FROM plugin_bodies WHERE uid=42")   # deleting forgets the words too
    assert _hits("number42") == 0
    _msg(5000)
    _body(5000, text="fresh invoice")
    assert _hits("invoice") == 1199


def test_conversion_stops_when_turned_off_and_resumes(old):
    api = types.SimpleNamespace(enabled=True, settings={})
    ix = li.Indexer(api)
    calls = []
    real = li.tx

    def stop_after_one(work, label):
        calls.append(label)
        out = real(work, label)
        api.enabled = False
        return out
    li.tx = stop_after_one
    try:
        assert ix.convert(chunk=500, pause=0) == 500
    finally:
        li.tx = real
    assert li.has_text_column()
    api.enabled = True
    assert ix.convert(chunk=500, pause=0) == 700
    assert _hits("invoice") == 1200 and not li.has_text_column()


def test_backup_copy_leaves_the_index_out(fresh, tmp_path):
    for u in range(1, 4):
        _msg(u)
        _body(u)
    copy = tmp_path / "copy.db"
    db.conn().execute("VACUUM INTO ?", (str(copy),))
    c = sqlite3.connect(copy, isolation_level=None)
    li.leave_out_of_backup(c)
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master")}
    assert "plugin_bodies_words" not in names and "plugin_bodies_wd" not in names
    assert c.execute("SELECT COUNT(*) FROM plugin_bodies").fetchone()[0] == 0
    assert c.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 3        # the mail cache stays
    c.executescript(li.SCHEMA)                                                   # restored: it starts again
    assert c.execute("SELECT COUNT(*) FROM plugin_bodies_words").fetchone()[0] == 0
    c.close()
    assert _hits("hello") == 3                                                   # the live index untouched


def test_a_message_that_cant_be_read_does_not_stall_the_folder(fresh, monkeypatch):
    """Indexing goes on past a message whose parsing fails, and marks it done so it is
    not fetched again every round."""
    for uid in (1, 2):
        _msg(uid)
    real = li.parse.parse_message

    def parse_message(raw):
        if raw == b"bad":
            raise ValueError("hostile")
        return real(raw)
    monkeypatch.setattr(li.parse, "parse_message", parse_message)
    fetched = []

    class Backend:
        def fetch_raw(self, folder, uid):
            fetched.append(uid)
            return (b"bad" if uid == 1 else b"Subject: ok\r\n\r\nhello there\r\n"), []
    acc = types.SimpleNamespace(id=1)
    assert _indexer().index_bodies(acc, Backend(), "INBOX", 10, 1000) == 1
    assert _hits("hello") == 1
    assert db.one("SELECT COUNT(*) n FROM plugin_bodies")["n"] == 2
    assert _indexer().index_bodies(acc, Backend(), "INBOX", 10, 1000) == 0
    assert sorted(fetched) == [1, 2]
