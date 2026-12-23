"""Signing in to the mail server: which failures count as a wrong password, and passwords
that aren't ASCII."""
import base64
import socket
import socketserver
import threading
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response
from starlette.requests import Request
from test_custom_servers import env  # noqa: F401 - a fixture

from fukumail import api, service
from fukumail.mail import imap, smtp

PASSWORD = "κωδικός"
REAL_CONNECT = imap.connect


class Server(socketserver.ThreadingTCPServer):
    """A pretend IMAP or SMTP server. `answer` is what it says to a password: ok, no, busy
    or drop. It keeps every username and password it was given, as bytes."""
    daemon_threads = allow_reuse_address = True

    def __init__(self, kind, answer="ok", auth="PLAIN"):
        srv = self
        self.got = []

        class Imap(socketserver.StreamRequestHandler):
            def handle(self):
                self.wfile.write(b"* OK ready\r\n")
                for line in self.rfile:
                    tag, cmd = line.strip().split(b" ", 1)
                    if cmd.upper().startswith(b"CAPABILITY"):
                        self.wfile.write(b"* CAPABILITY IMAP4rev1" + (b" AUTH=PLAIN" if auth else b"") + b"\r\n" + tag + b" OK done\r\n")
                        continue
                    if cmd.upper().startswith(b"LOGOUT"):
                        return self.wfile.write(b"* BYE\r\n" + tag + b" OK done\r\n")
                    if cmd.upper().startswith(b"AUTHENTICATE"):
                        self.wfile.write(b"+ \r\n")
                        srv.got.append(base64.b64decode(self.rfile.readline()))
                    else:
                        srv.got.append(cmd)
                    if answer == "drop":
                        return None
                    self.wfile.write(tag + {"ok": b" OK in", "no": b" NO [AUTHENTICATIONFAILED] wrong",
                                            "busy": b" NO [UNAVAILABLE] later"}[answer] + b"\r\n")
                return None

        class Smtp(socketserver.StreamRequestHandler):
            def handle(self):
                self.wfile.write(b"220 ready\r\n")
                for line in self.rfile:
                    cmd = line.strip()
                    if cmd.startswith(b"ehlo"):
                        self.wfile.write(b"250-hi\r\n250 AUTH " + auth.encode() + b"\r\n")
                        continue
                    if cmd == b"quit":
                        return self.wfile.write(b"221 bye\r\n")
                    srv.got.append(base64.b64decode(cmd.split()[-1]))
                    if cmd.upper().startswith(b"AUTH LOGIN"):
                        self.wfile.write(b"334 UGFzc3dvcmQ6\r\n")
                        srv.got.append(base64.b64decode(self.rfile.readline()))
                    if answer == "drop":
                        return None
                    self.wfile.write({"ok": b"235 in", "no": b"535 wrong", "busy": b"454 later"}[answer] + b"\r\n")
                return None
        super().__init__(("127.0.0.1", 0), Imap if kind == "imap" else Smtp)
        self.server = {"host": "127.0.0.1", "port": self.server_address[1], "security": "none"}
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()


@pytest.fixture
def start():
    running = []

    def make(*args, **kwargs):
        running.append(Server(*args, **kwargs))
        return running[-1]
    yield make
    for srv in running:
        srv.shutdown()
        srv.server_close()


def closed_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return {"host": "127.0.0.1", "port": s.getsockname()[1], "security": "none"}


# --- the password -------------------------------------------------------------------

def test_imap_password_that_is_not_ascii(start):
    srv = start("imap")
    imap.connect(srv.server, "me@example.com", PASSWORD).logout()
    assert srv.got == [f"\0me@example.com\0{PASSWORD}".encode()]
    srv = start("imap", auth="")                       # no AUTH=PLAIN: LOGIN with UTF-8
    imap.connect(srv.server, "me@example.com", PASSWORD).logout()
    assert len(srv.got) == 1 and f'"{PASSWORD}"'.encode() in srv.got[0]


def test_smtp_password_that_is_not_ascii(start):
    srv = start("smtp")
    assert smtp.check(srv.server, "me@example.com", PASSWORD, extra=False)
    assert srv.got == [f"\0me@example.com\0{PASSWORD}".encode()]
    srv = start("smtp", auth="LOGIN")
    assert smtp.check(srv.server, "me@example.com", PASSWORD, extra=False)
    assert srv.got == [b"me@example.com", PASSWORD.encode()]


@pytest.mark.parametrize("password", ["a\r\nb", "a\0b", "\ud800"])
def test_password_no_server_can_take_is_refused_before_sending(start, password):
    a, b = start("imap"), start("smtp")
    with pytest.raises(imap.SignInRefused):
        imap.connect(a.server, "me@example.com", password)
    with pytest.raises(imap.SignInRefused):
        smtp.check(b.server, "me@example.com", password, extra=False)
    assert a.got == b.got == []


