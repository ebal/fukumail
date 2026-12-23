"""SMTP sending (SSL, STARTTLS or plain) and building outgoing messages."""
import base64
import re
import smtplib
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid

from ..errors import BadInput
from ..net import BlockedAddress, blocked, resolve
from ..timing import measure
from .imap import (MailError, SignInRefused, SignInUnclear, cert_name_hint, check_credentials, security_of,
                   server_pin, tls_context)


# Seconds for uploading a message, and again for the server's answer to it. Large attachments
# take time, and so do the virus and spam checks many servers run before they answer (RFC 5321
# asks for 10 minutes). Connecting and signing in have their own, short limit.
DATA_TIMEOUT = 300


class _Pinned:
    """Connects to an address checked beforehand, while TLS still checks the host name."""
    pin = None
    _step = None                   # while sending a message: "go" (may we?), then "done" (is it taken?)
    handed_over = False            # the server has the whole message: it may go out, whatever it answers

    def data(self, msg):
        self._step = "go"
        try:
            return super().data(msg)
        finally:
            self._step = None

    def getreply(self):
        if self._step == "done":
            self.handed_over = True
        if self._step != "go":
            return super().getreply()
        answer = super().getreply()
        if self.sock:
            self.sock.settimeout(DATA_TIMEOUT)
        self._step = "done"
        return answer

    def _get_socket(self, host, port, timeout):
        return super()._get_socket(self.pin or host, port, timeout)


class _PinnedSMTP(_Pinned, smtplib.SMTP):
    pass


class _PinnedSSL(_Pinned, smtplib.SMTP_SSL):
    pass


def public_address(host, port, allow_private=False):
    """The address to connect to for a server someone added themselves. Refuses addresses
    on private networks (unless the administrator allows them), so the form can't be used
    to reach machines next to FukuMail."""
    try:
        return resolve(host, port, allow_private)
    except BlockedAddress as exc:
        raise MailError(f"{exc}, which your administrator doesn't allow for your own servers" if "private" in str(exc)
                        else f"Can't find the server {host}") from exc


def refuse_plaintext_password(server, pin):
    """A sending server someone added (or typed at sign-in) must not get the password
    unencrypted over the internet. Judged on `pin`, the address FukuMail is about to connect to, so a name that
    resolves differently the second time can't slip past. Also covers servers saved before
    this rule existed: they are checked each time they are used."""
    if server.get("auth", True) and security_of(server, "starttls") == "none" and pin and not blocked(pin):
        fix = "Choose SSL/TLS or STARTTLS." if server.get("_custom") else \
            "Edit this sending server in Settings → Accounts and choose SSL/TLS or STARTTLS."
        raise MailError(f"{server.get('host')} would get your password unencrypted over the internet. {fix}")


def _open(server, verify=True, timeout=30, pin=None):
    host, port, sec = server.get("host"), int(server.get("port") or 587), security_of(server, "starttls")
    if not host:
        raise MailError("No SMTP server configured. Ask your administrator to finish setup.")
    try:
        if sec == "ssl":
            conn = _PinnedSSL(context=tls_context(verify), timeout=timeout)
            conn.pin = pin
            conn.connect(host, port)
        else:
            conn = _PinnedSMTP(timeout=timeout)
            conn.pin = pin
            conn._host = host
            conn.connect(host, port)
            conn.ehlo()
            if sec == "starttls":
                conn.starttls(context=tls_context(verify))
                conn.ehlo()
    except (OSError, smtplib.SMTPException) as exc:
        hint = cert_name_hint(host, exc)
        raise MailError(f"Can't reach SMTP server {host}:{port} ({exc})" + (f" {hint}" if hint else "")) from exc
    return conn


def _sign_in(conn, server, username, password):
    """conn.login, which takes only ASCII; other passwords go as UTF-8."""
    check_credentials(username, password)
    try:
        if f"{username}{password}".isascii():
            conn.login(username, password)
            return
        conn.ehlo_or_helo_if_needed()
        if not conn.has_extn("auth"):
            raise smtplib.SMTPNotSupportedError("SMTP AUTH extension not supported by server.")

        def b64(text):
            return base64.b64encode(text.encode()).decode()
        if "PLAIN" in conn.esmtp_features["auth"].upper().split():
            code, answer = conn.docmd("AUTH", "PLAIN " + b64(f"\0{username}\0{password}"))
        else:
            code, answer = conn.docmd("AUTH", "LOGIN " + b64(username))
            if code == 334:
                code, answer = conn.docmd(b64(password))
        if code not in (235, 503):               # 503: already signed in
            raise smtplib.SMTPAuthenticationError(code, answer)
    except smtplib.SMTPAuthenticationError as exc:
        if 400 <= exc.smtp_code < 500:           # a passing problem: it couldn't check the password
            raise MailError(f"{server['host']} can't check passwords right now. Try again in a few minutes.") from exc
        raise
    except (OSError, smtplib.SMTPServerDisconnected) as exc:
        if isinstance(exc, smtplib.SMTPException) and not isinstance(exc, smtplib.SMTPServerDisconnected):
            raise                                # SMTPException is an OSError too
        raise SignInUnclear(f"{server['host']} closed the connection or stopped answering during sign-in. "
                            "Check the sending password, or try again in a few minutes.") from exc


