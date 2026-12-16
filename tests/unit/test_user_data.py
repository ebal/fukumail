"""Preferences, tag deletion and token revocation in the service layer (api.py only calls
them): each touches only the person's own rows."""
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from fukumail import db


@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_SECRET", "x" * 40)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.run("INSERT INTO users(email, created_at) VALUES('me@example.com', 0)")
    db.run("INSERT INTO users(email, created_at) VALUES('you@example.com', 0)")
    from fukumail import service
    me, you = (SimpleNamespace(id=r["id"], prefs={}, via="cookie") for r in db.q("SELECT id FROM users ORDER BY id"))
    yield SimpleNamespace(s=service, me=me, you=you)
    db._local.conn.close()
    db._local.conn = None


def stored_prefs(user):
    return json.loads(db.one("SELECT prefs FROM users WHERE id=?", (user.id,))["prefs"] or "{}")


def test_save_prefs_merges_known_keys_only(svc):
    svc.me.prefs = {"theme": "dusk"}
    prefs = svc.s.save_prefs(svc.me, {"density": "compact", "not_a_pref": 1})
    assert prefs == {"theme": "dusk", "density": "compact"}
    assert stored_prefs(svc.me) == prefs
    assert stored_prefs(svc.you) == {}


def test_save_prefs_refuses_bad_shape_and_size(svc):
    with pytest.raises(HTTPException) as e:
        svc.s.save_prefs(svc.me, {"identities": "me@example.com"})
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        svc.s.save_prefs(svc.me, {"display_name": "x" * (svc.s.PREFS_MAX_BYTES + 1)})
    assert e.value.status_code == 413
    assert stored_prefs(svc.me) == {}


def test_delete_tag_only_your_own(svc):
    mine, yours = svc.s.create_tag(svc.me, "Work"), svc.s.create_tag(svc.you, "Work")
    svc.s.delete_tag(svc.me, yours["id"])          # someone else's: nothing happens
    svc.s.delete_tag(svc.me, mine["id"])
    svc.s.delete_tag(svc.me, 9999)                 # gone already: nothing happens
    assert [r["user_id"] for r in db.q("SELECT user_id FROM tags")] == [svc.you.id]


def test_revoke_token_only_your_own(svc):
    svc.s.new_api_token(svc.me, "mine", "read", 30)
    svc.s.new_api_token(svc.you, "yours", "read", 30)
    mine, yours = (db.one("SELECT id FROM api_tokens WHERE name=?", (n,))["id"] for n in ("mine", "yours"))
    svc.s.revoke_api_token(svc.me, yours)
    svc.s.revoke_api_token(svc.me, mine)
    assert [r["name"] for r in db.q("SELECT name FROM api_tokens")] == ["yours"]
