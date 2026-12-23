"""Servers typed at sign-in (mail.allow_custom_servers): such a server must not sign anyone
in as a person who reads mail elsewhere, and FukuMail must not connect for it to machines
on its own network. Connections go to the address that was checked."""
import json
import socketserver
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response
from starlette.requests import Request

from fukumail import api, db, net, service
from fukumail.errors import BadInput
from fukumail.config import DEFAULTS, config, deep_merge
from fukumail.mail import accounts, imap
from fukumail.mail.imap import MailError
from fukumail.plugins import plugins
from fukumail.security import User, user_limiter, visitor_limiter

DEFAULT = {"host": "mail.example.com", "port": 993, "security": "ssl"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("APP_SECRET", "x" * 40)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    settings = {"mail": {"imap": DEFAULT, "allow_custom_servers": True}}
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, settings))
    # Every IMAP sign-in succeeds; remember which server it went to.
    tried = []

    def connect(server, username, password, verify=True):
        tried.append(dict(server))
        return SimpleNamespace(logout=lambda: None)
    monkeypatch.setattr(imap, "connect", connect)
    user_limiter._fails.clear()
    visitor_limiter._fails.clear()
    yield SimpleNamespace(tried=tried, settings=settings)
    user_limiter._fails.clear()
    visitor_limiter._fails.clear()
    db._local.conn.close()
    db._local.conn = None


def user(email, incoming=None, protocol="imap"):
    db.run("INSERT INTO users(email, created_at) VALUES(?, 0)", (email,))
    uid = db.one("SELECT id FROM users WHERE email=?", (email,))["id"]
    accounts.save(uid, email, email, protocol, "pw", incoming or {})
    return uid


def sign_in(email, host=None, port=993):
    body = api.LoginBody(email=email, password="anything",
                         incoming=api.Server(host=host, port=port, security="ssl") if host else None)
    request = Request({"type": "http", "method": "POST", "path": "/api/login", "headers": [], "client": ("198.51.100.7", 1)})
    return api.login(body, request, Response())


# ---- who may sign in through which server --------------------------------------------

def test_new_address_may_use_its_own_server(env):
    assert sign_in("bob@elsewhere.org", "imap.elsewhere.org")["ok"]
    assert env.tried[-1]["host"] == "imap.elsewhere.org" and env.tried[-1]["_custom"] is True


def test_someone_elses_server_cant_open_an_existing_user(env):
    uid = user("alice@example.com")                     # reads mail through the default server
    with pytest.raises(HTTPException) as e:
        sign_in("alice@example.com", "attacker.example")
    assert e.value.status_code == 401 and "different mail server" in e.value.detail
    assert env.tried == []                              # not even a connection
    assert "attacker.example" not in e.value.detail and "mail.example.com" not in e.value.detail
    stored = db.one("SELECT incoming FROM accounts WHERE user_id=?", (uid,))["incoming"]
    assert json.loads(stored) == {}                     # her account is untouched
    assert user_limiter._fails["198.51.100.7|alice@example.com"]   # and it counts as a failed try
    assert visitor_limiter._fails["198.51.100.7"]


def test_same_server_typed_again_is_fine(env):
    user("alice@example.com")
    assert sign_in("alice@example.com", "Mail.Example.com.", 993)["ok"]
    user("carol@elsewhere.org", {"host": "imap.elsewhere.org", "port": 993, "security": "ssl"})
    assert sign_in("carol@elsewhere.org", "imap.elsewhere.org")["ok"]


def test_other_port_or_protocol_is_another_server(env):
    user("carol@elsewhere.org", {"host": "imap.elsewhere.org", "port": 993, "security": "ssl"})
    assert accounts.signs_in_elsewhere("carol@elsewhere.org", "imap", {"host": "imap.elsewhere.org", "port": 1993})
    assert not accounts.signs_in_elsewhere("carol@elsewhere.org", "imap", {"host": "imap.elsewhere.org"})


def test_default_server_sign_in_works_as_before(env):
    user("alice@example.com")
    assert sign_in("alice@example.com")["ok"]
    assert "_custom" not in env.tried[-1]


def _squat(email):
    """Someone signs in as `email` through their own server (it takes any password) and sets
    things up: an API token that may send, and a second sign-in step."""
    sign_in(email, "attacker.example")
    uid = db.one("SELECT id FROM users WHERE email=?", (email,))["id"]
    service.new_api_token(User(uid, email, "", {}, "cookie"), "kept", "send", 90)
    return uid


def test_configured_server_takes_back_a_squatted_address(env, monkeypatch):
    old = _squat("victim@example.com")
    # The squatter turned on a second step: the owner must not be asked for their code.
    monkeypatch.setattr(plugins, "login_check", lambda uid, code: "Enter your code" if uid == old else None)
    assert sign_in("victim@example.com")["ok"]          # the owner, through the configured server
    assert "_custom" not in env.tried[-1]
    row = db.one("SELECT id FROM users WHERE email='victim@example.com'")
    assert db.one("SELECT COUNT(*) n FROM api_tokens")["n"] == 0     # the squatter's token is gone
    acc = accounts.for_user(row["id"])[0]
    assert json.loads(db.one("SELECT incoming FROM accounts WHERE id=?", (acc.id,))["incoming"]) == {}


