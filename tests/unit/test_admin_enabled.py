"""ADMIN_ENABLED in .env switches the admin area off from outside it: its API, its sign-in
and sessions already signed in all answer 404, whatever config.yaml or the admin area say.
(The /admin page in main.py reads the same admin.enabled; main.py isn't imported here
because importing it starts the plugins' background workers.)"""
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from conftest import ROOT  # noqa: F401  (puts the app on sys.path)
from fukumail import admin, config as configmod, db, security  # noqa: E402


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """A real Config on an empty database, with a config.yaml that turns the admin on."""
    monkeypatch.setenv("APP_SECRET", "x" * 40)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    yaml_file = tmp_path / "config.yaml"
    yaml_file.write_text("admin:\n  enabled: true\n")
    monkeypatch.setattr(configmod, "CONFIG_PATH", str(yaml_file))
    monkeypatch.delenv("ADMIN_ENABLED", raising=False)
    c = configmod.Config()
    for mod in (admin, security):
        monkeypatch.setattr(mod, "config", c)
    yield c
    db._local.conn.close()
    db._local.conn = None


@pytest.mark.parametrize(("raw", "expected"), [
    (None, None), ("", None), ("  ", None),
    ("true", True), ("1", True), ("YES", True), (" on ", True),
    ("false", False), ("0", False), ("no", False), ("Off", False),
    ("flase", False),                                  # a typo keeps it locked
])
def test_parse(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("ADMIN_ENABLED", raising=False)
    else:
        monkeypatch.setenv("ADMIN_ENABLED", raw)
    assert configmod.admin_enabled_from_env() is expected


def test_unset_keeps_the_config(cfg):
    cfg.reload()
    assert cfg.get("admin.enabled") is True


def test_env_wins_over_config_yaml_and_admin_changes(cfg, monkeypatch):
    db.kv_set("config_overrides", {"admin": {"enabled": True}})
    monkeypatch.setenv("ADMIN_ENABLED", "false")
    cfg.reload()
    assert cfg.get("admin.enabled") is False


def test_env_can_turn_it_on_over_config_yaml(cfg, monkeypatch, tmp_path):
    (tmp_path / "config.yaml").write_text("admin:\n  enabled: false\n")
    monkeypatch.setenv("ADMIN_ENABLED", "true")
    cfg.reload()
    assert cfg.get("admin.enabled") is True


def _request(path, cookies=""):
    headers = [(b"cookie", cookies.encode())] if cookies else []
    return Request({"type": "http", "method": "GET", "path": path, "headers": headers})


def test_off_means_404_everywhere_even_when_signed_in(cfg, monkeypatch):
    cfg.reload()
    token = security.create_session(0, "admin", 1)
    signed_in = _request("/api/admin/overview", f"{security.ADMIN_COOKIE}={token}")
    assert security.current_admin(signed_in) is True          # on: the session works

    monkeypatch.setenv("ADMIN_ENABLED", "off")
    cfg.reload()
    for call in (lambda: security.current_admin(signed_in),   # every /api/admin/... route
                 lambda: admin.admin_login(admin.Password(password="x"), _request("/api/admin/login"), None)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 404


def test_admin_guesses_from_many_addresses_meet_a_limit(cfg, monkeypatch):
    """Five wrong passwords stop one visitor; guesses spread over many visitors stop at the
    shared limit, for the right password too, until the window passes."""
    cfg.reload()
    monkeypatch.setenv("ADMIN_PASSWORD", "right")
    monkeypatch.setattr(security, "admin_limiter", security.RateLimiter(max_failures=3, window=3600))
    monkeypatch.setattr(admin, "admin_limiter", security.admin_limiter)
    security.login_limiter._fails.clear()

    def attempt(password, ip):
        req = Request({"type": "http", "method": "POST", "path": "/api/admin/login", "headers": [], "client": (ip, 1)})
        with pytest.raises(HTTPException) as e:
            admin.admin_login(admin.Password(password=password), req, None)
        return e.value.status_code

    assert [attempt("wrong", f"198.51.100.{n}") for n in range(3)] == [401, 401, 401]
    assert attempt("right", "203.0.113.9") == 429
    security.login_limiter._fails.clear()
