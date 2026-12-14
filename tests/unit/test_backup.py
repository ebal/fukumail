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
