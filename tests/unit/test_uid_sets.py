"""Big selections: UID sets are written compactly, a range never covers a UID that wasn't
asked for, and long selections go to the server in chunks of short commands."""
from types import SimpleNamespace

import pytest

from fukumail.mail import imap


@pytest.mark.parametrize("uids, expected", [
    ([5], "5"),
    ([3, 1, 2], "1:3"),
    ([1, 2, 3, 5, 7, 8, 10], "1:3,5,7:8,10"),
    ([9, 9, 8], "8:9"),                          # repeats once
    (["4", "6"], "4,6"),
])
def test_uid_sets_are_compact(uids, expected):
    assert imap._uidset(uids) == expected


def test_a_range_never_covers_a_uid_not_asked_for():
    import random
    rng = random.Random(7)
    for _ in range(200):
        asked = set(rng.sample(range(1, 400), rng.randint(1, 120)))
        covered = set()
        for part in imap._uidset(asked).split(","):
            a, _, b = part.partition(":")
            covered.update(range(int(a), int(b or a) + 1))
        assert covered == asked


class FakeConn:
    """Records commands. `deleted` is what UID SEARCH DELETED finds; `fail_copy_at` makes
    the nth COPY answer NO."""
    def __init__(self, deleted=(), fail_copy_at=None):
        self.calls = []
        self.deleted = set(deleted)
        self.fail_copy_at = fail_copy_at
        self.flagged_at_expunge = None

    def uid(self, cmd, uidset, *args):
        self.calls.append((cmd, uidset))
        if cmd == "SEARCH":
            return "OK", [" ".join(str(u) for u in sorted(self.deleted)).encode()]
        if cmd == "COPY" and self.fail_copy_at is not None:
            if sum(c[0] == "COPY" for c in self.calls) == self.fail_copy_at:
                return "NO", [b"over quota"]
        if cmd == "STORE":
            nums = {n for part in uidset.split(",") for n in _expand(part)}
            if args[0].startswith("+"):
                self.deleted |= nums
            else:
                self.deleted -= nums
        return "OK", [b""]

    def expunge(self):
        self.calls.append(("EXPUNGE-ALL", ""))
        self.flagged_at_expunge = set(self.deleted)


def _expand(part):
    a, _, b = part.partition(":")
    return range(int(a), int(b or a) + 1)


def backend(caps, **fake):
    b = imap.ImapBackend.__new__(imap.ImapBackend)
    b.account = SimpleNamespace(id=1)
    b.slot = SimpleNamespace(caps=set(caps))
    conn = FakeConn(**fake)
    b.run = lambda work: work(conn)
    b._select = lambda conn, folder, **k: None
    return b, conn


@pytest.fixture(autouse=True)
def no_cache(monkeypatch):
    monkeypatch.setattr(imap.cache, "forget", lambda *a, **k: None)
    monkeypatch.setattr(imap.cache, "get", lambda *a, **k: {})


def test_many_uids_go_in_short_commands():
    b, conn = backend({"MOVE", "UIDPLUS"})
    uids = list(range(1, 2400, 2))                 # 1,200 scattered UIDs: no ranges to merge
    b.move("INBOX", uids, "Archive")
    moves = [c for c in conn.calls if c[0] == "MOVE"]
    assert len(moves) == 3 and all(len(s) < 8000 for _, s in moves)
    assert sorted(int(x) for _, s in moves for x in s.split(",")) == uids
    conn.calls.clear()
    b.set_flags("INBOX", uids, add=["\\Seen"])
    assert len([c for c in conn.calls if c[0] == "STORE"]) == 3
    conn.calls.clear()
    b.delete("INBOX", uids, trash="INBOX")
    assert [c[0] for c in conn.calls].count("EXPUNGE") == 3


def test_without_uidplus_one_expunge_at_the_end():
    b, conn = backend(set())
    b.delete("Trash", list(range(1, 1200, 2)), trash="Trash")
    assert [c[0] for c in conn.calls] == ["STORE", "STORE", "SEARCH", "EXPUNGE-ALL"]


def test_without_uidplus_other_deleted_messages_survive():
    """Another mail app marked 50 and 60 \\Deleted: the expunge must not take them."""
    b, conn = backend(set(), deleted={50, 60})
    b.delete("Trash", [1, 2, 3], trash="Trash")
    assert conn.flagged_at_expunge == {1, 2, 3}
    assert conn.deleted >= {50, 60}                     # marked again afterwards


def test_copy_move_expunges_once_even_when_a_chunk_fails():
    b, conn = backend(set(), deleted={9999}, fail_copy_at=2)
    uids = list(range(1, 2400, 2))
    with pytest.raises(imap.MailError):
        b.move("INBOX", uids, "Archive")
    kinds = [c[0] for c in conn.calls]
    assert kinds.count("EXPUNGE-ALL") == 1
    assert conn.flagged_at_expunge == set(uids[:imap.UID_CHUNK])   # only the chunk that was copied
    assert 9999 in conn.deleted


def test_unsolicited_fetch_replies_never_blank_a_cached_message(monkeypatch):
    """A header FETCH can come back with other FETCH replies mixed in (flag changes from
    another connection). Only the messages asked for, with their headers, are stored."""
    stored = []
    monkeypatch.setattr(imap.cache, "upsert", lambda aid, folder, uid, summary, flags, size: stored.append((uid, summary["subject"])))
    b, conn = backend({"UIDPLUS"})
    header = b"Subject: Hello\r\nFrom: Ada <ada@example.com>\r\n\r\n"
    conn.uid = lambda *a: ("OK", [
        b"3 (UID 23 FLAGS (\\Seen))",                                       # unsolicited
        (b"7 (UID 40 FLAGS () RFC822.SIZE 10 BODY[HEADER.FIELDS (SUBJECT FROM)] {%d}" % len(header), header),
        b")",
    ])
    b._refresh(conn, "INBOX", [40])
    assert stored == [(40, "Hello")]
