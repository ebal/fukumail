"""Mailbox quota: reading GETQUOTAROOT answers, and the service's cached summary."""
import types

import pytest

from fukumail import service
from fukumail.mail import imap
from fukumail.mail.imap import MailError


def test_parse_quota_reads_storage_in_bytes():
    data = [[b'"INBOX" ""'], [b'"" (STORAGE 2048 10240 MESSAGE 12 1000)']]
    assert imap.parse_quota(data) == (2048 * 1024, 10240 * 1024)


@pytest.mark.parametrize("data", [
    [[b'"INBOX" ""'], [b'"" (MESSAGE 12 1000)']],       # no storage limit
    [[b'"INBOX" ""'], [b'"" (STORAGE 10 0)']],           # a limit of 0 means none
    [[b'"INBOX"'], [None]],
    [],
])
def test_parse_quota_without_a_storage_limit(data):
    assert imap.parse_quota(data) is None


def test_service_quota_percent_and_cache(monkeypatch):
    calls = []

    class Be:
        def quota(self):
            calls.append(1)
            return 900, 1000

    acc = types.SimpleNamespace(id=77)
    monkeypatch.setattr(service.accounts, "get", lambda uid, aid: acc)
    monkeypatch.setattr(service.accounts, "backend", lambda a: Be())
    service._quota_cache.clear()
    user = types.SimpleNamespace(id=1)
    assert service.quota(user, 77) == {"account": 77, "known": True, "used": 900, "limit": 1000, "percent": 90}
    service.quota(user, 77)
    assert len(calls) == 1                                   # asked once, then cached


def test_service_quota_unknown_when_the_server_fails(monkeypatch):
    class Be:
        def quota(self):
            raise MailError("down")

    monkeypatch.setattr(service.accounts, "get", lambda uid, aid: types.SimpleNamespace(id=78))
    monkeypatch.setattr(service.accounts, "backend", lambda a: Be())
    service._quota_cache.clear()
    assert service.quota(types.SimpleNamespace(id=1), 78) == {"account": 78, "known": False}
