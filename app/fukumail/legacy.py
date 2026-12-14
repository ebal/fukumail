"""Upgrades from FukuMail's old name, Halcyon.

Installs from before the rename keep data under the old name: the database file and its
backups, environment variables, encryption keys, session cookies, the Sieve script on the
mail server and message ids made up for mail without one. This module is the only place
that knows the old names. Each upgrade runs when it finds something old and does nothing
otherwise, so it is safe on every start. The browser's half lives in static/js/legacy.js.
"""
import base64
import hashlib
import logging
import os
import re

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

log = logging.getLogger("fukumail.legacy")

OLD = "halcyon"
SESSION_COOKIE = f"{OLD}_session"
ADMIN_COOKIE = f"{OLD}_admin"
SIEVE_SCRIPT = OLD
SIEVE_MARK = f"# {OLD}:v1 "
_OLD_MSGID = f"@{OLD}.local>"
_ENV = ("CONFIG", "DATA")
# API tokens made before 0.36 start with this. Tokens are found by their hash, never by the
# prefix, so they keep working; the token list shows the prefix it was made with.
TOKEN_PREFIX = OLD[:3] + "_"


def environment():
    """HALCYON_CONFIG and HALCYON_DATA still work when the new FUKUMAIL_* name isn't set.
    Runs when the package is imported, before any module reads them."""
    for name in _ENV:
        old = os.environ.get(f"{OLD.upper()}_{name}")
        if old and not os.environ.get(f"FUKUMAIL_{name}"):
            os.environ[f"FUKUMAIL_{name}"] = old


def move_files(data_dir, db_path):
    """data/halcyon.db (with its -wal and -shm) becomes data/fukumail.db, and old backups
    get the new prefix, so the nightly clean-up still counts them. Runs before the
    database opens. Each file moves only when the new name is free, and the WAL moves
    first, so a crash half-way loses nothing: the next start moves what is left."""
    old_db = os.path.join(data_dir, f"{OLD}.db")
    for suffix in ("-wal", "-shm", ""):
        _move(old_db + suffix, db_path + suffix)
    folder = os.path.join(data_dir, "backups")
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        if re.match(rf"^{OLD}-\d{{8}}-\d{{6}}\.db(\.gz)?$", name):
            _move(os.path.join(folder, name), os.path.join(folder, "fukumail" + name[len(OLD):]))


def _move(old, new):
    if os.path.exists(old) and not os.path.exists(new):
        os.rename(old, new)
        log.info("Renamed %s to %s", old, new)


def move_cookies(scope):
    """Session cookies called halcyon_* still sign people in. The request is changed to
    carry the new name instead; returns {new name: token} for the response to set (and
    the old one to be dropped), so nobody is signed out by the rename."""
    from starlette.requests import cookie_parser
    raw = next((v.decode("latin-1") for k, v in scope["headers"] if k == b"cookie"), "")
    if OLD not in raw:
        return {}
    jar = cookie_parser(raw)
    moved = {new: jar.pop(old) for old, new in ((SESSION_COOKIE, "fukumail_session"), (ADMIN_COOKIE, "fukumail_admin"))
             if old in jar and new not in jar}
    if moved:
        jar.update(moved)
        header = "; ".join(f"{k}={v}" for k, v in jar.items()).encode("latin-1")
        scope["headers"] = [(k, v) for k, v in scope["headers"] if k != b"cookie"] + [(b"cookie", header)]
    return moved


def finish_cookies(response, request, moved):
    """The response half of move_cookies: set each moved cookie under its new name (unless the
    route set it already, as sign-in and sign-out do) and drop the old one."""
    from .config import config
    from .security import set_cookie
    for name, token in moved.items():
        if not any(h.startswith(name.encode() + b"=") for k, h in response.raw_headers if k == b"set-cookie"):
            set_cookie(response, request, name, token, config.get("app.session_days", 30) if name == "fukumail_session" else 1)
        response.delete_cookie(name.replace("fukumail", OLD), path="/")


def fernets(secret: str):
    """Keys of earlier versions, newest first. They only decrypt: whatever they open is
    stored again with the current key (see accounts.read_secret)."""
    hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"fukumail-hkdf-v2:",
                info=f"{OLD}-fernet".encode()).derive(secret.encode())
    sha = hashlib.sha256(f"{OLD}-v1:".encode() + secret.encode()).digest()
    return [Fernet(base64.urlsafe_b64encode(hkdf)), Fernet(base64.urlsafe_b64encode(sha))]


def msgid_sql(c):
    """A migration: the made-up Message-ID of mail without one ended in @halcyon.local.
    Tags, snoozes and stats keep the id, so every msgid and thread column in the database,
    plugin tables included, moves to @fukumail.local."""
    parts = []
    tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    for table in tables:
        cols = {r[1] for r in c.execute(f'PRAGMA table_info("{table}")')}
        for col in sorted(cols & {"msgid", "thread"}):
            parts.append(f"""UPDATE "{table}" SET "{col}" = replace("{col}", '{_OLD_MSGID}', '@fukumail.local>')
                             WHERE "{col}" LIKE '%{_OLD_MSGID}'""")
    return ";\n".join(parts) or "SELECT 1"


def sieve_rename(ms, scripts):
    """The Sieve script FukuMail kept on the mail server was called "halcyon". Rename it
    on the server, which keeps it active and keeps any other script it includes. Returns
    the name to use: the old one when the server can't rename (it then stays in use)."""
    if not any(s["name"] == SIEVE_SCRIPT for s in scripts) or any(s["name"] == "fukumail" for s in scripts):
        return "fukumail"
    try:
        ms.rename(SIEVE_SCRIPT, "fukumail")
    except Exception as exc:     # an older server without RENAMESCRIPT: keep the old name
        log.info("Sieve script not renamed: %s", exc)
        return SIEVE_SCRIPT
    for s in scripts:
        if s["name"] == SIEVE_SCRIPT:
            s["name"] = "fukumail"
    return "fukumail"