def test_owner_through_the_configured_server_keeps_their_things(env):
    uid = user("alice@example.com")
    service.new_api_token(User(uid, "alice@example.com", "", {}, "cookie"), "mine", "read", 90)
    assert sign_in("alice@example.com")["ok"]
    assert db.one("SELECT id FROM users WHERE email='alice@example.com'")["id"] == uid
    assert db.one("SELECT COUNT(*) n FROM api_tokens WHERE user_id=?", (uid,))["n"] == 1


def test_configured_server_typed_by_hand_is_not_a_squat(env):
    uid = user("alice@example.com", {"host": "mail.example.com", "port": 993, "security": "ssl"})
    assert not accounts.typed_elsewhere("alice@example.com", "imap")
    assert sign_in("alice@example.com")["ok"]
    assert db.one("SELECT id FROM users WHERE email='alice@example.com'")["id"] == uid


def test_remove_user_tells_plugins_which_accounts_went(env, monkeypatch):
    uid = user("bob@elsewhere.org", {"host": "imap.elsewhere.org"})
    aid = accounts.for_user(uid)[0].id
    seen = []
    monkeypatch.setattr(plugins, "call", lambda name, *a: seen.append((name, *a)) or [])
    service.remove_user(uid)
    assert seen == [("user_removed", uid, [aid])]
    assert not db.one("SELECT 1 FROM users WHERE id=?", (uid,))
    assert not db.one("SELECT 1 FROM accounts WHERE id=?", (aid,))


def test_marker_is_never_stored(env):
    sign_in("bob@elsewhere.org", "imap.elsewhere.org")
    row = db.one("SELECT * FROM accounts WHERE email='bob@elsewhere.org'")
    assert "_custom" not in json.loads(row["incoming"])
    acc = accounts.get(row["user_id"], row["id"])
    assert acc.incoming["_custom"] is True and acc.custom_incoming == json.loads(row["incoming"])


# ---- no connections to FukuMail's own network -----------------------------------------

def test_typed_server_on_a_private_network_is_refused(env, monkeypatch):
    monkeypatch.setattr(net.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.0.0.5", 993))])
    with pytest.raises(MailError) as e:
        imap.server_pin({"host": "intranet.example", "_custom": True}, 993)
    assert "private network" in str(e.value) and "sign-in" in str(e.value)
    assert imap.server_pin({"host": "intranet.example"}, 993) is None     # the admin's server may be on the LAN
    env.settings["mail"]["allow_custom_private"] = True
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, env.settings))
    assert imap.server_pin({"host": "intranet.example", "_custom": True}, 993) == "10.0.0.5"


def test_sign_in_page_cant_probe_the_network(env, monkeypatch):
    monkeypatch.setattr(imap, "connect", lambda server, *a, **k: imap.open_connection(server))
    with pytest.raises(HTTPException) as e:
        sign_in("mallory@example.org", "127.0.0.1", 25)
    assert e.value.status_code == 400 and "private network" in e.value.detail
    assert "127.0.0.1:25" not in e.value.detail


class _Greeter(socketserver.ThreadingTCPServer):
    """Says hello like an IMAP server, answers CAPABILITY, and counts connections."""
    daemon_threads = allow_reuse_address = True

    def __init__(self, greeting):
        self.greeting, self.seen = greeting, 0
        srv = self

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                srv.seen += 1
                self.wfile.write(srv.greeting)
                for line in self.rfile:
                    tag = line.split(b" ", 1)[0]
                    cmd = line.upper()
                    if b"CAPABILITY" in cmd:
                        self.wfile.write(b"* CAPABILITY IMAP4rev1\r\n" + tag + b" OK done\r\n")
                    elif b"LOGOUT" in cmd:
                        return self.wfile.write(b"* BYE\r\n" + tag + b" OK\r\n")
                    else:
                        self.wfile.write(tag + b" OK\r\n")
        super().__init__(("127.0.0.1", 0), H)
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()


@pytest.mark.parametrize("mod, greeting", [(imap, b"* OK ready\r\n")])
def test_connection_goes_to_the_checked_address(env, monkeypatch, mod, greeting):
    """The name is looked up once: the connection uses that answer, so a DNS server can't
    send it somewhere else afterwards."""
    srv = _Greeter(greeting)
    lookups = []

    def resolve(host, port, allow_private=False):
        lookups.append(host)
        return "127.0.0.1"
    monkeypatch.setattr(net, "resolve", resolve)
    real = net.socket.getaddrinfo

    def getaddrinfo(host, *a, **k):
        assert host != "mail.invalid", "looked the name up again"
        return real(host, *a, **k)
    monkeypatch.setattr(net.socket, "getaddrinfo", getaddrinfo)
    server = {"host": "mail.invalid", "port": srv.server_address[1], "security": "none", "_custom": True}
    conn = mod.open_connection(server, timeout=5)
    assert lookups == ["mail.invalid"] and srv.seen == 1 and conn.host == "mail.invalid"
    conn.logout() if mod is imap else conn.quit()
    srv.shutdown()