class NotSent(MailError):
    """The message didn't go out, for a reason that may pass: the sending server couldn't be
    reached or signed in to, or said to try later. Nothing went out, so trying again can't send the message twice."""


class Unconfirmed(MailError):
    """The server got the whole message and never said whether it took it: it may have gone
    out. Sending it again could deliver it twice."""


def _connect(account, server_id=None):
    """Opens and signs in to the account's sending server (its default, or server_id)."""
    from .accounts import outgoing
    from ..config import config
    server, username, password, extra = outgoing(account, server_id)
    port = int(server.get("port") or 587)
    pin = public_address(server["host"], port, bool(config.get("mail.user_smtp.allow_private"))) if extra else server_pin(server, port)
    if extra or server.get("_custom"):     # a server someone added, or typed at sign-in
        refuse_plaintext_password(server, pin)
    conn = _open(server, account.tls_verify, pin=pin)
    try:
        if server.get("auth", True):
            _sign_in(conn, server, username, password)
    except MailError:
        _quit(conn)
        raise
    except smtplib.SMTPAuthenticationError as exc:
        _quit(conn)
        raise SignInRefused(f"{server['host']} rejected the sign-in for {username}. Check the sending password in Settings → Accounts.") from exc
    except smtplib.SMTPNotSupportedError as exc:
        _quit(conn)
        raise MailError(f"{server['host']} doesn't offer sign-in here. Turn off \"Sign in\" for this server, or use STARTTLS or SSL/TLS.") from exc
    except smtplib.SMTPException as exc:
        _quit(conn)
        raise MailError(f"Signing in to {server['host']} failed: {exc}") from exc
    return conn


def _quit(conn):
    try:
        conn.quit()
    except Exception:
        try:
            conn.close()
        except Exception:
            pass


@measure("smtp")
def check(server, username, password, verify=True, allow_private=False, extra=True):
    """Connects and signs in, without sending: is this server, username and password right?"""
    port = int(server.get("port") or 587)
    pin = public_address(server["host"], port, allow_private) if extra else server_pin(server, port)
    if extra or server.get("_custom"):     # a server someone added, or typed at sign-in
        refuse_plaintext_password(server, pin)
    conn = _open(server, verify, timeout=15, pin=pin)
    try:
        if server.get("auth", True):
            _sign_in(conn, server, username, password)
    except smtplib.SMTPAuthenticationError as exc:
        raise SignInRefused(f"{server['host']} rejected the sign-in for {username}: wrong username or password") from exc
    except smtplib.SMTPNotSupportedError as exc:
        raise MailError(f"{server['host']} doesn't offer sign-in on this connection. Try STARTTLS or SSL/TLS, or turn off \"Sign in\".") from exc
    except smtplib.SMTPException as exc:
        raise MailError(f"Signing in to {server['host']} failed: {exc}") from exc
    finally:
        _quit(conn)
    return True


@measure("smtp")
def send(account, msg: EmailMessage, server_id=None):
    """Send it. Returns the recipients the server refused while it took the message for the
    others: [{"email", "reason"}], empty when everyone was accepted."""
    try:
        conn = _connect(account, server_id)
    except SignInRefused:
        raise
    except MailError as exc:
        raise NotSent(str(exc)) from exc
    try:
        refused = conn.send_message(msg)
    except smtplib.SMTPRecipientsRefused as exc:
        later = all(400 <= code < 500 for code, _ in exc.recipients.values())     # "try again later"
        raise (NotSent if later else MailError)("Every recipient was refused: " + ", ".join(exc.recipients)) from exc
    except smtplib.SMTPResponseException as exc:
        raise (NotSent if 400 <= exc.smtp_code < 500 else MailError)(f"Sending failed: {exc}") from exc
    except smtplib.SMTPServerDisconnected as exc:
        if conn.handed_over:
            raise Unconfirmed("The mail server didn't confirm that it took your message") from exc
        raise NotSent(f"Sending failed: {exc}") from exc
    except smtplib.SMTPException as exc:
        raise MailError(f"Sending failed: {exc}") from exc
    finally:
        try:
            conn.quit()
        except Exception:
            pass
    return [{"email": addr, "reason": _reason(answer)} for addr, answer in refused.items()]


def _reason(answer):
    """A server's answer, (code, bytes), as one short line."""
    code, text = answer
    text = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)
    return " ".join(f"{code} {text}".split())[:200]


@measure("smtp")
def probe(server, verify=True):
    started = time.time()
    conn = _open(server, verify, timeout=10)
    try:
        caps = " ".join(sorted(conn.esmtp_features.keys()))
    finally:
        try:
            conn.quit()
        except Exception:
            pass
    return {"ok": True, "ms": int((time.time() - started) * 1000), "capabilities": caps}


