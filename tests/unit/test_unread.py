"""GET /api/unread: counts by folder name or id, at most a minute old, and a limit for
Counts only tokens."""
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("APP_SECRET", "x" * 40)

from fukumail import service, tokens  # noqa: E402

USER = SimpleNamespace(id=1)


class Backend:
    def __init__(self):
        self.asked, self.listed = [], 0
        self.unread = {"INBOX": 12, "New senders": 3, "Work/Projects": 1}

    def folders(self):
        self.listed += 1
        return [{"id": f, "path": f} for f in self.unread]

    def unread_count(self, fid):
        self.asked.append(fid)
        return self.unread[fid], 99


@pytest.fixture
def be(monkeypatch):
    b = Backend()
    accs = [SimpleNamespace(id=5, email="me@example.com"), SimpleNamespace(id=6, email="Work@Example.com")]
    monkeypatch.setattr(service.accounts, "for_user", lambda uid: accs)
    monkeypatch.setattr(service.accounts, "backend", lambda acc: b)
    service._unread_cache.clear()
    service._names_cache.clear()
    return b


def status(fn):
    with pytest.raises(HTTPException) as e:
        fn()
    return e.value.status_code, e.value.detail


def test_inbox_by_default(be):
    assert service.unread_counts(USER) == {"account": 5, "folders": {"INBOX": 12}, "total": 12}
    assert be.listed == 0                       # the Inbox needs no folder list


def test_named_folders_and_their_total(be):
    got = service.unread_counts(USER, None, ["INBOX", "new senders", "Work/Projects", "INBOX"])
    assert got["folders"] == {"INBOX": 12, "new senders": 3, "Work/Projects": 1} and got["total"] == 16


def test_counts_are_kept_a_minute(be):
    service.unread_counts(USER, None, ["INBOX"])
    be.unread["INBOX"] = 13
    assert service.unread_counts(USER, None, ["INBOX"])["total"] == 12 and be.asked == ["INBOX"]
    stamp, n = service._unread_cache[(5, "INBOX")]
    service._unread_cache[(5, "INBOX")] = (stamp - service.UNREAD_TTL - 1, n)       # a minute later
    assert service.unread_counts(USER, None, ["INBOX"])["total"] == 13


def test_account_by_id_or_address(be):
    assert service.unread_counts(USER, "6")["account"] == 6
    assert service.unread_counts(USER, "work@example.com")["account"] == 6
    assert status(lambda: service.unread_counts(USER, "nobody@x.org")) == (400, "No account nobody@x.org")


def test_unknown_and_too_many_folders(be):
    assert status(lambda: service.unread_counts(USER, None, ["Nope"])) == (400, "No folder called Nope")
    assert be.listed == 2                       # looked once more, in case it was just made
    got = status(lambda: service.unread_counts(USER, None, [f"F{n}" for n in range(21)]))
    assert got == (400, "Ask for at most 20 folders")


def test_counts_tokens_are_limited():
    limit = tokens.RequestLimit(limit=3, window=60)
    for _ in range(3):
        limit.check(1)
    got = status(lambda: limit.check(1))
    assert got[0] == 429 and "at most 3 a minute" in got[1]
    limit.check(2)                              # someone else isn't
