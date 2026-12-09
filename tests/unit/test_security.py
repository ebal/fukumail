"""The sign-in rate limiter: it blocks after too many failures, and its memory stays bounded
however many addresses fail."""
import os

import pytest
from fastapi import HTTPException

os.environ.setdefault("APP_SECRET", "x" * 40)

from halcyon import security  # noqa: E402


def test_blocks_after_max_failures():
    rl = security.RateLimiter(max_failures=3, window=60)
    for _ in range(3):
        rl.check("a")
        rl.fail("a")
    with pytest.raises(HTTPException) as exc:
        rl.check("a")
    assert exc.value.status_code == 429
    rl.check("b")                                   # other addresses are unaffected


def test_success_clears():
    rl = security.RateLimiter(max_failures=2, window=60)
    rl.fail("a")
    rl.ok("a")
    rl.fail("a")
    rl.check("a")


def test_failures_expire(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(security.time, "time", lambda: now[0])
    rl = security.RateLimiter(max_failures=1, window=60)
    rl.fail("a")
    with pytest.raises(HTTPException):
        rl.check("a")
    now[0] += 61
    rl.check("a")
    assert "a" not in rl._fails                     # nothing kept for an address with no failures


def test_check_alone_keeps_nothing():
    rl = security.RateLimiter()
    for i in range(100):
        rl.check(f"10.0.{i}.1")
    assert rl._fails == {}


def test_memory_is_bounded(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(security.time, "time", lambda: now[0])
    rl = security.RateLimiter(max_failures=2, window=60, max_keys=50)
    rl.fail("victim")
    rl.fail("victim")
    for i in range(500):                            # many made-up addresses
        now[0] += 0.001
        rl.fail(f"203.0.113.{i}")
    assert len(rl._fails) <= 50
    # the oldest entries go first, but an address that is still failing stays blocked while kept
    rl2 = security.RateLimiter(max_failures=2, window=60, max_keys=50)
    for i in range(49):
        rl2.fail(f"x{i}")
    rl2.fail("victim")
    rl2.fail("victim")
    with pytest.raises(HTTPException):
        rl2.check("victim")


def test_expired_entries_are_dropped_first(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(security.time, "time", lambda: now[0])
    rl = security.RateLimiter(max_failures=5, window=60, max_keys=10)
    for i in range(9):
        rl.fail(f"old{i}")
    now[0] += 120                                   # all of them expired
    rl.fail("recent")
    rl.fail("new")
    assert set(rl._fails) == {"recent", "new"}


def test_token_last_used_is_written_once_a_minute(tmp_path, monkeypatch):
    """An agent making many calls doesn't write to the database on every one."""
    from types import SimpleNamespace

    from halcyon import db
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "halcyon.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    try:
        db.run("INSERT INTO users(email, created_at) VALUES('me@example.com', 0)")
        db.run("INSERT INTO api_tokens(user_id, name, token_hash, prefix, created_at) VALUES(1, 't', ?, 'hal_x', 0)",
               (security.token_hash("hal_secret"),))
        writes = []
        real_run = db.run
        monkeypatch.setattr(db, "run", lambda sql, params=(): (writes.append(sql), real_run(sql, params))[1])
        clock = [1_000_000.0]
        monkeypatch.setattr(security.time, "time", lambda: clock[0])
        req = SimpleNamespace(headers={"authorization": "Bearer hal_secret"})
        for step in (0, 10, 30, 59):                   # first use, then three within the minute
            clock[0] = 1_000_000 + step
            assert security.bearer_user(req).email == "me@example.com"
        assert len(writes) == 1
        clock[0] = 1_000_000 + 60
        security.bearer_user(req)
        assert len(writes) == 2
        assert db.one("SELECT last_used FROM api_tokens")["last_used"] == 1_000_060
        assert security.bearer_user(SimpleNamespace(headers={"authorization": "Bearer nope"})) is None
    finally:
        db._local.conn.close()
        db._local.conn = None
