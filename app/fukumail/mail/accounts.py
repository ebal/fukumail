"""Mail accounts: server settings, stored credentials and the backend to use."""
import json
import time
from dataclasses import dataclass, field

from fastapi import HTTPException

from .. import db
from ..config import config
from ..errors import BadInput
from .. import security
from ..security import decrypt, encrypt  # noqa: F401  (decrypt is used by service.py too)
from .imap import ImapBackend

# Where stored secrets live, so read_secret knows what it may rewrite.
_SECRET_SLOTS = {("accounts", "secret"), ("accounts", "smtp_secret"), ("smtp_servers", "secret")}


def read_secret(table, row_id, column, value):
    """The text of a stored secret. Blobs from before the HKDF key are decrypted with the
    old one and rewritten to the new one here, on first read, so the migration finishes
    without a sweep over every table. table and column come from call sites, never input."""
    text, legacy = security.decrypt_legacy(value)
    if legacy and (table, column) in _SECRET_SLOTS:
        db.run(f"UPDATE {table} SET {column}=? WHERE id=?", (security.encrypt(text), row_id))
    return text


@dataclass
class Account:
    id: int
    user_id: int
    email: str
    username: str
    protocol: str
    custom_incoming: dict = field(default_factory=dict)
    custom_smtp: dict = field(default_factory=dict)
    secret: bytes = b""
    smtp_username: str = ""
    smtp_secret: bytes = None       # None: the account's own SMTP server uses the mail password
    smtp_default: int = 0           # 0: the account's own SMTP server, else smtp_servers.id
    _password: str = None

    @property
    def password(self):
        if self._password is None:
            self._password = read_secret("accounts", self.id, "secret", self.secret)
        return self._password

    # A server typed at sign-in comes back marked "_custom": connections to it get the
    # private-address check (imap.server_pin). The marker is never stored.
    @property
    def incoming(self):
        if self.custom_incoming.get("host"):
            return {**self.custom_incoming, "_custom": True}
        return dict(config.get(f"mail.{self.protocol}", {}))

    @property
    def smtp(self):
        if self.custom_smtp.get("host"):
            return {**self.custom_smtp, "_custom": True}
        return dict(config.get("mail.smtp", {}))

    @property
    def tls_verify(self):
        return bool(config.get("mail.tls_verify", True))

    def public(self):
        # The sending servers (names only) let Settings offer them per "From" address.
        servers = [{"id": 0, "label": own_label(self)}] + [{"id": r["id"], "label": r["label"]} for r in smtp_rows(self.id)]
        return {"id": self.id, "email": self.email, "protocol": self.protocol,
                "smtp_servers": servers, "smtp_default": self.smtp_default}


def own_label(acc):
    host = acc.smtp.get("host") or ""
    return f"Your mail server ({host})" if host else "Your mail server"


def _from_row(row):
    return Account(row["id"], row["user_id"], row["email"], row["username"], row["protocol"],
                   json.loads(row["incoming"] or "{}"), json.loads(row["smtp"] or "{}"), row["secret"],
                   row["smtp_username"] or "", row["smtp_secret"], row["smtp_default"] or 0)


def smtp_rows(account_id):
    return db.q("SELECT * FROM smtp_servers WHERE account_id=? ORDER BY id", (account_id,))


def smtp_row(account_id, server_id):
    row = db.one("SELECT * FROM smtp_servers WHERE id=? AND account_id=?", (server_id, account_id))
    if not row:
        raise HTTPException(404, "Sending server not found")
    return row


