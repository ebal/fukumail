"""IMAP backend (SSL, STARTTLS or plain) with a small per-account connection pool."""
import base64
import imaplib
import ipaddress
import logging
import re
import socket
import ssl
import threading
import time
from email.utils import parsedate_to_datetime

from .. import net
from ..errors import BadInput
from ..timing import measure
from . import cache, query
from .parse import summary_from_headers, unreadable_summary

log = logging.getLogger("fukumail.imap")

HEADER_FIELDS = "FROM TO CC SUBJECT DATE MESSAGE-ID CONTENT-TYPE IN-REPLY-TO REFERENCES"
NET_ERRORS = (imaplib.IMAP4.abort, OSError, ssl.SSLError, socket.timeout, EOFError)
_UNSAFE = re.compile(r"[\x00\r\n]")

ROLE_NAMES = {
    "drafts": {"drafts", "draft", "entwürfe", "brouillons", "borradores", "πρόχειρα"},
    "sent": {"sent", "sent items", "sent mail", "sent messages", "gesendet", "envoyés", "enviados", "απεσταλμένα"},
    "trash": {"trash", "deleted", "deleted items", "deleted messages", "bin", "papierkorb", "corbeille", "κάδος"},
    "junk": {"junk", "spam", "junk e-mail", "bulk mail", "ανεπιθύμητα"},
    "archive": {"archive", "archives", "all mail", "αρχείο"},
}
ROLE_ORDER = {"inbox": 0, "drafts": 1, "sent": 2, "archive": 3, None: 4, "junk": 5, "trash": 6}


class MailError(Exception):
    pass


class MessageGone(MailError):
    """The message isn't in that folder any more: asking again won't help."""


class SignInRefused(MailError):
    """The server said no to this username and password."""


class SignInUnclear(MailError):
    """The server got the username and password and never answered. Some hang up on a wrong
    password, so this counts as a failed try too (see api.login)."""


def check_credentials(username, password):
    """Refuse what no mail server could take, before it is sent."""
    try:
        text = f"{username}{password}".encode()
    except UnicodeEncodeError:
        text = b"\0"
    if any(c in text for c in b"\0\r\n"):
        raise SignInRefused("Sign-in failed: the username or password has a character that can't be used")


def cert_name_hint(host, exc):
    """A mail server typed as an IP address, with a certificate for a name, fails with a raw
    SSL error. Say what to do about it instead; empty for everything else."""
    if not isinstance(exc, ssl.SSLError):
        return ""
    try:
        ipaddress.ip_address(host or "")
    except ValueError:
        return ""
    text = str(exc).lower()
    if "hostname mismatch" in text or "not valid for" in text:
        return f"The certificate is for a name, not for an address: enter the server's name instead of {host}."
    return ""


# --- modified UTF-7 (RFC 3501 folder names) ------------------------------------

