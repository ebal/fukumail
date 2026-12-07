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
