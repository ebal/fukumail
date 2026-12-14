"""An API token sends mail only when it was created to: not directly, not scheduled, not
held for Undo send, and not through filters (which can forward) or the vacation reply.
A browser session, and FukuMail sending later on someone's behalf, always may."""
import asyncio
import logging
import os
from types import SimpleNamespace

import pytest
from conftest import load_plugin
from fastapi import APIRouter, HTTPException

os.environ.setdefault("APP_SECRET", "x" * 40)

from fukumail import db, mcp, security, service  # noqa: E402

later = load_plugin("later")
undo = load_plugin("undo-send")
sieve = load_plugin("sieve")

NO_SEND = SimpleNamespace(id=1, prefs={}, via="token", can_send=False)
MAY_SEND = SimpleNamespace(id=1, prefs={}, via="token", can_send=True)
BROWSER = SimpleNamespace(id=1, prefs={}, via="cookie")          # no can_send attribute: allowed


class FakeApi:
    def __init__(self):
        self.settings, self.enabled, self.log = {}, True, logging.getLogger("test")
        self.router, self.tools, self.exports = APIRouter(), {}, {}

    def export(self, **functions):
        self.exports.update(functions)

    def hook(self, name):
        return lambda fn: fn

    def mcp_tool(self, name, description, schema=None, access="change"):
        def deco(fn):
            self.tools[name] = fn
            return fn
        return deco

    def route(self, method, path):
        return next(r.endpoint for r in self.router.routes if r.path == path and method in r.methods)


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
    yield
    db._local.conn.close()
    db._local.conn = None


def refused(fn):
    with pytest.raises(HTTPException) as e:
        fn()
    assert e.value.status_code == 403 and "Allow sending mail" in e.value.detail


def test_token_carries_its_permission(fresh):
    for name, can in (("reader", 0), ("sender", 1)):
        db.run("INSERT INTO api_tokens(user_id, name, token_hash, prefix, created_at, can_send) VALUES(1,?,?,?,0,?)",
               (name, security.token_hash(f"fukumail_{name}"), "fukumail_x", can))
    get = lambda t: security.bearer_user(SimpleNamespace(headers={"authorization": f"Bearer fukumail_{t}"}))  # noqa: E731
    assert get("reader").can_send is False and get("sender").can_send is True
    assert security.User(1, "me@example.com", "").can_send is True        # sessions and FukuMail itself


def test_tokens_made_before_can_not_send(fresh):
    """The migration adds the column with 0: existing tokens lose sending, nothing gains it."""
    db.run("INSERT INTO api_tokens(user_id, name, token_hash, prefix, created_at) VALUES(1,'old','h','fukumail_x',0)")
    assert db.one("SELECT can_send FROM api_tokens")["can_send"] == 0


def test_send_refused_before_anything_happens(monkeypatch):
    monkeypatch.setattr(service, "_backend", lambda *a: pytest.fail("reached the mail server"))
    refused(lambda: service.send(NO_SEND, {"account": 1, "to": ["a@example.org"]}))
    service.check_may_send(MAY_SEND)
    service.check_may_send(BROWSER)


def test_scheduling_and_undo_send_refused(monkeypatch):
    monkeypatch.setattr(later.service, "_backend", lambda *a: pytest.fail("reached the mail server"))
    refused(lambda: later.schedule(NO_SEND, {"account": 1, "to": ["a@example.org"]}, [], 0))
    api = FakeApi()
    undo.register(api)
    hold = api.route("POST", "/hold")
    refused(lambda: asyncio.run(hold(None, NO_SEND)))          # before the form is even read


def test_filters_and_vacation_refused(monkeypatch):
    monkeypatch.setattr(sieve, "connect", lambda acc: pytest.fail("reached the filter server"), raising=False)
    api = FakeApi()
    sieve.register(api)
    put_state = api.route("PUT", "/state")
    refused(lambda: put_state({"rules": [], "vacation": {}}, NO_SEND))
    refused(lambda: api.tools["set_vacation_reply"](NO_SEND, {"enabled": True, "body": "Away"}))
    refused(lambda: api.exports["write"](NO_SEND, {"rules": [], "vacation": {}}))     # what the screener calls


def test_agents_only_see_sending_tools_when_allowed(monkeypatch):
    monkeypatch.setattr(mcp.config, "get", lambda key, default=None: True if key == "mcp.allow_send" else default)
    monkeypatch.setattr(mcp.plugins, "mcp_tools", {"set_vacation_reply": {"plugin": "sieve", "description": "", "inputSchema": {}}})
    monkeypatch.setattr(mcp.plugins, "is_enabled", lambda pid: True)
    names = lambda user: {t["name"] for t in mcp._tool_list(user)}  # noqa: E731
    assert {"send_message", "set_vacation_reply"} <= names(MAY_SEND)
    assert not {"send_message", "set_vacation_reply"} & names(NO_SEND)
    assert "create_draft" in names(NO_SEND)
