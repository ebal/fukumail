"""Two-step sign-in: the codes themselves (RFC 6238), the admin's code from .env, the
sign-in check that fails closed, and the totp plugin from setup to recovery codes."""
import logging
import os
from types import SimpleNamespace

import pytest
from conftest import load_plugin
from fastapi import APIRouter, HTTPException

os.environ.setdefault("APP_SECRET", "x" * 40)

from halcyon import db, security  # noqa: E402
from halcyon.plugins import plugins  # noqa: E402

tp = load_plugin("totp")
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"         # "12345678901234567890", RFC 6238 appendix B


@pytest.mark.parametrize("t, code", [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")])
def test_codes_match_the_rfc(t, code):
    assert security.totp_code(RFC_SECRET, t // 30) == code


def test_a_code_works_once_and_a_step_either_side():
    now = 1_000_000_000
    step = now // 30
    assert security.totp_match(RFC_SECRET, security.totp_code(RFC_SECRET, step - 1), now=now) == step - 1
    assert security.totp_match(RFC_SECRET, security.totp_code(RFC_SECRET, step + 2), now=now) is None
    assert security.totp_match(RFC_SECRET, security.totp_code(RFC_SECRET, step), after_step=step, now=now) is None
    assert security.totp_match(RFC_SECRET, "12 34 5", now=now) is None and security.totp_match(RFC_SECRET, "", now=now) is None


def test_secrets_are_random_and_uris_name_fukumail():
    a, b = security.totp_secret(), security.totp_secret()
    assert a != b and len(a) == 32
    uri = security.totp_uri(a, "me@example.com")
    assert uri.startswith("otpauth://totp/FukuMail:me%40example.com?secret=") and "issuer=FukuMail" in uri


def test_admin_code_from_env(monkeypatch):
    monkeypatch.delenv("ADMIN_TOTP_SECRET", raising=False)
    assert security.check_admin_code("") is None                   # not set: password only
    monkeypatch.setenv("ADMIN_TOTP_SECRET", RFC_SECRET)
    monkeypatch.setitem(security._admin_step, "last", -1)
    code = security.totp_code(RFC_SECRET, int(security.time.time()) // 30)
    assert security.check_admin_code("") is False and security.check_admin_code("000000") in (False, True)
    assert security.check_admin_code(code) is True
    assert security.check_admin_code(code) is False                # used once
    monkeypatch.setenv("ADMIN_TOTP_SECRET", "not base32 !")
    with pytest.raises(HTTPException) as e:
        security.check_admin_code("123456")
    assert e.value.status_code == 503


def test_a_broken_check_refuses_the_sign_in(monkeypatch):
    def broken(user_id, code):
        raise RuntimeError("bug")
    monkeypatch.setattr(plugins, "hooks", {"login_check": [("totp", broken)]})
    monkeypatch.setattr(plugins, "is_enabled", lambda pid: True)
    with pytest.raises(HTTPException) as e:
        plugins.login_check(1, "123456")
    assert e.value.status_code == 503
    monkeypatch.setattr(plugins, "is_enabled", lambda pid: False)
    assert plugins.login_check(1, "") == ""                       # plugin off: no second step


class FakeApi:
    def __init__(self):
        self.settings, self.enabled, self.log, self.router, self.hooks = {}, True, logging.getLogger("t"), APIRouter(), {}

    def storage(self, user_id):
        from halcyon.plugins import Storage
        return Storage("totp", user_id)

    def hook(self, name):
        def deco(fn):
            self.hooks[name] = fn
            return fn
        return deco

    def route(self, path):
        return next(r.endpoint for r in self.router.routes if r.path == path)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "halcyon.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
    here = security.create_session(1, "user", 30, "here")
    security.create_session(1, "user", 30, "elsewhere")
    monkeypatch.setattr(tp, "codes_limiter", security.RateLimiter())
    api = FakeApi()
    tp.register(api)
    me = SimpleNamespace(id=1, email="me@example.com", via="cookie")
    yield SimpleNamespace(api=api, me=me, here=here, request=SimpleNamespace(cookies={security.SESSION_COOKIE: here}))
    db._local.conn.close()
    db._local.conn = None


def now_code(secret):
    return security.totp_code(secret.replace(" ", ""), int(security.time.time()) // 30)


def turn_on(env):
    setup = env.api.route("/setup")(env.me)
    res = env.api.route("/enable")(env.request, {"code": now_code(setup["secret"])}, env.me)
    return setup["secret"].replace(" ", ""), res


def test_turning_on_needs_a_matching_code_and_signs_out_elsewhere(env):
    check = env.api.hooks["login_check"]
    assert check(1, "") is None                                   # off: no second step
    setup = env.api.route("/setup")(env.me)
    assert setup["uri"].startswith("otpauth://totp/FukuMail:")
    with pytest.raises(HTTPException):
        env.api.route("/enable")(env.request, {"code": "000000" if now_code(setup["secret"]) != "000000" else "111111"}, env.me)
    assert check(1, "") is None                                   # a wrong code changed nothing
    res = env.api.route("/enable")(env.request, {"code": now_code(setup["secret"])}, env.me)
    assert len(res["recovery_codes"]) == 10 and res["sessions_ended"] == 1
    assert security._session_user_id(env.here, "user") == 1
    stored = db.one("SELECT value FROM plugin_data WHERE plugin='totp' AND key='state'")["value"]
    assert setup["secret"].replace(" ", "") not in stored and res["recovery_codes"][0] not in stored


def test_sign_in_asks_for_the_code_and_takes_it_once(env):
    secret, res = turn_on(env)
    check = env.api.hooks["login_check"]
    assert "Enter the 6-digit code" in check(1, "")
    assert "isn't right" in check(1, "000000" if now_code(secret) != "000000" else "111111")
    # the code used to turn it on was spent; wait for no clock: use a recovery code
    rc = res["recovery_codes"][0]
    assert check(1, rc.upper()) is None
    assert "isn't right" in check(1, rc)                          # each recovery code works once


def test_wrong_codes_are_rate_limited(env):
    turn_on(env)
    check = env.api.hooks["login_check"]
    for _ in range(5):
        check(1, "abcd-efgh")
    with pytest.raises(HTTPException) as e:
        check(1, "abcd-efgh")
    assert e.value.status_code == 429


def test_turning_off_and_new_recovery_codes_need_a_code(env):
    secret, res = turn_on(env)
    with pytest.raises(HTTPException):
        env.api.route("/disable")({"code": "nope"}, env.me)
    fresh = env.api.route("/recovery-codes")({"code": res["recovery_codes"][1]}, env.me)["recovery_codes"]
    assert set(fresh).isdisjoint(res["recovery_codes"])
    with pytest.raises(HTTPException):
        env.api.route("/disable")({"code": res["recovery_codes"][2]}, env.me)   # old codes stopped working
    env.api.route("/disable")({"code": fresh[0]}, env.me)
    assert env.api.hooks["login_check"](1, "") is None


def test_api_tokens_cant_change_it(env):
    agent = SimpleNamespace(id=1, email="me@example.com", via="token")
    for call in (lambda: env.api.route("/setup")(agent), lambda: env.api.route("/disable")({"code": "x"}, agent)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 403