def test_pop3_is_gone(env):
    """POP3 was removed in 0.31: asking for it is refused clearly, an old POP3 account
    explains what to do, and its owner can move the same server to IMAP by signing in."""
    body = api.LoginBody(email="ada@example.com", password="pw", protocol="pop3")
    request = Request({"type": "http", "method": "POST", "path": "/api/login", "headers": [], "client": ("198.51.100.7", 1)})
    with pytest.raises(HTTPException) as e:
        api.login(body, request, Response())
    assert e.value.status_code == 400 and "POP3" in e.value.detail
    uid = user("dora@elsewhere.org", {"host": "mail.elsewhere.org", "port": 995, "security": "ssl"}, protocol="pop3")
    acc = accounts.for_user(uid)[0]
    with pytest.raises(BadInput, match="POP3"):
        accounts.backend(acc)
    assert not accounts.signs_in_elsewhere("dora@elsewhere.org", "imap", {"host": "mail.elsewhere.org", "port": 993})
    assert accounts.signs_in_elsewhere("dora@elsewhere.org", "imap", {"host": "imap.other.org", "port": 993})


# ---- no passwords in the clear to a server someone typed --------------------------------

def test_typed_server_security_must_be_known(env):
    body = api.LoginBody(email="bob@elsewhere.org", password="pw",
                         incoming=api.Server(host="imap.elsewhere.org", port=993, security="SSL/TLS"))
    request = Request({"type": "http", "method": "POST", "path": "/api/login", "headers": [], "client": ("198.51.100.7", 1)})
    with pytest.raises(HTTPException) as e:
        api.login(body, request, Response())
    assert e.value.status_code == 400 and env.tried == []
    assert imap.security_of({"security": " SSL "}, "starttls") == "ssl"
    with pytest.raises(MailError, match="must be ssl, starttls or none"):
        imap.security_of({"host": "x", "security": "tls"}, "ssl")


@pytest.mark.parametrize("mod", ["imap", "smtp"])
def test_typed_server_without_tls_on_the_internet_is_refused(env, monkeypatch, mod):
    from fukumail.mail import smtp
    monkeypatch.setattr(net, "resolve", lambda host, port, allow_private=False: "93.184.216.34")
    monkeypatch.setattr(net.socket, "create_connection", lambda *a, **k: pytest.fail("connected"))
    server = {"host": "mail.elsewhere.org", "port": 143 if mod == "imap" else 25, "security": "none", "_custom": True}
    with pytest.raises(MailError, match="unencrypted over the internet. Choose SSL/TLS or STARTTLS"):
        if mod == "imap":
            imap.open_connection(server)
        else:
            smtp.check(server, "me", "pw", extra=False)


def test_a_reused_account_id_starts_with_nothing_in_memory(env, monkeypatch):
    """SQLite gives a removed account's id to the next one made: what FukuMail kept in memory
    for the old account (mail, folder names, counts, its IDLE watcher) must not reach it."""
    from fukumail.mail import sync
    monkeypatch.setattr(plugins, "call", lambda *a, **k: [])
    old = user("squatter@example.com", {"host": "imap.attacker.example"})
    aid = accounts.for_user(old)[0].id
    stopped = []
    watcher = SimpleNamespace(stop=lambda: stopped.append(aid), is_alive=lambda: True)
    monkeypatch.setitem(sync.manager.watchers, aid, watcher)
    service.raw_cache.put((aid, "INBOX", 1), (b"Subject: from the old server\r\n\r\nhi", []))
    service.raw_cache.put((aid + 1000, "INBOX", 1), (b"Subject: someone else\r\n\r\nhi", []))
    service._names_cache[aid] = (0, {"INBOX": "INBOX"})
    service._quota_cache[aid] = (0, {"account": aid, "known": False})
    service._unread_cache[(aid, "INBOX")] = (0, 3)
    service.remove_user(old)

    new = user("someone@example.com")
    assert accounts.for_user(new)[0].id == aid                 # the id was given out again
    assert service.raw_cache.get((aid, "INBOX", 1)) is None
    assert service.raw_cache.get((aid + 1000, "INBOX", 1))     # other accounts keep theirs
    assert aid not in service._names_cache and aid not in service._quota_cache
    assert (aid, "INBOX") not in service._unread_cache
    assert aid not in sync.manager.watchers and stopped == [aid]
    service.raw_cache.drop_account(aid + 1000)


def test_a_stopped_watcher_syncs_nothing(monkeypatch):
    from fukumail.mail import sync
    calls = []
    monkeypatch.setattr(sync, "sync_and_notify", lambda *a, **k: calls.append(a))
    w = sync.Watcher(SimpleNamespace(id=1, user_id=1))
    w._sync("INBOX")
    w.stop()
    w._sync("INBOX")
    assert len(calls) == 1
