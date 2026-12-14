"""The database layer: writes retry while the database is locked, slow writes are logged,
and the write-ahead log is checkpointed and kept small."""
import logging
import os
import sqlite3
import threading

import pytest

from fukumail import db


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    monkeypatch.setattr(db.time, "sleep", lambda s: None)      # no real back-off waits
    db.run("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    yield
    if db._local.conn is not None:
        db._local.conn.close()
        db._local.conn = None


def test_settings_on_each_connection(fresh):
    assert db.one("PRAGMA journal_mode")[0] == "wal"
    assert db.one("PRAGMA journal_size_limit")[0] == db.WAL_LIMIT


def test_write_retries_while_locked_then_succeeds(fresh, monkeypatch, caplog):
    calls = {"n": 0}
    real = db.conn

    class Flaky:
        def execute(self, sql, params=()):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise sqlite3.OperationalError("database is locked")
            return real().execute(sql, params)

    monkeypatch.setattr(db, "conn", lambda: Flaky())
    with caplog.at_level(logging.WARNING, logger="fukumail.db"):
        db.run("INSERT INTO t(v) VALUES (?)", ("a",))
    monkeypatch.setattr(db, "conn", real)
    assert calls["n"] == 3
    assert db.one("SELECT v FROM t")["v"] == "a"
    assert sum("retrying" in r.message for r in caplog.records) == 2


def test_write_gives_up_after_the_retries(fresh, monkeypatch):
    calls = {"n": 0}

    class Locked:
        def execute(self, sql, params=()):
            calls["n"] += 1
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "conn", lambda: Locked())
    with pytest.raises(sqlite3.OperationalError):
        db.run("UPDATE t SET v='x'")
    assert calls["n"] == db.RETRIES + 1


def test_other_errors_and_reads_are_not_retried(fresh, monkeypatch):
    with pytest.raises(sqlite3.OperationalError):
        db.run("INSERT INTO missing(v) VALUES (1)")             # no such table: at once
    calls = {"n": 0}

    class Locked:
        def execute(self, sql, params=()):
            calls["n"] += 1
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "conn", lambda: Locked())
    with pytest.raises(sqlite3.OperationalError):
        db.run("SELECT 1")
    assert calls["n"] == 1


def test_many_is_one_transaction_and_rolls_back(fresh):
    db.many("INSERT INTO t(v) VALUES (?)", [("a",), ("b",)])
    assert db.one("SELECT COUNT(*) AS n FROM t")["n"] == 2
    with pytest.raises(sqlite3.IntegrityError):
        db.many("INSERT INTO t(id, v) VALUES (?, ?)", [(10, "c"), (10, "dup")])
    assert db.one("SELECT COUNT(*) AS n FROM t")["n"] == 2   # neither row stayed
    assert not db.conn().in_transaction


