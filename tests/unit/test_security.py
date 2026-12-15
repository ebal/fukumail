"""The sign-in rate limiter: it blocks after too many failures, and its memory stays bounded
however many addresses fail."""
import os

import pytest
from fastapi import HTTPException

os.environ.setdefault("APP_SECRET", "x" * 40)

from fukumail import security  # noqa: E402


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

    from fukumail import db
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    try:
        db.run("INSERT INTO users(email, created_at) VALUES('me@example.com', 0)")
        db.run("INSERT INTO api_tokens(user_id, name, token_hash, prefix, created_at) VALUES(1, 't', ?, 'fukumail_x', 0)",
               (security.token_hash("fukumail_secret"),))
        writes = []
        real_run = db.run
        monkeypatch.setattr(db, "run", lambda sql, params=(): (writes.append(sql), real_run(sql, params))[1])
        clock = [1_000_000.0]
        monkeypatch.setattr(security.time, "time", lambda: clock[0])
        req = SimpleNamespace(headers={"authorization": "Bearer fukumail_secret"})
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


@pytest.fixture
def limiters(monkeypatch):
    monkeypatch.setattr(security, "user_limiter", security.RateLimiter())
    monkeypatch.setattr(security, "visitor_limiter", security.RateLimiter(max_failures=30))


def test_one_persons_typos_dont_lock_out_their_neighbours(limiters):
    """Behind one shared address (an office), each person has their own 5 tries."""
    for _ in range(5):
        security.login_check("192.0.2.1", "ann@example.com")
        security.login_failed("192.0.2.1", "ann@example.com")
    with pytest.raises(HTTPException) as e:
        security.login_check("192.0.2.1", "ann@example.com")
    assert e.value.status_code == 429
    security.login_check("192.0.2.1", "bob@example.com")         # Bob can still sign in


def test_guessing_many_addresses_from_one_place_is_still_stopped(limiters):
    for i in range(30):
        security.login_failed("192.0.2.9", f"user{i}@example.com")
    security.login_ok("192.0.2.9", "real@example.com")           # one working account doesn't reset it
    with pytest.raises(HTTPException):
        security.login_check("192.0.2.9", "someone-new@example.com")
    security.login_check("198.51.100.1", "someone-new@example.com")  # other visitors are fine


def _request(scheme):
    from starlette.requests import Request
    return Request({"type": "http", "method": "GET", "path": "/api/admin/overview", "headers": [], "scheme": scheme,
                    "server": ("fukumail.example.com", 443 if scheme == "https" else 80)})


@pytest.mark.parametrize(("scheme", "base_url", "done"), [
    ("https", "", True),                        # behind a proxy that says https: no setting needed
    ("http", "https://mail.example.com", True),  # opened on the LAN, the public address is https
    ("http", "", False),
    ("http", "http://mail.example.com", False),
])
def test_https_checklist_item(monkeypatch, scheme, base_url, done):
    from fukumail import admin
    monkeypatch.setattr(admin.config, "get", lambda key, default=None: base_url if key == "app.base_url" else default)
    item = admin._https_item(_request(scheme))
    assert item["done"] is done
    assert ("hint" in item) is (not done)
    if not done:
        assert "FORWARDED_ALLOW_IPS" in item["hint"]


# ---- failed sign-ins kept in the database ------------------------------------------

@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    from fukumail import db
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    yield db
    db._local.conn.close()
    db._local.conn = None


def test_failures_survive_a_restart(fresh_db):
    before = security.RateLimiter(max_failures=3, window=60, name="t")
    for _ in range(3):
        before.fail("198.51.100.7|a@example.com")
    after = security.RateLimiter(max_failures=3, window=60, name="t")      # FukuMail started again
    with pytest.raises(HTTPException) as exc:
        after.check("198.51.100.7|a@example.com")
    assert exc.value.status_code == 429
    after.check("198.51.100.7|b@example.com")                              # other keys are free
    security.RateLimiter(max_failures=3, window=60, name="other").check("198.51.100.7|a@example.com")


def test_a_good_sign_in_clears_the_stored_failures(fresh_db):
    rl = security.RateLimiter(max_failures=2, window=60, name="t")
    rl.fail("k")
    rl.fail("k")
    rl.ok("k")
    assert fresh_db.one("SELECT COUNT(*) n FROM login_failures")["n"] == 0
    security.RateLimiter(max_failures=2, window=60, name="t").check("k")


def test_expired_failures_are_neither_read_nor_kept(fresh_db, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(security.time, "time", lambda: now[0])
    rl = security.RateLimiter(max_failures=2, window=60, name="t")
    rl.fail("old")
    rl.fail("old")
    now[0] += 61
    security.RateLimiter(max_failures=2, window=60, name="t").check("old")   # nothing read back
    rl.fail("new")                                                          # and the old rows go
    assert [r["key"] for r in fresh_db.q("SELECT key FROM login_failures")] == ["new"]


def test_a_broken_database_still_limits_in_memory(fresh_db, monkeypatch, caplog):
    import sqlite3

    def broken(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")
    monkeypatch.setattr(security.db, "run", broken)
    monkeypatch.setattr(security.db, "q", broken)
    rl = security.RateLimiter(max_failures=2, window=60, name="t")
    rl.check("k")
    rl.fail("k")
    rl.fail("k")
    with pytest.raises(HTTPException):
        rl.check("k")
    assert "sign-in failures" in caplog.text


def test_which_limiters_are_kept(fresh_db):
    assert security.user_limiter.name and security.visitor_limiter.name and security.login_limiter.name
    assert security.admin_limiter.name is None      # a restart must still let the administrator in
    rl = security.RateLimiter(max_failures=2, window=60)
    rl.fail("k")
    assert fresh_db.one("SELECT COUNT(*) n FROM login_failures")["n"] == 0