@pytest.mark.parametrize("password", ["pw", PASSWORD])
@pytest.mark.parametrize(("answer", "error"), [
    ("no", imap.SignInRefused), ("drop", imap.SignInUnclear), ("busy", imap.MailError)])
def test_what_the_server_says(start, answer, error, password):
    with pytest.raises(imap.MailError) as e:
        imap.connect(start("imap", answer).server, "me@example.com", password)
    assert type(e.value) is error
    with pytest.raises(imap.MailError) as e:
        smtp.check(start("smtp", answer).server, "me@example.com", password, extra=False)
    assert type(e.value) is error


def test_a_server_that_stops_answering(start, monkeypatch):
    real = imap.open_connection
    monkeypatch.setattr(imap, "open_connection", lambda server, verify=True: real(server, verify, timeout=0.3))
    with socket.create_server(("127.0.0.1", 0)) as s:
        def serve():
            c, _ = s.accept()
            c.sendall(b"* OK ready\r\n")
            tag = c.recv(1000).split()[0]
            c.sendall(b"* CAPABILITY IMAP4rev1\r\n" + tag + b" OK done\r\n")
            c.recv(1000)                                # LOGIN, and then nothing
            stop.wait(5)
            c.close()
        stop = threading.Event()
        threading.Thread(target=serve, daemon=True).start()
        with pytest.raises(imap.SignInUnclear):
            imap.connect({"host": "127.0.0.1", "port": s.getsockname()[1], "security": "none"}, "me", "pw")
        stop.set()


# --- what counts as a failed try ------------------------------------------------------

def try_sign_in(email="me@example.com", typed=None):
    body = api.LoginBody(email=email, password="pw", incoming=api.Server(**typed) if typed else None)
    request = Request({"type": "http", "method": "POST", "path": "/api/login", "headers": [], "client": ("198.51.100.7", 1)})
    try:
        api.login(body, request, Response())
        return 200
    except HTTPException as exc:
        return exc.status_code


def use(env, monkeypatch, server):  # noqa: F811
    monkeypatch.setattr(imap, "connect", REAL_CONNECT)
    api.config.data["mail"]["imap"] = server


def test_an_outage_locks_nobody_out(env, monkeypatch, start):  # noqa: F811
    use(env, monkeypatch, closed_port())
    assert [try_sign_in() for _ in range(35)] == [503] * 35
    use(env, monkeypatch, start("imap", "busy").server)
    assert [try_sign_in() for _ in range(6)] == [503] * 6
    use(env, monkeypatch, start("imap").server)
    assert try_sign_in() == 200                        # it is back


@pytest.mark.parametrize(("answer", "status"), [("no", 401), ("drop", 503)])
def test_wrong_passwords_still_count(env, monkeypatch, start, answer, status):  # noqa: F811
    """Also when the server hangs up instead of answering, or guessing would be free there."""
    use(env, monkeypatch, start("imap", answer).server)
    assert [try_sign_in() for _ in range(6)] == [status] * 5 + [429]


def test_typed_servers_that_do_not_answer_count_for_the_visitor(env, monkeypatch):  # noqa: F811
    use(env, monkeypatch, closed_port())
    api.config.data["mail"]["allow_custom_private"] = True
    tries = [try_sign_in(f"u{i}@example.com", typed=closed_port()) for i in range(31)]
    assert tries == [400] * 30 + [429]


def test_changing_the_password_during_an_outage(monkeypatch):
    acc = SimpleNamespace(id=1, incoming=closed_port(), username="me", tls_verify=True, protocol="imap")
    monkeypatch.setattr(service.accounts, "get", lambda *a: acc)
    monkeypatch.setattr(service.accounts, "set_password", lambda *a: pytest.fail("saved an unchecked password"))
    with pytest.raises(HTTPException) as e:
        service.change_password(SimpleNamespace(id=1, via="cookie"), 1, "new")
    assert e.value.status_code == 503 and "didn't accept" not in e.value.detail


@pytest.mark.parametrize(("answer", "error"), [("no", smtp.SignInRefused), ("busy", smtp.NotSent), ("drop", smtp.NotSent), (None, smtp.NotSent)])
def test_a_send_that_never_started_says_so(monkeypatch, start, answer, error):
    from fukumail.mail import accounts
    server = start("smtp", answer).server if answer else closed_port()
    monkeypatch.setattr(accounts, "outgoing", lambda *a: (server, "me", "pw", False))
    with pytest.raises(error):
        smtp.send(SimpleNamespace(tls_verify=True), None)