_ADDRESS_FIELDS = ("to", "cc", "bcc")
_HEADER_FIELDS = ("subject", "in_reply_to", "references")
_REF_FIELDS = ("reply_of", "forward_of")
_SEND_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
_LINE_BREAK = re.compile(r"[\r\n\0]")


def check_payload(payload):
    """Refuse a message of the wrong shape with BadInput (a 400), not a 500 from deep inside
    the email package: recipients are lists of text, the header fields are text without a
    line break (a header can't carry one), the body is text, and the message replied to or
    forwarded, the draft and the sending server are named properly. Everything is checked
    before sending: an error once the mail is out would invite sending it again."""
    if not isinstance(payload, dict):
        raise BadInput("The message must be a JSON object")
    for key in _ADDRESS_FIELDS:
        values = payload.get(key)
        if values is None:
            continue
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise BadInput(f"{key} must be a list of addresses")
        if any(_LINE_BREAK.search(v) for v in values):
            raise BadInput(f"An address in {key} contains a line break")
    for key in _HEADER_FIELDS:
        value = payload.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            raise BadInput(f"{key} must be text")
        if _LINE_BREAK.search(value):
            raise BadInput("The subject can't contain a line break" if key == "subject"
                           else f"{key} can't contain a line break")
    if not isinstance(payload.get("text") or "", str):
        raise BadInput("text must be text")
    for key in _REF_FIELDS:
        ref = payload.get(key)
        if ref and not (isinstance(ref, dict) and _whole(ref.get("account")) and _whole(ref.get("uid"))
                        and isinstance(ref.get("folder"), str) and ref["folder"]):
            raise BadInput(f"{key} must name a message: account, folder and uid")
    for key in ("draft_uid", "smtp"):
        if payload.get(key) not in (None, "") and not _whole(payload[key]):
            raise BadInput(f"{key} must be a number")
    send_id = payload.get("send_id")
    if send_id is not None and not (isinstance(send_id, str) and _SEND_ID.fullmatch(send_id)):
        raise BadInput("send_id must be 8 to 64 letters, digits, - or _")
    return payload


def _whole(value):
    """A whole number, or text that is one."""
    return isinstance(value, int) or (isinstance(value, str) and value.isdecimal())


_BARE_COMMA = re.compile(r'([^"<>@,]*,[^"<>@]*)<([^<>]+)>')


def recipient(name, email) -> str:
    """A name and an address as one recipient. The name is quoted: without quotes,
    "Doe, John <j@x.org>" is two recipients."""
    name = " ".join((name or "").split())
    return '"{}" <{}>'.format(re.sub(r'(["\\])', r"\\\1", name), email) if name else email


def _addr_header(values):
    values = [v.strip() for v in values or [] if v and v.strip()]
    # A comma in a name without quotes: no "@" before it, so it can't be a list of addresses.
    bare = (_BARE_COMMA.fullmatch(v) for v in values)
    pairs = getaddresses([recipient(m.group(1), m.group(2)) if m else v for m, v in zip(bare, values, strict=True)])
    return ", ".join(formataddr((n, a)) for n, a in pairs if a)


def build(account, sender, payload: dict, attachments=()):
    """sender: {"name", "email", "reply_to"} (see service.identity).
    payload: to/cc/bcc (lists of strings), subject, text, html (optional),
    in_reply_to, references. attachments: (filename, content_type, bytes)."""
    check_payload(payload)
    if isinstance(sender, str):          # older callers passed just a display name
        sender = {"name": sender, "email": account.email}
    from_addr = sender.get("email") or account.email
    msg = EmailMessage()
    msg["From"] = formataddr((sender.get("name") or "", from_addr))
    if sender.get("reply_to"):
        msg["Reply-To"] = sender["reply_to"]
    to, cc, bcc = _addr_header(payload.get("to")), _addr_header(payload.get("cc")), _addr_header(payload.get("bcc"))
    if to:
        msg["To"] = to
    if cc:
        msg["Cc"] = cc
    if bcc:
        msg["Bcc"] = bcc
    msg["Subject"] = payload.get("subject") or ""
    msg["Date"] = formatdate(localtime=True)
    domain = from_addr.split("@")[-1] if "@" in from_addr else None
    msg["Message-ID"] = make_msgid(domain=domain)
    if payload.get("in_reply_to"):
        msg["In-Reply-To"] = payload["in_reply_to"]
        refs = (payload.get("references") or "").split()
        if payload["in_reply_to"] not in refs:
            refs.append(payload["in_reply_to"])
        msg["References"] = " ".join(refs[-20:])
    msg["User-Agent"] = "FukuMail"
    msg.set_content(payload.get("text") or "")
    if payload.get("html"):
        msg.add_alternative(payload["html"], subtype="html")
    for filename, ctype, data in attachments:
        maintype, _, subtype = (ctype or "application/octet-stream").partition("/")
        if maintype == "message" and subtype == "rfc822":
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream", filename=filename)
    return msg


def recipients_present(payload):
    check_payload(payload)
    return any(v and v.strip() for key in ("to", "cc", "bcc") for v in payload.get(key) or [])
