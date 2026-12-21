"""The Unsubscribe button: one click when the sender offers it, otherwise one email to the
one address the link names, never both; archived afterwards when that is switched on. A
sender with only a web page gets the page, not a request from FukuMail.
(Which links are accepted is in test_payload_input.py, where they may go in test_net.py.)"""
from types import SimpleNamespace

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail import plugins, service
from fukumail.mail import parse

unsub = load_plugin("list-unsubscribe")
USER = SimpleNamespace(id=1, prefs={}, via="cookie")


def message(*headers):
    return b"\r\n".join([b"From: news@shop.example", b"Subject: Deals", *headers, b"", b"hi"])


@pytest.fixture
def plugin(monkeypatch):
    """(unsubscribe route, view hook, what was done, settings)."""
    settings = {}
    manager = plugins.PluginManager()
    monkeypatch.setattr(manager, "settings", lambda pid: settings)
    api = plugins.PluginAPI(manager, {"id": "list-unsubscribe"})
    hooks = {}
    monkeypatch.setattr(api, "hook", lambda name: lambda fn: hooks.setdefault(name, fn))
    unsub.register(api)
    route = next(r.endpoint for r in api.router.routes if r.path == "/unsubscribe")
    done = []
    monkeypatch.setattr(unsub, "one_click", lambda url: done.append(("one-click", url)) or 200)
    monkeypatch.setattr(service, "send", lambda user, payload: done.append(("email", payload["to"], payload["subject"])))
    monkeypatch.setattr(service, "archive", lambda user, account, folder, uids: done.append(("archive", folder, uids)))
    return route, hooks["message_view"], done, settings


def press(route, raw, monkeypatch):
    monkeypatch.setattr(service, "raw_source", lambda user, account, folder, uid: raw)
    return route(unsub.Target(account=1, folder="INBOX", uid=7), user=USER)


BOTH = (b"List-Unsubscribe: <mailto:leave@shop.example?subject=stop>, <https://shop.example/u?id=9>",
        b"List-Unsubscribe-Post: List-Unsubscribe=One-Click")


def test_one_click_wins_and_no_email_goes_out(plugin, monkeypatch):
    route, _, done, _ = plugin
    assert press(route, message(*BOTH), monkeypatch) == {"ok": True, "how": "one-click", "archived": False}
    assert done == [("one-click", "https://shop.example/u?id=9")]


def test_without_one_click_one_email_goes_to_the_one_address(plugin, monkeypatch):
    route, _, done, _ = plugin
    out = press(route, message(BOTH[0]), monkeypatch)                  # no List-Unsubscribe-Post
    assert out["how"] == "email" and done == [("email", ["leave@shop.example"], "stop")]


def test_archived_after_when_switched_on_even_if_archiving_fails(plugin, monkeypatch):
    route, _, done, settings = plugin
    settings["archive_after"] = True
    assert press(route, message(*BOTH), monkeypatch)["archived"] is True
    assert done[-1] == ("archive", "INBOX", [7])

    def refuse(*args):
        raise HTTPException(409, "already moved")
    monkeypatch.setattr(service, "archive", refuse)
    assert press(route, message(*BOTH), monkeypatch)["ok"] is True       # unsubscribed all the same


def test_a_web_page_only_is_left_to_the_reader(plugin, monkeypatch):
    route, view, done, _ = plugin
    raw = message(b"List-Unsubscribe: <https://shop.example/preferences>")
    with pytest.raises(HTTPException) as e:
        press(route, raw, monkeypatch)
    assert e.value.status_code == 400 and done == []
    assert view(None, parse.parse_message(raw), {}) == {"one_click": False, "mailto": False, "web": "https://shop.example/preferences"}
    assert view(None, parse.parse_message(message()), {}) is None       # not from a list: no banner