def outgoing(acc: "Account", server_id=None):
    """Where and how to send: (server settings, username, password, extra). server_id None
    means the account's default; a server that no longer exists falls back to the default.
    extra is True for a server the person added (connections to it get the address check)."""
    sid = acc.smtp_default if server_id in (None, "") else int(server_id)
    row = db.one("SELECT * FROM smtp_servers WHERE id=? AND account_id=?", (sid, acc.id)) if sid else None
    if sid and not row and server_id not in (None, ""):
        return outgoing(acc, None)
    if not row:
        server = acc.smtp
        username = acc.smtp_username or server.get("username") or acc.username
        password = read_secret("accounts", acc.id, "smtp_secret", acc.smtp_secret) if acc.smtp_secret else acc.password
        return server, username, password, False
    server = {"host": row["host"], "port": row["port"], "security": row["security"], "auth": bool(row["auth"])}
    password = read_secret("smtp_servers", row["id"], "secret", row["secret"]) if row["secret"] else acc.password
    return server, row["username"] or acc.username, password, True


def for_user(user_id):
    return [_from_row(r) for r in db.q("SELECT * FROM accounts WHERE user_id=? ORDER BY id", (user_id,))]


def get(user_id, account_id) -> Account:
    row = db.one("SELECT * FROM accounts WHERE id=? AND user_id=?", (account_id, user_id))
    if not row:
        raise HTTPException(404, "Account not found")
    return _from_row(row)


NO_POP3 = "FukuMail no longer supports POP3. Sign in again with your IMAP server to keep using this address."


def backend(account: Account):
    if account.protocol != "imap":          # a POP3 account from before 0.31
        raise BadInput(NO_POP3)
    return ImapBackend(account)


def _server_key(protocol, server):
    port = int(server.get("port") or (993 if protocol == "imap" else 995))
    return protocol, (server.get("host") or "").strip().lower().rstrip("."), port


def signs_in_elsewhere(email, protocol, incoming) -> bool:
    """True when `email` is already a FukuMail user who reads mail through a different server
    than `incoming` (a server typed at sign-in; empty: the administrator's own). FukuMail
    knows people by address, so a password checked by someone else's server must not open
    that person's FukuMail: their tokens, sending servers and saved passwords. Moving to a
    new server then needs the administrator (Admin → Users: delete the user)."""
    row = db.one("SELECT a.protocol, a.incoming FROM accounts a JOIN users u ON u.id = a.user_id "
                 "WHERE u.email=? AND a.email=?", (email, email))
    if not row:
        return False
    stored = json.loads(row["incoming"] or "{}")
    if not stored.get("host"):
        stored = dict(config.get(f"mail.{row['protocol']}", {}))
    if not (incoming or {}).get("host"):
        incoming = dict(config.get(f"mail.{protocol}", {}))
    if row["protocol"] != "imap":           # POP3, removed in 0.31: the same server may move to IMAP
        return _server_key("imap", stored)[1] != _server_key(protocol, incoming)[1]
    return _server_key(row["protocol"], stored) != _server_key(protocol, incoming)


def typed_elsewhere(email, protocol) -> bool:
    """True when `email` became a FukuMail user through a server typed at sign-in that isn't
    the administrator's own. Anyone can type a server that takes any password, so when the
    administrator's server now accepts this address, that server decides who owns it: the
    sign-in starts the person afresh instead of handing them what the other server's user
    set up (API tokens, sending servers, push devices)."""
    row = db.one("SELECT a.incoming FROM accounts a JOIN users u ON u.id = a.user_id "
                 "WHERE u.email=? AND a.email=?", (email, email))
    if not row or not json.loads(row["incoming"] or "{}").get("host"):
        return False
    return signs_in_elsewhere(email, protocol, {})


def same_mailbox_users(protocol, incoming, username):
    """Ids of the FukuMail users whose own account signs in to the same mailbox: the same
    server and the same username. Another address can reach one mailbox (just the local part
    with username_format localpart, a second domain), and each address is its own user.
    A mail server's aliases used as usernames look like different mailboxes: FukuMail can't
    tell them apart."""
    want = _server_key(protocol, incoming if (incoming or {}).get("host") else dict(config.get(f"mail.{protocol}", {})))
    rows = db.q("SELECT u.id, a.protocol, a.incoming FROM accounts a JOIN users u ON u.id = a.user_id "
                  "WHERE a.email = u.email AND lower(a.username) = ?", ((username or "").strip().lower(),))
    out = []
    for r in rows:
        stored = json.loads(r["incoming"] or "{}")
        if not stored.get("host"):
            stored = dict(config.get(f"mail.{r['protocol']}", {}))
        if _server_key(r["protocol"], stored) == want and r["id"] not in out:
            out.append(r["id"])
    return out


