"""MCP: each mail tool reaches the service with the right arguments, the JSON-RPC answers
and errors agents get, and the HTTP endpoint around them."""
import asyncio
import json
import types

import pytest
from starlette.requests import Request

from fukumail import mcp
from fukumail.config import DEFAULTS, config, deep_merge
from fukumail.errors import BadInput

ME = types.SimpleNamespace(id=1, prefs={}, display_name="Me", email="me@example.com")
SERVICE = ("folders", "list_messages", "get_message", "set_flags", "move", "archive", "junk", "empty_folder",
           "create_folder", "rename_folder", "delete_folder", "list_tags", "tag_messages", "save_draft", "send")


@pytest.fixture
def svc(monkeypatch):
    """The service as a recorder: every call is kept, and answers {"called": name} unless
    the test puts an answer in `answers`."""
    calls, answers, activity = [], {"list_messages": {"total": 0, "items": []}}, []
    for name in SERVICE:
        def fn(*args, _name=name):
            calls.append((_name, args[1:]))
            answer = answers.get(_name, {"called": _name})
            if isinstance(answer, BaseException):
                raise answer
            return answer
        monkeypatch.setattr(mcp.service, name, fn)
    monkeypatch.setattr(mcp.service, "record_activity", lambda user, kind, action, target, ok, detail: activity.append((action, ok, detail)))
    monkeypatch.setattr(mcp.accounts, "for_user", lambda uid: [types.SimpleNamespace(id=4, email="me@example.com")])
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, {}))
    return types.SimpleNamespace(calls=calls, answers=answers, activity=activity)


def call(name, args=None, user=ME):
    reply = mcp._handle(user, {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})
    return reply.get("error") or reply["result"]


ONE = {"account": 4, "folder": "INBOX", "uids": [1]}


@pytest.mark.parametrize("tool, args, called", [
    ("list_messages", {"unread_only": True, "query": "from:ann", "limit": 500}, ("list_messages", (4, "INBOX", 0, 100, "from:ann is:unread"))),
    ("search_messages", {"query": "invoice"}, ("list_messages", (4, mcp.service.SEARCH_ALL, 0, 20, "invoice"))),
    ("set_flags", {**ONE, "seen": True, "flagged": False}, ("set_flags", (4, "INBOX", [1], ["\\Seen"], ["\\Flagged"]))),
    ("move_messages", {**ONE, "dest": "Archive"}, ("move", (4, "INBOX", [1], "Archive"))),
    ("archive_messages", ONE, ("archive", (4, "INBOX", [1]))),
    ("junk_messages", {**ONE, "junk": False}, ("junk", (4, "INBOX", [1], False))),
    ("empty_folder", {"account": 4, "folder": "Trash", "confirm": True}, ("empty_folder", (4, "Trash"))),
    ("create_folder", {"account": 4, "name": "Bills", "parent": "INBOX"}, ("create_folder", (4, "Bills", "INBOX"))),
    ("rename_folder", {"account": 4, "folder": "Bills", "name": "Paid"}, ("rename_folder", (4, "Bills", "Paid"))),
    ("delete_folder", {"account": 4, "folder": "Paid", "confirm": True}, ("delete_folder", (4, "Paid"))),
    ("list_tags", {}, ("list_tags", ())),
    ("tag_messages", {**ONE, "add": ["work"]}, ("tag_messages", (4, "INBOX", [1], ["work"], []))),
])
def test_each_tool_reaches_the_service(svc, tool, args, called):
    result = call(tool, args)
    assert svc.calls == [called] and not result.get("isError")
    assert svc.activity == [(tool, True, "")]


