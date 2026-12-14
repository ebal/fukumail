"""The key migration: new stores use the current key, blobs made with the keys of earlier
versions (legacy.fernets) still read, and are rewritten to the current key on first read."""
import os

import pytest
from fastapi import HTTPException

os.environ.setdefault("APP_SECRET", "unit-test-secret-" + "z" * 40)

from fukumail import db, legacy, security  # noqa: E402
from fukumail.config import DEFAULTS, config, deep_merge   # noqa: E402
from fukumail.mail import accounts         # noqa: E402


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, {}))
    db.init()
    db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
    yield
    db._local.conn.close()
    db._local.conn = None


OLD_KEYS = [0, 1]     # legacy.fernets: the HKDF key before the rename, and the first SHA-256 one


def old_blob(text, which=1):
    """A secret as an earlier version stored it."""
    return legacy.fernets(security.app_secret())[which].encrypt(text.encode())


def test_new_stores_are_not_legacy():
    blob = security.encrypt("hunter2")
    assert security.decrypt_legacy(blob) == ("hunter2", False)
    assert security.decrypt(blob) == "hunter2"


@pytest.mark.parametrize("which", OLD_KEYS)
def test_old_blobs_still_read(which):
    assert security.decrypt(old_blob("hunter2", which)) == "hunter2"
    assert security.decrypt_legacy(old_blob("hunter2", which)) == ("hunter2", True)


def test_garbage_is_refused():
    with pytest.raises(HTTPException) as exc:
        security.decrypt(b"not a fernet token")
    assert exc.value.status_code == 401


@pytest.mark.parametrize("which", OLD_KEYS)
def test_read_secret_rewrites_on_first_read(fresh, which):
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES(1, 1, 'me@example.com', 'me', 'imap', '{}', '{}', ?)""", (old_blob("hunter2", which),))
    assert accounts.read_secret("accounts", 1, "secret", old_blob("hunter2", which)) == "hunter2"
    row = db.one("SELECT secret FROM accounts WHERE id=1")
    assert security.decrypt_legacy(row["secret"])[1] is False     # stored with the new key now


def test_unknown_slots_are_never_rewritten(fresh):
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES(1, 1, 'me@example.com', 'me', 'imap', '{}', '{}', ?)""", (old_blob("hunter2"),))
    before = db.one("SELECT secret FROM accounts WHERE id=1")["secret"]
    assert accounts.read_secret("accounts", 1, "not_a_column", old_blob("hunter2")) == "hunter2"
    assert db.one("SELECT secret FROM accounts WHERE id=1")["secret"] == before