def normalise_login(login: str):
    """Returns (email, username) for the login form value."""
    login = login.strip()
    domain = config.get("mail.login_domain", "") or ""
    email = login if "@" in login or not domain else f"{login}@{domain}"
    fmt = config.get("mail.username_format", "email")
    username = email.split("@")[0] if fmt == "localpart" else email
    if fmt == "as_typed":
        username = login
    return email.lower(), username


def save(user_id, email, username, protocol, password, incoming=None, smtp=None, smtp_password=None):
    now = int(time.time())
    db.run(
        """INSERT INTO accounts(user_id, email, username, protocol, incoming, smtp, secret, created_at)
           VALUES(?,?,?,?,?,?,?,?)
           ON CONFLICT(user_id, email) DO UPDATE SET username=excluded.username, protocol=excluded.protocol,
               incoming=excluded.incoming, smtp=excluded.smtp, secret=excluded.secret""",
        (user_id, email, username, protocol, json.dumps(incoming or {}), json.dumps(smtp or {}),
         encrypt(password), now),
    )
    account_id = db.one("SELECT id FROM accounts WHERE user_id=? AND email=?", (user_id, email))["id"]
    if smtp_password:
        db.run("UPDATE accounts SET smtp_secret=? WHERE id=?", (encrypt(smtp_password), account_id))
    return account_id


def set_password(acc, password):
    db.run("UPDATE accounts SET secret=? WHERE id=?", (encrypt(password), acc.id))


def set_own_smtp(acc, username, password, same):
    """The account's own SMTP server: its username, and its own password or the mail one."""
    if same:
        db.run("UPDATE accounts SET smtp_username=?, smtp_secret=NULL WHERE id=?", (username, acc.id))
    elif password:
        db.run("UPDATE accounts SET smtp_username=?, smtp_secret=? WHERE id=?", (username, encrypt(password), acc.id))
    else:
        db.run("UPDATE accounts SET smtp_username=? WHERE id=?", (username, acc.id))


def save_smtp(acc, fields, server_id=None):
    """Adds or updates a sending server. A blank password with same_password off keeps the
    stored one. Returns the server's id."""
    secret = None if fields["same_password"] else (encrypt(fields["password"]) if fields.get("password") else ...)
    cols = (fields["label"], fields["host"], int(fields["port"]), fields["security"], int(bool(fields["auth"])), fields["username"])
    if server_id:
        smtp_row(acc.id, server_id)
        db.run("UPDATE smtp_servers SET label=?, host=?, port=?, security=?, auth=?, username=? WHERE id=?", (*cols, server_id))
        if secret is not ...:
            db.run("UPDATE smtp_servers SET secret=? WHERE id=?", (secret, server_id))
        return int(server_id)
    cur = db.run("INSERT INTO smtp_servers(account_id, label, host, port, security, auth, username, secret, created_at) "
                 "VALUES(?,?,?,?,?,?,?,?,?)", (acc.id, *cols, None if secret is ... else secret, int(time.time())))
    return cur.lastrowid


def delete_smtp(acc, server_id):
    smtp_row(acc.id, server_id)
    db.run("DELETE FROM smtp_servers WHERE id=?", (server_id,))
    if acc.smtp_default == int(server_id):
        set_default_smtp(acc, 0)


def set_default_smtp(acc, server_id):
    if server_id:
        smtp_row(acc.id, server_id)
    db.run("UPDATE accounts SET smtp_default=? WHERE id=?", (int(server_id or 0), acc.id))
