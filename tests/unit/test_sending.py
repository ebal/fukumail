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
