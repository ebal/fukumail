"""Unified folders: one list over every account's inbox (or sent, archive, ...), the newest
UNIFIED_DEPTH messages, so no request asks the accounts for whole mailboxes."""
from types import SimpleNamespace

import pytest

from fukumail import service


class FakeBackend:
    def __init__(self, n, start):
        self.n, self.start, self.asked = n, start, []

    def role_folder(self, role, create_name=None):
        return "INBOX"

    def list(self, folder, offset, limit, q="", fulltext=None):
        self.asked.append(limit)
        items = [{"date": self.start - i, "msgid": f"<{self.start}-{i}>"} for i in range(min(limit, self.n))]
        return {"total": self.n, "items": items}


@pytest.fixture
def two_accounts(monkeypatch):
    bes = {1: FakeBackend(30_000, 10**9), 2: FakeBackend(5, 10**9 - 1)}
    monkeypatch.setattr(service.accounts, "for_user", lambda uid: [SimpleNamespace(id=1, email="a@x"), SimpleNamespace(id=2, email="b@x")])
    monkeypatch.setattr(service.accounts, "backend", lambda acc: bes[acc.id])
    monkeypatch.setattr(service, "_fulltext", lambda user: None)
    monkeypatch.setattr(service, "_with_tags", lambda user, items: items)
    return SimpleNamespace(user=SimpleNamespace(id=1, prefs={}), bes=bes)


def test_newest_first_across_accounts(two_accounts):
    res = service.list_messages(two_accounts.user, None, service.UNIFIED, 0, 4)
    assert [i["date"] for i in res["items"]] == sorted((i["date"] for i in res["items"]), reverse=True)
    assert len(res["items"]) == 4 and two_accounts.bes[1].asked == [4]


def test_deep_pages_stop_at_the_limit(two_accounts):
    depth = service.UNIFIED_DEPTH
    res = service.list_messages(two_accounts.user, None, service.UNIFIED, depth - 10, 50)
    assert two_accounts.bes[1].asked == [depth]                  # never more than the limit
    assert len(res["items"]) == 10 and res["total"] == depth     # the list ends there: no endless "Load more"
    res = service.list_messages(two_accounts.user, None, service.UNIFIED, 10**9, 50)
    assert res == {"total": depth, "items": [], "errors": []}
    assert two_accounts.bes[1].asked == [depth]                  # a huge offset asks no account at all
