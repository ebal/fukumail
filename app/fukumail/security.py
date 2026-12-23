"""Secrets, sessions, API tokens and the small login rate limiter."""
import base64
import binascii
import hashlib
import hmac
import logging
import os
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass, field

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException, Request

from . import db, legacy, tokens
from .config import config

log = logging.getLogger("fukumail.security")

SESSION_COOKIE = "fukumail_session"
ADMIN_COOKIE = "fukumail_admin"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
LAST_USED_EVERY = 60      # seconds between updates of an API token's "last used"

_fernet = None
_fernets_old = None


def app_secret() -> str:
    secret = os.environ.get("APP_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError(
            "APP_SECRET must be set to at least 32 characters (see .env.example). "
            "It encrypts the stored mail passwords."
        )
    return secret


def fernet() -> Fernet:
    """The key for everything stored: HKDF-SHA256 over APP_SECRET."""
    global _fernet
    if _fernet is None:
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"fukumail-hkdf-v3:",
                   info=b"fukumail-fernet").derive(app_secret().encode())
        _fernet = Fernet(base64.urlsafe_b64encode(key))
    return _fernet


def _legacy_fernets():
    """Keys of earlier versions (legacy.py). Nothing new is made with them."""
    global _fernets_old
    if _fernets_old is None:
        _fernets_old = legacy.fernets(app_secret())
    return _fernets_old


def encrypt(text: str) -> bytes:
    return fernet().encrypt(text.encode())


def decrypt_legacy(blob: bytes):
    """(text, legacy): legacy is True for a blob made with the old key; the caller stores
    encrypt(text) instead, so the migration finishes on first read instead of a sweep."""
    data = bytes(blob)
    try:
        return fernet().decrypt(data).decode(), False
    except InvalidToken:
        pass
    for old in _legacy_fernets():
        try:
            return old.decrypt(data).decode(), True
        except InvalidToken:
            pass
    raise HTTPException(401, "Stored credentials can't be read (was APP_SECRET changed?). Sign in again.")


def decrypt(blob: bytes) -> str:
    return decrypt_legacy(blob)[0]


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# --- sessions -------------------------------------------------------------------

def create_session(user_id, kind="user", days=None, user_agent=""):
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    days = days or config.get("app.session_days", 30)
    db.run(
        "INSERT INTO sessions(token_hash, user_id, kind, created_at, expires_at, user_agent) VALUES(?,?,?,?,?,?)",
        (token_hash(token), user_id, kind, now, now + int(days * 86400), user_agent[:200]),
    )
    db.run("DELETE FROM sessions WHERE expires_at < ?", (now,))
    return token


