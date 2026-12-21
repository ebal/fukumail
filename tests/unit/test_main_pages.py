"""What main.py serves itself: every answer carries the app's security headers, and the
pages, the app's modules and plugins' files never reach a file outside their folder (a
plugin's Python code is not a file to download).

main.py is imported with its background threads held back (db maintenance, plugins, sync),
so these tests don't write behind other tests' backs (see 4e27686)."""
import os
import sys

import pytest
from conftest import asgi, close_every_connection

os.environ.setdefault("APP_SECRET", "x" * 40)

from fukumail import db, plugins  # noqa: E402
from fukumail.mail import sync  # noqa: E402


@pytest.fixture(scope="module")
def main(tmp_path_factory):
    with pytest.MonkeyPatch.context() as mp:
        close = close_every_connection(mp)
        tmp = tmp_path_factory.mktemp("main")
        mp.setattr(db, "DATA_DIR", str(tmp))
        mp.setattr(db, "DB_PATH", str(tmp / "fukumail.db"))
        mp.setattr(db._local, "conn", None, raising=False)
        mp.setattr(db, "start_maintenance", lambda *a, **k: None)
        mp.setattr(plugins.plugins, "start", lambda: None)
        mp.setattr(sync, "start", lambda: None)
        if "fukumail.main" in sys.modules:          # imported by another test file already
            db.init()
            module = sys.modules["fukumail.main"]
        else:
            import fukumail.main as module
        yield module
        close()
        db._local.conn = None


def get(app, path, query=b"", method="GET", headers=()):
    return asgi(app, method, path, query, headers)[:2]


@pytest.mark.parametrize("path", ["/login", "/healthz", "/static/js/util.js", "/api/me", "/nowhere"])
def test_every_answer_has_the_security_headers(main, path):
    _, h = get(main.app, path)
    assert h["content-security-policy"] == main.APP_CSP
    assert h["x-content-type-options"] == "nosniff" and h["referrer-policy"] == "same-origin"
    assert "camera=()" in h["permissions-policy"]


@pytest.mark.parametrize("method, path, cache", [
    ("GET", "/api/me", "private, no-cache"),
    ("POST", "/api/logout", "no-store"),
])
def test_api_answers_are_not_kept_by_shared_caches(main, method, path, cache):
    assert get(main.app, path, method=method, headers=[(b"x-fukumail", b"1")])[1]["cache-control"] == cache


def test_modules_are_kept_for_a_year_only_when_versioned(main):
    status, h = get(main.app, "/static/js/util.js", query=f"v={main.BUILD}".encode())
    assert status == 200 and h["cache-control"] == main.IMMUTABLE
    status, h = get(main.app, "/static/js/util.js", query=b"v=old")
    assert status == 200 and h["cache-control"] == "no-cache"
    assert get(main.app, "/static/js/util.js", headers=[(b"if-none-match", h["etag"].encode())])[0] == 304


@pytest.mark.parametrize("name", ["../main.py", "..%2fapi.js", "util.js/../app.js", ".js", "util.mjs", "util", "UTIL.JS"])
def test_module_names_stay_inside_static_js(main, name):
    assert main._module_path(name) is None


def test_plugin_files_are_only_their_assets(main):
    found = plugins.plugins.asset_path("vip", "plugin.js")
    assert found and found.endswith(os.path.join("vip", "plugin.js"))
    for rel in ("plugin.py", "plugin.yaml", "../sieve/plugin.js", "../../fukumail/db.py", "/etc/passwd", ""):
        assert plugins.plugins.asset_path("vip", rel) is None, rel
    assert plugins.plugins.asset_path("no-such-plugin", "plugin.js") is None
    assert get(main.app, "/plugins/vip/plugin.py")[0] == 404


def test_pages_redirect_strangers_to_the_sign_in(main):
    for path in ("/", main.GATE_PAGE):
        status, h = get(main.app, path)
        assert status == 303 and h["location"] == "/login", path
    # The bare shell the service worker keeps for offline use: no data in it, that comes from /api.
    assert get(main.app, "/app")[0] == 200 and get(main.app, "/login")[0] == 200


def test_the_app_name_from_the_admin_is_escaped_in_pages(main, monkeypatch):
    real = main.config.get
    monkeypatch.setattr(main.config, "get", lambda key, default=None: '"><script>alert(1)</script>' if key == "app.name" else real(key, default))
    status, _, body = asgi(main.app, "GET", "/login")
    assert status == 200 and b"<script>alert(1)" not in body and b"&lt;script&gt;alert(1)" in body


def test_the_service_worker_is_this_build_and_covers_the_app(main):
    status, h, body = asgi(main.app, "GET", "/sw.js")
    assert status == 200 and h["service-worker-allowed"] == "/" and h["cache-control"] == "no-cache"
    assert main.BUILD.encode() in body and b"__VERSION__" not in body


def test_the_admin_page_is_gone_when_the_area_is_off(main, monkeypatch):
    assert get(main.app, "/admin")[0] == 200
    real = main.config.get
    monkeypatch.setattr(main.config, "get", lambda key, default=None: False if key == "admin.enabled" else real(key, default))
    assert get(main.app, "/admin")[0] == 404


def test_a_signed_in_person_gets_the_app_or_their_step_first(main, monkeypatch):
    db.run("INSERT OR IGNORE INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
    from fukumail import security
    signed_in = [(b"cookie", f"{security.SESSION_COOKIE}={security.create_session(1, 'user', 1)}".encode())]
    assert get(main.app, "/", headers=signed_in)[0] == 200
    status, h = get(main.app, main.GATE_PAGE, headers=signed_in)
    assert status == 303 and h["location"] == "/"                      # no step to finish: on to the app
    monkeypatch.setattr(main, "gate", lambda user: ("totp", 'Set up "two-step" sign-in'))
    monkeypatch.setattr(main.plugins, "gate_script", lambda pid: ("/plugins/totp/gate.js", "/plugins/totp/gate.css"))
    status, h = get(main.app, "/", headers=signed_in)
    assert status == 303 and h["location"] == main.GATE_PAGE
    status, _, body = asgi(main.app, "GET", main.GATE_PAGE, headers=signed_in)
    assert status == 200 and b"/plugins/totp/gate.js" in body and b"Set up &quot;two-step&quot; sign-in" in body
