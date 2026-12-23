"""Sender trust: which Authentication-Results header to believe, the DNS records that grade a
sender's domain, the scores and colour steps, and the message view and agent tool."""
import time
import types

import dns.exception
import dns.resolver
import pytest
from conftest import hook, load_plugin, registered
from fastapi import HTTPException

from fukumail.mail.parse import read_auth_results
from fukumail.plugins import PluginAPI, PluginManager

st = load_plugin("sender-trust")

USER = {"id": 1}
FULL = {
    "example.org": ["google-site-verification=x", "v=spf1 include:_spf.example.org -all"],
    "_dmarc.example.org": ["v=DMARC1; p=reject; rua=mailto:d@example.org"],
    "_mta-sts.example.org": ["v=STSv1; id=1"],
    "_smtp._tls.example.org": ["v=TLSRPTv1; rua=mailto:t@example.org"],
    "default._bimi.example.org": ["v=BIMI1; l=https://example.org/logo.svg"],
    "s1._domainkey.example.org": ["v=DKIM1; k=rsa; p=MII"],
}


@pytest.fixture
def records(monkeypatch):
    """DNS as a dict of TXT records; `records.asked` lists every name looked up."""
    found = {}
    found_asked = []

    def txt(name):
        found_asked.append(name)
        return found.get(name, [])
    monkeypatch.setattr(st, "_txt", txt)
    return types.SimpleNamespace(set=found.update, asked=found_asked)


@pytest.mark.parametrize("headers, trusted, expected", [
    (["mx.example.net; spf=pass smtp.mailfrom=a.org; dkim=fail; dkim=pass header.d=a.org; "
      "dmarc=pass (p=REJECT sp=none) header.from=a.org"], [],
     {"spf": "pass", "dkim": "pass", "dmarc": "pass", "dmarc_policy": "reject"}),
    (["evil.example; spf=pass", "mx.example.net; spf=softfail; dmarc=fail"], ["mx.example.net"],
     {"spf": "softfail", "dmarc": "fail"}),
    (["evil.example; spf=pass"], ["mx.example.net"], None),       # only a server we don't trust
    (["", "mx.example.net; dkim=none"], ["mx.example.net"], {"dkim": "none"}),
    (["mx.example.net; dmarc=pass (no policy given)"], [], {"dmarc": "pass"}),
])
def test_which_authentication_results_to_believe(headers, trusted, expected):
    assert st._auth_results(headers, trusted) == expected


def test_txt_records_are_joined_and_dns_trouble_is_not_no_records(monkeypatch):
    monkeypatch.setattr(dns.resolver, "resolve", lambda name, kind, lifetime:
                        [types.SimpleNamespace(strings=[b"v=spf1 ", b"-all"]), types.SimpleNamespace(strings=[b"\xff"])])
    assert st._txt("example.org") == ["v=spf1 -all", "\ufffd"]

    def fail(name, kind, lifetime):
        raise dns.exception.Timeout()
    monkeypatch.setattr(dns.resolver, "resolve", fail)
    with pytest.raises(st.NoAnswer):
        st._txt("example.org")

    def missing(name, kind, lifetime):
        raise dns.resolver.NXDOMAIN()
    monkeypatch.setattr(dns.resolver, "resolve", missing)
    assert st._txt("example.org") == []


def test_a_domain_report(records):
    records.set(FULL)
    rep = st.domain_report("example.org")
    assert {k: v for k, v in rep.items() if k != "checked_at"} == {
        "domain": "example.org", "spf_record": "v=spf1 include:_spf.example.org -all", "spf_all": "-all",
        "dmarc_record": "v=DMARC1; p=reject; rua=mailto:d@example.org", "dmarc_policy": "reject",
        "mta_sts": True, "tls_rpt": True, "bimi": True}


def test_a_subdomain_falls_back_to_the_organisations_dmarc(records):
    records.set({"_dmarc.example.org": ["v=DMARC1; p=quarantine"]})
    rep = st.domain_report("mail.example.org")
    assert (rep["spf_record"], rep["spf_all"], rep["dmarc_policy"], rep["mta_sts"]) == (None, None, "quarantine", False)
    assert set(records.asked) >= {"_dmarc.mail.example.org", "_dmarc.example.org"}


@pytest.mark.parametrize("rep, dkim, score, grade", [
    ({"spf_record": "x", "spf_all": "-all", "dmarc_policy": "reject", "mta_sts": True, "tls_rpt": True, "bimi": True},
     True, 100, "A"),
    ({"spf_record": "x", "spf_all": "-all", "dmarc_policy": "reject", "mta_sts": True}, False, 72, "B"),
    ({"spf_record": "x", "spf_all": "~all", "dmarc_policy": "none"}, True, 57, "C"),     # half and a quarter
    ({"spf_record": "x", "spf_all": "~all", "dmarc_policy": "none", "mta_sts": True, "tls_rpt": True}, False, 48, "D"),
    ({}, False, 0, "F"),
])
def test_domain_scores_and_grades(rep, dkim, score, grade):
    got, letter, checks = st.score_report(rep, dkim)
    assert (got, letter, len(checks)) == (score, grade, 7)


