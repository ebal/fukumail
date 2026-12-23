"""MCP requests of the wrong shape get a JSON-RPC error, never a server error."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import Request

from fukumail import mcp


@pytest.fixture(autouse=True)
def signed_in(monkeypatch):
    monkeypatch.setattr(mcp.config, "get", lambda key, default=None: default)
    monkeypatch.setattr(mcp, "bearer_user", lambda request: SimpleNamespace(id=1, access="send"))
    monkeypatch.setattr(mcp.service, "record_activity", lambda *a: None)


def post(body):
    async def receive():
        return {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}
    res = asyncio.run(mcp.mcp_post(Request({"type": "http", "method": "POST", "path": "/mcp", "headers": []}, receive)))
    return res.status_code, json.loads(res.body) if res.body else None


@pytest.mark.parametrize("body", ["ping", 5, None, True, []])
def test_not_a_request(body):
    status, reply = post(body)
    assert status == 400 and reply["error"]["code"] == -32600 and reply["id"] is None


def test_one_bad_item_does_not_spoil_a_batch():
    status, replies = post([5, {"jsonrpc": "2.0", "id": 2, "method": "ping"}, {"method": "notifications/initialized"}])
    assert status == 200 and [r["id"] for r in replies] == [None, 2]
    assert replies[0]["error"]["code"] == -32600 and replies[1]["result"] == {}


@pytest.mark.parametrize("params", ["x", ["x"], {"name": ["list_accounts"]}, {"name": "list_accounts", "arguments": "x"}, {}])
def test_wrong_params(params):
    status, reply = post({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params})
    assert status == 200 and reply["error"]["code"] == -32602 and reply["id"] == 1
