"""The IMAP backend against a pretend server: connecting (SSL, STARTTLS, plain, the checked
address), the connection pool, folders, listing and search, changing messages, and IDLE."""
import imaplib
import logging
import ssl
import threading
import time
import types

import pytest

from fukumail import net
from fukumail.mail import cache, imap
from fukumail.mail.imap import MailError

ACCOUNT = types.SimpleNamespace(id=1, user_id=1, incoming={"host": "imap.example.org"},
                                username="ada", password="pw", tls_verify=True)


def uid_set(spec, every):
    """'1:3,7' as a server reads it, against the UIDs `every` in the folder."""
    if spec == "1:*":
        return set(every)
    out = set()
    for part in spec.split(","):
        a, _, b = part.partition(":")
        out.update(range(int(a), int(b or a) + 1))
    return out & set(every)


def unquote(name):
    return name[1:-1].replace('\\"', '"').replace("\\\\", "\\") if name.startswith('"') else name


class Box:
    """A pretend IMAP server. `no` lists commands answered NO; `fail` makes one raise."""

    def __init__(self, caps=()):
        self.caps = {"IMAP4REV1", *caps}
        self.folders = {"INBOX": {}}
        self.next = {}
        self.listing = None          # a LIST answer as given; else one line per folder
        self.uidvalidity = b"7"
        self.no = set()
        self.raises = {}
        self.log = []
        self.conns = []

    def add(self, folder="INBOX", sender="ada@example.org", subject="Hello", flags=(), raw=None):
        uid = self.next.get(folder, 1)
        self.next[folder] = uid + 1
        head = (f"From: {sender}\r\nSubject: {subject}\r\nMessage-ID: <{folder}-{uid}@example.org>\r\n"
                f"Date: Tue, 1 Dec 2026 10:00:00 +0000\r\n\r\n").encode()
        self.folders.setdefault(folder, {})[uid] = {"flags": set(flags), "head": head, "raw": raw or head + b"Hi\r\n"}
        return uid

    def fail(self, command, exc, times=99):
        self.raises[command] = [exc] * times

    def connect(self, *args):
        conn = Conn(self)
        self.conns.append(conn)
        return conn


