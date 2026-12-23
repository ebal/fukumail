"""SMTP connections: SSL, STARTTLS or plain, the address that was checked, what each failure
from the server becomes, and that the connection is always closed."""
import smtplib
import types

import pytest

from fukumail.mail import accounts, smtp
from fukumail.mail.imap import MailError

PIN = "93.184.216.34"                      # public: plain passwords are refused there


class Conn:
    """smtplib.SMTP as the server answers it: `script` says what fails."""
    made = []

    def __init__(self, context=None, timeout=None, ssl=False):
        self.ssl, self.context, self.timeout, self.log, self.script = ssl, context, timeout, [], dict(Conn.script)
        self.esmtp_features = {"size": "", "auth": "PLAIN", "8bitmime": ""}
        Conn.made.append(self)

    def _step(self, name, *args):
        self.log.append((name, *args))
        fail = self.script.get(name)
        if fail:
            raise fail

    def connect(self, host, port):
        self._step("connect", host, port, self.pin)

    def ehlo(self):
        self._step("ehlo")

    def starttls(self, context=None):
        self._step("starttls")

    def login(self, user, password):
        self._step("login", user, password)

    def send_message(self, msg):
        self._step("send")
        return self.script.get("refused", {})

    def quit(self):
        self._step("quit")

    def close(self):
        self._step("close")


@pytest.fixture
def server(monkeypatch):
    Conn.made, Conn.script = [], {}
    monkeypatch.setattr(smtp, "_PinnedSMTP", lambda timeout: Conn(timeout=timeout))
    monkeypatch.setattr(smtp, "_PinnedSSL", lambda context, timeout: Conn(context, timeout, ssl=True))
    monkeypatch.setattr(smtp, "tls_context", lambda verify: ("tls", verify))
    monkeypatch.setattr(smtp, "server_pin", lambda server, port: PIN)
    monkeypatch.setattr(smtp, "public_address", lambda host, port, allow_private=False: PIN)
    return Conn


def steps(conn):
    return [s[0] for s in conn.log]


@pytest.mark.parametrize("security, port, ssl, expect", [
    ("ssl", 465, True, ["connect", "quit"]),
    ("starttls", 587, False, ["connect", "ehlo", "starttls", "ehlo", "quit"]),
    ("none", 25, False, ["connect", "ehlo", "quit"]),
])
def test_each_kind_of_connection(server, security, port, ssl, expect):
    out = smtp.probe({"host": "smtp.example.org", "port": port, "security": security}, verify=False)
    (conn,) = server.made
    assert (conn.ssl, steps(conn), out["capabilities"]) == (ssl, expect, "8bitmime auth size")
    assert conn.log[0][1:3] == ("smtp.example.org", port)


def test_no_server_configured(server):
    with pytest.raises(MailError, match="No SMTP server configured"):
        smtp.probe({"host": ""})


def test_a_server_that_cannot_be_reached(server):
    server.script = {"connect": ConnectionRefusedError("refused")}
    with pytest.raises(MailError, match=r"Can't reach SMTP server smtp.example.org:587 \(refused\)"):
        smtp.probe({"host": "smtp.example.org"})


SIGN_IN_FAILURES = [
    (smtplib.SMTPAuthenticationError(535, b"bad"), "rejected the sign-in for ann"),
    (smtplib.SMTPNotSupportedError("no AUTH"), "doesn't offer sign-in"),
    (smtplib.SMTPServerDisconnected("gone"), "closed the connection or stopped answering during sign-in"),
]


@pytest.mark.parametrize("error, says", SIGN_IN_FAILURES)
def test_check_says_why_signing_in_failed(server, error, says):
    server.script = {"login": error}
    with pytest.raises(MailError, match=says):
        smtp.check({"host": "smtp.example.org", "security": "ssl"}, "ann", "pw")
    assert steps(server.made[0])[-1] == "quit"


