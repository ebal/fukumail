"""Backup plugin: consistent copies, compressed, checked, pruned, and made once a day."""
import gzip
import logging
import os
import sqlite3
import threading
import time
import types
from contextlib import closing

import pytest
from conftest import endpoint, hook, load_plugin, registered
from fastapi import HTTPException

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
    with closing(sqlite3.connect(copy)) as c:
        assert c.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 500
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
    writer.close()
    with closing(sqlite3.connect(tmp_path / "b" / made["name"])) as c:
        assert c.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 500     # a consistent snapshot without the open write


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
    copy.close()
    assert writer.execute("SELECT COUNT(*) FROM big").fetchone()[0] == 500     # the live database untouched
    writer.close()


def test_a_backup_restores_with_the_same_secret(tmp_path, monkeypatch):
    """The whole round trip, as the README says to restore: gunzip the newest backup over
    data/fukumail.db in an empty data folder, start, and everything is back. Stored secrets
    open with the same APP_SECRET, and with no other."""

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
    with pytest.raises(RuntimeError, match="doesn't read back"):
        bk.read_back(str(bad))
    assert not bad.exists()


def test_a_copy_that_fails_its_check_is_removed(tmp_path, monkeypatch):
    _db(tmp_path / "src.db").close()
    real = sqlite3.connect

    def connect(path, **options):
        if options:
            return real(path, **options)
        return types.SimpleNamespace(execute=lambda sql: types.SimpleNamespace(fetchone=lambda: ("row 7 missing from index",)),
                                     close=lambda: None)          # the check, and only the check, finds a fault
    monkeypatch.setattr(bk.sqlite3, "connect", connect)
    with pytest.raises(RuntimeError, match="The copy failed its check: row 7 missing from index"):
        bk.make_backup(str(tmp_path / "src.db"), str(tmp_path / "b"))
    assert os.listdir(tmp_path / "b") == []


def test_parts_left_by_an_interrupted_backup_are_cleared(tmp_path):
    _db(tmp_path / "src.db").close()
    now = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    (tmp_path / "b").mkdir()
    for leftover in (f"fukumail-{stamp}.db.part", f"fukumail-{stamp}.db.part.gz"):
        (tmp_path / "b" / leftover).write_bytes(b"half a copy")
    bk.make_backup(str(tmp_path / "src.db"), str(tmp_path / "b"), now=now)
    assert os.listdir(tmp_path / "b") == [f"fukumail-{stamp}.db.gz"]
    assert bk.list_backups(str(tmp_path / "nowhere")) == []


@pytest.fixture
def plugin(empty_db, tmp_path, monkeypatch):
    threads = []
    monkeypatch.setattr(bk, "threading", types.SimpleNamespace(
        Lock=threading.Lock, Thread=lambda target, name, daemon: types.SimpleNamespace(start=lambda: threads.append(target))))
    settings, on = {"folder": str(tmp_path / "backups"), "keep": 1}, {"backup": True}
    manager, api = registered("backup", bk, settings)
    monkeypatch.setattr(manager, "is_enabled", lambda pid: on[pid])
    monkeypatch.setattr(bk.plugins, "call", lambda name, conn: None)
    hook(manager, "startup")()
    return types.SimpleNamespace(settings=settings, on=on, loop=threads[0], folder=tmp_path / "backups",
                                 overview=endpoint(api, "/"), run=endpoint(api, "/run", "POST"))


def test_run_now_trims_the_copy_and_keeps_the_newest(plugin, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    plugin.folder.mkdir()
    (plugin.folder / "fukumail-20200101-000000.db.gz").write_bytes(b"old")
    during = []

    def trim(name, conn):
        during.append((name, plugin.overview()["running"]))
        with pytest.raises(HTTPException) as busy:
            plugin.run()
        during.append(busy.value.status_code)
    monkeypatch.setattr(bk.plugins, "call", trim)
    made = plugin.run()
    assert made["ok"] and during == [("backup_copy", True), 409]
    overview = plugin.overview()
    assert [b["name"] for b in overview["backups"]] == [made["backup"]["name"]]
    assert (overview["running"], overview["last_error"], overview["folder"]) == (False, None, str(plugin.folder))
    assert "removed 1 old" in caplog.text


@pytest.mark.parametrize("failure, code", [(RuntimeError("the disk is full"), 400), (ValueError("odd"), 500)])
def test_a_failed_backup_says_why(plugin, monkeypatch, failure, code):
    def fail(**kwargs):
        raise failure
    monkeypatch.setattr(bk, "make_backup", fail)
    with pytest.raises(HTTPException) as err:
        plugin.run()
    assert (err.value.status_code, err.value.detail) == (code, f"Backup failed: {failure}")
    assert plugin.overview()["last_error"] == str(failure)


def test_a_folder_setting_that_is_not_a_full_path(plugin):
    plugin.settings["folder"] = "backups"
    overview = plugin.overview()
    assert (overview["folder"], overview["backups"]) == ("backups", [])
    assert "full path" in overview["last_error"]


def test_the_nightly_loop(plugin, monkeypatch):
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        if len(naps) == 3:
            plugin.settings["folder"] = "relative"       # a failing check is tried again later
        if len(naps) == 4:
            plugin.on["backup"] = False
        if len(naps) == 5:
            raise StopIteration
    monkeypatch.setattr(bk, "time", types.SimpleNamespace(
        sleep=sleep, **{n: getattr(time, n) for n in ("time", "strftime", "localtime", "mktime")}))
    with pytest.raises(StopIteration):
        plugin.loop()
    assert naps == [60, bk.CHECK_EVERY, bk.CHECK_EVERY, bk.CHECK_EVERY, bk.CHECK_EVERY]
    assert len(os.listdir(plugin.folder)) == 1       # made on the first check, not due on the second