def utf7_decode(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        if s[i] == "&":
            j = s.find("-", i)
            if j == -1:
                out.append(s[i:])
                break
            if j == i + 1:
                out.append("&")
            else:
                b64 = s[i + 1:j].replace(",", "/")
                b64 += "=" * (-len(b64) % 4)
                try:
                    out.append(base64.b64decode(b64).decode("utf-16-be"))
                except Exception:
                    out.append(s[i:j + 1])
            i = j + 1
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def utf7_encode(s: str) -> str:
    out, buf = [], []

    def flush():
        if buf:
            b = "".join(buf).encode("utf-16-be")
            out.append("&" + base64.b64encode(b).decode().rstrip("=").replace("/", ",") + "-")
            buf.clear()

    for ch in s:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def safe(value: str, what="folder name") -> str:
    """Refuses NUL, CR and LF: IMAP can't carry them in a quoted string, and imaplib would
    raise a bare ValueError (a 500) instead of a message people can act on."""
    if _UNSAFE.search(value):
        raise BadInput(f"That {what} contains a line break or another character mail servers can't take")
    return value


def quote(name: str) -> str:
    safe(name)
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


def tls_context(verify=True):
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2   # Python's default too; stated so it can't slip
    if not verify:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


SECURITY = ("ssl", "starttls", "none")


def security_of(server: dict, default: str) -> str:
    """The connection's security: ssl, starttls or none. Anything else is refused, so a typo
    such as "SSL/TLS" can't quietly mean a connection without encryption."""
    sec = str(server.get("security") or default).strip().lower()
    if sec not in SECURITY:
        raise MailError(f"The security setting for {server.get('host')} is {sec!r}: it must be ssl, starttls or none")
    return sec


def server_pin(server: dict, port: int):
    """The address to connect to for a server someone typed at sign-in (marked "_custom"
    by accounts.Account and the sign-in route), checked like any address a person chooses:
    not on a private network unless mail.allow_custom_private is on. None for the
    administrator's own servers, which may well be on the LAN."""
    if not server.get("_custom"):
        return None
    from ..config import config
    try:
        return net.resolve(server.get("host"), port, bool(config.get("mail.allow_custom_private")))
    except net.BlockedAddress as exc:
        raise MailError(f"{exc}, which your administrator doesn't allow for servers typed at sign-in"
                        if "private" in str(exc) else str(exc)) from exc


class _Timed:
    """Counts the time each IMAP command waits on the server (see timing.py)."""

    def _simple_command(self, name, *args):
        with measure("imap"):
            return super()._simple_command(name, *args)


class _PinnedIMAP(_Timed, imaplib.IMAP4):
    """IMAP to `host`, connected to the address `pin` when one was checked."""

    def __init__(self, host, port, pin, timeout):
        self._pin = pin
        super().__init__(host, port, timeout=timeout)

    def _create_socket(self, timeout):
        return socket.create_connection((self._pin or self.host, self.port), timeout)


class _PinnedIMAPSSL(_Timed, imaplib.IMAP4_SSL):
    """IMAP over TLS: connected to `pin`, while the certificate is checked for `host`."""

    def __init__(self, host, port, pin, ssl_context, timeout):
        self._pin = pin
        super().__init__(host, port, ssl_context=ssl_context, timeout=timeout)

    def _create_socket(self, timeout):
        sock = socket.create_connection((self._pin or self.host, self.port), timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


def open_connection(server: dict, verify=True, timeout=20):
    host, port, sec = server.get("host"), int(server.get("port") or 993), security_of(server, "ssl")
    if not host:
        raise MailError("No IMAP server configured. Ask your administrator to finish setup.")
    pin = server_pin(server, port)
    if server.get("_custom") and sec == "none" and pin and not net.blocked(pin):
        raise MailError(f"{host} would get your password unencrypted over the internet. Choose SSL/TLS or STARTTLS.")
    try:
        with measure("imap"):        # the connection, TLS and the server's greeting
            if sec == "ssl":
                conn = _PinnedIMAPSSL(host, port, pin, tls_context(verify), timeout)
            else:
                conn = _PinnedIMAP(host, port, pin, timeout)
                if sec == "starttls":
                    conn.starttls(ssl_context=tls_context(verify))
    except (OSError, imaplib.IMAP4.error) as exc:
        hint = cert_name_hint(host, exc)
        raise MailError(f"Can't reach IMAP server {host}:{port} ({exc})" + (f" {hint}" if hint else "")) from exc
    return conn


def connect(server, username, password, verify=True):
    check_credentials(username, password)
    conn = open_connection(server, verify)
    try:
        if f"{username}{password}".isascii():
            conn.login(username, password)
        elif "AUTH=PLAIN" in conn.capabilities:
            conn.authenticate("PLAIN", lambda _challenge: f"\0{username}\0{password}".encode())
        else:                                    # LOGIN is for ASCII, but most servers take UTF-8
            conn._encoding, saved = "utf-8", conn._encoding
            conn.login(username, password)
            conn._encoding = saved
    except (OSError, imaplib.IMAP4.abort) as exc:
        try:
            conn.shutdown()                      # no LOGOUT: it would wait for the server again
        except Exception:
            pass
        raise SignInUnclear("The mail server closed the connection or stopped answering during sign-in. "
                            "Check your password, or try again in a few minutes.") from exc
    except imaplib.IMAP4.error as exc:
        try:
            conn.logout()
        except Exception:
            pass
        if "[UNAVAILABLE]" in str(exc).upper():  # RFC 5530: it couldn't check the password
            raise MailError("The mail server can't check passwords right now. Try again in a few minutes.") from exc
        raise SignInRefused("Sign-in failed: wrong address or password") from exc
    return conn


class RefusedPasswords:
    """Stored passwords the server said no to, usually because they were changed there. The
    watcher, the background sync and every click would each try again, and mail servers ban
    an address that keeps failing: wait instead, longer each time, for all of them together.
    A new password is another key, so it is tried at once."""
    FIRST, MOST = 60, 3600          # seconds until the next try: doubles each time

    def __init__(self):
        self._lock = threading.Lock()
        self._tries = {}            # account id -> (key, failures, not before)

    @staticmethod
    def _key(account):
        return hash((repr(sorted(account.incoming.items())), account.username, account.password))

    def check(self, account):
        key, _, until = self._tries.get(account.id, (None, 0, 0))
        if time.time() < until and key == self._key(account):
            raise SignInRefused("The mail server refused the stored password. If you changed it, enter the new one "
                                "in Settings → Accounts, or sign in again.")

    def failed(self, account):
        with self._lock:
            key, n, _ = self._tries.get(account.id, (None, 0, 0))
            n = n + 1 if key == self._key(account) else 1
            self._tries[account.id] = (self._key(account), n, time.time() + min(self.MOST, self.FIRST * 2 ** min(n - 1, 10)))

    def forget(self, account_id):
        with self._lock:
            self._tries.pop(account_id, None)


refused_passwords = RefusedPasswords()


def connect_account(account):
    """connect() with an account's stored password."""
    refused_passwords.check(account)
    try:
        conn = connect(account.incoming, account.username, account.password, account.tls_verify)
    except SignInRefused:
        refused_passwords.failed(account)
        raise
    refused_passwords.forget(account.id)
    return conn


# --- FETCH response parsing ----------------------------------------------------

_START = re.compile(rb"^\d+ \(")


def parse_fetch(data):
    out, cur = [], None
    for item in data or []:
        if isinstance(item, tuple):
            meta = item[0]
            if _START.match(meta):
                cur = {"meta": meta, "lits": [item[1]]}
                out.append(cur)
            elif cur is not None:
                cur["meta"] += meta
                cur["lits"].append(item[1])
        elif isinstance(item, bytes):
            if _START.match(item):
                cur = {"meta": item, "lits": []}
                out.append(cur)
            elif cur is not None:
                cur["meta"] += item
    for rec in out:
        meta = rec["meta"].decode("utf-8", "replace")
        m = re.search(r"\bUID (\d+)", meta)
        rec["uid"] = int(m.group(1)) if m else None
        m = re.search(r"\bFLAGS \(([^)]*)\)", meta)
        rec["flags"] = m.group(1).split() if m else []
        m = re.search(r"\bRFC822\.SIZE (\d+)", meta)
        rec["size"] = int(m.group(1)) if m else 0
        m = re.search(r'\bINTERNALDATE "([^"]+)"', meta)
        rec["internaldate"] = m.group(1) if m else None
    return [r for r in out if r["uid"] is not None]


def _internaldate_epoch(value):
    if not value:
        return 0
    try:
        return int(parsedate_to_datetime(value.replace("-", " ", 2)).timestamp())
    except Exception:
        return 0


def _text(data):
    """A server reply as readable text (imaplib gives lists of bytes)."""
    if isinstance(data, (list, tuple)):
        data = b" ".join(d if isinstance(d, bytes) else str(d).encode() for d in data if d)
    return data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)


def _int(value):
    try:
        return int(value.decode() if isinstance(value, bytes) else value)
    except (TypeError, ValueError, AttributeError):
        return None


# Searching a cached folder locally: terms that look inside the message text, and how many
# messages the body index may not have read yet before the server does the whole search.
TEXT_KEYS = {"word", "body", "text"}
LOCAL_SEARCH_MAX_UNINDEXED = 500
SEARCH_FRESH_SECONDS = 30      # a folder synced this recently isn't checked again before a search


def _uidset(uids):
    """'1,3:7,9': exactly consecutive UIDs as a range, so a long selection stays a short
    command. A range never covers a UID that wasn't asked for."""
    nums = sorted({int(u) for u in uids})
    parts = []
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        parts.append(str(nums[i]) if i == j else f"{nums[i]}:{nums[j]}")
        i = j + 1
    return ",".join(parts)


UID_CHUNK = 500      # UIDs per STORE/MOVE/EXPUNGE: keeps each command line well under 8 KB


def _uid_chunks(uids, size=UID_CHUNK):
    """Sorted, distinct UIDs in groups for one command each."""
    nums = sorted({int(u) for u in uids})
    for i in range(0, len(nums), size):
        yield nums[i:i + size]


def _expunge_only(conn, uids):
    """EXPUNGE on a server without UIDPLUS, removing only `uids`. A plain EXPUNGE removes
    every message marked \\Deleted in the folder, also ones another mail app marked and
    meant to keep for now, so those lose the flag for the moment and get it back after.
    If that fails half way they stay unmarked: nothing is lost."""
    typ, data = conn.uid("SEARCH", "DELETED")
    marked = {int(x) for x in (data[0] or b"").split()} if typ == "OK" and data else set()
    others = sorted(marked - {int(u) for u in uids})
    for chunk in _uid_chunks(others):
        conn.uid("STORE", _uidset(chunk), "-FLAGS.SILENT", "(\\Deleted)")
    try:
        conn.expunge()
    finally:
        for chunk in _uid_chunks(others):
            conn.uid("STORE", _uidset(chunk), "+FLAGS.SILENT", "(\\Deleted)")


# --- connection pool -----------------------------------------------------------

class _Pooled:
    def __init__(self):
        self.conn = None
        self.lock = threading.RLock()
        self.selected = None
        self.last_used = 0.0
        self.caps = set()
        self.status = {}   # counters from the last SELECT: exists, uidnext, modseq


class Pool:
    IDLE_SECONDS = 240

    def __init__(self):
        self._slots = {}
        self._lock = threading.Lock()
        threading.Thread(target=self._reaper, daemon=True).start()

    def slot(self, account_id):
        with self._lock:
            return self._slots.setdefault(account_id, _Pooled())

    def drop(self, account_id):
        slot = self.slot(account_id)
        with slot.lock:
            self._close(slot)

    @staticmethod
    def _close(slot):
        if slot.conn is not None:
            try:
                slot.conn.logout()
            except Exception:
                pass
        slot.conn = None
        slot.selected = None

    def _reaper(self):
        while True:
            time.sleep(60)
            now = time.time()
            for slot in list(self._slots.values()):
                if slot.conn is not None and now - slot.last_used > self.IDLE_SECONDS:
                    if slot.lock.acquire(blocking=False):
                        try:
                            self._close(slot)
                        finally:
                            slot.lock.release()


pool = Pool()


QUOTA_STORAGE = re.compile(rb"\bSTORAGE\s+(\d+)\s+(\d+)", re.I)


def parse_quota(data):
    """The first STORAGE resource in a GETQUOTAROOT answer, in bytes (the server counts in
    units of 1024 octets): (used, limit), or None."""
    for part in data or []:
        for line in part if isinstance(part, list) else [part]:
            if isinstance(line, tuple):
                line = b" ".join(x for x in line if isinstance(x, bytes))
            m = QUOTA_STORAGE.search(line or b"") if isinstance(line, bytes) else None
            if m and int(m.group(2)) > 0:
                return int(m.group(1)) * 1024, int(m.group(2)) * 1024
    return None


class ImapBackend:
    protocol = "imap"

    def __init__(self, account, use_pool=None):
        self.account = account
        self.slot = (use_pool or pool).slot(account.id)

    # -- plumbing --
    def _ensure(self):
        s = self.slot
        if s.conn is None:
            s.conn = connect_account(self.account)
            s.conn._encoding = "utf-8"
            s.selected = None
            try:
                typ, data = s.conn.capability()
                s.caps = set(data[0].decode().upper().split()) if typ == "OK" else set()
            except Exception:
                s.caps = set()
            if "CONDSTORE" in s.caps and "ENABLE" in s.caps:
                # SELECT then reports HIGHESTMODSEQ, so sync can ask only for what changed.
                try:
                    s.conn.enable("CONDSTORE")
                except imaplib.IMAP4.error:
                    pass
        elif time.time() - s.last_used > 60:
            s.conn.noop()
        return s.conn

    def run(self, fn):
        with self.slot.lock:
            for attempt in (1, 2):
                try:
                    conn = self._ensure()
                    result = fn(conn)
                    self.slot.last_used = time.time()
                    return result
                except NET_ERRORS as exc:
                    log.info("IMAP connection for account %s dropped (%s), reconnecting", self.account.id, exc)
                    Pool._close(self.slot)
                    if attempt == 2:
                        raise MailError(f"Lost connection to the mail server: {exc}") from exc
                except imaplib.IMAP4.error as exc:
                    raise MailError(str(exc)) from exc

    def _select(self, conn, folder, force=False):
        if force or self.slot.selected != folder:
            typ, data = conn.select(quote(folder))
            if typ != "OK":
                self.slot.selected = None
                raise MailError(f"Can't open folder {utf7_decode(folder)}")
            self.slot.selected = folder
            self.slot.status = {
                "exists": _int(data[0]) or 0,
                "uidnext": _int(conn.response("UIDNEXT")[1][0]),
                "modseq": _int(conn.response("HIGHESTMODSEQ")[1][0]),
            }
            typ, val = conn.response("UIDVALIDITY")
            uidvalidity = int(val[0]) if val and val[0] else None
            self._check_uidvalidity(folder, uidvalidity)

    def _check_uidvalidity(self, folder, uidvalidity):
        from .. import db

        if uidvalidity is None:
            return
        row = db.one("SELECT uidvalidity FROM folder_state WHERE account_id=? AND folder=?",
                     (self.account.id, folder))
        if row and row["uidvalidity"] != uidvalidity:
            cache.forget(self.account.id, folder)
        if not row or row["uidvalidity"] != uidvalidity:
            db.run("INSERT INTO folder_state(account_id, folder, uidvalidity) VALUES(?,?,?) "
                   "ON CONFLICT(account_id, folder) DO UPDATE SET uidvalidity=excluded.uidvalidity, "
                   "uidnext=NULL, modseq=NULL, exists_count=NULL, complete=0",
                   (self.account.id, folder, uidvalidity))

    # -- counts --
    def unread_count(self, folder):
        """(unread, total) of one folder, by STATUS: no need to open it."""
        return self.run(lambda conn: self._status(conn, folder))

    # -- quota --
    def quota(self):
        """(used, limit) in bytes of the storage quota the Inbox counts against, or None when
        the server has no QUOTA extension or no storage limit (RFC 9208 / 2087)."""
        def work(conn):
            if "QUOTA" not in (getattr(self.slot, "caps", None) or set()):
                return None
            typ, data = conn.getquotaroot("INBOX")
            if typ != "OK":
                return None
            return parse_quota(data)
        return self.run(work)

    # -- folders --
    def folders(self):
        """Every folder with its role and its unread and total counts (one STATUS each)."""
        def work(conn):
            folders = self._list(conn)
            for f in folders:
                f["unread"], f["total"] = self._status(conn, f["id"])
            return folders
        return self.run(work)

    def _list(self, conn):
        """The folders without counts: a single LIST, however many there are."""
        typ, data = conn.list()
        if typ != "OK":
            raise MailError("Can't list folders")
        folders = []
        items = list(data or [])
        i = 0
        while i < len(items):
            item = items[i]
            if isinstance(item, tuple):
                line, name = item[0].decode("utf-8", "replace"), item[1].decode("utf-8", "replace")
                m = re.match(r'\((?P<flags>[^)]*)\) (?P<delim>"[^"]*"|NIL) ', line)
            elif item is None:
                i += 1
                continue
            else:
                line = item.decode("utf-8", "replace")
                m = re.match(r'\((?P<flags>[^)]*)\) (?P<delim>"[^"]*"|NIL) (?P<name>.+)$', line)
                name = m.group("name") if m else None
            i += 1
            if not m or name is None:
                continue
            name = name.strip()
            if name.startswith('"') and name.endswith('"'):
                name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            flags = m.group("flags").split()
            delim = m.group("delim").strip('"') if m.group("delim") != "NIL" else ""
            lower_flags = {f.lower() for f in flags}
            if "\\noselect" in lower_flags or "\\nonexistent" in lower_flags:
                continue
            decoded = utf7_decode(name)
            parts = decoded.split(delim) if delim else [decoded]
            folders.append({
                "id": name,
                "name": parts[-1],
                "path": decoded,
                "depth": len(parts) - 1,
                "role": self._role(name, decoded, lower_flags),
                "delim": delim,
                "special_flags": flags,
            })
        # Only the first folder found gets a role, so there's one Sent, one Trash...
        seen_roles = set()
        for f in sorted(folders, key=lambda f: "\\" not in " ".join(f["special_flags"])):
            if f["role"] in seen_roles:
                f["role"] = None
            elif f["role"]:
                seen_roles.add(f["role"])
        for f in folders:
            del f["special_flags"]
        folders.sort(key=lambda f: (ROLE_ORDER.get(f["role"], 4), f["path"].lower()))
        return folders

    @staticmethod
    def _role(raw, decoded, flags):
        if raw.upper() == "INBOX":
            return "inbox"
        for role in ("drafts", "sent", "trash", "junk", "archive"):
            if f"\\{role}" in flags:
                return role
        if "\\all" in flags:
            return "archive"
        leaf = re.split(r"[./]", decoded)[-1].lower()
        for role, names in ROLE_NAMES.items():
            if leaf in names:
                return role
        return None

    def gone(self, folders):
        """Which of these folders the server says don't exist. A folder missing from LIST is
        only reported gone when STATUS on it is refused too, so a short or odd LIST never
        empties the cache; a network error raises, and nothing is reported."""
        def work(conn):
            return [f for f in folders if conn.status(quote(f), "(MESSAGES)")[0] != "OK"]
        return self.run(work) if folders else []

    @staticmethod
    def _status(conn, folder):
        try:
            typ, data = conn.status(quote(folder), "(MESSAGES UNSEEN)")
            if typ == "OK" and data and data[0]:
                text = data[0].decode() if isinstance(data[0], bytes) else str(data[0])
                total = re.search(r"MESSAGES (\d+)", text)
                unseen = re.search(r"UNSEEN (\d+)", text)
                return int(unseen.group(1)) if unseen else 0, int(total.group(1)) if total else 0
        except imaplib.IMAP4.error:
            pass
        return 0, 0

    def role_folder(self, role, create_name=None):
        for f in self.run(self._list):
            if f["role"] == role:
                return f["id"]
        if create_name:
            self.create_folder(create_name)
            return utf7_encode(create_name)
        return None

    def create_folder(self, name, parent=None, delim="/"):
        """Create a folder; with `parent` (a folder id), inside it. Returns the new id."""
        new_id = (parent + delim if parent else "") + utf7_encode(name)

        def work(conn):
            typ, data = conn.create(quote(new_id))
            if typ != "OK":
                raise MailError(f"Can't create folder: {_text(data)}")
            conn.subscribe(quote(new_id))
        self.run(work)
        return new_id

    def _deselect(self, conn):
        """Leave the selected folder without expunging (UNSELECT, or EXAMINE INBOX)."""
        if self.slot.selected is None:
            return
        if "UNSELECT" in self.slot.caps:
            conn._simple_command("UNSELECT")
        else:
            conn.select("INBOX", readonly=True)
        self.slot.selected = None

    def rename_folder(self, folder, new_id, delim="/"):
        """Rename (or move) a folder. Subfolders follow on the server."""
        def work(conn):
            self._deselect(conn)
            typ, data = conn.rename(quote(folder), quote(new_id))
            if typ != "OK":
                raise MailError(f"Can't rename folder: {_text(data)}")
            for cmd, name in ((conn.subscribe, new_id), (conn.unsubscribe, folder)):
                try:
                    cmd(quote(name))
                except imaplib.IMAP4.error:
                    pass
        self.run(work)
        cache.rename_folder(self.account.id, folder, new_id, delim)

    def delete_folder(self, folder, trash=None):
        """Delete a folder. Its messages are moved to `trash` first (or deleted with it
        when there is no Trash). Returns how many messages were moved."""
        def work(conn):
            self._select(conn, folder, force=True)
            moved = self.slot.status.get("exists") or 0
            if moved and trash and trash != folder:
                if "MOVE" in self.slot.caps:
                    typ, data = conn.uid("MOVE", "1:*", quote(trash))
                else:
                    typ, data = conn.uid("COPY", "1:*", quote(trash))
                    if typ == "OK":
                        conn.store("1:*", "+FLAGS.SILENT", "(\\Deleted)")
                        conn.expunge()
                if typ != "OK":
                    raise MailError(f"Couldn't move the messages to {utf7_decode(trash)}: {_text(data)}")
            self._deselect(conn)
            try:
                conn.unsubscribe(quote(folder))
            except imaplib.IMAP4.error:
                pass
            typ, data = conn.delete(quote(folder))
            if typ != "OK":
                raise MailError(f"Can't delete folder: {_text(data)}")
            return moved
        moved = self.run(work)
        cache.drop_folder(self.account.id, folder)
        return moved

    # -- listing and search --
    def _search(self, conn, criteria):
        """UID SEARCH; non-ASCII terms are sent as UTF-8 (Dovecot and most servers accept
        that with CHARSET UTF-8). Returns None if the server rejects the search."""
        for c in criteria:
            safe(c, "search")
        ascii_only = all(c.isascii() for c in criteria)
        saved = conn._encoding
        try:
            if not ascii_only:
                conn._encoding = "utf-8"
            try:
                typ, data = conn.uid("SEARCH", "CHARSET", "UTF-8", *criteria)
            except imaplib.IMAP4.error:
                if not ascii_only:
                    return None
                typ, data = conn.uid("SEARCH", *criteria)
        except imaplib.IMAP4.error:
            return None
        finally:
            conn._encoding = saved
        if typ != "OK":
            return None
        return [int(x) for x in (data[0] or b"").split()]

    def _all_uids(self, conn):
        uids = self._search(conn, ["ALL"])
        if uids is None:
            raise MailError("Search failed")
        return uids

    def list(self, folder, offset=0, limit=50, q="", fulltext=None, deep=False):
        """A page of a folder, newest first. With a query, a fully cached folder is searched
        locally; `deep` makes the mail server do the search (it also looks inside every part)."""
        tree = query.parse(q)
        if folder_complete(self.account.id, folder) and not (deep and tree is not None):
            # The whole folder is in the cache: catch up on what changed, then answer locally.
            # A search right after a sync (typing a query) skips the round trip to the server.
            try:
                fresh = tree is not None and time.time() - (state(self.account.id, folder).get("synced_at") or 0) < SEARCH_FRESH_SECONDS
                if not fresh:
                    # Through sync_and_notify, so plugins (push, screener) and other open pages
                    # hear about mail this page found first.
                    from .sync import sync_and_notify

                    sync_and_notify(self.account, folder, self)
                if tree is None:
                    return cache.page(self.account.id, folder, offset, limit)
                found = self._local_search(folder, tree, fulltext, offset, limit)
                if found is not None:
                    return found
            except MailError:
                raise
            except Exception:  # noqa: BLE001 - fall back to the slow path below
                log.exception("Cache listing failed for %s", folder)

        def work(conn):
            self._select(conn, folder, force=True)
            if tree is None:
                uids = self._all_uids(conn)
            else:
                server_part, local_parts = query.split_and(tree)
                everything = set(self._all_uids(conn))
                found = self._search(conn, query.imap_criteria(server_part)) if server_part else None
                uids = set(found) if found is not None else (everything if server_part is None else set())
                if server_part is not None:
                    # Servers differ (whole-address FROM, encoded headers); the local
                    # cache adds matches for messages we've already seen.
                    uids |= _cache_matches(self.account, folder, server_part, fulltext) & everything
                for part in local_parts:
                    uids &= _cache_matches(self.account, folder, part, fulltext)
                uids = list(uids)
            uids.sort(reverse=True)
            if tree is None:
                stale = cache.cached_uids(self.account.id, folder) - set(uids)
                if stale:
                    cache.forget(self.account.id, folder, stale)
            page = uids[offset:offset + limit]
            self._refresh(conn, folder, page)
            rows = cache.get(self.account.id, folder, page)
            items = [cache.row_to_item(rows[u], self.account.id) for u in page if u in rows]
            return {"total": len(uids), "items": items}

        return self.run(work)

    def _local_search(self, folder, tree, fulltext, offset, limit):
        """Search a fully cached folder without asking the server (milliseconds instead of
        seconds). Headers, flags, sizes, dates and tags are all in the cache. Words in the
        message text need a body index (fulltext): messages it hasn't read yet (new mail)
        are searched on the server, by UID, when there are few of them. Returns None when
        the server has to do the whole search."""
        aid = self.account.id
        texty = any(t.key in TEXT_KEYS for t in query.terms(tree))
        unindexed = []
        if texty:
            missing = getattr(fulltext, "missing", None)
            unindexed = missing(aid, folder, LOCAL_SEARCH_MAX_UNINDEXED + 1) if missing else None
            if unindexed is None or len(unindexed) > LOCAL_SEARCH_MAX_UNINDEXED:
                return None
        from .. import db

        where, params = query.sql_where(tree, user_id=self.account.user_id, fulltext=fulltext)
        hits = {r["uid"]: r["date"] for r in db.q(
            f"SELECT m.uid, m.date FROM messages m WHERE m.account_id=? AND m.folder=? AND {where}",
            (aid, folder, *params))}
        if unindexed and query.server_ok(tree):
            def work(conn):
                self._select(conn, folder)
                return self._search(conn, ["UID", _uidset(unindexed), *query.imap_criteria(tree)]) or []
            extra = [u for u in self.run(work) if u not in hits]
            if extra:
                rows = cache.get(aid, folder, extra)
                hits.update({u: rows[u]["date"] for u in extra if u in rows})
        # newest UID first, like cache.page and the server path
        uids = sorted(hits, reverse=True)
        page = uids[offset:offset + limit]
        rows = cache.get(aid, folder, page)
        # `local`: words were looked up in FukuMail's index; the page can offer a server search.
        return {"total": len(uids), "items": [cache.row_to_item(rows[u], aid) for u in page if u in rows], "local": texty}

    def _refresh(self, conn, folder, uids, again=False):
        """Cache what is missing of these messages, and their flags. `again` reads the headers
        of cached ones once more."""
        if not uids:
            return
        known = cache.get(self.account.id, folder, uids)
        # rows cached before threading existed get their headers fetched once more
        missing = list(uids) if again else [u for u in uids if u not in known or not known[u]["thread"]]
        # Flags for everything on the page, headers only for what we haven't seen.
        if known:
            typ, data = conn.uid("FETCH", _uidset(known.keys()), "(UID FLAGS)")
            for rec in parse_fetch(data):
                if rec["uid"] in known:
                    cache.set_flags(self.account.id, folder, rec["uid"], rec["flags"])
        if missing:
            typ, data = conn.uid(
                "FETCH", _uidset(missing),
                f"(UID FLAGS RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS ({HEADER_FIELDS})])",
            )
            asked = set(missing)
            for rec in parse_fetch(data):
                # imaplib also hands back unsolicited FETCH replies (flag changes made by another
                # connection): they carry no headers and must not blank a cached message.
                if rec["uid"] not in asked or not rec["lits"]:
                    continue
                try:
                    summary = summary_from_headers(rec["lits"][0])
                except Exception:  # noqa: BLE001 - one odd message must not stop the whole folder
                    log.warning("Can't read the headers of message %s in %s (account %s)", rec["uid"], folder,
                                self.account.id, exc_info=True)
                    summary = unreadable_summary()
                if not summary["date"]:
                    summary["date"] = _internaldate_epoch(rec["internaldate"])
                cache.upsert(self.account.id, folder, rec["uid"], summary, rec["flags"], rec["size"])

    # -- incremental sync --
    def sync_folder(self, folder, batch=500, pause=0.0, should_stop=None):
        """Bring the header cache of one folder up to date with the server.

        Cheap when nothing changed: one SELECT, compared with what we stored last time
        (UIDNEXT, message count and, with CONDSTORE, HIGHESTMODSEQ). Otherwise flags come
        from `CHANGEDSINCE` (CONDSTORE) or the newest messages, expunged messages are found
        by comparing UIDs, and headers of new messages are fetched `batch` at a time.
        Returns {"new", "gone", "changed", "complete"}.
        """
        from .. import db

        aid = self.account.id

        def probe(conn):
            self._select(conn, folder, force=True)
            st = dict(self.slot.status)
            prev = state(aid, folder)
            cached = cache.count(aid, folder)
            complete = bool(prev.get("complete"))
            condstore = st.get("modseq") is not None
            same_shape = (complete and st.get("uidnext") is not None and prev.get("uidnext") == st["uidnext"]
                          and st["exists"] == cached)
            if same_shape and condstore and prev.get("modseq") == st["modseq"]:
                return st, [], 0, 0
            changed = 0
            if st["exists"]:
                if condstore and complete and prev.get("modseq"):
                    typ, data = conn.uid("FETCH", "1:*", f"(UID FLAGS) (CHANGEDSINCE {prev['modseq']})")
                    changed = self._apply_flags(folder, parse_fetch(data) if typ == "OK" else [])
                elif cached:
                    known = sorted(cache.cached_uids(aid, folder), reverse=True)
                    # Without CONDSTORE, flag changes are checked on the newest messages only.
                    recent = known if condstore else known[:500]
                    for chunk in _chunks(recent, 1000):
                        typ, data = conn.uid("FETCH", _uidset(chunk), "(UID FLAGS)")
                        changed += self._apply_flags(folder, parse_fetch(data) if typ == "OK" else [])
            if same_shape:
                return st, [], 0, changed
            server = set(self._all_uids(conn)) if st["exists"] else set()
            known = cache.cached_uids(aid, folder)
            gone = known - server
            if gone:
                cache.forget(aid, folder, gone)
            return st, sorted(server - known, reverse=True), len(gone), changed

        st, new, gone, changed = self.run(probe)
        fetched = 0
        for chunk in _chunks(new, max(50, int(batch))):
            if should_stop and should_stop():
                break
            self.run(lambda conn, chunk=chunk: (self._select(conn, folder), self._refresh(conn, folder, chunk)))
            fetched += len(chunk)
            if pause:
                time.sleep(pause)
        complete = fetched == len(new)
        changed += self._recheck(folder, batch)
        db.run("""INSERT INTO folder_state(account_id, folder, uidnext, modseq, exists_count, synced_at, complete)
                  VALUES(?,?,?,?,?,?,?)
                  ON CONFLICT(account_id, folder) DO UPDATE SET uidnext=excluded.uidnext, modseq=excluded.modseq,
                      exists_count=excluded.exists_count, synced_at=excluded.synced_at, complete=excluded.complete""",
               (aid, folder, st.get("uidnext"), st.get("modseq"), st["exists"], int(time.time()), 1 if complete else 0))
        return {"new": fetched, "gone": gone, "changed": changed, "complete": complete}

    def _recheck(self, folder, batch):
        """Read again, a batch per sync, the headers of messages an older FukuMail may have
        cached with the wrong sender (db.MIGRATIONS 10). Returns how many."""
        from .. import db

        aid = self.account.id
        uids = [r["uid"] for r in db.q("SELECT uid FROM messages_recheck WHERE account_id=? AND folder=? "
                                       "ORDER BY uid DESC LIMIT ?", (aid, folder, min(int(batch), 500)))]
        if not uids:
            return 0
        cached = sorted(cache.get(aid, folder, uids))
        if cached:
            self.run(lambda conn: (self._select(conn, folder), self._refresh(conn, folder, cached, again=True)))
        db.run(f"DELETE FROM messages_recheck WHERE account_id=? AND folder=? AND uid IN ({','.join('?' * len(uids))})",
               (aid, folder, *uids))
        return len(cached)

    def _apply_flags(self, folder, recs):
        """Store fetched FLAGS in the cache; returns how many differed."""
        uids = [r["uid"] for r in recs]
        known = {}
        for chunk in _chunks(uids, 500):
            known.update(cache.get(self.account.id, folder, chunk))
        changed = 0
        for rec in recs:
            row = known.get(rec["uid"])
            if row is not None and set((row["flags"] or "").split()) != set(rec["flags"]):
                cache.set_flags(self.account.id, folder, rec["uid"], rec["flags"])
                changed += 1
        return changed

    # -- messages --
    def fetch_raw(self, folder, uid):
        def work(conn):
            self._select(conn, folder)
            typ, data = conn.uid("FETCH", str(int(uid)), "(UID FLAGS BODY.PEEK[])")
            recs = parse_fetch(data)
            if not recs or not recs[0]["lits"]:
                raise MessageGone("Message not found (it may have been moved or deleted)")
            if not cache.get(self.account.id, folder, [uid]):
                self._refresh(conn, folder, [uid])
            return recs[0]["lits"][0], recs[0]["flags"]

        return self.run(work)

    def set_flags(self, folder, uids, add=(), remove=()):
        def work(conn):
            self._select(conn, folder)
            for chunk in _uid_chunks(uids):
                if add:
                    conn.uid("STORE", _uidset(chunk), "+FLAGS.SILENT", "(" + " ".join(add) + ")")
                if remove:
                    conn.uid("STORE", _uidset(chunk), "-FLAGS.SILENT", "(" + " ".join(remove) + ")")
            rows = cache.get(self.account.id, folder, uids)
            for uid, row in rows.items():
                flags = (set((row["flags"] or "").split()) | set(add)) - set(remove)
                cache.set_flags(self.account.id, folder, uid, flags)

        self.run(work)

    def move(self, folder, uids, dest):
        if folder == dest:
            return

        def work(conn):
            self._select(conn, folder)
            # Neither MOVE nor UIDPLUS: COPY and mark \Deleted, then expunge once at the end.
            plain = "MOVE" not in self.slot.caps and "UIDPLUS" not in self.slot.caps
            done = []
            try:
                for chunk in _uid_chunks(uids):
                    uidset = _uidset(chunk)
                    if "MOVE" in self.slot.caps:
                        typ, data = conn.uid("MOVE", uidset, quote(dest))
                    else:
                        typ, data = conn.uid("COPY", uidset, quote(dest))
                        if typ == "OK":
                            conn.uid("STORE", uidset, "+FLAGS.SILENT", "(\\Deleted)")
                            if not plain:
                                conn.uid("EXPUNGE", uidset)
                    if typ != "OK":
                        raise MailError(f"Move failed: {data}")
                    done += chunk
            finally:
                if plain and done:
                    _expunge_only(conn, done)      # the chunks that were copied, even if a later one failed
                cache.forget(self.account.id, folder, done)

        self.run(work)

    def delete(self, folder, uids, trash=None):
        trash = trash or self.role_folder("trash", create_name="Trash")
        if trash and folder != trash:
            return self.move(folder, uids, trash)

        def work(conn):
            self._select(conn, folder)
            for chunk in _uid_chunks(uids):
                conn.uid("STORE", _uidset(chunk), "+FLAGS.SILENT", "(\\Deleted)")
                if "UIDPLUS" in self.slot.caps:
                    conn.uid("EXPUNGE", _uidset(chunk))
            if "UIDPLUS" not in self.slot.caps:
                _expunge_only(conn, uids)
            cache.forget(self.account.id, folder, uids)

        self.run(work)

    def empty(self, folder):
        """Delete every message in a folder for good. Returns how many were removed."""
        def work(conn):
            self._select(conn, folder, force=True)
            typ, data = conn.uid("SEARCH", "ALL")
            count = len((data[0] or b"").split()) if typ == "OK" and data else 0
            if count:
                conn.store("1:*", "+FLAGS.SILENT", "(\\Deleted)")
                conn.expunge()
            cache.forget(self.account.id, folder)
            return count

        return self.run(work)

    def append(self, folder, raw: bytes, flags=("\\Seen",)):
        def work(conn):
            typ, data = conn.append(quote(folder), "(" + " ".join(flags) + ")",
                                    imaplib.Time2Internaldate(time.time()), raw)
            if typ != "OK":
                raise MailError(f"Can't save to {utf7_decode(folder)}: {data}")
            m = re.search(rb"APPENDUID \d+ (\d+)", data[0] or b"") if data else None
            self.slot.selected = None if self.slot.selected == folder else self.slot.selected
            return int(m.group(1)) if m else None

        return self.run(work)


def _cache_matches(account, folder, tree, fulltext=None):
    from .. import db

    where, params = query.sql_where(tree, user_id=account.user_id, fulltext=fulltext)
    rows = db.q(f"SELECT m.uid FROM messages m WHERE m.account_id=? AND m.folder=? AND {where}",
                (account.id, folder, *params))
    return {r["uid"] for r in rows}


def probe(server, verify=True):
    """Admin connection test: connect, negotiate TLS, read capabilities. No login."""
    started = time.time()
    conn = open_connection(server, verify, timeout=10)
    try:
        typ, data = conn.capability()
        caps = data[0].decode() if typ == "OK" and data else ""
    finally:
        try:
            conn.logout()
        except Exception:
            pass
    return {"ok": True, "ms": int((time.time() - started) * 1000), "capabilities": caps}


def _chunks(items, n):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def state(account_id, folder):
    """What the last sync stored for a folder ({} if never synced)."""
    from .. import db

    row = db.one("SELECT * FROM folder_state WHERE account_id=? AND folder=?", (account_id, folder))
    return dict(row) if row else {}


def folder_complete(account_id, folder):
    return bool(state(account_id, folder).get("complete"))


# --- IMAP IDLE ------------------------------------------------------------------

class Idler:
    """Waits for changes in one folder with IMAP IDLE (RFC 2177), over a connection of
    its own. Python's imaplib had no IDLE before 3.14, so the command is spoken by hand:
    send `tag IDLE`, read untagged lines until something changes or time is up,
    send `DONE`, read the tagged reply.
    """

    CHANGE = re.compile(rb"^\* (?:\d+ (?:EXISTS|EXPUNGE|FETCH|RECENT)|VANISHED)\b", re.I)

    def __init__(self, account, folder="INBOX"):
        self.account, self.folder = account, folder
        self.conn = None
        self.supported = True
        self._done_lock = threading.Lock()
        self._done_sent = True
        self._stopped = False

    def open(self):
        self.conn = connect_account(self.account)
        typ, data = self.conn.capability()
        caps = set(data[0].decode().upper().split()) if typ == "OK" and data and data[0] else set()
        self.supported = "IDLE" in caps
        typ, _ = self.conn.select(quote(self.folder), readonly=True)
        if typ != "OK":
            raise MailError(f"Can't open folder {utf7_decode(self.folder)}")

    def wait(self, seconds):
        """IDLE for up to `seconds`. True when the folder changed. Raises on a broken
        connection (the caller reconnects)."""
        conn = self.conn
        tag = conn._new_tag()
        # A dead network would otherwise block the read forever.
        conn.sock.settimeout(seconds + 90)
        conn.send(tag + b" IDLE\r\n")
        while True:
            line = conn.readline()
            if not line:
                raise EOFError("IMAP server closed the connection")
            if line.startswith(b"+"):
                break
            if line.startswith(tag):
                raise MailError(f"IDLE refused: {line.decode(errors='replace').strip()}")
        with self._done_lock:
            self._done_sent = False
        timer = threading.Timer(seconds, self.done)
        timer.daemon = True
        timer.start()
        changed = False
        try:
            if self._stopped:
                self.done()
            while True:
                line = conn.readline()
                if not line:
                    raise EOFError("IMAP server closed the connection")
                if line.startswith(tag):
                    break
                if self.CHANGE.match(line):
                    changed = True
                    self.done()
        finally:
            timer.cancel()
        return changed

    def done(self):
        """End the current IDLE (safe to call from any thread, and more than once)."""
        with self._done_lock:
            if self._done_sent or self.conn is None:
                return
            self._done_sent = True
            try:
                self.conn.send(b"DONE\r\n")
            except OSError:
                pass

    def stop(self):
        self._stopped = True
        self.done()

    def close(self):
        conn, self.conn = self.conn, None
        if conn is not None:
            try:
                conn.sock.settimeout(10)
                conn.logout()
            except Exception:  # noqa: BLE001 - closing anyway
                pass
