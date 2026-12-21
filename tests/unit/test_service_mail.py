"""The service against a fake mail server: folders (create, rename, delete and what is
refused), lists and searches, reading a message once, flags, moves, deletes and junk."""
import types

import pytest
from fastapi import HTTPException

from fukumail import db, service
from fukumail.errors import BadInput
from fukumail.mail.imap import MailError
from fukumail.security import User

RAW = (b"From: Ann <ann@example.org>\r\nTo: me@example.com\r\nSubject: Report\r\nMessage-ID: <r1@example.org>\r\n"
       b"MIME-Version: 1.0\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n"
       b"--b\r\nContent-Type: text/plain\r\n\r\nSee attached.\r\n"
       b"--b\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename=r.pdf\r\n\r\n%PDF-1\r\n"
       b"--b--\r\n")


class Server:
    """A mail server with folders; it records what it was asked to do."""

    def __init__(self, folders=None):
        self.list_ = folders or [
            {"id": "INBOX", "role": "inbox"}, {"id": "Sent", "role": "sent"}, {"id": "Trash", "role": "trash"},
            {"id": "Junk", "role": "junk"}, {"id": "Archive", "role": "archive"}, {"id": "Bills"}, {"id": "Bills/2024"}]
        for f in self.list_:
            f.setdefault("delim", "/")
            f.setdefault("role", None)
            f.setdefault("path", f["id"])
        self.calls, self.fetches, self.items = [], 0, []

    def folders(self):
        return self.list_

    def role_folder(self, role, create_name=None):
        return next((f["id"] for f in self.list_ if f["role"] == role), create_name)

    def create_folder(self, name, parent=None, delim="/"):
        self.calls.append(("create", name, parent, delim))
        return (parent + delim if parent else "") + name

    def rename_folder(self, old, new, delim):
        self.calls.append(("rename", old, new))

    def delete_folder(self, folder, trash):
        self.calls.append(("delete_folder", folder, trash))
        return 3

    def list(self, folder, offset, limit, q, fulltext=None, deep=False):
        self.calls.append(("list", folder, offset, limit, q, deep))
        return {"total": len(self.items), "items": [dict(i) for i in self.items]}

    def fetch_raw(self, folder, uid):
        self.fetches += 1
        return RAW, ["\\Seen"]

    def set_flags(self, folder, uids, add, remove):
        self.calls.append(("flags", folder, uids, add, remove))

    def move(self, folder, uids, dest):
        self.calls.append(("move", folder, uids, dest))

    def delete(self, folder, uids, trash=None):
        self.calls.append(("delete", folder, uids))

    def empty(self, folder):
        self.calls.append(("empty", folder))
        return 7


