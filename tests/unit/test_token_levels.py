"""API token levels and lifetimes: the migration keeps what old tokens could do, new tokens
get a level and an end date, expired tokens are refused, the administrator's limit lowers
every token, and only the web app makes, renews or revokes tokens."""
import os
import sqlite3
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("APP_SECRET", "x" * 40)

from fukumail import db, security, service, tokens  # noqa: E402
from fukumail.config import DEFAULTS, config, deep_merge  # noqa: E402

ME = SimpleNamespace(id=1, via="cookie")
OTHER = SimpleNamespace(id=2, via="cookie")


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, {}))
    db.init()
    db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
    db.run("INSERT INTO users(id, email, created_at) VALUES(2, 'you@example.com', 0)")
    yield monkeypatch
    db._local.conn.close()
    db._local.conn = None


def sign_in(token):
    return security.bearer_user(SimpleNamespace(headers={"authorization": f"Bearer {token}"}))


def status(fn):
    with pytest.raises(HTTPException) as e:
        fn()
    return e.value.status_code, e.value.detail


def test_migration_keeps_what_old_tokens_could_do():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.execute("CREATE TABLE api_tokens (id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, token_hash TEXT, "
              "prefix TEXT, created_at INTEGER, last_used INTEGER)")
    c.executescript(db.MIGRATIONS[3])
    c.execute("INSERT INTO api_tokens(user_id, name, token_hash, prefix, can_send) VALUES (1, 'agent', 'a', 'p', 0)")
    c.execute("INSERT INTO api_tokens(user_id, name, token_hash, prefix, can_send) VALUES (1, 'sender', 'b', 'p', 1)")
    c.executescript(db.MIGRATIONS[4])
    rows = {r["name"]: r for r in c.execute("SELECT * FROM api_tokens")}
    assert rows["agent"]["access"] == "change" and rows["sender"]["access"] == "send"
    for r in rows.values():
        assert r["migrated"] == 1 and abs(r["expires_at"] - (time.time() + 90 * 86400)) < 60


def test_new_token_has_a_level_and_an_end(fresh):
    made = service.new_api_token(ME, "Widget", "counts", 30)
    user = sign_in(made["token"])
    assert user.access == "counts" and user.can_send is False and user.via == "token"
    listed = service.api_tokens(ME)["tokens"][0]
    assert listed["access"] == "counts" and listed["label"] == "Counts only" and not listed["migrated"]
    assert abs(listed["expires_at"] - (time.time() + 30 * 86400)) < 60
    assert sign_in(service.new_api_token(ME, "Mailer", "send", 90)["token"]).can_send is True


@pytest.mark.parametrize("level, days, code, words", [
    ("admin", 30, 400, "counts, read, change or send"),
    ("read", 0, 400, "1 to 90 days"),
    ("read", 91, 400, "1 to 90 days"),
    ("read", "soon", 400, "how many days"),
])
def test_bad_levels_and_lifetimes_are_refused(fresh, level, days, code, words):
    got = status(lambda: service.new_api_token(ME, "x", level, days))
    assert got[0] == code and words in got[1]


def test_expired_tokens_are_refused(fresh):
    token = service.new_api_token(ME, "Old", "read", 1)["token"]
    db.run("UPDATE api_tokens SET expires_at=?", (int(time.time()) - 1,))
    assert status(lambda: sign_in(token)) == (401, "This token expired. Renew it or make a new one in Settings → API & agents.")
    assert service.api_tokens(ME)["tokens"][0]["expired"] is True


def test_renew_gives_more_days_and_clears_the_upgrade_note(fresh):
    service.new_api_token(ME, "Old", "read", 1)
    tid = db.one("SELECT id FROM api_tokens")["id"]
    db.run("UPDATE api_tokens SET expires_at=1, migrated=1")
    service.renew_api_token(ME, tid, 60)
    row = db.one("SELECT * FROM api_tokens")
    assert abs(row["expires_at"] - (time.time() + 60 * 86400)) < 60 and row["migrated"] == 0
    assert status(lambda: service.renew_api_token(OTHER, tid, 60))[0] == 404     # not yours
    assert status(lambda: service.renew_api_token(ME, tid, 120))[0] == 400


