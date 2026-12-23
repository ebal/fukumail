"""Finding a folder by its role asks the mail server once, however many folders there are."""
from types import SimpleNamespace

from fukumail.mail import imap

LIST = [b'(\\HasNoChildren) "/" INBOX', b'(\\HasNoChildren \\Trash) "/" "Bin"', b'(\\HasNoChildren) "/" Trash',
        b'(\\Noselect) "/" Lists'] + [f'(\\HasNoChildren) "/" "Lists/{n}"'.encode() for n in range(50)]


class Conn:
    def __init__(self):
        self.asked = []

    def list(self):
        self.asked.append("LIST")
        return "OK", LIST

    def status(self, folder, what):
        self.asked.append("STATUS")
        return "OK", [folder.encode() + b" (MESSAGES 3 UNSEEN 1)"]


def backend(monkeypatch):
    conn = Conn()
    be = imap.ImapBackend(SimpleNamespace(id=99))
    monkeypatch.setattr(be, "run", lambda work: work(conn))
    return be, conn


def test_a_role_costs_one_question(monkeypatch):
    be, conn = backend(monkeypatch)
    assert be.role_folder("trash") == "Bin"          # the server's own mark beats the name
    assert be.role_folder("inbox") == "INBOX" and be.role_folder("sent") is None
    assert conn.asked == ["LIST"] * 3


def test_the_folder_list_still_counts(monkeypatch):
    be, conn = backend(monkeypatch)
    folders = be.folders()
    assert len(folders) == 53 and conn.asked.count("STATUS") == 53
    assert (folders[0]["id"], folders[0]["unread"], folders[0]["total"]) == ("INBOX", 1, 3)
    assert all("special_flags" not in f for f in folders)
