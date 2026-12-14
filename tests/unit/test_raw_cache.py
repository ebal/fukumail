"""The cache of recently opened messages stays within its byte budget, so a few large
messages can't push the container past its memory limit."""
from fukumail.service import _RawCache


def entry(size):
    return (b"x" * size, ["\\Seen"])


def test_large_message_is_not_kept():
    cache = _RawCache(size=10, max_bytes=100, max_item=50)
    cache.put((1, "INBOX", 1), entry(51))
    assert cache.get((1, "INBOX", 1)) is None and cache.bytes == 0


def test_oldest_go_first_when_over_the_byte_budget():
    cache = _RawCache(size=10, max_bytes=100, max_item=50)
    for uid in (1, 2, 3):
        cache.put((1, "INBOX", uid), entry(40))
    assert cache.get((1, "INBOX", 1)) is None
    assert cache.get((1, "INBOX", 2)) and cache.get((1, "INBOX", 3))
    assert cache.bytes == 80


def test_count_limit_still_applies():
    cache = _RawCache(size=2, max_bytes=1000, max_item=500)
    for uid in (1, 2, 3):
        cache.put((1, "INBOX", uid), entry(1))
    assert list(cache.data) == [(1, "INBOX", 2), (1, "INBOX", 3)] and cache.bytes == 2


def test_bytes_follow_replace_and_drop():
    cache = _RawCache(size=10, max_bytes=1000, max_item=500)
    cache.put((1, "INBOX", 1), entry(30))
    cache.put((1, "INBOX", 1), entry(10))          # flags changed: same message, put again
    cache.put((1, "INBOX", 2), entry(20))
    cache.put((1, "Sent", 3), entry(5))
    assert cache.bytes == 35
    cache.drop(1, "INBOX", [1])
    assert cache.bytes == 25
    cache.drop_folder(1, "INBOX")
    assert cache.bytes == 5 and list(cache.data) == [(1, "Sent", 3)]
    cache.put((1, "Sent", 3), entry(600))          # grew past max_item: the old copy goes too
    assert cache.bytes == 0 and not cache.data
