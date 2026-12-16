"""A folder deleted from another mail client: the sync forgets its cached messages and sync
state, but only once the server confirms it is gone, never because LIST came back short."""
import time
from types import SimpleNamespace

import pytest

from fukumail import db, service
from fukumail.mail import cache, imap, sync


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_SECRET", "x" * 40)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    manager = sync.Manager()                 # a fresh one: no threads, no state from other tests
    monkeypatch.setattr(sync, "manager", manager)
    yield manager
    db._local.conn.close()
    db._local.conn = None


def cached(folder, n, account=1):
    for uid in range(1, n + 1):
        cache.upsert(account, folder, uid, {"msgid": f"<{folder}.{uid}@example.org>", "subject": f"{folder} {uid}",
                                            "from_name": "Ada", "from_addr": "ada@example.org", "to": [], "date": 0,
                                            "has_attachments": False}, [], 100)
    db.run("INSERT INTO folder_state(account_id, folder, uidvalidity, complete) VALUES(?,?,1,1)", (account, folder))


def count(sql, *args):
    return db.one(sql, args)[0]


class Backend:
    """folders() lists `listed`; gone() says which of the asked folders the server refuses."""

    def __init__(self, listed, refused=(), error=None):
        self.listed, self.refused, self.error, self.asked = listed, set(refused), error, []

    def folders(self):
        return [{"id": f, "path": f} for f in self.listed]

    def gone(self, folders):
        self.asked.append(list(folders))
        if self.error:
            raise self.error
        return [f for f in folders if f in self.refused]


def run_round(env, monkeypatch, be):
    monkeypatch.setattr(sync, "_bg_backend", lambda acc: be)
    monkeypatch.setattr(sync, "sync_and_notify", lambda *a, **k: None)
    env.sync_account(SimpleNamespace(id=1))


def test_a_folder_deleted_elsewhere_is_forgotten(env, monkeypatch):
    cached("INBOX", 3)
    cached("Projects", 1200)                   # more than one batch of 500
    cached("Projects", 2, account=2)           # someone else's folder of the same name stays
    service.raw_cache.put((1, "Projects", 1), (b"raw", []))
    service.raw_cache.put((1, "INBOX", 1), (b"raw", []))
    be = Backend(["INBOX"], refused=["Projects"])
    run_round(env, monkeypatch, be)
    assert be.asked == [["Projects"]]
    assert count("SELECT COUNT(*) FROM messages WHERE account_id=1 AND folder='Projects'") == 0
    assert count("SELECT COUNT(*) FROM folder_state WHERE account_id=1 AND folder='Projects'") == 0
    assert count("SELECT COUNT(*) FROM messages WHERE account_id=1 AND folder='INBOX'") == 3
    assert count("SELECT COUNT(*) FROM messages WHERE account_id=2") == 2
    # Search no longer finds it: the full-text index follows the messages table.
    assert count("SELECT COUNT(*) FROM messages_fts WHERE messages_fts MATCH 'Projects'") == 2
    assert service.raw_cache.get((1, "Projects", 1)) is None and service.raw_cache.get((1, "INBOX", 1))


def test_missing_from_list_but_still_there_is_kept(env, monkeypatch):
    cached("INBOX", 1)
    cached("Shared/Team", 5)
    run_round(env, monkeypatch, Backend(["INBOX"], refused=[]))     # LIST left it out, STATUS answers OK
    assert count("SELECT COUNT(*) FROM messages WHERE folder='Shared/Team'") == 5


def test_server_trouble_keeps_everything(env, monkeypatch):
    cached("INBOX", 1)
    cached("Projects", 5)
    run_round(env, monkeypatch, Backend(["INBOX"], error=imap.MailError("Lost connection to the mail server")))
    assert count("SELECT COUNT(*) FROM messages WHERE folder='Projects'") == 5
    assert count("SELECT COUNT(*) FROM folder_state WHERE folder='Projects'") == 1


def test_nothing_missing_asks_nothing(env, monkeypatch):
    cached("INBOX", 1)
    be = Backend(["INBOX", "Sent"])
    run_round(env, monkeypatch, be)
    assert be.asked == []


class StatusConn:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def status(self, mailbox, items):
        self.asked.append(mailbox)
        answer = self.answers[mailbox]
        if isinstance(answer, Exception):
            raise answer
        return answer, [b"[NONEXISTENT] Mailbox doesn't exist"] if answer != "OK" else [mailbox.encode() + b" (MESSAGES 4)"]


def backend_with(conn):
    be = imap.ImapBackend(SimpleNamespace(id=1, user_id=1), use_pool=imap.Pool())
    be.slot.conn = conn
    be.slot.last_used = time.time()
    be._ensure = lambda: conn
    return be


def test_gone_asks_status_for_each_folder():
    conn = StatusConn({'"Old"': "NO", '"Kept"': "OK", '"With space"': "NO"})
    assert backend_with(conn).gone(["Old", "Kept", "With space"]) == ["Old", "With space"]
    assert conn.asked == ['"Old"', '"Kept"', '"With space"']


def test_gone_with_nothing_to_ask_opens_nothing():
    assert backend_with(None).gone([]) == []


def test_gone_raises_when_the_connection_fails():
    conn = StatusConn({'"Old"': OSError("connection reset")})
    with pytest.raises(imap.MailError):
        backend_with(conn).gone(["Old"])
