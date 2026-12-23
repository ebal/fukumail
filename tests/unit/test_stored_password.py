"""A stored mail password that changed: the new one is used at once, and one the server
refused isn't tried over and over."""
import time
from types import SimpleNamespace

import pytest

from fukumail.mail import imap, sync


def account(password="old", aid=1):
    return SimpleNamespace(id=aid, user_id=1, incoming={"host": "mail.example.com"}, username="me", password=password,
                           tls_verify=True, protocol="imap", email="me@example.com")


class Conn:
    _encoding = "ascii"

    def capability(self):
        return "OK", [b"IMAP4rev1 IDLE"]

    def select(self, *a, **k):
        return "OK", [b"0"]

    def shutdown(self):
        pass

    logout = shutdown


@pytest.fixture
def server(monkeypatch):
    """A mail server that takes only `password`; `tried` lists what it was given."""
    srv = SimpleNamespace(password="new", tried=[], error=None, now=1000.0)

    def connect(incoming, username, password, verify=True):
        srv.tried.append(password)
        if srv.error:
            raise srv.error
        if password != srv.password:
            raise imap.SignInRefused("Sign-in failed: wrong address or password")
        return Conn()
    monkeypatch.setattr(imap, "connect", connect)
    monkeypatch.setattr(imap, "refused_passwords", imap.RefusedPasswords())
    monkeypatch.setattr(imap, "time", SimpleNamespace(time=lambda: srv.now, sleep=time.sleep))
    return srv


def test_a_refused_password_is_tried_less_and_less(server):
    """The background sync, the watcher and a click ask through the same gate."""
    acc, tried_at = account(), []
    be = imap.ImapBackend(acc, use_pool=imap.Pool())
    for t in range(1000, 1000 + 6 * 3600, 30):
        server.now, before = t, len(server.tried)
        for ask in (lambda: be.run(lambda conn: None), lambda: imap.Idler(acc).open()):
            with pytest.raises(imap.SignInRefused):
                ask()
        assert len(server.tried) - before <= 1
        if len(server.tried) > before:
            tried_at.append(t)
    gaps = [b - a for a, b in zip(tried_at, tried_at[1:], strict=False)]
    assert gaps[:4] == [60, 120, 240, 480] and gaps[-1] == 3600


def test_a_new_password_is_tried_at_once(server):
    with pytest.raises(imap.SignInRefused):
        imap.connect_account(account("old"))
    imap.connect_account(account("new"))
    assert server.tried == ["old", "new"]


def test_an_outage_is_not_a_refusal(server):
    server.error = imap.MailError("Can't reach IMAP server")
    for _ in range(3):
        with pytest.raises(imap.MailError):
            imap.connect_account(account("new"))
    server.error = None
    imap.connect_account(account("new"))
    assert server.tried == ["new"] * 4


def test_one_account_does_not_hold_up_another(server):
    with pytest.raises(imap.SignInRefused):
        imap.connect_account(account("old", aid=1))
    imap.connect_account(account("new", aid=2))


def until(check):
    end = time.monotonic() + 5
    while not check():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.02)


def test_the_watcher_takes_the_new_password(server, monkeypatch):
    """The page stays open while the password changes: the old watcher stops at once, and the
    new one signs in with the new password."""
    stored = {"password": "old"}
    manager = sync.Manager()
    monkeypatch.setattr(sync, "manager", manager)
    monkeypatch.setattr(sync, "bg_pool", imap.Pool())
    monkeypatch.setattr(sync.bus, "online", lambda user_id: True)
    monkeypatch.setattr(sync.accounts, "for_user", lambda user_id: [account(stored["password"])])
    monkeypatch.setattr(sync.accounts, "get", lambda user_id, aid: account(stored["password"]))
    monkeypatch.setattr(imap.ImapBackend, "role_folder", lambda self, role: self.run(lambda conn: "INBOX"))
    monkeypatch.setattr(sync, "sync_and_notify", lambda *a, **k: {})
    monkeypatch.setattr(imap.Idler, "wait", lambda self, seconds: time.sleep(0.02) or True)
    manager.user_online(1)
    old = manager.watchers[1]
    try:
        until(lambda: old.state["mode"] == "retrying")
        assert server.tried == ["old"]
        stored["password"] = "new"
        manager.reconnect(1, 1)
        until(lambda: manager.watcher_state(1)["mode"] == "idle")
        until(lambda: not old.is_alive())
        assert set(server.tried[1:]) == {"new"}
    finally:
        manager.forget(1)
