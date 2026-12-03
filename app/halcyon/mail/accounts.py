"""Mail accounts: server settings, stored credentials and the backend to use."""
import json
import time
from dataclasses import dataclass, field

from fastapi import HTTPException

from .. import db
from ..config import config
from ..security import decrypt, encrypt
from .imap import ImapBackend
from .pop3 import Pop3Backend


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
    _password: str = None

    @property
    def password(self):
        if self._password is None:
            self._password = decrypt(self.secret)
        return self._password

    @property
    def incoming(self):
        if self.custom_incoming.get("host"):
            return self.custom_incoming
        return dict(config.get(f"mail.{self.protocol}", {}))

    @property
    def smtp(self):
        if self.custom_smtp.get("host"):
            return self.custom_smtp
        return dict(config.get("mail.smtp", {}))

    @property
    def tls_verify(self):
        return bool(config.get("mail.tls_verify", True))

    def public(self):
        return {"id": self.id, "email": self.email, "protocol": self.protocol}


def _from_row(row):
    return Account(row["id"], row["user_id"], row["email"], row["username"], row["protocol"],
                   json.loads(row["incoming"] or "{}"), json.loads(row["smtp"] or "{}"), row["secret"])


def for_user(user_id):
    return [_from_row(r) for r in db.q("SELECT * FROM accounts WHERE user_id=? ORDER BY id", (user_id,))]


def get(user_id, account_id) -> Account:
    row = db.one("SELECT * FROM accounts WHERE id=? AND user_id=?", (account_id, user_id))
    if not row:
        raise HTTPException(404, "Account not found")
    return _from_row(row)


def backend(account: Account):
    return ImapBackend(account) if account.protocol == "imap" else Pop3Backend(account)


def default_protocol():
    if config.get("mail.imap.enabled", True) and config.get("mail.imap.host"):
        return "imap"
    if config.get("mail.pop3.enabled", False) and config.get("mail.pop3.host"):
        return "pop3"
    return "imap"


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


def save(user_id, email, username, protocol, password, incoming=None, smtp=None):
    now = int(time.time())
    db.run(
        """INSERT INTO accounts(user_id, email, username, protocol, incoming, smtp, secret, created_at)
           VALUES(?,?,?,?,?,?,?,?)
           ON CONFLICT(user_id, email) DO UPDATE SET username=excluded.username, protocol=excluded.protocol,
               incoming=excluded.incoming, smtp=excluded.smtp, secret=excluded.secret""",
        (user_id, email, username, protocol, json.dumps(incoming or {}), json.dumps(smtp or {}),
         encrypt(password), now),
    )
    return db.one("SELECT id FROM accounts WHERE user_id=? AND email=?", (user_id, email))["id"]
