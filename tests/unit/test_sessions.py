"""Where you're signed in: listing sessions, "sign out everywhere else", and ending other
sessions when the mail password changes (in Settings, or at sign-in with a new one)."""
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("APP_SECRET", "x" * 40)

from fukumail import db, security, service  # noqa: E402
from fukumail.mail import accounts  # noqa: E402


@pytest.fixture
def me(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    for email in ("me@example.com", "you@example.com"):
        db.run("INSERT INTO users(email, created_at) VALUES(?, 0)", (email,))
    accounts.save(1, "me@example.com", "me@example.com", "imap", "oldpw")
    tokens = [security.create_session(1, "user", 30, ua) for ua in (
        "Mozilla/5.0 (X11; Linux x86_64) Firefox/133.0",
        "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) Safari/604.1",
        "Mozilla/5.0 (Windows NT 10.0) Chrome/131.0 Safari/537.36")]
    other = security.create_session(2, "user", 30, "someone else")
    yield SimpleNamespace(user=SimpleNamespace(id=1, prefs={}, via="cookie"), tokens=tokens, other=other)
    db._local.conn.close()
    db._local.conn = None


def alive(user_id):
    return db.one("SELECT COUNT(*) AS n FROM sessions WHERE user_id=? AND kind='user'", (user_id,))["n"]


def test_list_marks_this_device_and_hides_tokens(me):
    rows = service.sessions(me.user, me.tokens[1])
    assert len(rows) == 3 and [r["current"] for r in rows].count(True) == 1
    assert next(r for r in rows if r["current"])["user_agent"].startswith("Mozilla/5.0 (iPhone")
    assert all(set(r) == {"created_at", "expires_at", "user_agent", "current"} for r in rows)


def test_sign_out_everywhere_else_keeps_this_one(me):
    assert service.sign_out_others(me.user, me.tokens[0]) == {"ok": True, "ended": 2}
    assert security._session_user_id(me.tokens[0], "user") == 1
    assert security._session_user_id(me.tokens[1], "user") is None
    assert alive(2) == 1                                        # nobody else is touched


def test_tokens_cant_list_or_end_sessions(me):
    agent = SimpleNamespace(id=1, prefs={}, via="token")
    for call in (lambda: service.sessions(agent), lambda: service.sign_out_others(agent, None)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 403
    assert alive(1) == 3


def test_new_mail_password_signs_out_the_others(me, monkeypatch):
    monkeypatch.setattr(service.imap, "connect", lambda *a: SimpleNamespace(logout=lambda: None))
    res = service.change_password(me.user, accounts.for_user(1)[0].id, "newpw", me.tokens[2])
    assert res["sessions_ended"] == 2 and alive(1) == 1
    assert security._session_user_id(me.tokens[2], "user") == 1 and alive(2) == 1


def test_sign_in_with_a_different_password_is_a_change(me):
    assert service.mail_password_changed(1, "me@example.com", "oldpw") is False
    assert service.mail_password_changed(1, "ME@example.com", "newpw") is True
    assert service.mail_password_changed(1, "nobody@example.com", "x") is False
    assert service.end_sessions(1) == 3 and alive(1) == 0 and alive(2) == 1
