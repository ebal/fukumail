"""Sending passwords and extra SMTP servers: which server and which password a message
goes out with, the sign-in check before saving, and the private-address guard. Runs
against a small fake SMTP server that checks usernames and passwords."""
import base64
import socketserver
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from fukumail import db
from fukumail.config import DEFAULTS, config, deep_merge
from fukumail.mail import accounts, smtp
from fukumail.mail.imap import MailError


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        srv = self.server

        def w(s):
            self.wfile.write((s + "\r\n").encode())

        w("220 fake ESMTP")
        user = None
        while True:
            line = self.rfile.readline()
            if not line:
                return
            cmd = line.decode().strip()
            up = cmd.upper()
            if up.startswith(("EHLO", "HELO")):
                w("250-fake")
                w("250-AUTH PLAIN")
                w("250 OK")
            elif up.startswith("AUTH PLAIN"):
                parts = cmd.split()
                if len(parts) == 3:
                    data = parts[2]
                else:
                    w("334 ")
                    data = self.rfile.readline().decode().strip()
                _, name, pw = base64.b64decode(data).decode().split("\0")
                if srv.creds.get(name) == pw:
                    user = name
                    srv.logins.append((name, pw))
                    w("235 ok")
                else:
                    w("535 bad credentials")
            elif up == "DATA":
                w("354 go on")
                while self.rfile.readline() not in (b".\r\n", b""):
                    pass
                srv.sent.append(user)
                w("250 queued")
            elif up == "QUIT":
                w("221 bye")
                return
            else:
                w("250 ok")


class FakeSMTP(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, creds):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.creds, self.logins, self.sent = dict(creds), [], []
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()

    @property
    def port(self):
        return self.server_address[1]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_SECRET", "x" * 40)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    own = FakeSMTP({"me@example.com": "mailpw", "sender": "sendpw"})
    relay = FakeSMTP({"relay-user": "relaypw", "me@example.com": "mailpw"})
    settings = {"mail": {"smtp": {"host": "127.0.0.1", "port": own.port, "security": "none", "auth": True},
                         "tls_verify": False, "user_smtp": {"enabled": True, "allow_private": True}}}
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, settings))
    db.run("INSERT INTO users(email, created_at) VALUES('me@example.com', 0)")
    uid = db.one("SELECT id FROM users")["id"]
    acc_id = accounts.save(uid, "me@example.com", "me@example.com", "imap", "mailpw")
    from fukumail import service
    yield SimpleNamespace(svc=service, user=SimpleNamespace(id=uid, prefs={}, display_name="", via="cookie"), acc_id=acc_id,
                          own=own, relay=relay, settings=settings)
    own.shutdown()
    relay.shutdown()
    db._local.conn.close()
    db._local.conn = None


def acc(env):
    return accounts.get(env.user.id, env.acc_id)


def relay_body(env, **kw):
    body = {"label": "Relay", "host": "127.0.0.1", "port": env.relay.port, "security": "none", "auth": True,
            "username": "relay-user", "same_password": False, "password": "relaypw", "default": False}
    body.update(kw)
    return body


def test_own_server_uses_mail_password_by_default(env):
    server, user, pw, extra = accounts.outgoing(acc(env))
    assert (server["port"], user, pw, extra) == (env.own.port, "me@example.com", "mailpw", False)


def test_own_server_with_its_own_password_is_checked_first(env):
    with pytest.raises(HTTPException) as e:
        env.svc.set_own_smtp(env.user, env.acc_id, {"username": "sender", "same_password": False, "password": "wrong"})
    assert e.value.status_code == 400 and "rejected" in e.value.detail
    res = env.svc.set_own_smtp(env.user, env.acc_id, {"username": "sender", "same_password": False, "password": "sendpw"})
    assert res["own"]["same_password"] is False and res["own"]["username"] == "sender"
    assert accounts.outgoing(acc(env))[1:3] == ("sender", "sendpw")
    # back to the same password as for reading mail
    env.svc.set_own_smtp(env.user, env.acc_id, {"username": "", "same_password": True})
    assert accounts.outgoing(acc(env))[1:3] == ("me@example.com", "mailpw")


def test_add_server_checks_the_password(env):
    with pytest.raises(HTTPException) as e:
        env.svc.add_smtp(env.user, env.acc_id, relay_body(env, password="nope"))
    assert e.value.status_code == 400
    assert db.one("SELECT COUNT(*) AS n FROM smtp_servers")["n"] == 0
    res = env.svc.add_smtp(env.user, env.acc_id, relay_body(env, default=True))
    assert [s["label"] for s in res["servers"]] == ["Relay"] and res["default"] == res["servers"][0]["id"]