class Conn:
    """The imaplib.IMAP4 methods ImapBackend uses, answered from a Box."""

    def __init__(self, box):
        self.box, self.sel, self._encoding, self._resp, self.encodings = box, None, "ascii", {}, []

    def _ok(self, *entry):
        self.box.log.append(entry)
        waiting = self.box.raises.get(entry[0])
        if waiting:
            raise waiting.pop()
        return entry[0] not in self.box.no

    def _msgs(self):
        return self.box.folders[self.sel]

    def capability(self):
        self._ok("CAPABILITY")
        return "OK", [" ".join(sorted(self.box.caps)).encode()]

    def enable(self, what):
        self._ok("ENABLE", what)
        return "OK", [b""]

    def noop(self):
        self._ok("NOOP")
        return "OK", [b""]

    def logout(self):
        self._ok("LOGOUT")
        return "BYE", [b""]

    def select(self, mailbox, readonly=False):
        name = unquote(mailbox)
        if not self._ok("SELECT", name, readonly) or name not in self.box.folders:
            return "NO", [b"no such folder"]
        self.sel = name
        self._resp = {"UIDNEXT": [str(self.box.next.get(name, 1)).encode()], "UIDVALIDITY": [self.box.uidvalidity]}
        return "OK", [str(len(self.box.folders[name])).encode()]

    def response(self, code):
        return code, self._resp.pop(code, [None])

    def _simple_command(self, name, *args):
        self._ok(name)
        self.sel = None
        return "OK", [b""]

    def list(self):
        if not self._ok("LIST"):
            return "NO", [b"denied"]
        return "OK", self.box.listing or [f'(\\HasNoChildren) "/" "{n}"'.encode() for n in self.box.folders]

    def status(self, mailbox, items):
        name = unquote(mailbox)
        if not self._ok("STATUS", name) or name not in self.box.folders:
            return "NO", [b"no such folder"]
        msgs = self.box.folders[name].values()
        unseen = sum("\\Seen" not in m["flags"] for m in msgs)
        return "OK", [f'"{name}" (MESSAGES {len(msgs)} UNSEEN {unseen})'.encode()]

    def create(self, mailbox):
        if not self._ok("CREATE", unquote(mailbox)):
            return "NO", [b"[ALREADYEXISTS] it is there"]
        self.box.folders.setdefault(unquote(mailbox), {})
        return "OK", [b""]

    def subscribe(self, mailbox):
        self._ok("SUBSCRIBE", unquote(mailbox))
        return "OK", [b""]

    def unsubscribe(self, mailbox):
        self._ok("UNSUBSCRIBE", unquote(mailbox))
        return "OK", [b""]

    def rename(self, old, new):
        if not self._ok("RENAME", unquote(old), unquote(new)):
            return "NO", [b"in use"]
        self.box.folders[unquote(new)] = self.box.folders.pop(unquote(old))
        return "OK", [b""]

    def delete(self, mailbox):
        if not self._ok("DELETE", unquote(mailbox)):
            return "NO", [b"in use"]
        self.box.folders.pop(unquote(mailbox))
        return "OK", [b""]

    def store(self, spec, op, flags):
        self._ok("STORE", spec, op, flags)
        self._flag(uid_set(spec, self._msgs()), op, flags)
        return "OK", [b""]

    def _flag(self, uids, op, flags):
        names = set(flags.strip("()").split())
        for uid in uids:
            m = self._msgs()[uid]
            m["flags"] = m["flags"] | names if op.startswith("+") else m["flags"] - names

    def expunge(self):
        self._ok("EXPUNGE")
        for uid in [u for u, m in self._msgs().items() if "\\Deleted" in m["flags"]]:
            del self._msgs()[uid]
        return "OK", [b""]

    def _search(self, args):
        if args[:1] == ("CHARSET",):
            self.encodings.append(self._encoding)
            args = args[2:]
        if not self._ok("SEARCH", *args):
            return "NO", [b"bad search"]
        found = set(self._msgs())
        args = list(args)
        while args:
            key = args.pop(0)
            if key == "DELETED":
                found = {u for u in found if "\\Deleted" in self._msgs()[u]["flags"]}
            elif key == "UID":
                found &= uid_set(args.pop(0), found)
            elif key in ("FROM", "TEXT"):
                word = unquote(args.pop(0)).lower().encode()
                found = {u for u in found if word in self._msgs()[u]["raw"].lower()}
        return "OK", [" ".join(str(u) for u in sorted(found)).encode()]

    def _copy(self, uids, dest):
        for uid in sorted(uids):
            new = self.box.add(dest)
            self.box.folders[dest][new] = dict(self._msgs()[uid])

    def uid(self, cmd, *args):
        if cmd == "SEARCH":
            if args[:1] == ("CHARSET",) and "CHARSET" in self.box.raises:
                self._ok("CHARSET")
            return self._search(args)
        if cmd == "FETCH":
            return self._fetch(*args)
        uids = uid_set(args[0], self._msgs())
        if not self._ok(cmd, *args):
            return "NO", [b"over quota"]
        if cmd == "STORE":
            self._flag(uids, args[1], args[2])
        elif cmd in ("MOVE", "COPY"):
            dest = unquote(args[1])
            if dest not in self.box.folders:
                return "NO", [b"[TRYCREATE] no such folder"]
            self._copy(uids, dest)
            if cmd == "MOVE":
                for uid in uids:
                    del self._msgs()[uid]
        elif cmd == "EXPUNGE":
            for uid in [u for u in uids if "\\Deleted" in self._msgs()[u]["flags"]]:
                del self._msgs()[uid]
        return "OK", [b""]

    def _fetch(self, spec, items):
        self._ok("FETCH", spec, items)
        out = []
        for i, uid in enumerate(sorted(uid_set(spec, self._msgs())), 1):
            m = self._msgs()[uid]
            meta = f'{i} (UID {uid} FLAGS ({" ".join(sorted(m["flags"]))}) RFC822.SIZE {len(m["raw"])}'
            if "BODY.PEEK[]" in items:
                out += [(f"{meta} BODY[] {{{len(m['raw'])}}}".encode(), m["raw"]), b")"]
            elif "HEADER" in items:
                out += [(f"{meta} BODY[HEADER.FIELDS (FROM)] {{{len(m['head'])}}}".encode(), m["head"]), b")"]
            else:
                out.append(f"{meta})".encode())
        return "OK", out

    def append(self, mailbox, flags, date, raw):
        name = unquote(mailbox)
        if not self._ok("APPEND", name, flags):
            return "NO", [b"over quota"]
        uid = self.box.add(name, raw=raw)
        return "OK", [f"[APPENDUID 7 {uid}] done".encode() if "UIDPLUS" in self.box.caps else b"done"]

    def getquotaroot(self, mailbox):
        if not self._ok("GETQUOTAROOT", mailbox):
            return "NO", [b"no quota"]
        return "OK", [[b'"INBOX" ""'], [b'"" (STORAGE 512 1024)']]


