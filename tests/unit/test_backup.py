"""Backup plugin: consistent copies, compressed, checked, pruned, and made once a day."""
import gzip
import sqlite3
import time

from conftest import load_plugin

bk = load_plugin("backup")


def _db(path):
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    c.executemany("INSERT INTO t(v) VALUES (?)", [(f"row {i}",) for i in range(500)])
    c.commit()
    return c


def test_backup_copies_and_compresses(tmp_path):
    src = tmp_path / "fukumail.db"
    writer = _db(src)
    out = tmp_path / "backups"
    made = bk.make_backup(str(src), str(out), compress=True, now=time.mktime((2026, 12, 4, 3, 0, 0, 0, 0, -1)))
    assert made["name"] == "fukumail-20261204-030000.db.gz"
    raw = gzip.decompress((out / made["name"]).read_bytes())
    copy = tmp_path / "copy.db"
    copy.write_bytes(raw)
    assert sqlite3.connect(copy).execute("SELECT COUNT(*) FROM t").fetchone()[0] == 500
    assert oct((out / made["name"]).stat().st_mode & 0o777) == "0o600"
    assert not list(out.glob("*.part*"))
    writer.close()


def test_backup_while_another_connection_writes(tmp_path):
    src = tmp_path / "fukumail.db"
    writer = _db(src)
    writer.execute("BEGIN")
    writer.execute("INSERT INTO t(v) VALUES ('not committed')")
    made = bk.make_backup(str(src), str(tmp_path / "b"), compress=False)
    writer.commit()                                  # the writer was never blocked
    n = sqlite3.connect(tmp_path / "b" / made["name"]).execute("SELECT COUNT(*) FROM t").fetchone()[0]
    assert n == 500                                  # a consistent snapshot without the open write


def test_prune_keeps_the_newest(tmp_path):
    for day in range(1, 6):
        (tmp_path / f"fukumail-202612{day:02d}-030000.db.gz").write_bytes(b"x")
    (tmp_path / "something-else.db").write_bytes(b"x")
    removed = bk.prune(2, str(tmp_path))
    assert sorted(removed) == ["fukumail-20261201-030000.db.gz", "fukumail-20261202-030000.db.gz", "fukumail-20261203-030000.db.gz"]
    assert [b["name"] for b in bk.list_backups(str(tmp_path))] == ["fukumail-20261205-030000.db.gz", "fukumail-20261204-030000.db.gz"]
    assert (tmp_path / "something-else.db").exists()
    assert bk.prune(0, str(tmp_path)) == ["fukumail-20261204-030000.db.gz"]     # always keeps one


def at(h, d=4):
    return time.mktime((2026, 12, d, h, 30, 0, 0, 0, -1))


def test_due_once_a_day_after_the_hour():
    assert bk.due(0, 3, now=at(1))                   # never backed up
    assert not bk.due(at(3, d=3), 3, now=at(2))      # yesterday's 03:30 counts until today's 03:00
    assert bk.due(at(3, d=3), 3, now=at(4))          # past 03:00 today: due
    assert not bk.due(at(3), 3, now=at(4))           # done today


def test_backup_trim_drops_rebuildable_data(tmp_path):
    src = tmp_path / "fukumail.db"
    writer = _db(src)
    writer.execute("CREATE TABLE big (v TEXT)")
    writer.executemany("INSERT INTO big VALUES (?)", [("x" * 4000,) for _ in range(500)])
    writer.commit()
    plain = bk.make_backup(str(src), str(tmp_path / "a"), compress=False)
    made = bk.make_backup(str(src), str(tmp_path / "b"), compress=False, trim=lambda c: c.execute("DELETE FROM big"))
    assert made["size"] < plain["size"] / 4                     # compacted after the trim
    copy = sqlite3.connect(tmp_path / "b" / made["name"])
    assert copy.execute("SELECT COUNT(*) FROM big").fetchone()[0] == 0
    assert copy.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 500
    assert writer.execute("SELECT COUNT(*) FROM big").fetchone()[0] == 500     # the live database untouched
    writer.close()


def test_a_backup_restores_with_the_same_secret(tmp_path, monkeypatch):
    """The whole round trip, as the README says to restore: gunzip the newest backup over
    data/fukumail.db in an empty data folder, start, and everything is back. Stored secrets
    open with the same APP_SECRET, and with no other."""
    import pytest
    from fastapi import HTTPException

    from fukumail import db, security
    from fukumail.config import DEFAULTS, config, deep_merge
    monkeypatch.setenv("APP_SECRET", "restore-test-secret-" + "r" * 32)
    monkeypatch.setattr(security, "_fernet", None)
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, {}))
    live, restored = tmp_path / "live", tmp_path / "restored"
    for folder in (live, restored):
        folder.mkdir()

    def use(folder):
        if getattr(db._local, "conn", None):
            db._local.conn.close()
        monkeypatch.setattr(db, "DATA_DIR", str(folder))
        monkeypatch.setattr(db, "DB_PATH", str(folder / "fukumail.db"))
        monkeypatch.setattr(db._local, "conn", None, raising=False)
        db.init()

    use(live)
    db.run("INSERT INTO users(id, email, created_at, prefs) VALUES(1, 'me@example.com', 0, '{\"theme\": \"nord\"}')")
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES(1, 1, 'me@example.com', 'me', 'imap', '{}', '{}', ?)""", (security.encrypt("hunter2"),))
    made = bk.make_backup(source=db.DB_PATH, folder=str(live / "backups"))

    with gzip.open(live / "backups" / made["name"], "rb") as src:
        (restored / "fukumail.db").write_bytes(src.read())
    use(restored)
    assert db.one("SELECT prefs FROM users WHERE id=1")["prefs"] == '{"theme": "nord"}'
    assert security.decrypt(db.one("SELECT secret FROM accounts WHERE id=1")["secret"]) == "hunter2"
    monkeypatch.setenv("APP_SECRET", "another-secret-" + "q" * 32)
    monkeypatch.setattr(security, "_fernet", None)
    monkeypatch.setattr(security, "_fernets_old", None)
    with pytest.raises(HTTPException, match="APP_SECRET"):
        security.decrypt(db.one("SELECT secret FROM accounts WHERE id=1")["secret"])
    db._local.conn.close()
    db._local.conn = None


def test_the_folder_setting(tmp_path, monkeypatch):
    import pytest
    assert bk.backup_dir("").endswith("/backups")
    assert bk.backup_dir("  /backups ") == "/backups"
    with pytest.raises(RuntimeError, match="full path"):
        bk.backup_dir("backups")
    with pytest.raises(RuntimeError, match="Mount a folder there"):
        bk.check_folder("/proc/no-such/backups")
    monkeypatch.setattr(bk.os, "access", lambda *a: False)     # the tests run as root, who may write anywhere
    with pytest.raises(RuntimeError, match="can't write"):
        bk.check_folder(str(tmp_path))


def test_a_copy_that_doesnt_read_back_is_refused(tmp_path):
    bad = tmp_path / "x.db.gz"
    with gzip.open(bad, "wb") as fh:
        fh.write(b"x" * 100000)
    bad.write_bytes(bad.read_bytes()[:-20])          # cut short, as on a full disk
    import pytest
    with pytest.raises(RuntimeError, match="doesn't read back"):
        bk.read_back(str(bad))
    assert not bad.exists()