def test_add_server_needs_a_password_or_the_same_one(env):
    with pytest.raises(HTTPException):
        env.svc.add_smtp(env.user, env.acc_id, relay_body(env, password=""))
    res = env.svc.add_smtp(env.user, env.acc_id, relay_body(env, username="", password="", same_password=True,
                                                            current_password="mailpw"))
    sid = res["servers"][0]["id"]
    assert accounts.outgoing(acc(env), sid)[1:3] == ("me@example.com", "mailpw")


# --- the mail password isn't handed to a server without the person's say-so ---------

def test_same_password_needs_the_mail_password(env):
    """A stolen session could otherwise point a server at a machine it controls and read the
    mail password there: no sign-in happens until the password is confirmed."""
    same = relay_body(env, username="", password="", same_password=True)
    for given, words in (("", "Enter your mail password"), ("guess", "isn't your mail password")):
        with pytest.raises(HTTPException) as e:
            env.svc.add_smtp(env.user, env.acc_id, {**same, "current_password": given})
        assert e.value.status_code == 400 and words in e.value.detail
    assert env.relay.logins == [] and db.one("SELECT COUNT(*) AS n FROM smtp_servers")["n"] == 0


def test_editing_a_same_password_server(env):
    """Renaming needs no password; a new address, or switching to the mail password, does."""
    sid = env.svc.add_smtp(env.user, env.acc_id, relay_body(env, username="", password="", same_password=True,
                                                            current_password="mailpw"))["servers"][0]["id"]
    env.svc.update_smtp(env.user, env.acc_id, sid, relay_body(env, label="Work", username="", password="", same_password=True))
    other = FakeSMTP({"me@example.com": "mailpw"})
    try:
        with pytest.raises(HTTPException):
            env.svc.update_smtp(env.user, env.acc_id, sid, relay_body(env, port=other.port, username="", password="",
                                                                       same_password=True))
        assert other.logins == []
    finally:
        other.shutdown()
    own_pw = env.svc.add_smtp(env.user, env.acc_id, relay_body(env))["servers"][1]["id"]
    with pytest.raises(HTTPException):
        env.svc.update_smtp(env.user, env.acc_id, own_pw, relay_body(env, username="", password="", same_password=True))


def test_api_tokens_cant_change_sending_servers(env):
    token_user = SimpleNamespace(**{**vars(env.user), "via": "token"})
    for call in (lambda: env.svc.add_smtp(token_user, env.acc_id, relay_body(env)),
                 lambda: env.svc.update_smtp(token_user, env.acc_id, 1, relay_body(env)),
                 lambda: env.svc.set_own_smtp(token_user, env.acc_id, {"username": "x", "same_password": True}),
                 lambda: env.svc.delete_smtp(token_user, env.acc_id, 1),
                 lambda: env.svc.default_smtp(token_user, env.acc_id, 1)):
        with pytest.raises(HTTPException) as e:
            call()
        assert e.value.status_code == 403


def test_no_unencrypted_sign_in_over_the_internet(env, monkeypatch):
    """A public server must use SSL/TLS or STARTTLS to sign in; a LAN relay may skip it."""
    from fukumail import net
    monkeypatch.setattr(net, "resolve", lambda host, port, allow_private=False: "93.184.216.34")
    with pytest.raises(HTTPException) as e:
        env.svc.add_smtp(env.user, env.acc_id, relay_body(env, host="smtp.example.net"))
    assert e.value.status_code == 400 and "unencrypted" in e.value.detail
    assert env.relay.logins == []


def _public_dns(monkeypatch, ip="93.184.216.34"):
    from fukumail import net
    monkeypatch.setattr(net.socket, "getaddrinfo", lambda host, port, **kw: [(2, 1, 6, "", (ip, port))])


def test_a_name_that_changes_its_answer_cant_get_the_password(env, monkeypatch):
    """The form's early check sees a private address, the connection a public one (a DNS
    server someone controls). The decision is made on the address actually used."""
    from fukumail import net

    def private(host, port, allow_private=False):
        raise net.BlockedAddress(f"{host} is on a private network")
    monkeypatch.setattr(net, "resolve", private)
    _public_dns(monkeypatch)
    with pytest.raises(HTTPException) as e:
        env.svc.add_smtp(env.user, env.acc_id, relay_body(env, host="rebind.example.net"))
    assert "unencrypted" in e.value.detail and env.relay.logins == []