def quiet_pool():
    """A Pool without its reaper thread."""
    pool = imap.Pool.__new__(imap.Pool)
    pool._slots, pool._lock = {}, threading.Lock()
    return pool


@pytest.fixture
def box(empty_db, monkeypatch):
    box = Box()
    monkeypatch.setattr(imap, "connect", box.connect)
    return box


@pytest.fixture
def be(box):
    return imap.ImapBackend(ACCOUNT, use_pool=quiet_pool())


def sent(box, *names):
    return [e for e in box.log if e[0] in names]


# --- connecting ------------------------------------------------------------------------

def test_tls_context_checks_certificates_unless_told_not_to():
    strict, loose = imap.tls_context(), imap.tls_context(verify=False)
    assert (strict.verify_mode, strict.check_hostname, strict.minimum_version) == (ssl.CERT_REQUIRED, True, ssl.TLSVersion.TLSv1_2)
    assert (loose.verify_mode, loose.check_hostname) == (ssl.CERT_NONE, False)


def test_sockets_go_to_the_checked_address_and_tls_checks_the_name(monkeypatch):
    monkeypatch.setattr(imap.socket, "create_connection", lambda addr, timeout: ("sock", addr))
    plain = imap._PinnedIMAP.__new__(imap._PinnedIMAP)
    plain.host, plain.port, plain._pin = "imap.example.org", 143, "93.184.216.34"
    assert plain._create_socket(5) == ("sock", ("93.184.216.34", 143))
    plain._pin = None
    assert plain._create_socket(5) == ("sock", ("imap.example.org", 143))
    tls = imap._PinnedIMAPSSL.__new__(imap._PinnedIMAPSSL)
    tls.host, tls.port, tls._pin = "imap.example.org", 993, "93.184.216.34"
    tls.ssl_context = types.SimpleNamespace(wrap_socket=lambda sock, server_hostname: (sock, server_hostname))
    assert tls._create_socket(5) == (("sock", ("93.184.216.34", 993)), "imap.example.org")


@pytest.fixture
def made(monkeypatch):
    """The IMAP connection classes, replaced by one that records how it was made."""
    class Made:
        fail = None

        def __init__(self, kind, host, port, pin):
            self.kind, self.host, self.port, self.pin, self.tls = kind, host, port, pin, None
            if Made.fail:
                raise Made.fail

        def starttls(self, ssl_context):
            self.tls = ssl_context

    monkeypatch.setattr(imap, "_PinnedIMAPSSL", lambda host, port, pin, ctx, timeout: Made("ssl", host, port, pin))
    monkeypatch.setattr(imap, "_PinnedIMAP", lambda host, port, pin, timeout: Made("plain", host, port, pin))
    return Made


@pytest.mark.parametrize("security, kind, starttls, port", [
    (None, "ssl", False, 993),
    ("starttls", "plain", True, 143),
    ("none", "plain", False, 143),
])
def test_each_kind_of_connection(made, security, kind, starttls, port):
    conn = imap.open_connection({"host": "imap.example.org", "port": port, "security": security})
    assert (conn.kind, conn.port, conn.pin, conn.tls is not None) == (kind, port, None, starttls)


def test_a_typed_server_is_reached_at_the_checked_address(made, monkeypatch):
    monkeypatch.setattr(net, "resolve", lambda host, port, allow_private: "93.184.216.34")
    assert imap.open_connection({"host": "imap.example.org", "_custom": True}).pin == "93.184.216.34"
    with pytest.raises(MailError, match="unencrypted over the internet"):
        imap.open_connection({"host": "imap.example.org", "port": 143, "security": "none", "_custom": True})
    monkeypatch.setattr(net, "resolve", lambda host, port, allow_private: "10.0.0.5")
    assert imap.open_connection({"host": "imap.lan", "port": 143, "security": "none", "_custom": True}).pin == "10.0.0.5"


