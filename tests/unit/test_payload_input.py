"""A message of the wrong shape is refused with a 400 (BadInput), not a 500."""
from types import SimpleNamespace

import pytest

from fukumail import service
from fukumail.errors import BadInput
from fukumail.mail import smtp

ACC = SimpleNamespace(id=1, email="me@example.com", display_name="Me")
SENDER = {"name": "Me", "email": "me@example.com"}
USER = SimpleNamespace(id=1, email="me@example.com", display_name="Me", prefs={}, can_send=True)

BAD = [
    ([], "JSON object"),
    ({"to": "ada@example.org"}, "list of addresses"),
    ({"to": [5]}, "list of addresses"),
    ({"to": ["ada@example.org\r\nBcc: x@evil.example"]}, "line break"),
    ({"to": ["a@b.example"], "subject": "hi\r\nBcc: x@evil.example"}, "subject can't contain a line break"),
    ({"to": ["a@b.example"], "subject": 5}, "subject must be text"),
    ({"to": ["a@b.example"], "in_reply_to": "<a@b>\nX: y"}, "line break"),
    ({"to": ["a@b.example"], "references": "<a@b>\r<c@d>"}, "line break"),
    ({"to": ["a@b.example"], "text": ["x"]}, "text must be text"),
]


@pytest.mark.parametrize("payload, words", BAD)
def test_build_refuses_bad_payload(payload, words):
    with pytest.raises(BadInput, match=words):
        smtp.build(ACC, SENDER, payload)


@pytest.mark.parametrize("payload, words", BAD)
def test_recipients_present_refuses_bad_payload(payload, words):
    with pytest.raises(BadInput, match=words):
        smtp.recipients_present(payload)


@pytest.mark.parametrize("fn", [service.send, service.save_draft])
def test_send_and_draft_refuse_before_anything_else(fn):
    with pytest.raises(BadInput):
        fn(USER, [])
    with pytest.raises(BadInput):
        fn(USER, {"to": ["a@b.example"], "subject": "a\nb"})


def test_good_payload_still_builds():
    msg = smtp.build(ACC, SENDER, {"to": ["Ada <ada@example.org>"], "cc": None, "subject": "Hi",
                                   "text": "x", "in_reply_to": "<a@b.example>", "references": "<z@b.example>"})
    assert msg["To"] == "Ada <ada@example.org>"
    assert msg["References"] == "<z@b.example> <a@b.example>"