@pytest.mark.parametrize("auth, score, step", [
    ({"spf": "pass", "dkim": "pass", "dmarc": "pass"}, 100, "a"),
    ({"spf": "neutral", "dkim": "pass", "dmarc": "pass"}, 80, "b"),
    ({"spf": "pass", "dkim": "pass"}, 60, "c"),
    ({"dmarc": "pass", "dkim": "softfail"}, 40, "d"),        # softfail counts only for SPF
    ({"spf": "fail", "dkim": "none"}, 0, "e"),
    ({"dmarc_policy": "reject"}, None, "none"),
])
def test_message_scores_and_colour_steps(auth, score, step):
    assert st.auth_score(auth) == score
    assert st.level(score) == step


@pytest.fixture
def plugin(empty_db, records):
    settings = {}
    manager, api = registered("sender-trust", st, settings)
    return types.SimpleNamespace(view=hook(manager, "message_view"), settings=settings, api=api,
                                 check=manager.mcp_tools["check_sender_domain"]["fn"], records=records)


def message(sender="ada@example.org", sigs=(), **extra):
    return {"from": {"email": sender}, "dkim_signatures": list(sigs), **extra}


def test_the_message_view_grades_the_sender_once_a_day(plugin):
    plugin.records.set(FULL)
    parsed = message(sigs=[{"s": "s1", "d": "example.org"}, {"s": "", "d": "x.org"}],
                     auth_results=["mx.example.net; spf=pass; dkim=pass; dmarc=pass (p=reject)"])
    out = plugin.view({}, parsed, {})
    assert (out["auth_score"], out["auth_level"]) == (100, "a")
    assert {k: out["domain"][k] for k in ("name", "score", "grade", "level", "dmarc_policy", "spf_all")} == {
        "name": "example.org", "score": 100, "grade": "A", "level": "a", "dmarc_policy": "reject", "spf_all": "-all"}
    asked = len(plugin.records.asked)
    plugin.view({}, parsed, {})
    assert len(plugin.records.asked) == asked           # the domain and the DKIM key were remembered


def test_a_signature_from_another_domain_still_counts_when_none_is_aligned(plugin):
    plugin.records.set({"s9._domainkey.mailer.example": ["k=rsa; p=MII"]})       # a key without v=DKIM1
    out = plugin.view({}, message(sigs=[{"s": "s9", "d": "mailer.example"}]), {})
    assert next(c for c in out["domain"]["checks"] if c["id"] == "dkim")["ok"] is True


def test_an_old_grade_is_looked_up_again(plugin):
    plugin.settings["cache_hours"] = 1
    plugin.api.storage(st.GLOBAL).set("domain:example.org", {"checked_at": time.time() - 7200, "spf_record": None})
    plugin.records.set(FULL)
    assert plugin.view({}, message(), {})["domain"]["grade"] == "B"       # everything but DKIM: 80


def test_received_spf_when_the_results_header_has_none(plugin):
    parsed = message(sender="no address", auth_results=["mx.example.net; dkim=pass"], received_spf=["Softfail (domain)"])
    assert plugin.view({}, parsed, {}) == {"auth": {"dkim": "pass", "spf": "softfail"}, "auth_score": 40, "auth_level": "d"}
    assert plugin.api.exports["auth"](parsed) == {"dkim": "pass", "spf": "softfail"}


def test_dns_checks_can_be_turned_off(plugin):
    plugin.settings["dns_checks"] = False
    assert "domain" not in plugin.view({}, message(), {})
    assert plugin.records.asked == []


def test_the_agent_tool_grades_a_domain(plugin):
    plugin.records.set(FULL)
    out = plugin.check(USER, {"domain": " Example.ORG ", "dkim_selector": "s1"})
    assert (out["domain"], out["grade"], out["score"], out["level"]) == ("example.org", "A", 100, "a")
    assert out["spf_record"] == FULL["example.org"][1] and out["dmarc_record"] == FULL["_dmarc.example.org"][0]
    assert plugin.check(USER, {"domain": "example.org"})["score"] == 80        # no selector: no DKIM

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

    monkeypatch.setattr(st.db, "run", lambda *a, **k: None)
    monkeypatch.setattr("fukumail.plugins.Storage", Memory)
    manager = PluginManager()
    monkeypatch.setattr(manager, "settings", lambda pid: {"dns_checks": True})
    api = PluginAPI(manager, {"id": "sender-trust"})
    hooks, tools = {}, {}
    monkeypatch.setattr(api, "hook", lambda name: lambda fn: hooks.setdefault(name, fn))
    monkeypatch.setattr(api, "mcp_tool", lambda name, *a, **k: lambda fn: tools.setdefault(name, fn))
    st.register(api)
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
        raise st.NoAnswer(name)

    monkeypatch.setattr(st, "_txt", silent)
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
    monkeypatch.setattr(st, "_txt", lambda name: records.get(name, []))
    out = plug.view(None, MAIL, {})["domain"]
    assert out["grade"] == "A" and out["score"] == 85 and out["dmarc_policy"] == "reject"
    monkeypatch.setattr(st, "_txt", lambda name: 1 / 0)
    assert plug.view(None, MAIL, {})["domain"] == out


@pytest.mark.parametrize("domain", ["", "x", "a b.example", "a@b.example", "x" * 300 + ".example", None])
def test_check_wants_a_domain(plug, domain):
    with pytest.raises(HTTPException) as err:
        plug.check(None, {"domain": domain})
    assert err.value.status_code == 400