@pytest.mark.parametrize("reason, expected", [
    ("imap.lan is a private address", "which your administrator doesn't allow"),
    ("nowhere.example does not resolve", "^nowhere.example does not resolve$"),
])
def test_a_typed_server_that_is_refused(monkeypatch, reason, expected):
    def refuse(host, port, allow_private):
        raise net.BlockedAddress(reason)
    monkeypatch.setattr(net, "resolve", refuse)
    with pytest.raises(MailError, match=expected):
        imap.server_pin({"host": "imap.lan", "_custom": True}, 993)


def test_no_server_configured(made):
    with pytest.raises(MailError, match="No IMAP server configured"):
        imap.open_connection({})


@pytest.mark.parametrize("host, exc, expected", [
    ("imap.example.org", ConnectionRefusedError("refused"), r"Can't reach IMAP server imap.example.org:993 \(refused\)$"),
    ("192.0.2.7", ssl.SSLCertVerificationError("hostname mismatch, certificate is not valid for '192.0.2.7'"),
     "enter the server's name instead of 192.0.2.7"),
])
def test_a_server_that_cannot_be_reached(made, host, exc, expected):
    made.fail = exc
    with pytest.raises(MailError, match=expected):
        imap.open_connection({"host": host})


def test_sign_in_and_a_wrong_password(monkeypatch):
    calls = []

    class Server:
        def login(self, user, password):
            calls.append(("login", user))
            if password != "pw":
                raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

        def logout(self):
            calls.append("logout")
            raise OSError("gone")

    monkeypatch.setattr(imap, "open_connection", lambda server, verify: Server())
    assert isinstance(imap.connect({"host": "imap.example.org"}, "ada", "pw"), Server)
    with pytest.raises(MailError, match="Sign-in failed"):
        imap.connect({"host": "imap.example.org"}, "ada", "nope")
    assert calls == [("login", "ada"), ("login", "ada"), "logout"]         # closed after the refusal


def test_the_admin_probe_reads_capabilities_without_signing_in(monkeypatch):
    box = Box(caps=["IDLE"])
    box.fail("LOGOUT", OSError("gone"))
    monkeypatch.setattr(imap, "open_connection", lambda server, verify, timeout: box.connect())
    result = imap.probe({"host": "imap.example.org"})
    assert result["ok"] and result["capabilities"] == "IDLE IMAP4REV1"
    assert [e[0] for e in box.log] == ["CAPABILITY", "LOGOUT"]


# --- small parsers ------------------------------------------------------------------------

def test_fetch_answers_split_over_several_parts():
    data = [b"1 (UID 4 FLAGS (\\Seen)", b" RFC822.SIZE 9)",
            (b"2 (UID 5 BODY[HEADER] {3}", b"one"), (b" BODY[TEXT] {3}", b"two"), b")"]
    recs = imap.parse_fetch(data)
    assert [(r["uid"], r["flags"], r["size"], r["lits"]) for r in recs] == [(4, ["\\Seen"], 9, []), (5, [], 0, [b"one", b"two"])]


def test_small_helpers():
    assert imap._internaldate_epoch("not a date") == 0
    assert imap._text([b"[ALREADYEXISTS]", None, "it is there"]) == "[ALREADYEXISTS] it is there"
    assert imap.parse_quota([[(b'"" (STORAGE 1 2)', b"")]]) == (1024, 2048)


# --- the connection pool -------------------------------------------------------------------

def test_the_reaper_closes_only_idle_connections_it_can_take(monkeypatch):
    me, real_sleep, naps = threading.current_thread(), time.sleep, []

    def sleep(seconds):
        if threading.current_thread() is not me:     # another Pool's reaper waking up
            return real_sleep(seconds)
        naps.append(seconds)
        if len(naps) > 1:
            raise StopIteration
    monkeypatch.setattr(imap, "time", types.SimpleNamespace(time=time.time, sleep=sleep))
    box, pool = Box(), quiet_pool()
    idle, busy, recent = pool.slot(1), pool.slot(2), pool.slot(3)
    for slot in (idle, busy, recent):
        slot.conn = box.connect()
    idle.last_used = busy.last_used = 0
    recent.last_used = time.time()
    busy.lock = threading.Lock()
    busy.lock.acquire()
    with pytest.raises(StopIteration):
        pool._reaper()
    assert (idle.conn, busy.conn is not None, recent.conn is not None) == (None, True, True)
    assert naps == [60, 60]


