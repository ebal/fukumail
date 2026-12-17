"""A message of the wrong shape is refused with a 400 (BadInput), not a 500; and the
unsubscribe email goes to one address only."""
from types import SimpleNamespace

import pytest
from conftest import load_plugin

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
    ({"to": ["a@b.example"], "reply_of": "x"}, "reply_of must name a message"),
    ({"to": ["a@b.example"], "reply_of": {"account": 1}}, "reply_of must name a message"),
    ({"to": ["a@b.example"], "forward_of": {"account": 1, "folder": "INBOX", "uid": "x"}}, "forward_of must name a message"),
    ({"to": ["a@b.example"], "draft_uid": "abc"}, "draft_uid must be a number"),
    ({"to": ["a@b.example"], "smtp": [1]}, "smtp must be a number"),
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


@pytest.mark.parametrize("account", [None, "zz", [1]])
def test_a_bad_account_is_refused(account):
    with pytest.raises(BadInput, match="account must be a number"):
        service.send(USER, {"account": account, "to": ["a@b.example"]})


def test_references_the_browser_sends_are_accepted():
    ref = {"account": 1, "folder": "INBOX", "uid": 5}
    for good in ({"reply_of": ref, "forward_of": None, "draft_uid": None, "smtp": ""}, {"reply_of": {**ref, "uid": "5"}},
                 {"forward_of": ref, "draft_uid": 3, "smtp": 0}, {"draft_uid": "3"}):
        assert smtp.check_payload(good) is good


def test_good_payload_still_builds():
    msg = smtp.build(ACC, SENDER, {"to": ["Ada <ada@example.org>"], "cc": None, "subject": "Hi",
                                   "text": "x", "in_reply_to": "<a@b.example>", "references": "<z@b.example>"})
    assert msg["To"] == "Ada <ada@example.org>"
    assert msg["References"] == "<z@b.example> <a@b.example>"


# --- unsubscribe by email ------------------------------------------------------------

unsub = load_plugin("list-unsubscribe")


@pytest.mark.parametrize("url, want", [
    ("mailto:leave@list.example", ("leave@list.example", "unsubscribe")),
    ("MAILTO:leave@list.example?subject=Remove%20me", ("leave@list.example", "Remove me")),
    ("mailto:leave@list.example?subject=a%0D%0ABcc:%20x@evil.example", ("leave@list.example", "a Bcc: x@evil.example")),
    ("mailto:a@x.example,b@y.example", None),               # several addresses
    ("mailto:a@x.example%2Cb@y.example", None),             # a second one behind an encoded comma
    ("mailto:a@x.example?to=b@y.example", None),            # or added with to=
    ("mailto:a@x.example?cc=b@y.example", None),            # or with cc / bcc
    ("mailto:a@x.example?BCC=b@y.example", None),
    ("mailto:a@x.example%0D%0ABcc:b@y.example", None),      # a line break in the address
    ("mailto:", None),
    ("mailto:not-an-address", None),
    ("https://list.example/u", None),
])
def test_mailto_target(url, want):
    assert unsub.mailto_target(url) == want


def test_options_skips_an_unusable_mailto():
    parsed = {"list_unsubscribe": "<mailto:a@x.example,b@y.example>, <mailto:leave@list.example>, <https://list.example/u>",
              "headers": []}
    opts = unsub.options(parsed)
    assert opts["mailto"] == ("leave@list.example", "unsubscribe")
    assert opts["web"] == "https://list.example/u"
    assert unsub.options({"list_unsubscribe": "<mailto:a@x.example?cc=b@y.example>", "headers": []})["mailto"] is None
