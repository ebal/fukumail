"""The mail API through its routes. An attachment is a stranger's file: only a few kinds
are shown in the browser, anything else is a download the browser can't run (HTML, SVG),
under a sandbox, with a file name that can't add headers. Signing in on the configured
server sets the session, and a wrong password counts as a failed try.
(Signing in with servers the visitor typed is in test_custom_servers.py.)"""
import base64
from urllib.parse import quote

import pytest
from conftest import ROOT, asgi, close_every_connection  # noqa: F401  (ROOT puts the app on sys.path)
from fastapi import FastAPI

from fukumail import api, db, security, service  # noqa: E402
from fukumail.mail.imap import SignInRefused  # noqa: E402

ACC = type("Acc", (), {"id": 1, "email": "me@example.com", "display_name": "Me"})()

FILES = [  # (content type, file name, bytes)
    ("text/html", "page.html", b"<script>alert(1)</script>"),
    ("image/svg+xml", "logo.svg", b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>'),
    ("image/png", "photo.png", b"\x89PNG\r\n\x1a\n"),
    ("application/pdf", "report.pdf", b"%PDF-1.4"),
    ("text/plain", 'a"b\r\nSet-Cookie: x=1.txt', b"hello"),
]


def _message():
    parts = b"".join(                                     # RFC 2231 names, so quotes and line breaks get through
        b"--b\r\nContent-Type: " + ctype.encode() + b"\r\nContent-Transfer-Encoding: base64\r\n"
        b"Content-Disposition: attachment; filename*=utf-8''" + quote(name).encode() + b"\r\n\r\n"
        + base64.b64encode(data) + b"\r\n" for ctype, name, data in FILES)
    return (b'From: m@example.com\r\nSubject: files\r\nMIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary="b"\r\n\r\n'
            b"--b\r\nContent-Type: text/plain\r\n\r\nsee attached\r\n" + parts + b"--b--\r\n")


@pytest.fixture
def app(tmp_path, monkeypatch):
    close = close_every_connection(monkeypatch)
    monkeypatch.setenv("APP_SECRET", "x" * 40)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
    monkeypatch.setattr(service, "_backend", lambda user, account_id: (ACC, None))
    monkeypatch.setattr(service, "_raw", lambda acc, be, folder, uid: (_message(), ()))
    for limiter in (security.user_limiter, security.visitor_limiter):
        monkeypatch.setattr(limiter, "_fails", {})
    a = FastAPI()
    a.include_router(api.router)
    yield a
    close()
    db._local.conn = None


def fetch(app, part, inline=0):
    cookie = (b"cookie", f"{security.SESSION_COOKIE}={security.create_session(1, 'user', 1)}".encode())
    query = f"account=1&folder=INBOX&uid=7&part={part}&inline={inline}".encode()
    status, headers, body = asgi(app, "GET", "/api/attachment", query, [cookie])
    assert status == 200
    return headers, body


@pytest.mark.parametrize("part, inline, media, shown", [
    (1, 1, "application/octet-stream", "attachment"),     # HTML: never a page of FukuMail's
    (2, 1, "image/svg+xml", "attachment"),                # SVG can run scripts: a download only
    (3, 1, "image/png", "inline"),
    (3, 0, "image/png", "attachment"),                    # shown only when asked to
    (4, 1, "application/pdf", "inline"),
])
def test_only_safe_kinds_are_shown_and_none_can_run(app, part, inline, media, shown):
    headers, body = fetch(app, part, inline)
    assert headers["content-type"].split(";")[0] == media
    assert headers["content-disposition"].startswith(shown + ";")
    assert headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in headers["content-security-policy"] and "default-src 'none'" in headers["content-security-policy"]
    assert body == FILES[part - 1][2]


def test_a_file_name_cannot_add_headers(app):
    headers, _ = fetch(app, 5)
    assert "set-cookie" not in headers
    assert headers["content-disposition"] == "attachment; filename*=UTF-8''a_b__Set-Cookie%3A%20x%3D1.txt"


def test_a_part_that_isnt_there_is_404(app):
    cookie = (b"cookie", f"{security.SESSION_COOKIE}={security.create_session(1, 'user', 1)}".encode())
    assert asgi(app, "GET", "/api/attachment", b"account=1&folder=INBOX&uid=7&part=99", [cookie])[0] == 404


class _Conn:
    def logout(self):
        pass


def test_signing_in_sets_the_session(app, monkeypatch):
    seen = []
    monkeypatch.setattr(api.imapmod, "connect", lambda server, user, password, verify: seen.append((user, password)) or _Conn())
    status, headers, _ = asgi(app, "POST", "/api/login", json={"email": "Ada@Example.org", "password": "pw"})
    assert status == 200 and seen == [("Ada@Example.org", "pw")]          # the server gets it as typed
    token = headers["set-cookie"].split(";")[0].split("=", 1)[1]
    assert security._session_user_id(token, "user") == db.one("SELECT id FROM users WHERE email='ada@example.org'")["id"]


def test_a_wrong_password_is_401_and_counts(app, monkeypatch):
    def refuse(server, user, password, verify):
        raise SignInRefused("Wrong email or password")
    monkeypatch.setattr(api.imapmod, "connect", refuse)
    status, headers, body = asgi(app, "POST", "/api/login", json={"email": "ada@example.org", "password": "nope"})
    assert status == 401 and b"Wrong email or password" in body and "set-cookie" not in headers
    assert security.user_limiter._fails and security.visitor_limiter._fails
    assert asgi(app, "POST", "/api/login", json={"email": "ada@example.org", "password": ""})[0] == 400


def cookie():
    return (b"cookie", f"{security.SESSION_COOKIE}={security.create_session(1, 'user', 1)}".encode())


def test_a_second_step_is_asked_for_and_a_wrong_code_counts(app, monkeypatch):
    monkeypatch.setattr(api.imapmod, "connect", lambda *a: _Conn())
    monkeypatch.setattr(service, "second_step", lambda user_id, protocol, incoming, username, code:
                        "" if code == "123456" else "Enter the code from your authenticator app")
    login = {"email": "me@example.com", "password": "pw"}
    status, headers, body = asgi(app, "POST", "/api/login", json=login)
    assert status == 428 and b"authenticator" in body and "set-cookie" not in headers
    assert not security.user_limiter._fails                       # asking is not a failure
    assert asgi(app, "POST", "/api/login", json={**login, "code": "000000"})[0] == 428
    assert security.user_limiter._fails                           # a wrong code is
    assert asgi(app, "POST", "/api/login", json={**login, "code": "123456"})[0] == 200


def test_a_sending_password_that_fails_stops_the_sign_in(app, monkeypatch):
    monkeypatch.setattr(api.imapmod, "connect", lambda *a: _Conn())
    monkeypatch.setattr(api.config, "get", lambda key, default=None: {"mail.smtp": {"host": "smtp.example.org"}}.get(key, default))

    def refuse(server, user, password, verify, extra=True):
        raise SignInRefused("535 Authentication failed")
    monkeypatch.setattr(api.smtpmod, "check", refuse)
    status, _, body = asgi(app, "POST", "/api/login", json={"email": "me@example.com", "password": "pw", "smtp_password": "x"})
    assert status == 401 and b"Reading mail works, but sending doesn't: 535" in body


def _form(message, *files):
    parts = [b'--f\r\nContent-Disposition: form-data; name="message"\r\n\r\n' + message + b"\r\n"]
    parts += [b'--f\r\nContent-Disposition: form-data; name="attachments"; filename="' + name + b'"\r\n'
              b"Content-Type: " + ctype + b"\r\n\r\n" + data + b"\r\n" for name, ctype, data in files]
    return b"".join(parts) + b"--f--\r\n", (b"content-type", b"multipart/form-data; boundary=f")


@pytest.mark.parametrize("path, called", [("/api/send", "send"), ("/api/drafts", "save_draft")])
def test_the_compose_form_reaches_the_service_with_its_files(app, monkeypatch, path, called):
    got = []
    monkeypatch.setattr(service, called, lambda user, payload, uploads, *a: got.append((user.id, payload, uploads)) or {"ok": True})
    body, ctype = _form(b'{"to": ["ada@example.org"], "subject": "hi"}', (b"a.txt", b"text/plain", b"one"), (b"b.png", b"image/png", b"\x89PNG"))
    assert asgi(app, "POST", path, headers=[cookie(), ctype, (b"x-fukumail", b"1")], body=body)[0] == 200
    assert got == [(1, {"to": ["ada@example.org"], "subject": "hi"}, [("a.txt", "text/plain", b"one"), ("b.png", "image/png", b"\x89PNG")])]
    body, ctype = _form(b"{not json")
    status, _, text = asgi(app, "POST", path, headers=[cookie(), ctype, (b"x-fukumail", b"1")], body=body)
    assert status == 400 and b"Invalid message JSON" in text


def test_the_list_opens_the_first_account_when_none_is_named(app, monkeypatch):
    got = []
    monkeypatch.setattr(service, "list_messages", lambda user, account, folder, *a, **k: got.append((account, folder)) or {"messages": []})
    monkeypatch.setattr(api.accounts, "for_user", lambda uid: [type("A", (), {"id": 4})(), type("A", (), {"id": 9})()])
    for query in (b"folder=INBOX", b"folder=__unified_inbox", b"folder=INBOX&account=9"):
        assert asgi(app, "GET", "/api/messages", query, [cookie()])[0] == 200
    assert got == [(4, "INBOX"), (None, "__unified_inbox"), (9, "INBOX")]
    monkeypatch.setattr(api.accounts, "for_user", lambda uid: [])
    assert asgi(app, "GET", "/api/messages", b"folder=INBOX", [cookie()])[0] == 404


def test_counts_only_tokens_are_held_to_their_rate(app, monkeypatch):
    checked = []
    monkeypatch.setattr(api.tokens.counts_limit, "check", lambda uid: checked.append(uid))
    monkeypatch.setattr(service, "unread_counts", lambda user, account, folders: {"INBOX": 3})
    monkeypatch.setattr(api, "current_user", None, raising=False)
    from fukumail.security import User
    for access, expected in (("counts", [1]), (None, [])):
        checked.clear()
        user = User(id=1, email="me@example.com", display_name="", via="token", access=access)
        assert api.get_unread(folder=["INBOX"], account=None, user=user) == {"INBOX": 3}
        assert checked == expected


def test_sync_now_forgets_only_this_persons_accounts(app, monkeypatch):
    monkeypatch.setattr(api.accounts, "for_user", lambda uid: [type("A", (), {"id": 4})()])
    monkeypatch.setattr(api.sync.manager, "last_sync", {4: 100.0, 5: 100.0})
    api.sync.manager.wake.clear()
    assert asgi(app, "POST", "/api/sync/run", headers=[cookie(), (b"x-fukumail", b"1")])[0] == 200
    assert api.sync.manager.last_sync == {5: 100.0} and api.sync.manager.wake.is_set()


def test_live_updates_stream_events_until_bye(app, monkeypatch):
    import asyncio
    queue = asyncio.Queue()
    for event in ({"type": "mail", "account": 1, "folder": "INBOX", "new": 2}, {"type": "bye"}):
        queue.put_nowait(event)
    sub = type("Sub", (), {"queue": queue, "user_id": 1})()
    gone = []
    monkeypatch.setattr(api.sync.bus, "subscribe", lambda uid: sub)
    monkeypatch.setattr(api.sync.bus, "unsubscribe", lambda s: gone.append(s))
    status, headers, body = asgi(app, "GET", "/api/events", headers=[cookie()])
    assert status == 200 and headers["content-type"].startswith("text/event-stream") and headers["cache-control"] == "no-store"
    assert body.decode() == ('retry: 5000\nevent: hello\ndata: {}\n\n'
                             'event: mail\ndata: {"type": "mail", "account": 1, "folder": "INBOX", "new": 2}\n\n')
    assert gone == [sub]                                          # the subscription ends with the stream
    monkeypatch.setattr(api.config, "get", lambda key, default=None: False if key == "sync.push" else default)
    assert asgi(app, "GET", "/api/events", headers=[cookie()])[0] == 404