def test_the_administrators_limit_lowers_every_token(fresh):
    token = service.new_api_token(ME, "Mailer", "send", 30)["token"]
    fresh.setattr(config, "data", deep_merge(DEFAULTS, {"api": {"tokens": "counts"}}))
    user = sign_in(token)
    assert user.access == "counts" and user.can_send is False
    assert status(lambda: service.new_api_token(ME, "x", "read", 30)) == (400, "Your administrator allows only “Counts only” tokens")
    assert service.new_api_token(ME, "Widget", "counts", 30)["access"] == "counts"
    for off in ({"api": {"tokens": "off"}}, {"api": {"enabled": False}}):
        fresh.setattr(config, "data", deep_merge(DEFAULTS, off))
        assert status(lambda: sign_in(token))[0] == 403
        assert status(lambda: service.new_api_token(ME, "x", "counts", 30))[0] == 403


def test_rows_from_before_levels_still_mean_send():
    assert tokens.level_of({"access": "change", "can_send": 1}) == "send"
    assert tokens.level_of({"access": "read", "can_send": 0}) == "read"


def test_only_the_web_app_manages_tokens(fresh, monkeypatch):
    token_user = SimpleNamespace(id=1, via="token", access="send")
    monkeypatch.setattr(security, "current_user", lambda request: token_user)
    code, words = status(lambda: security.browser_user(None))
    assert code == 403 and "web app" in words
    monkeypatch.setattr(security, "current_user", lambda request: ME)
    assert security.browser_user(None) is ME


def request(method, path, token=None, cookie=None):
    from starlette.requests import Request
    headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
    if cookie:
        headers += [(b"cookie", f"{security.SESSION_COOKIE}={cookie}".encode()), (b"x-fukumail", b"1")]
    return Request({"type": "http", "method": method, "path": path, "headers": headers, "query_string": b""})


@pytest.mark.parametrize("level, method, path, ok", [
    ("counts", "GET", "/api/unread", True),
    ("counts", "GET", "/api/folders", False),
    ("counts", "POST", "/api/unread", False),
    ("counts", "GET", "/api/plugins/screener/state", False),
    ("read", "GET", "/api/folders", True),
    ("read", "GET", "/api/plugins/screener/state", True),
    ("read", "POST", "/api/messages/flags", False),
    ("read", "DELETE", "/api/tags/x", False),
    ("read", "POST", "/api/plugins/screener/decide", False),
    ("change", "POST", "/api/messages/move", True),
    ("change", "DELETE", "/api/tags/x", True),
    ("send", "POST", "/api/send", True),
])
def test_each_level_reaches_only_its_requests(fresh, level, method, path, ok):
    token = service.new_api_token(ME, "t", level, 30)["token"]
    if ok:
        assert security.current_user(request(method, path, token)).access == level
    else:
        assert status(lambda: security.current_user(request(method, path, token)))[0] == 403


def test_browser_sessions_are_not_limited(fresh):
    cookie = security.create_session(1, "user", 1)
    user = security.current_user(request("POST", "/api/messages/move", cookie=cookie))
    assert user.via == "cookie" and user.access is None


def test_counts_tokens_cant_use_agents(fresh, monkeypatch):
    import asyncio
    import json

    from fukumail import mcp
    token = service.new_api_token(ME, "Widget", "counts", 30)["token"]
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}
    from starlette.requests import Request
    req = Request({"type": "http", "method": "POST", "path": "/mcp", "query_string": b"",
                   "headers": [(b"authorization", f"Bearer {token}".encode()), (b"content-type", b"application/json")]}, receive)
    reply = asyncio.run(mcp.mcp_post(req))
    assert reply.status_code == 403 and b"unread counts only" in reply.body


SETTINGS_ROUTES = {         # settings: only the web app changes them, at every token level
    "core": [("PUT", "/me/prefs"), ("PUT", "/accounts/{account_id}/password"), ("POST", "/me/sessions/sign-out-others"),
             ("POST", "/tokens"), ("POST", "/tokens/{token_id}/renew"), ("DELETE", "/tokens/{token_id}"),
             ("PUT", "/accounts/{account_id}/smtp/0"), ("POST", "/accounts/{account_id}/smtp"),
             ("PUT", "/accounts/{account_id}/smtp/{server_id}"), ("DELETE", "/accounts/{account_id}/smtp/{server_id}"),
             ("PUT", "/accounts/{account_id}/smtp-default")],
    "screener": [("put", "/me")], "triage": [("put", "/me")], "tracker-stats": [("put", "/scope")],
    "push": [("post", "/subscribe"), ("post", "/unsubscribe"), ("post", "/test")],
    "remote-images": [("post", "/rules"), ("delete", "/rules")],
    "dav": [("post", "/accounts"), ("put", "/accounts/{acc_id}"), ("delete", "/accounts/{acc_id}"), ("put", "/collections")],
}


