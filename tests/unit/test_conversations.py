"""Conversations: a thread across folders and accounts, one copy of each message, oldest
first, and only the person's own accounts."""
import types

import pytest
from conftest import endpoint, load_plugin, registered
from fastapi import HTTPException

from fukumail import db

cv = load_plugin("conversations")
ADA = types.SimpleNamespace(id=1)


@pytest.fixture
def fresh(empty_db):
    for uid in (1, 2):
        db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (?, ?, '', '{}')", (uid, f"u{uid}@example.com"))
    for aid, uid in ((5, 1), (6, 1), (7, 2)):
        db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
                  VALUES (?, ?, ?, 'u', 'imap', '{}', '{}', x'00')""", (aid, uid, f"a{aid}@example.com"))
    # A thread rooted at <root>: the root in INBOX and copied to Archive, a reply in Sent of the
    # second account, and a reply someone else has in their own mailbox.
    for account, folder, uid, msgid, thread, date in (
            (5, "INBOX", 1, "<root>", "", 100), (5, "Archive", 9, "<root>", "", 100),
            (6, "Sent", 3, "<r1>", "<root>", 200), (5, "INBOX", 2, "<r2>", "<root>", 300),
            (7, "INBOX", 4, "<r3>", "<root>", 250), (5, "INBOX", 5, "<other>", "", 150)):
        db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date,
                                       flags, snippet, thread)
                  VALUES (?, ?, ?, ?, 'Plans', 'Ann', 'ann@example.org', '[]', ?, '', 'hi', ?)""",
               (account, folder, uid, msgid, date, thread))


def test_the_whole_thread_from_any_message(fresh):
    for start in ((5, "INBOX", 1), (6, "Sent", 3), (5, "Archive", 9)):
        assert [i["msgid"] for i in cv.thread_messages(1, *start)] == ["<root>", "<r1>", "<r2>"]


def test_a_message_on_its_own_and_one_not_cached(fresh):
    assert [i["msgid"] for i in cv.thread_messages(1, 5, "INBOX", 5)] == ["<other>"]
    assert cv.thread_messages(1, 5, "INBOX", 77) == []


def test_someone_elses_account(fresh):
    with pytest.raises(HTTPException) as e:
        cv.thread_messages(1, 7, "INBOX", 4)
    assert e.value.status_code == 404


def test_route_limit_and_tool(fresh):
    m, api = registered("conversations", cv, {"max_messages": 1})
    db.run("DELETE FROM messages WHERE folder='Archive'")
    assert len(endpoint(api, "/thread")(account=5, folder="INBOX", uid=1, user=ADA)["messages"]) == 2   # the setting, and one more
    tool = m.mcp_tools["get_conversation"]
    assert tool["access"] == "read"
    last = tool["fn"](ADA, {"account": 5, "folder": "INBOX", "uid": 1})[-1]
    assert last == {"account": 5, "folder": "INBOX", "uid": 2, "date": 300,
                    "from": {"name": "Ann", "email": "ann@example.org"}, "subject": "Plans", "snippet": "hi"}