def test_dropping_a_connection_ignores_a_failed_logout():
    box, pool = Box(), quiet_pool()
    box.fail("LOGOUT", OSError("gone"))
    pool.slot(1).conn, pool.slot(1).selected = box.connect(), "INBOX"
    pool.drop(1)
    assert (pool.slot(1).conn, pool.slot(1).selected) == (None, None)


# --- the backend's connection -----------------------------------------------------------------

def test_the_first_command_signs_in_and_turns_on_condstore(box, be):
    box.caps |= {"CONDSTORE", "ENABLE"}
    assert be.unread_count("INBOX") == (0, 0)
    assert be.slot.caps == {"IMAP4REV1", "CONDSTORE", "ENABLE"} and be.slot.conn._encoding == "utf-8"
    assert [e[0] for e in box.log] == ["CAPABILITY", "ENABLE", "STATUS"]


def test_capabilities_that_fail_to_load(box, be):
    box.caps |= {"CONDSTORE", "ENABLE"}
    box.fail("ENABLE", imaplib.IMAP4.error("not now"))
    be.unread_count("INBOX")
    assert "CONDSTORE" in be.slot.caps
    imap.Pool._close(be.slot)
    box.fail("CAPABILITY", OSError("odd"))
    be.unread_count("INBOX")
    assert be.slot.caps == set()


def test_an_idle_connection_is_checked_before_use(box, be):
    be.unread_count("INBOX")
    be.slot.last_used = time.time() - 61
    be.unread_count("INBOX")
    assert [e[0] for e in box.log] == ["CAPABILITY", "STATUS", "NOOP", "STATUS"]


def test_a_dropped_connection_is_opened_again_once(box, be, caplog):
    caplog.set_level(logging.INFO)
    box.add()
    box.fail("STATUS", OSError("reset"), times=1)
    assert be.unread_count("INBOX") == (1, 1)
    assert len(box.conns) == 2 and "dropped (reset), reconnecting" in caplog.text
    box.fail("STATUS", OSError("reset"), times=2)
    with pytest.raises(MailError, match="Lost connection to the mail server: reset"):
        be.unread_count("INBOX")


def test_an_imap_error_becomes_a_mail_error(box, be):
    box.fail("GETQUOTAROOT", imaplib.IMAP4.error("GETQUOTAROOT command error: BAD"))
    box.caps.add("QUOTA")
    with pytest.raises(MailError, match="GETQUOTAROOT command error"):
        be.quota()


def test_quota(box, be):
    assert be.quota() is None                    # no QUOTA extension
    box.caps.add("QUOTA")
    imap.Pool._close(be.slot)
    assert be.quota() == (512 * 1024, 1024 * 1024)
    box.no.add("GETQUOTAROOT")
    assert be.quota() is None


def test_a_folder_the_server_will_not_open(box, be):
    be.list("INBOX")
    with pytest.raises(MailError, match="Can't open folder Entwürfe"):
        be.list(imap.utf7_encode("Entwürfe"))
    assert be.slot.selected is None                  # the next command selects again


def test_a_folder_without_uidvalidity_stores_no_state(box, be):
    box.uidvalidity = None
    be.list("INBOX")
    assert imap.state(1, "INBOX") == {}


# --- folders --------------------------------------------------------------------------------

def test_folders_with_their_roles_depth_and_counts(box, be):
    box.add(flags=["\\Seen"])
    box.add()
    drafts = "Parent/" + imap.utf7_encode("Πρόχειρα")
    box.listing = [
        b'(\\HasNoChildren) "/" "INBOX"',
        b'() "/" "Sent"',                                # a guessed Sent ...
        b'(\\HasNoChildren \\Sent) "/" "Sent Items"',    # ... loses to the one the server marks
        (b'(\\HasNoChildren) "/" {7}', b"Archief"),      # a name sent as a literal
        None,
        b'(\\Noselect \\HasChildren) "/" "Parent"',
        f'(\\HasNoChildren) "/" "{drafts}"'.encode(),
        b'(\\HasNoChildren) NIL "Flat"',
        b'(\\HasNoChildren \\All) "/" "Everything"',
        b'(\\NonExistent) "/" "Gone"',
        b"not a LIST line",
        b'(\\HasNoChildren) "/" "Say \\"hi\\""',
    ]
    folders = be.folders()
    assert [(f["path"], f["name"], f["role"], f["depth"]) for f in folders] == [
        ("INBOX", "INBOX", "inbox", 0),
        ("Parent/Πρόχειρα", "Πρόχειρα", "drafts", 1),
        ("Sent Items", "Sent Items", "sent", 0),
        ("Everything", "Everything", "archive", 0),
        ("Archief", "Archief", None, 0),
        ("Flat", "Flat", None, 0),
        ('Say "hi"', 'Say "hi"', None, 0),
        ("Sent", "Sent", None, 0),
    ]
    assert (folders[0]["unread"], folders[0]["total"], folders[-1]["total"]) == (1, 2, 0)
    assert folders[1]["id"] == drafts and folders[5]["delim"] == ""


