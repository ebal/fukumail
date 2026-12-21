"""Sender trust: which Authentication-Results header to believe, the DNS records that grade a
sender's domain, the scores and colour steps, and the message view and agent tool."""
import time
import types

import dns.exception
import dns.resolver
import pytest
from conftest import hook, load_plugin, registered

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


def test_txt_records_are_joined_and_dns_trouble_is_no_records(monkeypatch):
    monkeypatch.setattr(dns.resolver, "resolve", lambda name, kind, lifetime:
                        [types.SimpleNamespace(strings=[b"v=spf1 ", b"-all"]), types.SimpleNamespace(strings=[b"\xff"])])
    assert st._txt("example.org") == ["v=spf1 -all", "\ufffd"]

    def fail(name, kind, lifetime):
        raise dns.exception.Timeout()
    monkeypatch.setattr(dns.resolver, "resolve", fail)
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
    assert records.asked[1:3] == ["_dmarc.mail.example.org", "_dmarc.example.org"]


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