def drop_session(token):
    if token:
        db.run("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))


def set_cookie(response, request: Request, name, token, days):
    secure = request.url.scheme == "https"
    response.set_cookie(
        name, token, max_age=int(days * 86400), httponly=True, samesite="lax", secure=secure, path="/"
    )


@dataclass
class User:
    id: int
    email: str
    display_name: str
    prefs: dict = field(default_factory=dict)
    via: str = "cookie"
    can_send: bool = True     # False for an API token that wasn't created to send
    access: str | None = None  # an API token's level (tokens.LEVELS); None for browser sessions
    token_id: int | None = None    # the API token, for the activity log
    token_name: str = ""


def _session_user_id(token, kind):
    if not token:
        return None
    row = db.one(
        "SELECT user_id FROM sessions WHERE token_hash=? AND kind=? AND expires_at>?",
        (token_hash(token), kind, int(time.time())),
    )
    return row["user_id"] if row else None


def _load_user(user_id, via):
    import json

    row = db.one("SELECT * FROM users WHERE id=?", (user_id,))
    if not row:
        return None
    return User(row["id"], row["email"], row["display_name"], json.loads(row["prefs"] or "{}"), via)


def bearer_user(request: Request):
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return None
    token = auth[7:].strip()
    row = db.one("SELECT * FROM api_tokens WHERE token_hash=?", (token_hash(token),))
    if not row:
        return None
    now = int(time.time())
    if row["expires_at"] and row["expires_at"] <= now:
        raise HTTPException(401, "This token expired. Renew it or make a new one in Settings → API & agents.")
    access = tokens.effective(tokens.level_of(row))
    if access is None:
        raise HTTPException(403, "API tokens are turned off by the administrator")
    # "Last used" is shown to the minute: an agent making many calls needn't write each time.
    if not row["last_used"] or now - row["last_used"] >= LAST_USED_EVERY:
        db.run("UPDATE api_tokens SET last_used=? WHERE id=?", (now, row["id"]))
    user = _load_user(row["user_id"], "token")
    if user:
        user.access = access
        user.can_send = access == "send"
        user.token_id, user.token_name = row["id"], row["name"]
        state = getattr(request, "state", None)
        if state is not None:
            state.token_user = user       # main.py logs what this token changes
    return user


GATE_PAGE = "/step"


def gate(user):
    """(plugin id, message) when a plugin needs this browser session to finish a step first."""
    from .plugins import plugins       # plugins import this module
    return plugins.access_gate(user) if user and user.via == "cookie" else None


def current_user(request: Request) -> User:
    """FastAPI dependency: the signed-in user, by session cookie or API token."""
    user = None
    uid = _session_user_id(request.cookies.get(SESSION_COOKIE), "user")
    if uid:
        user = _load_user(uid, "cookie")
        # Cookies are sent by the browser automatically, so a state-changing request
        # must also carry a header that a cross-site form can't set.
        if user and request.method not in SAFE_METHODS and request.headers.get("x-fukumail") != "1":
            raise HTTPException(403, "Missing X-FukuMail header")
        # A step to finish first (setting up two-step sign-in): only that plugin's routes.
        g = gate(user)
        if g and not request.url.path.startswith(f"/api/plugins/{g[0]}/"):
            raise HTTPException(403, g[1], headers={"X-FukuMail-Gate": GATE_PAGE})
    if not user:
        if not config.get("api.enabled", True) and request.headers.get("authorization"):
            raise HTTPException(403, "The API is disabled by the administrator")
        user = bearer_user(request)
        # The token's level: counts only reaches /api/unread, read only reads.
        if user:
            tokens.check_request(user, request.method, request.url.path)
    if not user:
        raise HTTPException(401, "Not signed in")
    return user


def browser_user(request: Request) -> User:
    """FastAPI dependency for settings: the signed-in user, from the web app only. API tokens
    can't change settings at any level, so a leaked token can't widen what it, or a new
    token, may do, or point mail somewhere else."""
    user = current_user(request)
    if user.via != "cookie":
        raise HTTPException(403, "Change this in FukuMail's settings, in the web app: API tokens can't change settings")
    return user


def current_admin(request: Request):
    if not config.get("admin.enabled", True):
        raise HTTPException(404, "Admin interface is disabled")
    if _session_user_id(request.cookies.get(ADMIN_COOKIE), "admin") is None:
        raise HTTPException(401, "Admin sign-in required")
    if request.method not in SAFE_METHODS and request.headers.get("x-fukumail") != "1":
        raise HTTPException(403, "Missing X-FukuMail header")
    return True


def check_admin_password(password: str) -> bool:
    expected = os.environ.get("ADMIN_PASSWORD", "")
    if not expected:
        return False
    return hmac.compare_digest(password.encode(), expected.encode())


# --- one-time codes (TOTP, RFC 6238) -----------------------------------------------
# The six-digit codes of authenticator apps: HMAC-SHA1 over 30-second steps. Used for the
# admin sign-in (ADMIN_TOTP_SECRET in .env) and by the totp plugin for people.

TOTP_STEP = 30


def totp_secret() -> str:
    """A new random secret, in the base32 form authenticator apps take."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp_code(secret: str, step: int) -> str:
    key = base64.b32decode(secret.strip().replace(" ", "").upper() + "=" * (-len(secret.strip().replace(" ", "")) % 8))
    mac = hmac.new(key, step.to_bytes(8, "big"), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    return f"{(int.from_bytes(mac[off:off + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06d}"


def totp_match(secret: str, code: str, after_step: int = -1, now: float = None):
    """The step a code belongs to (this one, or one either side for a slow clock), or None.
    Steps up to `after_step` were used already: a code works once."""
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != 6:
        return None
    current = int((now or time.time()) // TOTP_STEP)
    for step in (current - 1, current, current + 1):
        if step > after_step and hmac.compare_digest(totp_code(secret, step), code):
            return step
    return None


def totp_uri(secret: str, account: str, issuer: str = "FukuMail") -> str:
    from urllib.parse import quote
    return (f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret}&issuer={quote(issuer)}"
            f"&algorithm=SHA1&digits=6&period={TOTP_STEP}")


_admin_lock = threading.Lock()


def check_admin_code(code: str):
    """None when the admin sign-in has no second step (no ADMIN_TOTP_SECRET); else True or
    False for the code. A code works once, also across a restart (the last step is stored)."""
    secret = os.environ.get("ADMIN_TOTP_SECRET", "").strip()
    if not secret:
        return None
    with _admin_lock:
        try:
            step = totp_match(secret, code, int(db.kv_get("admin_totp_step", -1)))
        except (ValueError, binascii.Error):
            raise HTTPException(503, "ADMIN_TOTP_SECRET in .env isn't a valid secret (base32, like the one an app shows)") from None
        if step is None:
            return False
        db.kv_set("admin_totp_step", step)
        return True


# --- rate limiting --------------------------------------------------------------

class RateLimiter:
    """Slows down password guessing: after 5 failures from one address, wait.

    Remembers at most `max_keys` addresses, so many addresses can't grow it without end:
    expired entries go first, then the ones whose last failure is oldest.

    A limiter with a `name` also keeps its failures in the database (login_failures), so a
    restart doesn't wipe the count: it reads back what is still inside its window the first
    time it is used. The database is a copy: if it can't be written, the limit still holds
    in memory and the sign-in goes on."""

    def __init__(self, max_failures=5, window=900, max_keys=10000, name=None):
        self.max_failures = max_failures
        self.window = window
        self.max_keys = max_keys
        self.name = name
        self._fails = {}
        self._lock = threading.Lock()
        self._loaded = name is None

    def _load(self):
        """Once, under the lock: the failures still inside the window, newest keys kept."""
        self._loaded = True
        try:
            rows = db.q("SELECT key, at FROM login_failures WHERE limiter=? AND at>? ORDER BY at",
                        (self.name, time.time() - self.window))
        except sqlite3.Error as exc:
            log.warning("Can't read the %s sign-in failures: %s", self.name, exc)
            return
        for row in rows:
            self._fails.setdefault(row["key"], []).append(row["at"])
        if len(self._fails) > self.max_keys:
            newest = sorted(self._fails.items(), key=lambda kv: kv[1][-1])[-self.max_keys:]
            self._fails = dict(newest)

    def _store(self, sql, params):
        if self.name is None:
            return
        try:
            db.run(sql, params)
        except sqlite3.Error as exc:
            log.warning("Can't save the %s sign-in failures: %s", self.name, exc)

    def _trim(self, now):
        if len(self._fails) < self.max_keys:
            return
        self._fails = {k: v for k, v in self._fails.items() if v and now - v[-1] < self.window}
        if len(self._fails) >= self.max_keys:
            # Keep the newest max_keys - 1: fail() is about to add one more, so the dict ends at max_keys.
            newest = sorted(self._fails.items(), key=lambda kv: kv[1][-1])[len(self._fails) - self.max_keys + 1:]
            self._fails = dict(newest)

    def check(self, key):
        now = time.time()
        with self._lock:
            if not self._loaded:
                self._load()
            fails = [t for t in self._fails.get(key, []) if now - t < self.window]
            if fails:
                self._fails[key] = fails
            else:
                self._fails.pop(key, None)
            if len(fails) >= self.max_failures:
                wait = int(self.window - (now - fails[0]))
                raise HTTPException(429, f"Too many failed attempts. Try again in {wait // 60 + 1} minutes.")

    def fail(self, key):
        now = time.time()
        with self._lock:
            if not self._loaded:
                self._load()
            if key not in self._fails:
                self._trim(now)
            self._fails.setdefault(key, []).append(now)
        # Expired rows go as new ones come, so the table holds one window's failures at most.
        self._store("DELETE FROM login_failures WHERE limiter=? AND at<=?", (self.name, now - self.window))
        self._store("INSERT INTO login_failures(limiter, key, at) VALUES(?,?,?)", (self.name, key, now))

    def ok(self, key):
        with self._lock:
            self._fails.pop(key, None)
        self._store("DELETE FROM login_failures WHERE limiter=? AND key=?", (self.name, key))


login_limiter = RateLimiter(name="admin-visitor")   # the admin sign-in: one password, so per visitor
# ...and across all visitors: guesses spread over many addresses still meet a limit. Someone
# could use it to keep the administrator out for an hour; restarting FukuMail clears it, so
# this one is kept in memory only.
admin_limiter = RateLimiter(max_failures=100, window=3600)
ADMIN_KEY = "admin"
# People sign in per address and visitor, so one person's typos behind a shared address
# (an office, carrier NAT) don't lock out everyone else there. The wider per-visitor limit
# still stops someone trying many addresses from one place.
user_limiter = RateLimiter(name="user")                      # 5 failures for one address from one visitor
visitor_limiter = RateLimiter(max_failures=30, name="visitor")  # 30 failures from one visitor, any address


def _user_key(ip, email):
    return f"{ip}|{email}"


def login_check(ip, email):
    """Raise HTTPException(429) when this visitor must wait before trying this address."""
    visitor_limiter.check(ip)
    user_limiter.check(_user_key(ip, email))


def login_failed(ip, email):
    visitor_limiter.fail(ip)
    user_limiter.fail(_user_key(ip, email))


def login_unreachable(ip):
    """A server typed on the sign-in page didn't answer. No password was guessed, but the
    visitor's count goes up: the page must not be a way to look for open ports."""
    visitor_limiter.fail(ip)


def login_ok(ip, email):
    """A sign-in worked: forget this address's failures. The visitor's count stays, so one
    working account can't be used to reset it while guessing others."""
    user_limiter.ok(_user_key(ip, email))


def client_ip(request: Request):
    return request.client.host if request.client else "unknown"
