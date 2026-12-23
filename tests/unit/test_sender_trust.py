"""Sender trust: whose word is believed, and a DNS that doesn't answer."""
import time
import types

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail.mail.parse import read_auth_results
from fukumail.plugins import PluginAPI, PluginManager

trust = load_plugin("sender-trust")

FAILED = {"spf": "fail", "dkim": "none", "dmarc": "fail"}


@pytest.mark.parametrize("header,want", [
    ("mx.example; spf=pass smtp.mailfrom=a@b.c; dkim=pass header.d=b.c; dmarc=pass (p=REJECT sp=NONE) header.from=b.c",
     {"spf": "pass", "dkim": "pass", "dmarc": "pass", "dmarc_policy": "reject"}),
    # The sender chooses the address the server repeats.
    ('mx.example; spf=fail smtp.mailfrom="x dkim=pass dmarc=pass spf=pass"@evil.example; dkim=none; dmarc=fail', FAILED),
    ('mx.example; spf=fail smtp.mailfrom="x; dkim=pass; dmarc=pass; spf=pass"@evil.example; dkim=none; dmarc=fail', FAILED),
    ("mx.example; spf=fail smtp.mailfrom=dkim=pass@evil.example; dkim=none; dmarc=fail", FAILED),
    ("mx.example; spf=fail (sender x; dkim=pass; dmarc=pass (spf=pass) is odd); dkim=none; dmarc=fail", FAILED),
    ('mx.example; spf=fail smtp.mailfrom="a\\"; dmarc=pass"@evil.example; dkim=none; dmarc=fail', FAILED),
    ("mx.example; spf=fail smtp.mailfrom=x;dmarc=pass; dkim=none; dmarc=fail", FAILED),
    # Google, Microsoft (no server name), several signatures, versions, odd spacing.
    ("mx.google.com; dkim=pass header.i=@b.c header.s=s1; spf=pass (google.com: domain of a@b.c designates 1.2.3.4 as permitted sender) "
     "smtp.mailfrom=a@b.c; dmarc=pass (p=NONE) header.from=b.c", {"spf": "pass", "dkim": "pass", "dmarc": "pass", "dmarc_policy": "none"}),
    ("spf=pass (sender IP is 1.2.3.4) smtp.mailfrom=b.c; dkim=fail (body hash did not verify) header.d=b.c;dmarc=bestguesspass action=none",
     {"spf": "pass", "dkim": "fail", "dmarc": "bestguesspass"}),
    ("mx.example 1; dkim=fail header.d=list.example; dkim = pass header.d=b.c;\r\n\tdkim/1=neutral", {"dkim": "pass"}),
    ("mx.example; spf=none smtp.helo=mail.b.c; spf=pass smtp.mailfrom=b.c", {"spf": "pass"}),
    ("mx.example; none", {}), ("", {}), (";", {}), ('mx; spf="', {}), ("mx (; spf=pass", {}),
])
def test_results_count_only_where_the_server_writes_them(header, want):
    assert read_auth_results(header) == want


@pytest.fixture
def plug(monkeypatch):
    store = {}

    class Memory:
        def __init__(self, *_):
            pass

        def get(self, key, default=None):
            return store.get(key, default)

        def set(self, key, value):
            store[key] = value

    monkeypatch.setattr(trust.db, "run", lambda *a, **k: None)
    monkeypatch.setattr("fukumail.plugins.Storage", Memory)
    manager = PluginManager()
    monkeypatch.setattr(manager, "settings", lambda pid: {"dns_checks": True})
    api = PluginAPI(manager, {"id": "sender-trust"})
    hooks, tools = {}, {}
    monkeypatch.setattr(api, "hook", lambda name: lambda fn: hooks.setdefault(name, fn))
    monkeypatch.setattr(api, "mcp_tool", lambda name, *a, **k: lambda fn: tools.setdefault(name, fn))
    trust.register(api)
    return types.SimpleNamespace(auth=api.exports["auth"], view=hooks["message_view"], check=tools["check_sender_domain"], store=store)


@pytest.mark.parametrize("parsed", [{"auth_results": [";x"]}, {"auth_results": [" "]}, {"received_spf": [""]}, {"received_spf": ["  "]}])
def test_an_empty_header_says_nothing(plug, parsed):
    assert plug.auth(parsed) in ({}, {"spf": "none"})


MAIL = {"from": {"email": "a@b.example"}, "dkim_signatures": [{"d": "b.example", "s": "s1"}]}


def test_a_silent_dns_gives_no_grade_and_is_not_remembered_as_missing_records(plug, monkeypatch):
    asked = []

    def silent(name):
        asked.append(name)
        time.sleep(0.2)
        raise trust.NoAnswer(name)

    monkeypatch.setattr(trust, "_txt", silent)
    began = time.time()
    out = plug.view(None, MAIL, {})
    assert out["dns_silent"] is True and "domain" not in out and plug.store == {}
    assert time.time() - began < 0.9                                 # side by side, not one after the other
    n = len(asked)
    plug.view(None, MAIL, {})
    assert len(asked) == n                                           # not asked again for each message
    with pytest.raises(HTTPException) as err:
        plug.check(None, {"domain": "b.example"})
    assert err.value.status_code == 502


def test_grade_and_cache(plug, monkeypatch):
    records = {"b.example": ["v=spf1 -all"], "_dmarc.b.example": ["v=DMARC1; p=reject"], "s1._domainkey.b.example": ["v=DKIM1; p=x"]}
    monkeypatch.setattr(trust, "_txt", lambda name: records.get(name, []))
    out = plug.view(None, MAIL, {})["domain"]
    assert out["grade"] == "A" and out["score"] == 85 and out["dmarc_policy"] == "reject"
    monkeypatch.setattr(trust, "_txt", lambda name: 1 / 0)
    assert plug.view(None, MAIL, {})["domain"] == out


@pytest.mark.parametrize("domain", ["", "x", "a b.example", "a@b.example", "x" * 300 + ".example", None])
def test_check_wants_a_domain(plug, domain):
    with pytest.raises(HTTPException) as err:
        plug.check(None, {"domain": domain})
    assert err.value.status_code == 400