@pytest.fixture
def mail(empty_db, monkeypatch):
    monkeypatch.setenv("APP_SECRET", "x" * 40)
    for uid in (1, 2):
        db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (?, ?, 'Me', '{}')", (uid, f"u{uid}@example.com"))
    for aid, uid in ((4, 1), (5, 1), (9, 2)):
        db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
                  VALUES (?, ?, ?, 'u', 'imap', '{}', '{}', x'00')""", (aid, uid, f"a{aid}@example.com"))
    servers = {4: Server(), 5: Server(), 9: Server()}
    monkeypatch.setattr(service.accounts, "backend", lambda acc: servers[acc.id])
    monkeypatch.setattr(service, "raw_cache", service._RawCache())
    hooks = {}
    monkeypatch.setattr(service.plugins, "call", lambda name, *a: hooks.get(name, lambda *a: [])(*a))
    nudged = []
    monkeypatch.setattr(service.sync.manager, "nudge", lambda acc, folder: nudged.append((acc.id, folder)))
    me = User(1, "u1@example.com", "Me", {})
    return types.SimpleNamespace(me=me, s=servers[4], other=servers[5], servers=servers, hooks=hooks, nudged=nudged)


def test_the_account_must_be_a_number_and_yours(mail):
    with pytest.raises(BadInput):
        service.move(mail.me, "four", "INBOX", [1], "Archive")
    with pytest.raises(HTTPException) as e:
        service.move(mail.me, 9, "INBOX", [1], "Archive")
    assert e.value.status_code == 404 and mail.servers[9].calls == []


def test_a_message_is_fetched_once(mail):
    msg = service.get_message(mail.me, 4, "INBOX", 7)
    assert (msg["subject"], msg["seen"], msg["flagged"], msg["has_html"], msg["remote_allowed"]) == ("Report", True, False, False, True)
    (pdf,) = msg["attachments"]
    assert pdf["filename"] == "r.pdf" and service.raw_source(mail.me, 4, "INBOX", 7) == RAW
    found = service.attachment(mail.me, 4, "INBOX", 7, pdf["part"])
    assert (found["filename"], found["data"]) == ("r.pdf", b"%PDF-1")
    with pytest.raises(HTTPException) as e:
        service.attachment(mail.me, 4, "INBOX", 7, 9)
    assert e.value.status_code == 404 and mail.s.fetches == 1
    assert service._forwarded_attachments(mail.me, {"account": 4, "folder": "INBOX", "uid": 7}) == [("r.pdf", "application/pdf", b"%PDF-1")]


def test_plugins_add_to_the_message_and_may_block_remote_content(mail):
    mail.hooks["message_view"] = lambda ctx, parsed, msg: [("vip", {"vip": True}), ("quiet", None)]
    mail.hooks["remote_content_allowed"] = lambda ctx, parsed, msg: [("remote-images", False), ("other", None)]
    msg = service.get_message(mail.me, 4, "INBOX", 7)
    assert msg["plugins"] == {"vip": {"vip": True}} and msg["remote_allowed"] is False


def test_flags_only_the_known_ones_and_the_cached_copy_follows(mail):
    service.get_message(mail.me, 4, "INBOX", 7)
    service.set_flags(mail.me, 4, "INBOX", [7], add=["\\Flagged", "\\Deleted"], remove=["\\Seen", "$Custom"])
    assert mail.s.calls[-1] == ("flags", "INBOX", [7], ["\\Flagged"], ["\\Seen"])
    assert service.raw_cache.get((4, "INBOX", 7))[1] == ["\\Flagged"]


def test_archive_junk_and_not_junk(mail):
    assert service.archive(mail.me, 4, "INBOX", [1])["folder"] == "Archive"
    assert service.junk(mail.me, 4, "INBOX", [2])["folder"] == "Junk"
    assert service.junk(mail.me, 4, "Junk", [3], is_junk=False)["folder"] == "INBOX"
    assert mail.s.calls == [("move", "INBOX", [1], "Archive"),
                            ("flags", "INBOX", [2], ["$Junk"], ["$NotJunk"]), ("move", "INBOX", [2], "Junk"),
                            ("flags", "Junk", [3], ["$NotJunk"], ["$Junk"]), ("move", "Junk", [3], "INBOX")]


def test_your_own_folder_choices_and_no_keywords(mail):
    mail.me.prefs = {"folder_actions": {"4": {"archive": "Bills", "junk": "Bills/2024", "junk_keywords": False}}}
    assert service.archive(mail.me, 4, "INBOX", [1])["folder"] == "Bills"
    assert service.junk(mail.me, 4, "INBOX", [2])["folder"] == "Bills/2024"
    assert [c[0] for c in mail.s.calls] == ["move", "move"]


def test_keywords_a_server_refuses_are_skipped(mail, monkeypatch):
    def refuse(*a):
        raise MailError("PERMANENTFLAGS doesn't allow $Junk")
    monkeypatch.setattr(mail.s, "set_flags", refuse)
    assert service.junk(mail.me, 4, "INBOX", [2])["ok"]


def test_delete_to_trash_or_for_good(mail):
    assert service.delete(mail.me, 4, "INBOX", [1]) == {"ok": True, "permanent": False, "folder": "Trash"}
    assert service.delete(mail.me, 4, "Trash", [2]) == {"ok": True, "permanent": True, "folder": None}
    mail.me.prefs = {"folder_actions": {"4": {"delete": "permanent"}}}
    assert service.delete(mail.me, 4, "INBOX", [3])["permanent"] is True
    assert service.delete(mail.me, 4, "INBOX", [4], permanent=False)["folder"] == "Trash"
    assert mail.s.calls == [("move", "INBOX", [1], "Trash"), ("delete", "Trash", [2]), ("delete", "INBOX", [3]),
                            ("move", "INBOX", [4], "Trash")]


def test_only_trash_and_junk_can_be_emptied(mail):
    assert service.empty_folder(mail.me, 4, "Trash") == {"ok": True, "deleted": 7, "role": "trash", "folder": "Trash"}
    with pytest.raises(HTTPException, match="Only the Trash and Junk"):
        service.empty_folder(mail.me, 4, "Bills")
    mail.me.prefs = {"folder_actions": {"4": {"junk": "Bills"}}}
    assert service.empty_folder(mail.me, 4, "Bills")["role"] == "junk"


def test_folders_of_every_account_even_when_one_is_down(mail, monkeypatch):
    def down():
        raise MailError("Connection refused")
    monkeypatch.setattr(mail.other, "folders", down)
    got = {a["id"]: a for a in service.folders(mail.me)}
    assert len(got[4]["folders"]) == 7 and got[4]["error"] is None
    assert (got[5]["folders"], got[5]["error"]) == ([], "Connection refused")


def test_create_a_folder(mail):
    assert service.create_folder(mail.me, 4, " Taxes ") == {"ok": True, "folder": "Taxes"}
    assert service.create_folder(mail.me, 4, "2025", parent="Bills") == {"ok": True, "folder": "Bills/2025"}
    assert mail.s.calls == [("create", "Taxes", None, "/"), ("create", "2025", "Bills", "/")]
    mail.s.list_.append({"id": "K&APY-ln", "path": "Köln", "delim": "/", "role": None})   # its name on the server, in IMAP's UTF-7
    with pytest.raises(HTTPException, match="already exists"):
        service.create_folder(mail.me, 4, "Köln")


@pytest.mark.parametrize("name, parent, why", [
    ("", None, "Folder name is required"), ("x" * 121, None, "Folder name is required"), ("a/b", None, "can't contain “/”"),
    ("bills", None, "already exists"), ("2024", "Bills", "already exists"), ("New", "Nowhere", "Folder not found"),
])
def test_folder_names_that_are_refused(mail, name, parent, why):
    with pytest.raises(HTTPException, match=why):
        service.create_folder(mail.me, 4, name, parent=parent)
    assert mail.s.calls == []


def test_a_server_error_is_a_502(mail, monkeypatch):
    def refuse(*a, **k):
        raise MailError("NO [CANNOT] Mailbox name not allowed")
    monkeypatch.setattr(mail.s, "create_folder", refuse)
    with pytest.raises(HTTPException) as e:
        service.create_folder(mail.me, 4, "Taxes")
    assert e.value.status_code == 502 and "not allowed" in e.value.detail


def test_rename_a_folder_and_the_choices_that_point_at_it(mail):
    db.run("UPDATE users SET prefs=? WHERE id=1", ('{"folder_actions": {"4": {"archive": "Bills/2024", "junk": "Junk"}}}',))
    mail.me.prefs = {"folder_actions": {"4": {"archive": "Bills/2024", "junk": "Junk"}}}
    assert service.rename_folder(mail.me, 4, "Bills", "Paid") == {"ok": True, "folder": "Paid"}
    assert mail.s.calls == [("rename", "Bills", "Paid")]
    assert mail.me.prefs["folder_actions"]["4"] == {"archive": "Paid/2024", "junk": "Junk"}
    assert '"Paid/2024"' in db.one("SELECT prefs FROM users WHERE id=1")["prefs"]


def test_renames_that_change_nothing_or_only_the_case(mail):
    assert service.rename_folder(mail.me, 4, "Bills/2024", "2024") == {"ok": True, "folder": "Bills/2024"}
    assert service.rename_folder(mail.me, 4, "Bills", "bills") == {"ok": True, "folder": "bills"}
    assert mail.s.calls == [("rename", "Bills", "bills")]


@pytest.mark.parametrize("folder, name, why", [("Sent", "Outbox", "can't be renamed"), ("Bills", "Archive", "already exists"),
                                               ("Gone", "Here", "Folder not found")])
def test_renames_that_are_refused(mail, folder, name, why):
    with pytest.raises(HTTPException, match=why):
        service.rename_folder(mail.me, 4, folder, name)


def test_delete_a_folder(mail):
    assert service.delete_folder(mail.me, 4, "Bills/2024") == {"ok": True, "moved": 3, "trash": "Trash"}


@pytest.mark.parametrize("folder, prefs, why", [
    ("Trash", {}, "can't be deleted"), ("Bills", {}, "subfolders first"),
    ("Bills/2024", {"archive": "Bills/2024"}, "your Archive folder"), ("Nope", {}, "Folder not found"),
])
def test_deletes_that_are_refused(mail, folder, prefs, why):
    mail.me.prefs = {"folder_actions": {"4": prefs}}
    with pytest.raises(HTTPException, match=why):
        service.delete_folder(mail.me, 4, folder)
    assert mail.s.calls == []


def item(msgid, date, account=4, folder="INBOX"):
    return {"account": account, "folder": folder, "uid": date, "msgid": msgid, "date": date}


def test_a_folder_list_brings_tags_and_asks_for_the_rest(mail):
    mail.s.items = [item("<a@x>", 2), item("<b@x>", 1)]
    service.tag_messages(mail.me, 4, "INBOX", [], add=["work"])                     # makes the tag
    tid = service.list_tags(mail.me)[0]["id"]
    db.run("INSERT INTO message_tags(user_id, tag_id, msgid) VALUES (1, ?, '<a@x>')", (tid,))
    res = service.list_messages(mail.me, 4, "Bills", offset=-5, limit=999, deep=1)
    assert [i["tags"] for i in res["items"]] == [[tid], []]
    assert mail.s.calls[-1] == ("list", "Bills", 0, 200, "", True) and mail.nudged == [(4, "Bills")]
    service.list_messages(mail.me, 4, "Bills", q="from:ann")
    assert mail.nudged == [(4, "Bills")]                                             # a search fetches nothing more


def test_the_unified_inbox_merges_accounts_and_says_which_failed(mail, monkeypatch):
    mail.s.items = [item("<a@x>", 3), item("<c@x>", 1)]
    mail.other.items = [item("<b@x>", 2, account=5)]
    res = service.list_messages(mail.me, None, service.UNIFIED, limit=2)
    assert [i["msgid"] for i in res["items"]] == ["<a@x>", "<b@x>"] and res["total"] == 3 and res["errors"] == []

    def down(*a, **k):
        raise MailError("Timed out")
    monkeypatch.setattr(mail.other, "list", down)
    res = service.list_messages(mail.me, None, service.UNIFIED_PREFIX + "archive")
    assert mail.s.calls[-1][1] == "Archive" and res["errors"] == ["a5@example.com: Timed out"]


def test_a_tag_folder_searches_every_folder(mail):
    for uid, (msgid, subject) in enumerate([("<a@x>", "Plan"), ("<b@x>", "Other")], 1):
        db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date, flags, thread)
                  VALUES (4, 'INBOX', ?, ?, ?, '', 'ann@x', '[]', ?, '', '')""", (uid, msgid, subject, uid))
    service.tag_messages(mail.me, 4, "INBOX", [1], add=["big project"])
    tid = service.list_tags(mail.me)[0]["id"]
    res = service.list_messages(mail.me, None, service.TAG_PREFIX + str(tid))
    assert [i["subject"] for i in res["items"]] == ["Plan"] and res["items"][0]["tags"] == [tid]
    with pytest.raises(HTTPException) as e:
        service.list_messages(mail.me, None, service.TAG_PREFIX + "999")
    assert e.value.status_code == 404
    service.tag_messages(mail.me, 4, "INBOX", [1], remove=[str(tid), "never made"])
    assert service.list_messages(mail.me, None, service.TAG_PREFIX + str(tid))["total"] == 0
    with pytest.raises(HTTPException) as e:
        service.tag_messages(mail.me, 4, "INBOX", [1], add=[999])
    assert e.value.status_code == 404


def test_search_without_accounts(mail):
    db.run("DELETE FROM accounts")
    assert service.list_messages(mail.me, None, service.SEARCH_ALL, q="ann") == {"total": 0, "items": []}


def test_full_text_from_plugins_skips_a_broken_one(mail):
    def broken(fts):
        raise RuntimeError("index is rebuilding")
    mail.hooks["fulltext_provider"] = lambda ctx: [("a", broken), ("b", lambda fts: ("SELECT 1", [fts])), ("c", None), ("d", lambda fts: None)]
    mail.hooks["fulltext_missing"] = lambda ctx, aid, folder, limit: [("a", None), ("b", {3, 4})]
    run = service._fulltext(mail.me)
    assert run("ann") == [("SELECT 1", ["ann"])] and sorted(run.missing(4, "INBOX", 10)) == [3, 4]
    mail.hooks["fulltext_missing"] = lambda ctx, aid, folder, limit: [("a", None)]
    assert run.missing(4, "INBOX", 10) is None
    mail.hooks["fulltext_provider"] = lambda ctx: []
    assert service._fulltext(mail.me) is None
