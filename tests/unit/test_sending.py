"""From identities: building the message and the admin policy."""
from types import SimpleNamespace

import pytest

from fukumail.mail import smtp

ACC = SimpleNamespace(id=1, email="me@example.com", display_name="Me")


def test_build_uses_identity():
    msg = smtp.build(ACC, {"name": "Desk", "email": "hello@example.com", "reply_to": "desk@example.com"},
                     {"to": ["ada@example.org"], "subject": "Hi", "text": "x"})
    assert msg["From"] == "Desk <hello@example.com>"
    assert msg["Reply-To"] == "desk@example.com"
    assert msg["Message-ID"].endswith("@example.com>")


def test_build_accepts_plain_name():
    msg = smtp.build(ACC, "Me", {"to": ["a@b.example"], "subject": "", "text": ""})
    assert msg["From"] == "Me <me@example.com>"


@pytest.mark.parametrize(("to", "name", "email"), [
    ('"Doe, John" <john@example.org>', "Doe, John", "john@example.org"),
    ("Doe, John <john@example.org>", "Doe, John", "john@example.org"),
    (smtp.recipient("evil@attacker.example, Bob", "bob@example.org"), "evil@attacker.example, Bob", "bob@example.org"),
    (smtp.recipient('Al "Ace" \\ Müller, Jr', "al@example.org"), 'Al "Ace" \\ Müller, Jr', "al@example.org"),
    (smtp.recipient("", "ada@example.org"), "", "ada@example.org"),
])
def test_a_comma_in_a_name_is_one_recipient(to, name, email):
    msg = smtp.build(ACC, "Me", {"to": [to], "subject": "", "text": ""})
    assert [(a.display_name, a.addr_spec) for a in msg["To"].addresses] == [(name, email)]


def test_several_addresses_in_one_text_stay_several():
    msg = smtp.build(ACC, "Me", {"to": ["a@example.org, Bo <bo@example.org>"], "subject": "", "text": ""})
    assert [a.addr_spec for a in msg["To"].addresses] == ["a@example.org", "bo@example.org"]


def test_an_agents_reply_goes_to_the_sender_only(monkeypatch):
    from fukumail import mcp
    orig = {"msgid": "<1@x>", "references": "", "subject": "Hi", "reply_to": [],
            "from": {"name": "evil@attacker.example, Bob", "email": "bob@example.org"}}
    monkeypatch.setattr(mcp.service, "get_message", lambda *a: orig)
    payload = mcp._compose_payload(None, {"account": 1, "reply_to": {"account": 1, "folder": "INBOX", "uid": 1}})
    msg = smtp.build(ACC, "Me", payload)
    assert [a.addr_spec for a in msg["To"].addresses] == ["bob@example.org"]


@pytest.fixture
def service(monkeypatch):
    from fukumail import service as svc
    policy = {"enabled": True, "allowed_domains": ["example.com"]}
    monkeypatch.setattr(svc.config, "get", lambda key, default=None: policy if key == "mail.identities" else default)
    return svc, policy


def _user(*identities):
    return SimpleNamespace(id=1, email="me@example.com", display_name="Me", prefs={"identities": list(identities)})


def test_identity_default_and_policy(service):
    svc, policy = service
    from fastapi import HTTPException
    user = _user({"id": "a", "email": "hello@example.com", "name": "Desk", "default": True},
                 {"id": "b", "email": "boss@evil.example"})
    assert svc.identity(user, ACC)["email"] == "hello@example.com"
    with pytest.raises(HTTPException) as e:
        svc.identity(user, ACC, "b")
    assert e.value.status_code == 403
    with pytest.raises(HTTPException):
        svc.identity(user, ACC, "missing")
    policy["enabled"] = False
    with pytest.raises(HTTPException):
        svc.identity(user, ACC, "a")
    assert svc.identity(user, ACC, "me@example.com")["email"] == "me@example.com"  # own address is always fine