def test_a_folder_list_that_is_refused(box, be):
    box.no.add("LIST")
    with pytest.raises(MailError, match="Can't list folders"):
        be.folders()


def test_status_that_fails_counts_nothing(box, be):
    box.fail("STATUS", imaplib.IMAP4.error("BAD"))
    assert be.unread_count("INBOX") == (0, 0)


def test_the_folder_for_a_role(box, be):
    box.folders["Junk"] = {}
    assert be.role_folder("junk") == "Junk"
    assert be.role_folder("trash") is None
    assert be.role_folder("trash", create_name="Papierkörbe") == imap.utf7_encode("Papierkörbe")
    assert imap.utf7_encode("Papierkörbe") in box.folders


def test_create_a_folder_inside_another(box, be):
    made = "Work." + imap.utf7_encode("Ünï")
    assert be.create_folder("Ünï", parent="Work", delim=".") == made
    assert sent(box, "CREATE", "SUBSCRIBE") == [("CREATE", made), ("SUBSCRIBE", made)]
    box.no.add("CREATE")
    with pytest.raises(MailError, match=r"Can't create folder: \[ALREADYEXISTS\] it is there"):
        be.create_folder("Work")


@pytest.mark.parametrize("caps, leave", [({"UNSELECT"}, ("UNSELECT",)), (set(), ("SELECT", "INBOX", True))])
def test_rename_leaves_the_folder_first(box, be, caps, leave):
    box.caps |= caps
    box.folders["Work"] = {}
    box.add("Work")
    be.list("Work")
    box.fail("UNSUBSCRIBE", imaplib.IMAP4.error("not subscribed"))
    be.rename_folder("Work", "Jobs")
    assert box.log[-4:] == [leave, ("RENAME", "Work", "Jobs"), ("SUBSCRIBE", "Jobs"), ("UNSUBSCRIBE", "Work")]
    assert cache.cached_uids(1, "Jobs") == {1} and be.slot.selected is None


def test_a_rename_the_server_refuses(box, be):
    box.no.add("RENAME")
    with pytest.raises(MailError, match="Can't rename folder: in use"):
        be.rename_folder("INBOX", "Old")


@pytest.mark.parametrize("caps, moves", [({"MOVE"}, ["MOVE"]), (set(), ["COPY", "STORE", "EXPUNGE"])])
def test_delete_a_folder_moves_its_mail_to_trash(box, be, caps, moves):
    box.caps |= caps
    box.folders.update(Work={}, Trash={})
    box.add("Work")
    box.add("Work")
    be.list("Work")
    box.fail("UNSUBSCRIBE", imaplib.IMAP4.error("not subscribed"))
    assert be.delete_folder("Work", trash="Trash") == 2
    assert [e[0] for e in box.log if e[0] in ("MOVE", "COPY", "STORE", "EXPUNGE")] == moves
    assert "Work" not in box.folders and len(box.folders["Trash"]) == 2 and cache.count(1, "Work") == 0


def test_delete_a_folder_when_the_server_refuses(box, be):
    box.folders["Work"] = {}
    box.add("Work")
    with pytest.raises(MailError, match="Couldn't move the messages to Nowhere: .*no such folder"):
        be.delete_folder("Work", trash="Nowhere")
    box.no.add("DELETE")
    with pytest.raises(MailError, match="Can't delete folder: in use"):
        be.delete_folder("Work")
    assert len(box.folders["Work"]) == 1


# --- listing and search ----------------------------------------------------------------------

def run(be, fn):
    return be.run(lambda conn: (be._select(conn, "INBOX"), fn(conn))[1])


def test_search_with_words_outside_ascii(box, be):
    box.add(raw="Subject: hi\r\n\r\ncafé\r\n".encode())
    box.add()
    be.unread_count("INBOX")
    conn = be.slot.conn
    conn._encoding = "ascii"
    assert run(be, lambda conn: be._search(conn, ["TEXT", '"café"'])) == [1]
    assert conn.encodings == ["utf-8"] and conn._encoding == "ascii"         # UTF-8 for that search only