def test_lists_are_brief(svc):
    svc.answers["folders"] = [{"id": 4, "email": "me@example.com", "error": None, "extra": 1,
                               "folders": [{"id": "INBOX", "path": "Inbox", "role": "inbox", "unread": 2, "total": 5, "delim": "/"}]}]
    assert call("list_folders")["structuredContent"] == {"result": [
        {"account": 4, "email": "me@example.com", "error": None,
         "folders": [{"id": "INBOX", "name": "Inbox", "role": "inbox", "unread": 2, "total": 5}]}]}
    item = {"account": 4, "folder": "INBOX", "uid": 9, "date": 1, "from": {"email": "a@x"}, "subject": "Hi", "seen": False,
            "flagged": True, "size": 1234, "msgid": "<m@x>"}
    svc.answers["list_messages"] = {"total": 1, "items": [item]}
    assert call("list_messages")["structuredContent"] == {"total": 1, "messages": [
        {"account": 4, "folder": "INBOX", "uid": 9, "date": 1, "from": {"email": "a@x"}, "subject": "Hi", "snippet": "",
         "seen": False, "flagged": True, "tags": []}]}


def test_read_message_is_cut_and_marked(svc):
    svc.answers["get_message"] = {"text": "x" * 30, "subject": "Hi", "account": 4, "private": "left out",
                                  "attachments": [{"filename": "a.pdf", "content_type": "application/pdf", "size": 9, "inline": False},
                                                  {"filename": "logo.png", "content_type": "image/png", "size": 3, "inline": True}]}
    out = call("read_message", {"account": 4, "folder": "INBOX", "uid": 9, "max_chars": 10})["structuredContent"]
    assert out["body"] == "x" * 10 + "\n\n[... truncated, 30 characters in total]" and out["note"] == mcp.UNTRUSTED
    assert out["attachments"] == [{"filename": "a.pdf", "content_type": "application/pdf", "size": 9}] and "private" not in out


@pytest.mark.parametrize("tool, args", [("empty_folder", {"account": 4, "folder": "Trash"}),
                                        ("delete_folder", {"account": 4, "folder": "Bills", "confirm": False})])
def test_destructive_tools_ask_first(svc, tool, args):
    result = call(tool, args)
    assert result["isError"] and "Ask the user" in result["content"][0]["text"] and svc.calls == []
    assert svc.activity[0][:2] == (tool, False) and "Ask the user" in svc.activity[0][2]


def test_identities(svc, monkeypatch):
    monkeypatch.setattr(mcp.service, "_display_name", lambda user: "Me")
    assert call("list_identities")["structuredContent"] == {"result": [
        {"id": "", "name": "Me", "email": "me@example.com", "reply_to": None, "default": True}]}
    mine = types.SimpleNamespace(id=1, prefs={"identities": [{"id": "w", "name": "Work", "email": "me@work.example", "smtp": 3}]})
    assert call("list_identities", user=mine)["structuredContent"]["result"] == [
        {"id": "w", "name": "Work", "email": "me@work.example", "reply_to": None, "default": None}]


def test_a_reply_draft_takes_the_thread_from_the_original(svc):
    svc.answers["get_message"] = {"msgid": "<o@x>", "references": "<r@x> <o@x>", "subject": "Lunch",
                                  "from": {"name": "Ann", "email": "ann@x"}, "reply_to": None}
    call("create_draft", {"body": "Yes", "reply_to": {"account": 4, "folder": "INBOX", "uid": 3}})
    payload = svc.calls[-1][1][0]
    assert (payload["to"], payload["subject"], payload["in_reply_to"], payload["references"]) == (
        ['"Ann" <ann@x>'], "Re: Lunch", "<o@x>", "<r@x> <o@x>")
    assert (payload["account"], payload["text"], payload["html"], payload["reply_of"]["uid"]) == (4, "Yes", None, 3)
    svc.answers["get_message"] = {**svc.answers["get_message"], "subject": "RE: Lunch",
                                  "reply_to": [{"name": "List", "email": "list@x"}]}
    call("create_draft", {"to": ["bob@x"], "reply_to": {"account": 4, "folder": "INBOX", "uid": 3}})
    payload = svc.calls[-1][1][0]
    assert (payload["to"], payload["subject"]) == (["bob@x"], "RE: Lunch")
    call("create_draft", {"reply_to": {"account": 4, "folder": "INBOX", "uid": 3}})
    assert svc.calls[-1][1][0]["to"] == ['"List" <list@x>']