def test_check_signs_in_at_the_checked_address(server):
    assert smtp.check({"host": "smtp.example.org", "security": "ssl"}, "ann", "pw")
    assert server.made[0].log[:2] == [("connect", "smtp.example.org", 587, PIN), ("login", "ann", "pw")]
    assert smtp.check({"host": "smtp.example.org", "security": "ssl", "auth": False}, "ann", "pw", extra=False)
    assert "login" not in steps(server.made[1])


def test_check_never_sends_a_password_in_the_clear(server):
    with pytest.raises(MailError, match="unencrypted over the internet"):
        smtp.check({"host": "smtp.example.org", "security": "none"}, "ann", "pw")
    assert server.made == []


@pytest.fixture
def account(server, monkeypatch):
    route = {"server": {"host": "smtp.example.org", "port": 465, "security": "ssl"}, "extra": False}
    monkeypatch.setattr(accounts, "outgoing", lambda acc, sid=None: (route["server"], "ann", "pw", route["extra"]))
    acc = types.SimpleNamespace(id=4, tls_verify=True)
    acc.route = route
    return acc


@pytest.mark.parametrize("error, says", [
    (smtplib.SMTPAuthenticationError(535, b"bad"), "rejected the sign-in for ann. Check the sending password"),
    (smtplib.SMTPNotSupportedError("no AUTH"), "doesn't offer sign-in here"),
    (smtplib.SMTPServerDisconnected("gone"), "closed the connection or stopped answering during sign-in"),
])
def test_sending_says_why_signing_in_failed(account, server, error, says):
    server.script = {"login": error}
    with pytest.raises(MailError, match=says):
        smtp.send(account, smtp.EmailMessage())
    assert steps(server.made[0])[-1] == "quit"


def test_send_reports_refused_recipients(account, server):
    server.script = {"refused": {"bob@x.org": (550, b"No  such\r\n user")}}
    assert smtp.send(account, smtp.EmailMessage()) == [{"email": "bob@x.org", "reason": "550 No such user"}]
    assert steps(server.made[0]) == ["connect", "login", "send", "quit"]


@pytest.mark.parametrize("error, says", [
    (smtplib.SMTPRecipientsRefused({"a@x.org": (550, b"no"), "b@x.org": (550, b"no")}), "Every recipient was refused: a@x.org, b@x.org"),
    (smtplib.SMTPDataError(554, b"spam"), "Sending failed"),
])
def test_send_failures(account, server, error, says):
    server.script = {"send": error, "quit": smtplib.SMTPServerDisconnected("gone")}
    with pytest.raises(MailError, match=says):
        smtp.send(account, smtp.EmailMessage())


def test_a_server_someone_added_is_checked_and_needs_no_sign_in(account, server):
    account.route.update(server={"host": "smtp.example.org", "port": 25, "security": "none", "auth": False}, extra=True)
    smtp.send(account, smtp.EmailMessage())                                   # no password: plain is fine
    assert steps(server.made[0]) == ["connect", "ehlo", "send", "quit"]
    account.route["server"]["auth"] = True
    with pytest.raises(MailError, match="unencrypted"):
        smtp.send(account, smtp.EmailMessage())


def test_closing_after_a_quit_that_fails(server):
    conn = Conn()
    conn.script = {"quit": OSError("reset")}
    smtp._quit(conn)
    conn.script["close"] = OSError("reset")
    smtp._quit(conn)
    assert steps(conn) == ["quit", "close", "quit", "close"]
    Conn.script = {"quit": OSError("reset")}
    assert smtp.probe({"host": "smtp.example.org"})["ok"]                    # a quit that fails is no failure


def test_cc_and_a_forwarded_message_as_a_file():
    acc = types.SimpleNamespace(email="me@example.com")
    msg = smtp.build(acc, {"email": "me@example.com"}, {"to": ["a@x.org"], "cc": ["b@x.org"], "subject": "Fwd", "text": "x"},
                     [("old.eml", "message/rfc822", b"Subject: old\r\n\r\nhi")])
    assert msg["Cc"] == "b@x.org"
    (part,) = list(msg.iter_attachments())
    assert part.get_content_type() == "application/octet-stream" and part.get_filename() == "old.eml"