def test_a_server_without_charset_support(box, be):
    box.add()
    box.fail("CHARSET", imaplib.IMAP4.error("BADCHARSET"))
    assert run(be, lambda conn: be._search(conn, ["ALL"])) == [1]
    assert run(be, lambda conn: be._search(conn, ["TEXT", '"Ω"'])) is None


def test_a_search_the_server_refuses(box, be):
    box.no.add("SEARCH")
    assert run(be, lambda conn: be._search(conn, ["FROM", '"x"'])) is None
    with pytest.raises(MailError, match="Search failed"):
        run(be, be._all_uids)
    box.fail("SEARCH", imaplib.IMAP4.error("BAD"))
    assert run(be, lambda conn: be._search(conn, ["FROM", '"x"'])) is None


def test_the_server_searches_a_folder_not_yet_cached(box, be):
    box.add(sender="ada@example.org")
    bob = box.add(sender="bob@example.org", subject="Lunch")
    found = be.list("INBOX", q="from:bob")
    assert found["total"] == 1 and found["items"][0]["subject"] == "Lunch" and found["items"][0]["uid"] == bob
    assert be.list("INBOX", q="from:bob tag:none") == {"total": 0, "items": []}


def test_a_plain_listing_forgets_messages_the_server_no_longer_has(box, be):
    assert be.list("INBOX") == {"total": 0, "items": []}
    box.add()
    cache.upsert(1, "INBOX", 99, imap.summary_from_headers(b"Subject: gone\r\n\r\n"), [], 1)
    assert be.list("INBOX")["total"] == 1
    assert cache.cached_uids(1, "INBOX") == {1}


def test_a_deep_search_of_a_cached_folder_asks_the_server(box, be):
    box.add(sender="bob@example.org")
    be.sync_folder("INBOX")
    box.log.clear()
    assert be.list("INBOX", q="from:bob", deep=True)["total"] == 1
    assert ("SEARCH", "FROM", '"bob"') in box.log


def test_a_broken_cache_falls_back_to_the_server(box, be, monkeypatch, caplog):
    box.add()
    be.sync_folder("INBOX")

    def broken(*args):
        raise RuntimeError("disk I/O error")
    monkeypatch.setattr(cache, "page", broken)
    assert be.list("INBOX")["total"] == 1
    assert "Cache listing failed for INBOX" in caplog.text


def test_a_mail_error_while_catching_up_is_not_hidden(box, be, monkeypatch):
    box.add()
    be.sync_folder("INBOX")

    def down(*args):
        raise MailError("Lost connection to the mail server")
    monkeypatch.setattr("fukumail.mail.sync.sync_and_notify", down)
    with pytest.raises(MailError, match="Lost connection"):
        be.list("INBOX")


def test_a_sync_can_stop_part_way_and_pause_between_batches(box, be):
    for _ in range(120):
        box.add()
    asked = []
    result = be.sync_folder("INBOX", batch=50, pause=0.001, should_stop=lambda: asked.append(1) or len(asked) > 1)
    assert result == {"new": 50, "gone": 0, "changed": 0, "complete": False}
    assert not imap.folder_complete(1, "INBOX")


# --- changing messages ------------------------------------------------------------------------

def test_fetch_a_whole_message(box, be):
    uid = box.add(flags=["\\Seen"])
    raw, flags = be.fetch_raw("INBOX", uid)
    assert raw.endswith(b"Hi\r\n") and flags == ["\\Seen"]
    assert cache.cached_uids(1, "INBOX") == {uid}
    with pytest.raises(MailError, match="Message not found"):
        be.fetch_raw("INBOX", 42)


def test_set_flags_on_the_server_and_in_the_cache(box, be):
    uid = box.add(flags=["\\Seen"])
    be.list("INBOX")
    be.set_flags("INBOX", [uid], add=["\\Flagged"], remove=["\\Seen"])
    assert box.folders["INBOX"][uid]["flags"] == {"\\Flagged"}
    assert cache.get(1, "INBOX", [uid])[uid]["flags"].split() == ["\\Flagged"]


def test_a_move_to_the_same_folder_does_nothing(box, be):
    be.move("INBOX", [1], "INBOX")
    assert box.log == []