def test_settings_routes_are_browser_only():
    from fukumail import api
    for method, path in SETTINGS_ROUTES["core"]:
        route = next(r for r in api.router.routes if r.path == "/api" + path and method in r.methods)
        calls = [d.call for d in route.dependant.dependencies]
        assert security.browser_user in calls, (method, path)


@pytest.mark.parametrize("plugin", [p for p in SETTINGS_ROUTES if p != "core"])
def test_plugin_settings_routes_are_browser_only(plugin):
    import re
    src = open(os.path.join(os.environ.get("FUKUMAIL_APP", "app"), "plugins", plugin, "plugin.py")).read()
    for method, path in SETTINGS_ROUTES[plugin]:
        m = re.search(rf'@(?:api\.router|r)\.{method}\("{re.escape(path)}"\)\s*\n\s*def [^\n]*', src)
        assert m and "Depends(browser_user)" in m.group(0), (plugin, method, path)


def test_get_routes_only_read():
    """Read tokens may call every GET route, so none may change anything. A rough scan for
    writes in the route bodies; helpers they call are covered by their own tests.

    Mechanising this further (following helpers, or a runtime write guard) was tried and
    rejected: GET routes legitimately rebuild caches (the header cache upserts on
    GET /api/messages; dav syncs accounts and contacts on GET; junk-stats prunes old
    records), so a guard that refuses writes on GET would enforce a rule the project
    does not want. The rule that matters - a GET changes no user-visible state and sends
    no mail - stays a review convention, with the junk-stats scanner start (fixed in
    b091593) as the instance that taught it."""
    import ast
    import glob
    import re
    write = re.compile(r"\.set\(|db\.run\(|service\.(move|set_flags|delete|archive|junk|send_message)\(|INSERT |UPDATE |DELETE FROM")
    app = os.environ.get("FUKUMAIL_APP", "app")
    files = [os.path.join(app, "fukumail", "api.py")] + sorted(glob.glob(os.path.join(app, "plugins", "*", "plugin.py")))
    found = []
    for f in files:
        src = open(f).read()
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in node.decorator_list:
                    t = ast.unparse(d)
                    if re.match(r"(api\.router|router|r)\.get\(", t) and write.search(ast.get_source_segment(src, node)):
                        found.append(f"{f}:{node.lineno} {node.name}")
    assert not found, found


def test_agents_see_and_call_only_the_tools_of_their_level(fresh, monkeypatch):
    from fukumail import mcp
    from fukumail.plugins import plugins
    monkeypatch.setattr(plugins, "mcp_tools", {
        "peek": {"plugin": "p", "fn": lambda u, a: {"ok": 1}, "description": "", "inputSchema": {}, "access": "read"},
        "poke": {"plugin": "p", "fn": lambda u, a: {"ok": 1}, "description": "", "inputSchema": {}},     # unmarked
        "set_vacation_reply": {"plugin": "p", "fn": lambda u, a: {"ok": 1}, "description": "", "inputSchema": {}}})
    monkeypatch.setattr(plugins, "is_enabled", lambda pid: True)
    names = lambda level: {t["name"] for t in mcp._tool_list(SimpleNamespace(via="token", access=level))}  # noqa: E731
    read = names("read")
    assert {"list_messages", "read_message", "search_messages", "peek"} <= read
    assert not read & {"set_flags", "move_messages", "create_draft", "poke", "set_vacation_reply", "send_message"}
    assert {"set_flags", "create_draft", "poke"} <= names("change") and "set_vacation_reply" not in names("change")
    assert "set_vacation_reply" in names("send")
    reader = SimpleNamespace(via="token", access="read", id=1, prefs={})
    got = status(lambda: mcp._call_tool(reader, "poke", {}))
    assert got[0] == 403 and "Read and change" in got[1]
    assert mcp._call_tool(reader, "peek", {}) == {"ok": 1}
    got = status(lambda: mcp._call_tool(SimpleNamespace(via="token", access="change"), "set_vacation_reply", {}))
    assert "may not send mail" in got[1]
    with pytest.raises(mcp.UnknownTool):
        mcp._call_tool(reader, "nope", {})


def test_plugin_tools_need_a_known_level():
    from fukumail.plugins import PluginAPI, PluginManager
    api = PluginAPI(PluginManager(), {"id": "x"})
    with pytest.raises(ValueError):
        api.mcp_tool("t", "d", access="admin")