def test_servers_saved_before_the_rule_are_refused_when_sending(env, monkeypatch):
    """Saved while the name pointed at the LAN (or before 0.19.3); now it is public."""
    env.svc.add_smtp(env.user, env.acc_id, relay_body(env))
    sid = db.one("SELECT id FROM smtp_servers")["id"]
    _public_dns(monkeypatch)
    with pytest.raises(MailError, match="unencrypted"):
        smtp._connect(acc(env), sid)
    assert env.relay.logins == [("relay-user", "relaypw")]          # only the check at save time


def test_private_addresses_refused_unless_allowed(env, monkeypatch):
    env.settings["mail"]["user_smtp"]["allow_private"] = False
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, env.settings))
    with pytest.raises(HTTPException) as e:
        env.svc.add_smtp(env.user, env.acc_id, relay_body(env))
    assert "private network" in e.value.detail
    with pytest.raises(MailError):
        smtp.public_address("127.0.0.1", 25)
    assert smtp.public_address("127.0.0.1", 25, allow_private=True) == "127.0.0.1"


def test_adding_servers_can_be_turned_off(env, monkeypatch):
    env.settings["mail"]["user_smtp"]["enabled"] = False
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, env.settings))
    with pytest.raises(HTTPException) as e:
        env.svc.add_smtp(env.user, env.acc_id, relay_body(env))
    assert e.value.status_code == 403


def test_send_goes_through_default_then_chosen_server(env):
    msg = smtp.build(acc(env), {"name": "", "email": "me@example.com", "reply_to": ""},
                     {"to": ["ada@example.org"], "subject": "Hi", "text": "x"})
    smtp.send(acc(env), msg)
    assert env.own.sent == ["me@example.com"] and env.relay.sent == []
    sid = env.svc.add_smtp(env.user, env.acc_id, relay_body(env))["servers"][0]["id"]
    smtp.send(acc(env), msg, sid)                       # chosen for this message
    assert env.relay.sent == ["relay-user"]
    env.svc.default_smtp(env.user, env.acc_id, sid)     # now the default
    smtp.send(acc(env), msg)
    assert env.relay.sent == ["relay-user", "relay-user"]
    smtp.send(acc(env), msg, 0)                         # the account's own server, by choice
    assert env.own.sent == ["me@example.com", "me@example.com"]


def test_unknown_or_deleted_server_falls_back_to_default(env):
    sid = env.svc.add_smtp(env.user, env.acc_id, relay_body(env, default=True))["servers"][0]["id"]
    assert accounts.outgoing(acc(env), 9999)[0]["port"] == env.relay.port     # unknown id: the default
    res = env.svc.delete_smtp(env.user, env.acc_id, sid)
    assert res["default"] == 0 and res["servers"] == []
    assert accounts.outgoing(acc(env), sid)[0]["port"] == env.own.port


def test_edit_with_blank_password_keeps_it(env):
    sid = env.svc.add_smtp(env.user, env.acc_id, relay_body(env))["servers"][0]["id"]
    env.svc.update_smtp(env.user, env.acc_id, sid, relay_body(env, label="Work", password=""))
    row = accounts.smtp_row(env.acc_id, sid)
    assert row["label"] == "Work" and accounts.outgoing(acc(env), sid)[2] == "relaypw"


def test_settings_never_include_passwords(env):
    env.svc.add_smtp(env.user, env.acc_id, relay_body(env))
    text = repr(env.svc.sending(env.user, env.acc_id))
    for secret in ("relaypw", "mailpw", "secret"):
        assert secret not in text


def test_identity_carries_its_sending_server(env):
    sid = env.svc.add_smtp(env.user, env.acc_id, relay_body(env))["servers"][0]["id"]
    env.user.prefs = {"identities": [{"id": "a", "email": "me@example.com", "default": True, "smtp": str(sid)}]}
    assert env.svc.identity(env.user, acc(env))["smtp"] == str(sid)
    env.user.prefs = {}
    assert env.svc.identity(env.user, acc(env))["smtp"] == ""


def test_change_mail_password_is_checked_with_the_server(env, monkeypatch):
    from fukumail.mail import imap
    tried = []

    def connect(server, username, password, verify=True):
        tried.append(password)
        if password != "newpw":
            raise MailError("bad password")
        return SimpleNamespace(logout=lambda: None)

    monkeypatch.setattr(imap, "connect", connect)
    with pytest.raises(HTTPException):
        env.svc.change_password(env.user, env.acc_id, "wrong")
    assert acc(env).password == "mailpw"
    env.svc.change_password(env.user, env.acc_id, "newpw")
    assert acc(env).password == "newpw" and tried == ["wrong", "newpw"]
