"""SMTP sending (SSL, STARTTLS or plain) and building outgoing messages."""
import smtplib
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, getaddresses, make_msgid

from .imap import MailError, tls_context


def _open(server, verify=True, timeout=30):
    host, port, sec = server.get("host"), int(server.get("port") or 587), server.get("security", "starttls")
    if not host:
        raise MailError("No SMTP server configured. Ask your administrator to finish setup.")
    try:
        if sec == "ssl":
            conn = smtplib.SMTP_SSL(host, port, timeout=timeout, context=tls_context(verify))
        else:
            conn = smtplib.SMTP(host, port, timeout=timeout)
            conn.ehlo()
            if sec == "starttls":
                conn.starttls(context=tls_context(verify))
                conn.ehlo()
    except (OSError, smtplib.SMTPException) as exc:
        raise MailError(f"Can't reach SMTP server {host}:{port} ({exc})") from exc
    return conn


def send(account, msg: EmailMessage):
    conn = _open(account.smtp, account.tls_verify)
    try:
        if account.smtp.get("auth", True):
            conn.login(account.smtp.get("username") or account.username, account.password)
        refused = conn.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError("The SMTP server rejected the sign-in") from exc
    except smtplib.SMTPRecipientsRefused as exc:
        raise MailError("Every recipient was refused: " + ", ".join(exc.recipients)) from exc
    except smtplib.SMTPException as exc:
        raise MailError(f"Sending failed: {exc}") from exc
    finally:
        try:
            conn.quit()
        except Exception:
            pass
    return refused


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


def _addr_header(values):
    pairs = getaddresses([v for v in values or [] if v and v.strip()])
    return ", ".join(formataddr((n, a)) for n, a in pairs if a)


def build(account, sender, payload: dict, attachments=()):
    """sender: {"name", "email", "reply_to"} (see service.identity).
    payload: to/cc/bcc (lists of strings), subject, text, html (optional),
    in_reply_to, references. attachments: (filename, content_type, bytes)."""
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
    msg["User-Agent"] = "Halcyon Webmail"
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
    return any(v and v.strip() for key in ("to", "cc", "bcc") for v in payload.get(key) or [])
