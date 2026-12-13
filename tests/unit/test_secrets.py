"""The key migration: new stores use HKDF-SHA256, blobs from the old single SHA-256 round
still read, and are rewritten to the new key on first read."""
import base64
import hashlib
import os

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

os.environ.setdefault("APP_SECRET", "unit-test-secret-" + "z" * 40)

from halcyon import db, security          # noqa: E402
from halcyon.config import DEFAULTS, config, deep_merge   # noqa: E402
from halcyon.mail import accounts         # noqa: E402


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "halcyon.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, {}))
    db.init()
    db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
    yield
    db._local.conn.close()
    db._local.conn = None


def old_blob(text):
    """A secret as stored before the HKDF migration."""
    key = hashlib.sha256(b"halcyon-v1:" + security.app_secret().encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key)).encrypt(text.encode())


def test_new_stores_are_not_legacy():
    blob = security.encrypt("hunter2")
    assert security.decrypt_legacy(blob) == ("hunter2", False)
    assert security.decrypt(blob) == "hunter2"


def test_old_blobs_still_read():
    assert security.decrypt(old_blob("hunter2")) == "hunter2"
    assert security.decrypt_legacy(old_blob("hunter2")) == ("hunter2", True)


def test_garbage_is_refused():
    with pytest.raises(HTTPException) as exc:
        security.decrypt(b"not a fernet token")
    assert exc.value.status_code == 401


def test_read_secret_rewrites_on_first_read(fresh):
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES(1, 1, 'me@example.com', 'me', 'imap', '{}', '{}', ?)""", (old_blob("hunter2"),))
    assert accounts.read_secret("accounts", 1, "secret", old_blob("hunter2")) == "hunter2"
    row = db.one("SELECT secret FROM accounts WHERE id=1")
    assert security.decrypt_legacy(row["secret"])[1] is False     # stored with the new key now


def test_unknown_slots_are_never_rewritten(fresh):
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES(1, 1, 'me@example.com', 'me', 'imap', '{}', '{}', ?)""", (old_blob("hunter2"),))
    before = db.one("SELECT secret FROM accounts WHERE id=1")["secret"]
    assert accounts.read_secret("accounts", 1, "not_a_column", old_blob("hunter2")) == "hunter2"
    assert db.one("SELECT secret FROM accounts WHERE id=1")["secret"] == before