def test_sending_needs_the_administrator(svc, monkeypatch):
    result = call("send_message", {"to": ["a@x"], "body": "hi"})
    assert result["isError"] and "mcp.allow_send" in result["content"][0]["text"] and svc.calls == []
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, {"mcp": {"allow_send": True}}))
    assert call("send_message", {"to": ["a@x"], "body": "hi"})["structuredContent"] == {"called": "send"}


def test_errors_agents_get(svc, monkeypatch, caplog):
    monkeypatch.setattr(mcp.accounts, "for_user", lambda uid: [])
    assert call("list_messages")["content"][0]["text"] == "No mail account"
    assert call("read_message", {"account": 4})["content"][0]["text"] == "Missing argument: 'folder'"
    svc.answers["move"] = BadInput("That folder name is too long")
    assert call("move_messages", {**ONE, "dest": "x"})["content"][0]["text"] == "That folder name is too long"
    svc.answers["archive"] = RuntimeError("boom")
    assert call("archive_messages", ONE)["content"][0]["text"] == "RuntimeError: boom" and "MCP tool archive_messages failed" in caplog.text
    unknown = call("no_such_tool")
    assert unknown == {"code": -32602, "message": "Unknown tool: no_such_tool"}
    assert svc.activity[-1] == ("no_such_tool", False, "Unknown tool: no_such_tool")


def test_the_protocol(svc):
    assert mcp._handle(ME, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    init = mcp._handle(ME, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}})["result"]
    assert init["protocolVersion"] == "2025-03-26" and init["instructions"] == mcp.INSTRUCTIONS
    init = mcp._handle(ME, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})["result"]
    assert init["protocolVersion"] == mcp.SUPPORTED_VERSIONS[0]
    assert mcp._handle(ME, {"jsonrpc": "2.0", "id": 2, "method": "ping"}) == {"jsonrpc": "2.0", "id": 2, "result": {}}
    assert mcp._handle(ME, {"jsonrpc": "2.0", "id": 3, "method": "prompts/list"})["result"] == {"prompts": []}
    names = [t["name"] for t in mcp._handle(ME, {"jsonrpc": "2.0", "id": 5, "method": "tools/list"})["result"]["tools"]]
    assert "read_message" in names and "send_message" not in names            # sending is off by default
    assert mcp._handle(ME, {"jsonrpc": "2.0", "id": 4, "method": "nope"})["error"]["code"] == -32601


def post(monkeypatch, body, user=ME):
    monkeypatch.setattr(mcp, "bearer_user", lambda request: user)

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}
    req = Request({"type": "http", "method": "POST", "path": "/mcp", "headers": [(b"content-type", b"application/json")]}, receive)
    return asyncio.run(mcp.mcp_post(req))


def test_the_http_endpoint(svc, monkeypatch):
    assert post(monkeypatch, b"{not json").status_code == 400
    batch = json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"}, {"jsonrpc": "2.0", "method": "notifications/initialized"}]).encode()
    assert json.loads(post(monkeypatch, batch).body) == [{"jsonrpc": "2.0", "id": 1, "result": {}}]
    assert post(monkeypatch, json.dumps([{"jsonrpc": "2.0", "method": "x"}]).encode()).status_code == 202
    assert post(monkeypatch, json.dumps({"jsonrpc": "2.0", "method": "x"}).encode()).status_code == 202
    counts = types.SimpleNamespace(id=1, via="token", access="counts")
    resp = post(monkeypatch, json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode(), counts)
    assert resp.status_code == 403 and b"unread counts only" in resp.body
    assert (mcp.mcp_get().status_code, mcp.mcp_delete().headers["allow"]) == (405, "POST")
