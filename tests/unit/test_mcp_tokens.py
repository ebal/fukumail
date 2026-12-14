"""/mcp signs agents in with personal API tokens, so turning API tokens off
(api.enabled: false, Admin → "Allow API tokens") turns them off for MCP too."""
import asyncio
import json

import pytest
from starlette.requests import Request

from fukumail import mcp
from fukumail.config import DEFAULTS, config, deep_merge


def post(monkeypatch, settings, user=None):
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, settings))
    looked_up = []

    def bearer_user(request):
        looked_up.append(True)
        return user
    monkeypatch.setattr(mcp, "bearer_user", bearer_user)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}
    req = Request({"type": "http", "method": "POST", "path": "/mcp",
                   "headers": [(b"authorization", b"Bearer fukumail_x"), (b"content-type", b"application/json")]}, receive)
    return asyncio.run(mcp.mcp_post(req)), looked_up


def test_tokens_off_means_off_for_mcp_too(monkeypatch):
    resp, looked_up = post(monkeypatch, {"api": {"enabled": False}})
    assert resp.status_code == 403 and b"turned off" in resp.body
    assert looked_up == []                   # the token isn't even checked


def test_mcp_off_wins(monkeypatch):
    resp, _ = post(monkeypatch, {"api": {"enabled": False}, "mcp": {"enabled": False}})
    assert resp.status_code == 404


@pytest.mark.parametrize("user, status", [(None, 401), (object(), 200)])
def test_tokens_on_works_as_before(monkeypatch, user, status):
    monkeypatch.setattr(mcp, "_handle", lambda u, m: {"jsonrpc": "2.0", "id": m["id"], "result": {}})
    resp, looked_up = post(monkeypatch, {}, user)
    assert resp.status_code == status and looked_up == [True]
