"""Tags: names are required and unique per person, colours are 0-7, and removing a tag by a
name that doesn't exist creates nothing."""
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
    me, you = (SimpleNamespace(id=r["id"], prefs={}) for r in db.q("SELECT id FROM users ORDER BY id"))
    yield SimpleNamespace(s=service, me=me, you=you)
    db._local.conn.close()
    db._local.conn = None


def names(user):
    return [r["name"] for r in db.q("SELECT name FROM tags WHERE user_id=? ORDER BY name", (user.id,))]


def test_rename_and_colour(svc):
    t = svc.s.create_tag(svc.me, "Work")
    assert svc.s.update_tag(svc.me, t["id"], "  Office  ", 3) == {"id": t["id"], "name": "Office", "color": 3}
    assert svc.s.update_tag(svc.me, t["id"], "Office")["color"] == 3          # no colour given: kept


def test_rename_refuses_empty_taken_and_bad_colour(svc):
    work, home = svc.s.create_tag(svc.me, "Work"), svc.s.create_tag(svc.me, "Home")
    for name, color, words in (("   ", None, "required"), ("Home", None, "already have a tag"), ("Work", 8, "0 to 7")):
        with pytest.raises(HTTPException) as e:
            svc.s.update_tag(svc.me, work["id"], name, color)
        assert e.value.status_code == 400 and words in e.value.detail
    assert names(svc.me) == ["Home", "Work"] and home


def test_someone_elses_tag_is_not_found(svc):
    mine = svc.s.create_tag(svc.me, "Work")
    svc.s.create_tag(svc.you, "Home")                 # another person may use any name
    with pytest.raises(HTTPException) as e:
        svc.s.update_tag(svc.you, mine["id"], "Mine now")
    assert e.value.status_code == 404 and names(svc.me) == ["Work"]


def test_create_refuses_bad_colour(svc):
    with pytest.raises(HTTPException):
        svc.s.create_tag(svc.me, "Work", 99)


def test_removing_an_unknown_name_creates_nothing(svc):
    assert svc.s._tag_id(svc.me, "Nope", create=False) is None
    assert names(svc.me) == []
    tid = svc.s._tag_id(svc.me, "Work")               # adding by name still creates it
    assert svc.s._tag_id(svc.me, "Work", create=False) == tid and names(svc.me) == ["Work"]
