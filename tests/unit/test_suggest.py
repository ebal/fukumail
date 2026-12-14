"""Address suggestions: address books first, then the people you wrote to (weighted) and
the people who wrote to you; never yourself."""
import json
import types

import pytest

from fukumail import db, service

ME = "me@example.com"


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    monkeypatch.setattr(service.accounts, "for_user", lambda uid: [types.SimpleNamespace(id=1, email=ME)])
    monkeypatch.setattr(service.plugins, "call", lambda *a, **k: [])
    yield
    db._local.conn.close()
    db._local.conn = None


n = iter(range(1, 10000))


def mail(frm, to=(), name=""):
    uid = next(n)
    db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date, flags, size)
              VALUES (1, 'INBOX', ?, ?, 's', ?, ?, ?, ?, '', 0)""",
           (uid, f"<{uid}@x>", name, frm, json.dumps([{"name": t[0], "email": t[1]} for t in to]), uid))


def user(identities=()):
    return types.SimpleNamespace(id=1, prefs={"identities": [{"email": e} for e in identities]})


def test_people_you_wrote_to_come_first(fresh):
    for _ in range(4):
        mail("anna@shop.example", name="Anna Shop")                   # wrote to me 4 times
    mail(ME, [("Anna Berg", "anna@berg.example")])                    # I wrote to her twice: 2 x 3 = 6
    mail(ME.upper(), [("", "anna@berg.example"), ("Me", ME)])         # (also to myself)
    got = service.suggest_contacts(user(), "anna")
    assert [c["email"] for c in got] == ["anna@berg.example", "anna@shop.example"]
    assert got[0]["name"] == "Anna Berg"


def test_matches_names_and_never_suggests_yourself(fresh):
    mail("other@me.example", [("Bob Stone", "bob@stone.example")])  # sent from an identity
    mail(ME, [("Me", "me@example.com")])
    got = service.suggest_contacts(user(["other@me.example"]), "stone")
    assert got == [{"name": "Bob Stone", "email": "bob@stone.example"}]
    assert service.suggest_contacts(user(), "me@") == []
    mail("someone@else.example", [("Carol", "carol@x.example")])    # mail to me, not from me: not "sent"
    assert service.suggest_contacts(user(), "carol") == []


def test_address_book_first_and_limit(fresh, monkeypatch):
    monkeypatch.setattr(service.plugins, "call", lambda *a, **k: [("dav", [{"name": "Dana", "email": "dana@book.example"}])])
    for i in range(10):
        mail(ME, [("", f"dan{i}@x.example")])
    got = service.suggest_contacts(user(), "dan", limit=5)
    assert got[0]["email"] == "dana@book.example" and len(got) == 5
