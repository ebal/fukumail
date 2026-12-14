"""The activity log: MCP tool calls and API changes made with a token, without message text,
kept 90 days, shown only to the browser."""
import asyncio
import json

import pytest
from starlette.requests import Request
from starlette.responses import Response

from fukumail import db, mcp, service
from fukumail.config import DEFAULTS, config, deep_merge
from fukumail.security import User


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


def agent():
    return User(1, "me@example.com", "", via="token", access="change", can_send=False, token_id=5, token_name="Claude")


def call(user, name, args):
    return mcp._handle(user, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})


def test_tool_calls_are_logged_without_message_text(fresh, monkeypatch):
    monkeypatch.setitem(mcp.TOOLS, "create_draft", (lambda user, a: {"ok": True}, "", {}))
    call(agent(), "create_draft", {"to": ["a@example.com"], "subject": "Hi", "body": "secret text", "html": "<b>x</b>"})
    items = service.agent_activity(agent())["items"]
    assert len(items) == 1
    row = items[0]
    assert (row["kind"], row["action"], row["token_name"], row["ok"]) == ("mcp", "create_draft", "Claude", True)
    assert json.loads(row["target"]) == {"to": ["a@example.com"], "subject": "Hi"}
    assert "secret" not in row["target"] and "<b>" not in row["target"]


def test_refusals_are_logged_with_the_reason(fresh):
    call(agent(), "send_message", {"to": ["evil@example.com"], "body": "invoices"})
    call(agent(), "no_such_tool", {})
    rows = service.agent_activity(agent())["items"]
    assert [r["ok"] for r in rows] == [False, False]
    assert {r["action"] for r in rows} == {"send_message", "no_such_tool"}
    assert all(r["detail"] for r in rows)


def test_the_browser_is_not_logged(fresh):
    service.record_activity(User(1, "me@example.com", ""), "api", "POST /api/x")
    assert service.agent_activity(agent())["items"] == []


def test_old_lines_are_cleaned_up(fresh, monkeypatch):
    db.run("INSERT INTO agent_activity(user_id, at, kind, action, ok) VALUES(1, 1000, 'mcp', 'old', 1)")
    monkeypatch.setitem(service._pruned, "at", 0)
    service.record_activity(agent(), "mcp", "new")
    assert [r["action"] for r in service.agent_activity(agent())["items"]] == ["new"]


def test_a_removed_person_takes_their_log_along(fresh):
    service.record_activity(agent(), "mcp", "list_folders")
    db.run("DELETE FROM users WHERE id=1")
    assert db.one("SELECT COUNT(*) n FROM agent_activity")["n"] == 0


def test_api_changes_made_with_a_token_are_logged(fresh):
    from fukumail import main

    def request(method, user):
        req = Request({"type": "http", "method": method, "path": "/api/flags", "query_string": b"account=1",
                       "scheme": "http", "server": ("x", 80), "root_path": "", "headers": []})

        async def call_next(r):
            if user:
                r.scope["state"]["token_user"] = user        # as bearer_user does
            return Response("{}", status_code=403 if method == "DELETE" else 200)
        return asyncio.run(main.security_headers(req, call_next))

    request("POST", agent())
    request("DELETE", agent())
    request("GET", agent())          # reads over the API aren't logged
    request("POST", None)            # nor the browser
    rows = service.agent_activity(agent())["items"]
    assert sorted((r["action"], r["ok"], r["detail"]) for r in rows) == [
        ("DELETE /api/flags", False, "403"), ("POST /api/flags", True, "200")]
    assert rows[0]["target"] == "account=1"
