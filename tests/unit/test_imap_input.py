"""Values with a line break never reach the IMAP server: a clear 400, not imaplib's
ValueError (which came back as a 500). Injection was never possible; the message was bad."""
import asyncio
import json
import os

import pytest

os.environ.setdefault("APP_SECRET", "x" * 40)

from fukumail.errors import BadInput  # noqa: E402
from fukumail.mail import imap  # noqa: E402


@pytest.mark.parametrize("name", ["INBOX\r\nA1 LOGOUT", "a\nb", "nul\x00"])
def test_folder_names_with_line_breaks_are_refused(name):
    with pytest.raises(BadInput, match="line break"):
        imap.quote(name)


def test_ordinary_names_are_quoted():
    assert imap.quote('Work "2026"\\x') == '"Work \\"2026\\"\\\\x"'
    assert imap.quote("Αρχείο") == '"Αρχείο"'


def test_search_terms_are_checked_before_sending():
    sent = []
    conn = type("C", (), {"_encoding": "ascii", "uid": lambda self, *a: sent.append(a) or ("OK", [b""])})()
    with pytest.raises(BadInput, match="search"):
        imap.ImapBackend._search(None, conn, ["BODY", '"a\r\nb"'])
    assert sent == []


def test_the_api_answers_400_with_the_reason(monkeypatch):
    from fukumail import db
    from fukumail.mail import sync
    from fukumail.plugins import plugins
    # Importing main starts the database checkpoints, every plugin's background thread and the
    # mail sync, which would keep running through the other tests (the search indexer among them).
    for module, name in ((db, "start_maintenance"), (plugins, "start"), (sync, "start")):
        monkeypatch.setattr(module, name, lambda: None)
    from fukumail import main
    assert main.app.exception_handlers[BadInput] is main.bad_input
    r = asyncio.run(main.bad_input(None, BadInput("That search is too long")))
    assert r.status_code == 400 and json.loads(r.body) == {"detail": "That search is too long"}