@pytest.mark.parametrize("caps, commands", [({"MOVE"}, ["MOVE"]), ({"UIDPLUS"}, ["COPY", "STORE", "EXPUNGE"])])
def test_move(box, be, caps, commands):
    box.caps |= caps
    box.folders["Archive"] = {}
    uid = box.add()
    be.list("INBOX")
    be.move("INBOX", [uid], "Archive")
    assert [e[0] for e in box.log if e[0] in ("MOVE", "COPY", "STORE", "EXPUNGE")] == commands
    assert (len(box.folders["INBOX"]), len(box.folders["Archive"]), cache.count(1, "INBOX")) == (0, 1, 0)


def test_a_move_the_server_refuses(box, be):
    box.caps.add("MOVE")
    uid = box.add()
    with pytest.raises(MailError, match="Move failed"):
        be.move("INBOX", [uid], "Nowhere")
    assert len(box.folders["INBOX"]) == 1


def test_delete_moves_to_a_trash_made_when_missing(box, be):
    box.caps.add("MOVE")
    uid = box.add()
    be.delete("INBOX", [uid])
    assert list(box.folders["Trash"]) == [1] and not box.folders["INBOX"]


@pytest.mark.parametrize("caps, expunge", [({"UIDPLUS"}, ("EXPUNGE", "1")), (set(), ("EXPUNGE",))])
def test_delete_in_the_trash_is_for_good(box, be, caps, expunge):
    box.caps |= caps
    box.folders["Trash"] = {}
    uid = box.add("Trash")
    keep = box.add("Trash")
    be.list("Trash")
    be.delete("Trash", [uid], trash="Trash")
    assert list(box.folders["Trash"]) == [keep] and cache.cached_uids(1, "Trash") == {keep}
    assert expunge in box.log


def test_empty_a_folder(box, be):
    assert be.empty("INBOX") == 0
    assert "STORE" not in [e[0] for e in box.log]
    box.add()
    box.add()
    be.list("INBOX")
    assert be.empty("INBOX") == 2
    assert box.folders["INBOX"] == {} and cache.count(1, "INBOX") == 0


def test_append(box, be):
    be.list("INBOX")
    assert be.append("INBOX", b"Subject: x\r\n\r\nbody") is None
    assert be.slot.selected is None                   # the next command opens it again
    box.caps.add("UIDPLUS")
    assert be.append("INBOX", b"Subject: y\r\n\r\nbody", flags=("\\Seen", "\\Draft")) == 2
    assert box.log[-1] == ("APPEND", "INBOX", "(\\Seen \\Draft)")
    box.no.add("APPEND")
    with pytest.raises(MailError, match="Can't save to Entwürfe"):
        be.append(imap.utf7_encode("Entwürfe"), b"x")


# --- IDLE -------------------------------------------------------------------------------------

def test_idle_opens_the_folder_read_only(box):
    box.caps.add("IDLE")
    idler = imap.Idler(ACCOUNT)
    idler.open()
    assert idler.supported and box.log[-1] == ("SELECT", "INBOX", True)
    with pytest.raises(MailError, match="Can't open folder Ordner"):
        imap.Idler(ACCOUNT, "Ordner").open()


class LineConn:
    def __init__(self, lines):
        self.lines, self.sent = list(lines), []
        self.sock = types.SimpleNamespace(settimeout=lambda s: None)

    def _new_tag(self):
        return b"T1"

    def send(self, data):
        self.sent.append(data)

    def readline(self):
        return self.lines.pop(0)


@pytest.mark.parametrize("lines, error", [
    ([b"* OK still here\r\n", b"T1 BAD unknown command\r\n"], "IDLE refused: T1 BAD unknown command"),
    ([b""], "closed the connection"),
])
def test_idle_that_never_starts(lines, error):
    idler = imap.Idler(ACCOUNT)
    idler.conn = LineConn(lines)
    with pytest.raises((MailError, EOFError), match=error):
        idler.wait(60)


def test_ending_idle_on_a_broken_connection_and_closing(monkeypatch):
    idler = imap.Idler(ACCOUNT)
    idler.conn = LineConn([])
    idler._done_sent = False
    monkeypatch.setattr(idler.conn, "send", lambda data: (_ for _ in ()).throw(OSError("broken pipe")))
    idler.done()
    assert idler._done_sent
    monkeypatch.setattr(idler.conn, "logout", lambda: (_ for _ in ()).throw(OSError("gone")), raising=False)
    idler.close()
    assert idler.conn is None
    idler.close()                                     # twice is fine

