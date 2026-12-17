"""Drafts carry everything: a forward saved as a draft takes the original's files, and the
Bcc of a draft can be read back."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from fukumail import service
from fukumail.mail import parse
from fukumail.mail.imap import MailError

ACC = SimpleNamespace(id=1, email="me@example.com", display_name="Me")
USER = SimpleNamespace(id=1, can_send=True)
FWD = {"account": 1, "folder": "INBOX", "uid": 5}
PDF = ("contract.pdf", "application/pdf", b"%PDF-1.4")


@pytest.fixture
def saved(monkeypatch):
    raws = []
    be = SimpleNamespace(role_folder=lambda role, create_name=None: "Drafts",
                         append=lambda folder, raw, flags: raws.append(raw) or 7)
    monkeypatch.setattr(service, "_backend", lambda user, acc: (ACC, be))
    monkeypatch.setattr(service, "identity", lambda *a: {"name": "Me", "email": ACC.email})
    monkeypatch.setattr(service, "_forwarded_attachments", lambda user, ref: [PDF])
    return raws


def names(raw):
    return [a["filename"] for a in parse.parse_message(raw)["attachments"]]


def test_a_forward_saved_as_a_draft_keeps_the_files(saved):
    res = service.save_draft(USER, {"account": 1, "subject": "Fwd", "text": "x", "forward_of": FWD},
                             [("mine.txt", "text/plain", b"mine")])
    assert names(saved[0]) == ["mine.txt", "contract.pdf"] and res["warning"] is None
    service.save_draft(USER, {"account": 1, "subject": "Fwd", "text": "x", "forward_of": FWD, "include_attachments": False})
    assert names(saved[1]) == []


@pytest.mark.parametrize("error", [MailError("gone"), HTTPException(404, "gone"), KeyError("uid")])
def test_the_text_is_saved_when_the_original_is_gone(saved, monkeypatch, error):
    def fail(user, ref):
        raise error
    monkeypatch.setattr(service, "_forwarded_attachments", fail)
    res = service.save_draft(USER, {"account": 1, "subject": "Fwd", "text": "my words", "forward_of": FWD})
    assert "my words" in parse.parse_message(saved[0])["text"]
    assert "without the forwarded attachments" in res["warning"]


def test_the_bcc_of_a_draft_can_be_read_back(saved):
    service.save_draft(USER, {"account": 1, "to": ["a@b.example"], "bcc": ["Boss <boss@b.example>"], "text": "x"})
    assert parse.parse_message(saved[0])["bcc"] == [{"name": "Boss", "email": "boss@b.example"}]
