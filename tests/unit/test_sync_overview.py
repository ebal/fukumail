"""Mail sync on Admin → Welcome: an account's last sync failure is kept until a clean round,
and sync.overview() reports every IMAP account, those with a problem first."""
import time
from types import SimpleNamespace

import pytest

from fukumail import db
from fukumail.mail import sync


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_SECRET", "x" * 40)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.run("INSERT INTO users(email, created_at) VALUES('owner@example.com', 0)")
    for n, email in enumerate(("bea@example.com", "ada@example.com", "pop@example.com"), start=1):
        db.run("INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret) "
               "VALUES(?, 1, ?, ?, ?, '{}', '{}', x'00')", (n, email, email, "pop3" if email.startswith("pop") else "imap"))
    manager = sync.Manager()                 # a fresh one: no threads, no state from other tests
    monkeypatch.setattr(sync, "manager", manager)
    yield SimpleNamespace(manager=manager, monkeypatch=monkeypatch)
    db._local.conn.close()
    db._local.conn = None


def folder_state(account, folder, complete, synced_at):
    db.run("INSERT INTO folder_state(account_id, folder, uidvalidity, synced_at, complete) VALUES(?,?,1,?,?)",
           (account, folder, synced_at, complete))


def fake_backend(env, folders=None, folders_error=None):
    class Backend:
        def folders(self):
            if folders_error:
                raise OSError(folders_error)
            return [{"id": f, "path": f} for f in folders]
    env.monkeypatch.setattr(sync, "_bg_backend", lambda acc: Backend())


def test_failure_is_kept_until_a_clean_round(env):
    acc = SimpleNamespace(id=1)
    fake_backend(env, folders_error="Sign-in failed: wrong address or password")
    env.manager.sync_account(acc)
    assert env.manager.errors[1]["error"] == "Sign-in failed: wrong address or password"

    fake_backend(env, folders=["INBOX", "Sent"])

    def one_bad(acc, folder, **kw):
        if folder == "Sent":
            raise OSError("NO [UNAVAILABLE]")
    env.monkeypatch.setattr(sync, "sync_and_notify", one_bad)
    env.manager.sync_account(acc)
    assert env.manager.errors[1]["error"] == "Sent: NO [UNAVAILABLE]"      # one bad folder: still a problem

    env.monkeypatch.setattr(sync, "sync_and_notify", lambda *a, **k: None)
    env.manager.sync_account(acc)
    assert 1 not in env.manager.errors                                       # a clean round clears it


def test_forget_drops_the_error(env):
    env.manager.errors[1] = {"at": 1, "error": "x"}
    env.manager.forget(1)
    assert 1 not in env.manager.errors


def test_overview_lists_imap_accounts_problems_first(env):
    now = int(time.time())
    folder_state(1, "INBOX", 1, now - 60)
    folder_state(1, "Sent", 0, now - 30)
    folder_state(2, "INBOX", 1, now - 10)
    env.manager.errors[1] = {"at": now, "error": "Sent: NO [UNAVAILABLE]"}
    env.manager.last_sync[2] = now - 5
    got = sync.overview()
    assert [a["email"] for a in got["accounts"]] == ["bea@example.com", "ada@example.com"]   # no POP3 account
    bea, ada = got["accounts"]
    assert (bea["folders"], bea["complete"], bea["synced_at"]) == (2, 1, now - 30)
    assert bea["error"] == "Sent: NO [UNAVAILABLE]" and bea["error_at"] == now
    assert (ada["folders"], ada["complete"], ada["error"], ada["round_at"]) == (1, 1, None, now - 5)
    assert ada["push"] == "off" and bea["round_at"] is None
    assert got["running"] is False and got["last_round"] is None and got["more"] == 0
    assert got["active_seconds"] >= 30 and isinstance(got["push"], bool)


def test_overview_without_folders_yet(env):
    got = {a["email"]: a for a in sync.overview()["accounts"]}
    assert got["ada@example.com"] == {"email": "ada@example.com", "folders": 0, "complete": 0, "synced_at": None,
                                      "round_at": None, "push": "off", "push_error": None, "error": None, "error_at": None}


def test_overview_caps_the_list(env, monkeypatch):
    monkeypatch.setattr(sync, "OVERVIEW_ACCOUNTS", 1)
    env.manager.errors[2] = {"at": 1, "error": "x"}
    got = sync.overview()
    assert [a["email"] for a in got["accounts"]] == ["ada@example.com"] and got["more"] == 1
