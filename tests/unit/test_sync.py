"""Incremental folder sync (ImapBackend.sync_folder) and IMAP IDLE (Idler), against a
fake IMAP connection that records what was asked."""
import re
import time
import types

import pytest

from halcyon import db
from halcyon.mail import cache, imap


class FakeServer:
    """One folder on a pretend IMAP server. `condstore` toggles HIGHESTMODSEQ."""

    def __init__(self, condstore=True):
        self.condstore = condstore
        self.msgs = {}          # uid -> {"flags": [...], "modseq": n}
        self.uidnext = 1
        self.modseq = 1
        self.calls = []

    def add(self, flags=()):
        self.modseq += 1
        self.msgs[self.uidnext] = {"flags": list(flags), "modseq": self.modseq}
        self.uidnext += 1

    def set_flags(self, uid, flags):
        self.modseq += 1
        self.msgs[uid] = {"flags": list(flags), "modseq": self.modseq}

    def expunge(self, uid):
        self.modseq += 1
        del self.msgs[uid]


class FakeConn:
    def __init__(self, server):
        self.s = server
        self._encoding = "utf-8"
        self._resp = {}

    def noop(self):
        return "OK", [b""]

    def select(self, mailbox, readonly=False):
        s = self.s
        s.calls.append("SELECT")
        self._resp = {"UIDNEXT": [str(s.uidnext).encode()], "UIDVALIDITY": [b"7"],
                      "HIGHESTMODSEQ": [str(s.modseq).encode()] if s.condstore else [None]}
        return "OK", [str(len(s.msgs)).encode()]

    def response(self, code):
        return code, self._resp.pop(code, [None])

    def _uids(self, spec):
        if spec == "1:*":
            return sorted(self.s.msgs)
        return [int(u) for u in spec.split(",") if int(u) in self.s.msgs]

    def uid(self, cmd, *args):
        s = self.s
        if cmd == "SEARCH":
            s.calls.append("SEARCH")
            return "OK", [" ".join(str(u) for u in sorted(s.msgs)).encode()]
        assert cmd == "FETCH"
        spec, items = args     # like imaplib 3.13: modifiers go in the second argument
        m = re.search(r"CHANGEDSINCE (\d+)", items)
        since = int(m.group(1)) if m else None
        s.calls.append("FETCH-HEADERS" if "HEADER" in items else ("FETCH-CHANGED" if since else "FETCH-FLAGS"))
        out = []
        for i, uid in enumerate(self._uids(spec), 1):
            m = s.msgs[uid]
            if since is not None and m["modseq"] <= since:
                continue
            flags = " ".join(m["flags"])
            if "HEADER" in items:
                head = (f"From: Ada <ada@example.org>\r\nSubject: Message {uid}\r\n"
                        f"Message-ID: <{uid}@example.org>\r\nDate: Tue, 1 Dec 2026 10:00:00 +0000\r\n\r\n").encode()
                meta = f'{i} (UID {uid} FLAGS ({flags}) RFC822.SIZE 100 BODY[HEADER.FIELDS (FROM)] {{{len(head)}}}'
                out += [(meta.encode(), head), b")"]
            else:
                out.append(f"{i} (UID {uid} FLAGS ({flags}))".encode())
        return "OK", out


