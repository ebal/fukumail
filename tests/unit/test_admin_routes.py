"""The admin area through its routes: signing in (password, then the authenticator code),
signing out for good, plugin settings that keep only the keys a plugin declares, a server
check that answers instead of failing, and people's actions that only the plugin named runs.
(Guesses and their limit are in test_admin_enabled.py.)"""
import pytest
from conftest import ROOT, asgi, close_every_connection  # noqa: F401  (ROOT puts the app on sys.path)
from fastapi import FastAPI

from fukumail import admin, config as configmod, db, plugins as pluginsmod, security  # noqa: E402
from fukumail.mail.imap import MailError  # noqa: E402

HDR = (b"x-fukumail", b"1")


@pytest.fixture
def area(tmp_path, monkeypatch):
    """(app, config, plugin manager): the admin router on an empty database, password "right"."""
    close = close_every_connection(monkeypatch)
    monkeypatch.setenv("APP_SECRET", "x" * 40)
    monkeypatch.setenv("ADMIN_PASSWORD", "right")
    monkeypatch.delenv("ADMIN_TOTP_SECRET", raising=False)
    monkeypatch.delenv("ADMIN_ENABLED", raising=False)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    (tmp_path / "config.yaml").write_text("admin:\n  enabled: true\n")
    monkeypatch.setattr(configmod, "CONFIG_PATH", str(tmp_path / "config.yaml"))
    cfg = configmod.Config()
    for mod in (admin, security):
        monkeypatch.setattr(mod, "config", cfg)
    manager = pluginsmod.PluginManager()
    manager.discover()
    monkeypatch.setattr(admin, "plugins", manager)
    for limiter in (security.login_limiter, security.admin_limiter):
        monkeypatch.setattr(limiter, "_fails", {})
    app = FastAPI()
    app.include_router(admin.router)
    yield app, cfg, manager
    close()
    db._local.conn = None


def signed_in():
    return (b"cookie", f"{security.ADMIN_COOKIE}={security.create_session(0, 'admin', 1)}".encode())


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_sign_in_sets_a_cookie_scripts_cannot_read(area, scheme):
    app, _, _ = area
    status, headers, _ = asgi(app, "POST", "/api/admin/login", json={"password": "right"}, scheme=scheme)
    cookie = headers["set-cookie"]
    assert status == 200 and cookie.startswith(f"{security.ADMIN_COOKIE}=")
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie          # lax: cross-site changes need X-FukuMail
    assert ("Secure" in cookie) is (scheme == "https")
    token = cookie.split(";")[0].split("=", 1)[1]
    state = asgi(app, "GET", "/api/admin/session", headers=[(b"cookie", f"{security.ADMIN_COOKIE}={token}".encode())])[2]
    assert state.startswith(b'{"admin":true')


def test_no_password_in_env_locks_the_area(area, monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD")
    status, _, body = asgi(area[0], "POST", "/api/admin/login", json={"password": ""})
    assert status == 503 and b"ADMIN_PASSWORD" in body


def test_an_authenticator_code_is_asked_for_and_checked(area, monkeypatch):
    app, _, _ = area
    secret = security.totp_secret()
    monkeypatch.setenv("ADMIN_TOTP_SECRET", secret)
    status, _, body = asgi(app, "POST", "/api/admin/login", json={"password": "right"})
    assert status == 428 and b"Enter the 6-digit code" in body
    status, _, body = asgi(app, "POST", "/api/admin/login", json={"password": "right", "code": "000000"})
    assert status == 428 and b"isn't right" in body
    assert security.login_limiter._fails                          # a wrong code is a failed try
    import time
    code = security.totp_code(secret, int(time.time()) // security.TOTP_STEP)
    assert asgi(app, "POST", "/api/admin/login", json={"password": "right", "code": code})[0] == 200


def test_sign_out_ends_the_session(area):
    app, _, _ = area
    cookie = signed_in()
    assert asgi(app, "GET", "/api/admin/overview", headers=[cookie])[0] == 200
    assert asgi(app, "POST", "/api/admin/logout", headers=[cookie])[0] == 200
    assert asgi(app, "GET", "/api/admin/overview", headers=[cookie])[0] == 401
    assert asgi(app, "GET", "/api/admin/session", headers=[cookie])[2] == b'{"admin":false}'


def test_plugin_settings_keep_only_the_keys_the_plugin_declares(area):
    app, cfg, manager = area
    pid = next(p for p, m in manager.manifests.items() if m.get("settings"))
    key = manager.manifests[pid]["settings"][0]["key"]
    body = {"enabled": False, "settings": {key: 7, "evil": "x", "__class__": 1}}
    assert asgi(app, "PUT", f"/api/admin/plugins/{pid}", headers=[signed_in(), HDR], json=body)[0] == 200
    assert cfg.overrides["plugins"][pid] == {"enabled": False, "settings": {key: 7}}
    assert asgi(app, "PUT", "/api/admin/plugins/no-such", headers=[signed_in(), HDR], json=body)[0] == 404


@pytest.mark.parametrize("raised, error", [
    (MailError("Connection refused"), "Connection refused"),
    (OSError("Name or service not known"), "OSError: Name or service not known"),
])
def test_a_server_check_answers_with_the_reason(area, monkeypatch, raised, error):
    def probe(server, verify):
        raise raised
    monkeypatch.setattr(admin.imapmod, "probe", probe)
    probe_ = {"kind": "imap", "host": "mail.example.org", "port": 993}
    status, _, body = asgi(area[0], "POST", "/api/admin/test", headers=[signed_in(), HDR], json=probe_)
    assert status == 200 and body == ('{"ok":false,"error":"' + error + '"}').encode()
    status, _, _ = asgi(area[0], "POST", "/api/admin/test", headers=[signed_in(), HDR], json={**probe_, "kind": "pop3"})
    assert status == 400


def test_a_persons_action_goes_to_the_plugin_named_only(area, monkeypatch):
    app, _, manager = area
    db.run("INSERT INTO users(id, email, created_at) VALUES(5, 'ada@example.org', 0)")
    ran = []
    manager.hooks["admin_user_action"] = [("totp", lambda uid, action: ran.append((uid, action)) or {"ok": True}),
                                          ("vip", lambda uid, action: ran.append("vip") or {"ok": True})]
    monkeypatch.setattr(manager, "is_enabled", lambda pid: True)
    act = {"plugin": "totp", "action": "reset"}
    assert asgi(app, "POST", "/api/admin/users/5/action", headers=[signed_in(), HDR], json=act)[0] == 200
    assert ran == [(5, "reset")]
    assert asgi(app, "POST", "/api/admin/users/99/action", headers=[signed_in(), HDR], json=act)[0] == 404
    assert asgi(app, "POST", "/api/admin/users/5/action", headers=[signed_in(), HDR], json={**act, "plugin": "nope"})[0] == 400


def test_people_are_listed_and_removed(area):
    app, _, _ = area
    db.run("INSERT INTO users(id, email, created_at, last_login) VALUES(5, 'ada@example.org', 0, 10)")
    db.run("INSERT INTO api_tokens(user_id, name, token_hash, prefix, created_at) VALUES(5, 't', 'h', 'p', 0)")
    status, _, body = asgi(app, "GET", "/api/admin/users", headers=[signed_in()])
    assert status == 200 and b'"email":"ada@example.org"' in body and b'"tokens":1' in body
    assert asgi(app, "DELETE", "/api/admin/users/5", headers=[signed_in(), HDR])[0] == 200
    assert db.one("SELECT 1 FROM users WHERE id=5") is None and db.one("SELECT 1 FROM api_tokens WHERE user_id=5") is None
