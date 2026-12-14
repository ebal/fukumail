"""The activity log: MCP tool calls and API changes made with a token, without message text,
kept 90 days, shown only to the browser."""
import json
import os

import pytest

os.environ.setdefault("APP_SECRET", "unit-test-secret-" + "z" * 40)

from fukumail import db, mcp, service  # noqa: E402
from fukumail.config import DEFAULTS, config, deep_merge  # noqa: E402
from fukumail.security import User  # noqa: E402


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
    """main.py's middleware hands every request made with a token to record_token_change
    (importing main here would start the whole app, so the test calls it directly)."""
    service.record_token_change(agent(), "POST", "/api/flags", "account=1", 200)
    service.record_token_change(agent(), "DELETE", "/api/flags", "", 403)
    service.record_token_change(agent(), "GET", "/api/messages", "", 200)        # reads aren't logged
    service.record_token_change(agent(), "POST", "/mcp", "", 200)               # MCP logs its own calls
    rows = service.agent_activity(agent())["items"]
    assert sorted((r["action"], r["ok"], r["detail"]) for r in rows) == [
        ("DELETE /api/flags", False, "403"), ("POST /api/flags", True, "200")]
    assert [r["target"] for r in rows if r["action"] == "POST /api/flags"] == ["account=1"]


def test_bearer_user_notes_its_token_for_the_middleware(fresh):
    from types import SimpleNamespace

    from fukumail import security
    db.run("""INSERT INTO api_tokens(id, user_id, name, token_hash, prefix, created_at, access)
              VALUES(5, 1, 'Claude', ?, 'x', 0, 'read')""", (security.token_hash("fukumail_t"),))
    request = SimpleNamespace(headers={"authorization": "Bearer fukumail_t"}, state=SimpleNamespace())
    user = security.bearer_user(request)
    assert request.state.token_user is user and (user.token_id, user.token_name) == (5, "Claude")