@pytest.fixture()
def backend(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "halcyon.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()

    def make(server):
        acc = types.SimpleNamespace(id=1, user_id=1)
        be = imap.ImapBackend(acc, use_pool=imap.Pool())
        be.slot.conn = FakeConn(server)
        be.slot.last_used = time.time()
        return be

    yield make
    db._local.conn.close()
    db._local.conn = None


def test_first_sync_caches_everything(backend):
    srv = FakeServer()
    for _ in range(120):
        srv.add()
    be = backend(srv)
    res = be.sync_folder("INBOX", batch=50)
    assert res == {"new": 120, "gone": 0, "changed": 0, "complete": True}
    assert cache.count(1, "INBOX") == 120
    assert imap.folder_complete(1, "INBOX")
    assert srv.calls.count("FETCH-HEADERS") == 3       # 50 + 50 + 20, newest first


def test_nothing_changed_costs_one_select(backend):
    srv = FakeServer()
    srv.add()
    be = backend(srv)
    be.sync_folder("INBOX")
    srv.calls.clear()
    assert be.sync_folder("INBOX") == {"new": 0, "gone": 0, "changed": 0, "complete": True}
    assert srv.calls == ["SELECT"]


def test_flag_change_uses_changedsince(backend):
    srv = FakeServer()
    srv.add()
    srv.add()
    be = backend(srv)
    be.sync_folder("INBOX")
    srv.calls.clear()
    srv.set_flags(1, ["\\Seen"])
    res = be.sync_folder("INBOX")
    assert res["changed"] == 1 and res["new"] == 0
    assert srv.calls == ["SELECT", "FETCH-CHANGED"]    # no full UID SEARCH
    assert cache.get(1, "INBOX", [1])[1]["flags"] == "\\Seen"


def test_new_and_expunged(backend):
    srv = FakeServer()
    for _ in range(3):
        srv.add()
    be = backend(srv)
    be.sync_folder("INBOX")
    srv.expunge(2)
    srv.add()
    res = be.sync_folder("INBOX")
    assert (res["new"], res["gone"]) == (1, 1)
    assert sorted(cache.cached_uids(1, "INBOX")) == [1, 3, 4]


def test_list_served_from_cache_when_complete(backend):
    srv = FakeServer()
    for _ in range(4):
        srv.add()
    be = backend(srv)
    be.sync_folder("INBOX")
    srv.add()          # arrives later: list() catches up before paging
    srv.calls.clear()
    page = be.list("INBOX", 0, 2)
    assert page["total"] == 5
    assert [i["uid"] for i in page["items"]] == [5, 4]
    assert "SEARCH" in srv.calls and srv.calls.count("FETCH-HEADERS") == 1


def test_without_condstore_checks_recent_flags(backend):
    srv = FakeServer(condstore=False)
    srv.add()
    be = backend(srv)
    be.sync_folder("INBOX")
    srv.set_flags(1, ["\\Flagged"])
    srv.calls.clear()
    res = be.sync_folder("INBOX")
    assert res["changed"] == 1
    assert srv.calls == ["SELECT", "FETCH-FLAGS"]


def test_uidvalidity_change_resets(backend):
    srv = FakeServer()
    srv.add()
    be = backend(srv)
    be.sync_folder("INBOX")
    be._check_uidvalidity("INBOX", 99)
    assert not imap.folder_complete(1, "INBOX")
    assert cache.count(1, "INBOX") == 0


def test_rename_moves_cached_rows_with_subfolders(backend):
    srv = FakeServer()
    srv.add()
    be = backend(srv)
    for folder in ("Projects", "Projects/2026", "Projects_old"):
        be.sync_folder(folder)
    cache.rename_folder(1, "Projects", "Work", "/")
    folders = {r["folder"] for r in db.q("SELECT DISTINCT folder FROM messages")}
    assert folders == {"Work", "Work/2026", "Projects_old"}     # _ is not a wildcard
    assert imap.folder_complete(1, "Work/2026")


# --- IDLE ---------------------------------------------------------------------------

class IdleConn:
    def __init__(self, lines):
        self.lines = list(lines)
        self.sent = []
        self.sock = types.SimpleNamespace(settimeout=lambda s: None)

    def _new_tag(self):
        return b"T1"

    def send(self, data):
        self.sent.append(data)
        if data == b"DONE\r\n":
            self.lines.append(b"T1 OK Idle completed\r\n")

    def readline(self):
        while not self.lines:
            time.sleep(0.01)
        return self.lines.pop(0)


def _idler(lines):
    idler = imap.Idler(types.SimpleNamespace(id=1), "INBOX")
    idler.conn = IdleConn(lines)
    return idler


def test_idle_reports_new_mail_and_ends_with_done():
    idler = _idler([b"+ idling\r\n", b"* 4 EXISTS\r\n", b"* 1 RECENT\r\n"])
    assert idler.wait(60) is True
    assert idler.conn.sent == [b"T1 IDLE\r\n", b"DONE\r\n"]


def test_idle_times_out_quietly():
    idler = _idler([b"+ idling\r\n"])
    assert idler.wait(0.05) is False
    assert idler.conn.sent[-1] == b"DONE\r\n"


def test_idle_stop_from_another_thread():
    idler = _idler([b"+ idling\r\n"])
    idler.stop()
    assert idler.wait(60) is False


def test_idle_connection_closed():
    idler = _idler([b"+ idling\r\n", b""])
    with pytest.raises(EOFError):
        idler.wait(60)
