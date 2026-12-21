"""Every route asks who is calling. Each one declares its own sign-in dependency, so a new
route that forgets it would answer anyone. Here every route of the core and of every plugin
(all switched on) is called without credentials and must answer 401, unless it is in PUBLIC
with the reason it is meant for anyone. A browser session can't change anything without the
X-FukuMail header (a cross-site form can't set it), the admin one neither.

The routes are put in an app of their own and called over ASGI: importing fukumail.main
would start every plugin's background thread (see 4e27686). main.py's own routes are pages
and static files; test_main_serves_only_pages reads them from the source instead."""
import ast
import os
import re

import pytest
from conftest import ROOT, asgi, close_every_connection
from fastapi import FastAPI

os.environ.setdefault("APP_SECRET", "x" * 40)

from fukumail import admin, api, db, mcp, plugins, security  # noqa: E402

PUBLIC = {
    ("POST", "/api/login"): "signing in",
    ("POST", "/api/logout"): "signing out needs no session that still works",
    ("GET", "/api/public-config"): "what the sign-in page shows",
    ("GET", "/api/themes"): "the sign-in page has the user's theme",
    ("POST", "/api/admin/login"): "the admin sign-in",
    ("POST", "/api/admin/logout"): "signing out of admin",
    ("GET", "/api/admin/session"): "the admin page asks whether it is signed in",
    ("GET", "/api/plugins/junk-stats/public/{token}"): "a shared report, for anyone with its link",
    ("POST", "/mcp"): "agents sign in with a bearer token, checked in the handler (test_mcp_asks_for_a_token)",
    ("GET", "/mcp"): "no event stream: 405 for everyone",
    ("DELETE", "/mcp"): "no MCP sessions to end: 405 for everyone",
}

# main.py's own routes: pages, static files and health. What the pages show comes from /api, above.
PAGES = {"/static/js/{name}", "/", "GATE_PAGE", "/app", "/login", "/admin", "/api/docs", "/sw.js",
         "/manifest.webmanifest", "/favicon.ico", "/plugins/{pid}/{path:path}", "/themes/user/{fname}", "/healthz"}


@pytest.fixture(scope="module")
def routes(tmp_path_factory):
    """(app, [(method, path)]) with the core routers and every plugin's routes, all plugins on."""
    with pytest.MonkeyPatch.context() as mp:
        close = close_every_connection(mp)
        tmp = tmp_path_factory.mktemp("sweep")
        mp.setattr(db, "DATA_DIR", str(tmp))
        mp.setattr(db, "DB_PATH", str(tmp / "fukumail.db"))
        mp.setattr(db._local, "conn", None, raising=False)
        db.init()
        db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
        manager = plugins.PluginManager()
        manager.discover()
        mp.setattr(manager, "is_enabled", lambda pid: True)
        app = FastAPI()
        for router in (api.router, admin.router, mcp.router):
            app.include_router(router)
        manager.load(app)
        assert not manager.errors
        found = [(r, "") for router in (api.router, admin.router, mcp.router) for r in router.routes]
        found += [(r, f"/api/plugins/{pid}") for pid, papi in manager.apis.items() for r in papi.router.routes]
        pairs = sorted({(m, prefix + r.path) for r, prefix in found for m in getattr(r, "methods", ()) if m != "HEAD"})
        yield app, pairs
        close()
        db._local.conn = None


def call(app, method, path, headers=()):
    """The status the app answers, with no body; path parameters filled with 1 or x."""
    url = re.sub(r"\{[^}:]+\}", "1", re.sub(r"\{[^}]+:path\}", "x", path))
    return asgi(app, method, url, headers=headers)[0]


def test_every_route_needs_a_sign_in(routes):
    app, pairs = routes
    assert len(pairs) > 150                                    # the plugins' routes are in it
    answered = {(m, p): call(app, m, p) for m, p in pairs if (m, p) not in PUBLIC}
    assert {k: v for k, v in answered.items() if v != 401} == {}


def test_the_public_list_has_no_stale_entries(routes):
    _, pairs = routes
    assert set(PUBLIC) - set(pairs) == set()


def test_a_session_cookie_alone_cannot_change_anything(routes):
    app, pairs = routes
    # Both sessions, so routes for users and admin-only ones (some plugins have them) alike
    # find one: what stops them must be the missing header.
    cookies = (b"cookie", (f"{security.SESSION_COOKIE}={security.create_session(1, 'user', 1)}; "
                           f"{security.ADMIN_COOKIE}={security.create_session(0, 'admin', 1)}").encode())
    changing = [(m, p) for m, p in pairs if m not in {"GET", "HEAD", "OPTIONS"} and (m, p) not in PUBLIC]
    assert len(changing) > 80
    answered = {(m, p): call(app, m, p, [cookies]) for m, p in changing}
    assert {k: v for k, v in answered.items() if v != 403} == {}


def test_mcp_asks_for_a_token(routes):
    app, _ = routes
    assert call(app, "POST", "/mcp") == 401
    assert call(app, "POST", "/mcp", [(b"authorization", b"Bearer fukumail_not-a-token")]) == 401


def test_main_serves_only_pages():
    tree = ast.parse((ROOT / "fukumail" / "main.py").read_text(encoding="utf-8"))
    paths = set()
    for fn in ast.walk(tree):
        for deco in getattr(fn, "decorator_list", ()):
            if isinstance(deco, ast.Call) and re.fullmatch(r"app\.(get|post|put|patch|delete|api_route)", ast.unparse(deco.func)) and deco.args:
                arg = deco.args[0]
                paths.add(arg.value if isinstance(arg, ast.Constant) else ast.unparse(arg))
    assert paths == PAGES
