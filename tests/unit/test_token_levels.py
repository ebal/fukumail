"""API token levels and lifetimes: the migration keeps what old tokens could do, new tokens
get a level and an end date, expired tokens are refused, the administrator's limit lowers
every token, and only the web app makes, renews or revokes tokens."""
import os
import sqlite3
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("APP_SECRET", "x" * 40)

from halcyon import db, security, service, tokens  # noqa: E402
from halcyon.config import DEFAULTS, config, deep_merge  # noqa: E402

ME = SimpleNamespace(id=1, via="cookie")
OTHER = SimpleNamespace(id=2, via="cookie")


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "halcyon.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, {}))
    db.init()
    db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
    db.run("INSERT INTO users(id, email, created_at) VALUES(2, 'you@example.com', 0)")
    yield monkeypatch
    db._local.conn.close()
    db._local.conn = None


def sign_in(token):
    return security.bearer_user(SimpleNamespace(headers={"authorization": f"Bearer {token}"}))


def status(fn):
    with pytest.raises(HTTPException) as e:
        fn()
    return e.value.status_code, e.value.detail


def test_migration_keeps_what_old_tokens_could_do():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE api_tokens (id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, token_hash TEXT, "
              "prefix TEXT, created_at INTEGER, last_used INTEGER)")
    c.executescript(db.MIGRATIONS[3])
    c.execute("INSERT INTO api_tokens(user_id, name, token_hash, prefix, can_send) VALUES (1, 'agent', 'a', 'p', 0)")
    c.execute("INSERT INTO api_tokens(user_id, name, token_hash, prefix, can_send) VALUES (1, 'sender', 'b', 'p', 1)")
    c.executescript(db.MIGRATIONS[4])
    rows = {r["name"]: r for r in c.execute("SELECT * FROM api_tokens")}
    assert rows["agent"]["access"] == "change" and rows["sender"]["access"] == "send"
    for r in rows.values():
        assert r["migrated"] == 1 and abs(r["expires_at"] - (time.time() + 90 * 86400)) < 60


def test_new_token_has_a_level_and_an_end(fresh):
    made = service.new_api_token(ME, "Widget", "counts", 30)
    user = sign_in(made["token"])
    assert user.access == "counts" and user.can_send is False and user.via == "token"
    listed = service.api_tokens(ME)["tokens"][0]
    assert listed["access"] == "counts" and listed["label"] == "Counts only" and not listed["migrated"]
    assert abs(listed["expires_at"] - (time.time() + 30 * 86400)) < 60
    assert sign_in(service.new_api_token(ME, "Mailer", "send", 90)["token"]).can_send is True


@pytest.mark.parametrize("level, days, code, words", [
    ("admin", 30, 400, "counts, read, change or send"),
    ("read", 0, 400, "1 to 90 days"),
    ("read", 91, 400, "1 to 90 days"),
    ("read", "soon", 400, "how many days"),
])
def test_bad_levels_and_lifetimes_are_refused(fresh, level, days, code, words):
    got = status(lambda: service.new_api_token(ME, "x", level, days))
    assert got[0] == code and words in got[1]


def test_expired_tokens_are_refused(fresh):
    token = service.new_api_token(ME, "Old", "read", 1)["token"]
    db.run("UPDATE api_tokens SET expires_at=?", (int(time.time()) - 1,))
    assert status(lambda: sign_in(token)) == (401, "This token expired. Renew it or make a new one in Settings → API & agents.")
    assert service.api_tokens(ME)["tokens"][0]["expired"] is True


def test_renew_gives_more_days_and_clears_the_upgrade_note(fresh):
    service.new_api_token(ME, "Old", "read", 1)
    tid = db.one("SELECT id FROM api_tokens")["id"]
    db.run("UPDATE api_tokens SET expires_at=1, migrated=1")
    service.renew_api_token(ME, tid, 60)
    row = db.one("SELECT * FROM api_tokens")
    assert abs(row["expires_at"] - (time.time() + 60 * 86400)) < 60 and row["migrated"] == 0
    assert status(lambda: service.renew_api_token(OTHER, tid, 60))[0] == 404     # not yours
    assert status(lambda: service.renew_api_token(ME, tid, 120))[0] == 400


def test_the_administrators_limit_lowers_every_token(fresh):
    token = service.new_api_token(ME, "Mailer", "send", 30)["token"]
    fresh.setattr(config, "data", deep_merge(DEFAULTS, {"api": {"tokens": "counts"}}))
    user = sign_in(token)
    assert user.access == "counts" and user.can_send is False
    assert status(lambda: service.new_api_token(ME, "x", "read", 30)) == (400, "Your administrator allows only “Counts only” tokens")
    assert service.new_api_token(ME, "Widget", "counts", 30)["access"] == "counts"
    for off in ({"api": {"tokens": "off"}}, {"api": {"enabled": False}}):
        fresh.setattr(config, "data", deep_merge(DEFAULTS, off))
        assert status(lambda: sign_in(token))[0] == 403
        assert status(lambda: service.new_api_token(ME, "x", "counts", 30))[0] == 403


def test_rows_from_before_levels_still_mean_send():
    assert tokens.level_of({"access": "change", "can_send": 1}) == "send"
    assert tokens.level_of({"access": "read", "can_send": 0}) == "read"


def test_only_the_web_app_manages_tokens(fresh, monkeypatch):
    token_user = SimpleNamespace(id=1, via="token", access="send")
    monkeypatch.setattr(security, "current_user", lambda request: token_user)
    code, words = status(lambda: security.browser_user(None))
    assert code == 403 and "web app" in words
    monkeypatch.setattr(security, "current_user", lambda request: ME)
    assert security.browser_user(None) is ME
