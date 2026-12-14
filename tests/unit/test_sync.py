"""Incremental folder sync (ImapBackend.sync_folder) and IMAP IDLE (Idler), against a
fake IMAP connection that records what was asked."""
import re
import time
import types

import pytest

from fukumail import db
from fukumail.mail import cache, imap



def uid_set(spec):
    """'1:3,7' -> {1, 2, 3, 7}, as an IMAP server reads a UID set."""
    out = set()
    for part in spec.split(","):
        a, _, b = part.partition(":")
        out.update(range(int(a), int(b or a) + 1))
    return out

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
        return [u for u in sorted(uid_set(spec)) if u in self.s.msgs]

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
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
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


def test_mail_a_page_finds_first_is_announced(backend, monkeypatch):
    """Plugins (push, screener) hear about new mail whichever sync fetched it first."""
    from fukumail.mail import sync

    heard = []
    monkeypatch.setattr(sync, "_new_mail", lambda acc, folder, count: heard.append((folder, count)))
    monkeypatch.setattr(sync.bus, "publish", lambda user_id, event: heard.append(event["type"]))
    srv = FakeServer()
    srv.add()
    be = backend(srv)
    be.sync_folder("INBOX")
    srv.add()
    be.list("INBOX", 0, 10)
    assert heard == ["mail", ("INBOX", 1)]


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


# --- searching a fully cached folder locally -------------------------------------------

class TextConn(FakeConn):
    """Records SEARCH criteria; 'text' matches are the UIDs in `body_hits`."""

    def __init__(self, server, body_hits=()):
        super().__init__(server)
        self.body_hits = set(body_hits)
        self.criteria = []

    def uid(self, cmd, *args):
        if cmd != "SEARCH":
            return super().uid(cmd, *args)
        self.s.calls.append("SEARCH")
        crit = [a for a in args if a not in ("CHARSET", "UTF-8")]
        self.criteria.append(crit)
        if crit == ["ALL"]:
            return "OK", [" ".join(str(u) for u in sorted(self.s.msgs)).encode()]
        if crit[:1] == ["UID"]:
            within = uid_set(crit[1])
            return "OK", [" ".join(str(u) for u in sorted(within & self.body_hits)).encode()]
        return "OK", [" ".join(str(u) for u in sorted(self.body_hits)).encode()]


def _cached(backend, n=6, body_hits=()):
    srv = FakeServer()
    for _ in range(n):
        srv.add()
    be = backend(srv)
    be.slot.conn = TextConn(srv, body_hits)
    be.sync_folder("INBOX")
    srv.calls.clear()
    be.slot.conn.criteria.clear()
    return srv, be


def _index(missing):
    """A stand-in body index: matches nothing itself, reports which UIDs it hasn't read."""
    def fulltext(fts):
        return []
    fulltext.missing = lambda account_id, folder, limit: list(missing)[:limit]
    return fulltext


def test_header_search_in_cached_folder_never_asks_the_server(backend):
    srv, be = _cached(backend)
    res = be.list("INBOX", 0, 50, 'subject:"Message 3"')
    assert [i["uid"] for i in res["items"]] == [3] and res["total"] == 1
    assert "SEARCH" not in srv.calls


def test_flag_and_attachment_terms_are_local_too(backend):
    srv, be = _cached(backend)
    db.run("UPDATE messages SET flags='\\Seen' WHERE uid IN (1, 2)")
    res = be.list("INBOX", 0, 50, "is:unread")
    assert [i["uid"] for i in res["items"]] == [6, 5, 4, 3]
    assert "SEARCH" not in srv.calls


def test_word_search_with_a_complete_index_is_local(backend):
    srv, be = _cached(backend)
    res = be.list("INBOX", 0, 50, "Message", fulltext=_index([]))
    assert res["total"] == 6 and [i["uid"] for i in res["items"]][:2] == [6, 5]
    assert "SEARCH" not in srv.calls


def test_unindexed_new_mail_is_searched_on_the_server_by_uid(backend):
    srv, be = _cached(backend, body_hits={6})
    res = be.list("INBOX", 0, 50, "zanzibar", fulltext=_index([6, 5]))
    assert [i["uid"] for i in res["items"]] == [6]
    assert be.slot.conn.criteria == [["UID", "5:6", "TEXT", '"zanzibar"']]


def test_word_search_without_an_index_uses_the_server(backend):
    srv, be = _cached(backend, body_hits={2})
    res = be.list("INBOX", 0, 50, "zanzibar")
    assert [i["uid"] for i in res["items"]] == [2]
    assert ["ALL"] in be.slot.conn.criteria


def test_too_much_unindexed_mail_uses_the_server(backend):
    srv, be = _cached(backend, body_hits={4})
    many = list(range(1000, 1000 + imap.LOCAL_SEARCH_MAX_UNINDEXED + 1))
    res = be.list("INBOX", 0, 50, "zanzibar", fulltext=_index(many))
    assert [i["uid"] for i in res["items"]] == [4]
    assert ["ALL"] in be.slot.conn.criteria


def test_local_search_pages(backend):
    srv, be = _cached(backend, n=8)
    res = be.list("INBOX", 2, 3, "Message", fulltext=_index([]))
    assert res["total"] == 8 and [i["uid"] for i in res["items"]] == [6, 5, 4]


def test_local_word_search_is_marked_and_deep_asks_the_server(backend):
    srv, be = _cached(backend, body_hits={2})
    res = be.list("INBOX", 0, 50, "zanzibar", fulltext=_index([]))
    assert res["local"] is True and res["total"] == 0 and "SEARCH" not in srv.calls
    res = be.list("INBOX", 0, 50, "zanzibar", fulltext=_index([]), deep=True)
    assert [i["uid"] for i in res["items"]] == [2] and "local" not in res
    assert "SEARCH" in srv.calls


def test_header_search_is_not_marked_local(backend):
    srv, be = _cached(backend)
    assert be.list("INBOX", 0, 50, "is:unread")["local"] is False


def test_search_right_after_a_sync_skips_the_server_check(backend):
    srv, be = _cached(backend)
    be.list("INBOX", 0, 50, "subject:Message")
    assert srv.calls == []                     # synced moments ago: no SELECT either
    db.run("UPDATE folder_state SET synced_at=0")
    be.list("INBOX", 0, 50, "subject:Message")
    assert srv.calls == ["SELECT"]


def test_too_many_streams_drops_the_oldest(monkeypatch):
    """Past MAX_STREAMS_PER_USER pages, the page opened first is told to go, not a random one."""
    import asyncio

    from fukumail.mail import sync

    monkeypatch.setattr(sync.manager, "user_online", lambda user_id: None)

    async def run():
        bus = sync.Bus()
        subs = [bus.subscribe(7) for _ in range(sync.MAX_STREAMS_PER_USER + 1)]
        await asyncio.sleep(0)                          # let the "bye" be delivered
        told = [s for s in subs if not s.queue.empty()]
        assert told == [subs[0]] and subs[0].queue.get_nowait() == {"type": "bye"}
        assert subs[0] not in bus._subs[7] and len(bus._subs[7]) == sync.MAX_STREAMS_PER_USER
        for s in subs[1:]:
            bus.unsubscribe(s)
        assert not bus.online_users() - {7} and 7 not in bus._subs
    asyncio.run(run())