def test_many_waits_for_another_writer(fresh, tmp_path):
    """A second connection holds the write lock briefly; many() waits for it, then writes."""
    other = sqlite3.connect(db.DB_PATH, isolation_level=None, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    other.execute("INSERT INTO t(v) VALUES ('other')")
    threading.Timer(0.3, lambda: other.execute("COMMIT")).start()
    db.many("INSERT INTO t(v) VALUES (?)", [("mine",)])
    other.close()
    assert {r["v"] for r in db.q("SELECT v FROM t")} == {"other", "mine"}


def test_slow_write_is_logged(fresh, monkeypatch, caplog):
    ticks = iter([0.0, db.SLOW + 1])
    monkeypatch.setattr(db.time, "monotonic", lambda: next(ticks))
    with caplog.at_level(logging.WARNING, logger="fukumail.db"):
        db.run("INSERT INTO t(v) VALUES ('slow')")
    assert any("Slow database write" in r.message and "INSERT INTO t" in r.message for r in caplog.records)


def test_one_ends_its_read(fresh):
    for i in range(3):
        db.run("INSERT INTO t(v) VALUES (?)", (str(i),))
    assert db.one("SELECT v FROM t ORDER BY id")["v"] == "0"
    assert not db.conn().in_transaction


def test_checkpoint_empties_a_large_wal(fresh, monkeypatch):
    monkeypatch.setattr(db, "WAL_TRUNCATE_AT", 64 * 1024)
    db.run("PRAGMA wal_autocheckpoint=0")                       # let the WAL grow
    db.many("INSERT INTO t(v) VALUES (?)", [("x" * 2000,) for _ in range(300)])
    assert os.path.getsize(db.DB_PATH + "-wal") > 64 * 1024
    res = db.checkpoint()
    assert res and res["busy"] == 0
    assert os.path.getsize(db.DB_PATH + "-wal") == 0
    assert db.one("SELECT COUNT(*) AS n FROM t")["n"] == 300


# --- migrations -------------------------------------------------------------------

def version():
    return db.one("PRAGMA user_version")[0]


def columns(table):
    return {r[1] for r in db.q(f"PRAGMA table_info({table})")}


def test_migration_is_applied_and_counted(fresh):
    c = db.conn()
    db.migrate(c, 1, "ALTER TABLE t ADD COLUMN a TEXT; ALTER TABLE t ADD COLUMN b TEXT;")
    assert version() == 1 and {"a", "b"} <= columns("t")
    assert not c.in_transaction


def test_failed_migration_changes_nothing(fresh):
    """The second statement fails: the first one is rolled back and the version stays, so
    the next start can run the whole migration again."""
    c = db.conn()
    with pytest.raises(sqlite3.OperationalError):
        db.migrate(c, 1, "ALTER TABLE t ADD COLUMN a TEXT; ALTER TABLE missing ADD COLUMN b TEXT;")
    assert version() == 0
    assert "a" not in columns("t")
    assert not c.in_transaction
    db.migrate(c, 1, "ALTER TABLE t ADD COLUMN a TEXT;")          # and it can run again
    assert version() == 1 and "a" in columns("t")


def test_interrupted_migration_leaves_nothing_behind(fresh, tmp_path):
    """A process that dies mid-migration: its transaction never commits, so another
    connection sees neither the column nor a new version."""
    c = db.conn()
    c.executescript("BEGIN IMMEDIATE; ALTER TABLE t ADD COLUMN a TEXT;")   # ... and the process stops here
    other = sqlite3.connect(db.DB_PATH)
    try:
        assert other.execute("PRAGMA user_version").fetchone()[0] == 0
        assert "a" not in {r[1] for r in other.execute("PRAGMA table_info(t)")}
    finally:
        other.close()
    c.execute("ROLLBACK")


def test_init_runs_all_migrations(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    try:
        db.init()
        assert version() == len(db.MIGRATIONS)
        assert {"thread"} <= columns("messages") and {"smtp_default"} <= columns("accounts")
        db.init()                                                  # a second start changes nothing
        assert version() == len(db.MIGRATIONS)
    finally:
        db._local.conn.close()
        db._local.conn = None


def test_data_dir_writable_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path / "data"))
    db.check_data_dir()                                       # creates it, no error
    assert (tmp_path / "data").is_dir()


def test_data_dir_not_writable_says_how_to_fix(tmp_path, monkeypatch):
    # Docker creates a missing ./data as root; FukuMail runs as PUID:PGID and can't write.
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db.os, "access", lambda path, mode: False)
    monkeypatch.setattr(db.os, "stat", lambda path: os.stat_result((0o40755, 0, 0, 0, 0, 0, 0, 0, 0, 0)))   # root's
    with pytest.raises(RuntimeError) as e:
        db.check_data_dir()
    msg = str(e.value)
    assert str(tmp_path) in msg and f"chown -R {os.getuid()}:{os.getgid()} data" in msg


def test_data_dir_of_another_user_says_set_puid(tmp_path, monkeypatch):
    # The folder is yours (uid 374) but .env still has PUID=1000 from .env.example.
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db.os, "access", lambda path, mode: False)
    monkeypatch.setattr(db.os, "stat", lambda path: os.stat_result((0o40755, 0, 0, 0, 374, 374, 0, 0, 0, 0)))
    with pytest.raises(RuntimeError) as e:
        db.check_data_dir()
    assert "set PUID=374 and PGID=374 in .env" in str(e.value)


def test_data_is_private_after_start(tmp_path, monkeypatch):
    """Older installs left the folder 0755 and the database 0644: readable by every user on
    the host, with mail bodies inside. Starting tightens them; other files are left alone."""
    data = tmp_path / "data"
    (data / "backups").mkdir(parents=True)
    (data / "themes").mkdir()
    for path, mode in ((data, 0o755), (data / "backups", 0o755), (data / "themes", 0o755)):
        os.chmod(path, mode)
    monkeypatch.setattr(db, "DATA_DIR", str(data))
    monkeypatch.setattr(db, "DB_PATH", str(data / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    (data / "fukumail.db").touch(mode=0o644)
    os.chmod(data / "fukumail.db", 0o644)
    try:
        db.init()
        db.run("CREATE TABLE IF NOT EXISTS t (id INTEGER)")       # makes the -wal and -shm files
        db.make_private()
        mode = lambda p: os.stat(p).st_mode & 0o777                # noqa: E731
        assert mode(data) == 0o700 and mode(data / "backups") == 0o700
        for name in ("fukumail.db", "fukumail.db-wal", "fukumail.db-shm"):
            assert mode(data / name) == 0o600, name
        assert mode(data / "themes") == 0o755                       # only what holds mail is changed
    finally:
        if db._local.conn is not None:
            db._local.conn.close()
            db._local.conn = None
