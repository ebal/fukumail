"""Local search index: cleanup works in small batches, and the index reports which cached
messages it hasn't read yet (so folder searches can stay local)."""
import types

import pytest
from conftest import load_plugin

from halcyon import db

li = load_plugin("local-index")


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "halcyon.db"))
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
    db.run("INSERT INTO plugin_bodies(account_id, folder, uid, msgid, body, indexed_at) VALUES (1, ?, ?, ?, ?, 0)",
           (folder, uid, f"<{uid}@x>", text))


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
        if sql.startswith("DELETE FROM plugin_bodies"):
            deletes.append(len(params))
        return real_run(sql, params)
    monkeypatch.setattr(li.db, "run", counting)
    assert _indexer().cleanup(chunk=100, pause=0) == 250
    assert deletes == [100, 100, 50]
    assert db.one("SELECT COUNT(*) n FROM plugin_bodies")["n"] == 5
    # the full-text index forgot them too
    assert db.one("SELECT COUNT(*) n FROM plugin_bodies_fts WHERE plugin_bodies_fts MATCH 'hello'")["n"] == 5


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
