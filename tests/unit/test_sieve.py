"""The sieve plugin: script generation, validation, round trip and protocol parsing."""
import base64
import io

import pytest

from conftest import load_plugin

sv = load_plugin("sieve")
ALL = ["fileinto", "copy", "imap4flags", "vacation", "date", "relational", "include"]


def rule(**kw):
    base = {"id": "r1", "name": "News", "enabled": True, "match": "all", "stop": True,
            "conditions": [{"field": "from", "op": "contains", "value": "news@example.org"}],
            "actions": [{"type": "move", "folder": "Newsletters"}]}
    return {**base, **kw}


def test_simple_rule():
    s = sv.build_script({"rules": [rule()]}, ALL)
    assert 'require "fileinto";' in s
    assert 'if header :contains "from" "news@example.org" {' in s
    assert '    fileinto "Newsletters";' in s and "    stop;" in s


def test_any_of_with_negation_size_and_globs():
    r = rule(match="any", conditions=[
        {"field": "subject", "op": "starts", "value": "[ad]*"},
        {"field": "to_or_cc", "op": "not_contains", "value": "me"},
        {"field": "size", "op": "over", "value": "2m"}])
    s = sv.build_script({"rules": [r]}, ALL)
    assert 'anyof(header :matches "subject" "[ad]\\\\**", not header :contains ["to", "cc"] "me", size :over 2M)' in s


def test_flags_come_before_fileinto():
    r = rule(actions=[{"type": "move", "folder": "Work"}, {"type": "mark_read"}, {"type": "flag"}])
    s = sv.build_script({"rules": [r]}, ALL)
    assert s.index('addflag "\\\\Seen"') < s.index('fileinto "Work"')
    assert '"imap4flags"' in s


def test_forward_keeps_a_copy():
    s = sv.build_script({"rules": [rule(actions=[{"type": "forward", "address": "me@elsewhere.org"}])]}, ALL)
    assert 'redirect :copy "me@elsewhere.org";' in s


def test_quotes_are_escaped():
    s = sv.build_script({"rules": [rule(conditions=[{"field": "subject", "op": "is", "value": 'say "hi" \\o/'}])]}, ALL)
    assert 'header :is "subject" "say \\"hi\\" \\\\o/"' in s


def test_vacation_with_dates():
    v = {"enabled": True, "subject": "Away", "body": "Back on Monday.", "days": 3, "start": "2026-12-20",
         "end": "2027-01-04", "addresses": ["hello@example.com"]}
    s = sv.build_script({"vacation": v}, ALL)
    assert 'currentdate :value "ge" "date" "2026-12-20"' in s
    assert 'vacation :days 3 :subject "Away" :addresses "hello@example.com" "Back on Monday.";' in s
    assert '"date"' in s and '"relational"' in s


def test_disabled_rules_and_include():
    s = sv.build_script({"rules": [rule(enabled=False)]}, ALL, include="roundcube")
    assert "fileinto" not in s.split("\n# Your other filters")[0].split("require")[-1] or 'if header' not in s
    assert 'include :personal :optional "roundcube";' in s


def test_missing_extension_is_explained():
    with pytest.raises(sv.SieveError, match="vacation"):
        sv.build_script({"vacation": {"enabled": True, "body": "x"}}, ["fileinto"])


def test_round_trip():
    model = {"rules": [rule(name="Ελληνικά ✓")], "vacation": {"enabled": True, "body": "Hi", "subject": "Out"}}
    back = sv.read_model(sv.build_script(model, ALL))
    assert back["rules"][0]["name"] == "Ελληνικά ✓"
    assert back["vacation"]["body"] == "Hi"
    assert sv.read_model('require "fileinto";\nkeep;') is None


@pytest.mark.parametrize("bad, match", [
    ({"rules": [rule(actions=[])]}, "nothing to do"),
    ({"rules": [rule(actions=[{"type": "move"}])]}, "folder"),
    ({"rules": [rule(actions=[{"type": "forward", "address": "nope"}])]}, "email"),
    ({"rules": [rule(conditions=[{"field": "header", "header": "X Bad", "value": "1"}])]}, "Header"),
    ({"rules": [rule(conditions=[{"field": "size", "op": "over", "value": "lots"}])]}, "Size"),
    ({"rules": [rule(conditions=[{"field": "evil", "value": "1"}])]}, "Unknown"),
    ({"vacation": {"enabled": True, "body": " "}}, "Write"),
    ({"vacation": {"start": "2027-01-02", "end": "2027-01-01"}}, "ends before"),
    ({"rules": [rule(conditions=[{"field": "from", "op": "sounds_like", "value": "x"}])]}, "Unknown comparison"),
    ({"rules": [rule(conditions=[{"field": "subject", "op": "address_is", "value": "x@y.org"}])]}, "work with From, To and Cc"),
    ({"rules": [rule(conditions=[{"field": "subject", "op": "contains", "value": "  "}])]}, "condition with no text"),
    ({"rules": [rule(actions=[{"type": "delete_everything"}])]}, "Unknown action"),
    ({"vacation": {"start": "24/12/2026"}}, "Dates look like"),
    ({"vacation": {"addresses": ["me@example.com", "not an address"]}}, "Not an email address: not an address"),
])
def test_validation(bad, match):
    with pytest.raises(sv.SieveError, match=match):
        sv.validate(bad)


def test_capabilities():
    caps = sv.parse_capabilities(['"IMPLEMENTATION" "Dovecot Pigeonhole"', '"SIEVE" "fileinto vacation imap4flags"',
                                  '"STARTTLS"', '"SASL" "PLAIN LOGIN"'])
    assert caps["SIEVE"] == "fileinto vacation imap4flags" and "STARTTLS" in caps and caps["SASL"] == "PLAIN LOGIN"


class FakeSock:
    def __init__(self):
        self.sent = []

    def sendall(self, data):
        self.sent.append(data)


def client(reply):
    ms = sv.ManageSieve.__new__(sv.ManageSieve)
    ms.sock, ms.file = FakeSock(), io.BytesIO(reply)
    return ms


def test_listscripts_and_getscript_literals():
    ms = client(b'"fukumail" ACTIVE\r\n"old"\r\nOK "Listscripts completed."\r\n')
    assert ms.list() == [{"name": "fukumail", "active": True}, {"name": "old", "active": False}]
    ms = client(b'{9}\r\nkeep;\r\nab\r\nOK "Getscript completed."\r\n')
    assert ms.get("x").startswith("keep;\nab")


def test_putscript_sends_a_literal_and_reports_errors():
    ms = client(b'NO "line 2: unknown command"\r\n')
    with pytest.raises(sv.SieveError, match="unknown command"):
        ms.put("fukumail", "keep;\n")
    assert ms.sock.sent[0] == b'PUTSCRIPT "fukumail" {7+}\r\nkeep;\r\n\r\n'
    ms = client(b'NO {12}\r\nbad: line 1\r\n')
    with pytest.raises(sv.SieveError, match="bad: line 1"):
        ms.check("x")


def test_address_is_compares_the_address_only():
    r = rule(conditions=[{"field": "from", "op": "address_is", "value": "bad@spam.org"},
                         {"field": "to_or_cc", "op": "not_address_is", "value": "me@example.com"}])
    s = sv.build_script({"rules": [sv.validate({"rules": [r]})["rules"][0]]}, ALL)
    assert 'allof(address :is :all "from" "bad@spam.org", not address :is :all ["to", "cc"] "me@example.com")' in s
    with pytest.raises(sv.SieveError, match="address is"):
        sv.validate({"rules": [rule(conditions=[{"field": "subject", "op": "address_is", "value": "x"}])]})


def test_domain_is_takes_the_domain_and_those_under_it():
    r = rule(conditions=[{"field": "from", "op": "domain_is", "value": "shop.co"}])
    s = sv.build_script({"rules": [sv.validate({"rules": [r]})["rules"][0]]}, ALL)
    assert 'anyof (address :is :domain "from" "shop.co", address :matches :domain "from" "*.shop.co")' in s
    with pytest.raises(sv.SieveError, match="domain is"):
        sv.validate({"rules": [rule(conditions=[{"field": "subject", "op": "domain_is", "value": "x"}])]})
def test_every_action_and_the_vacation_sender():
    acts = [{"type": "copy", "folder": "Kept"}, {"type": "forward", "address": "a@example.org", "keep": False},
            {"type": "discard"}, {"type": "mark_read"}]
    model = sv.validate({"rules": [rule(actions=acts, stop=False)],
                         "vacation": {"enabled": True, "body": "Away", "from": "me@example.org"}})
    script = sv.build_script(model, ALL)
    assert 'fileinto :copy "Kept";' in script and 'redirect "a@example.org";' in script and "discard;" in script
    assert script.index('addflag "\\\\Seen";') < script.index("fileinto :copy")        # flags before filing
    assert ':from "me@example.org"' in script
    assert sv._action({"type": "unknown"}, set()) == []


def test_a_stored_model_that_cannot_be_read():
    assert sv.read_model(sv.MARK + "not base64 at all!") is None
    assert sv.read_model(sv.MARK + "e25vdCBqc29u") is None                               # "{not json"


@pytest.mark.parametrize("bad, match", [
    ([1], "Filters should be an object"),
    ({"rules": "x"}, "Rules should be a list"),
    ({"rules": [{"conditions": "x", "actions": [{"type": "flag"}]}]}, "Conditions should be a list"),
    ({"rules": [{"actions": "flag"}]}, "Actions should be a list"),
    ({"vacation": "x"}, "vacation reply should be an object"),
    ({"vacation": {"days": "soon"}}, "number from 1 to 30"),
    ({"vacation": {"addresses": "me@example.org"}}, "should be a list"),
])
def test_wrong_shapes_say_what_is_wrong(bad, match):
    with pytest.raises(sv.SieveError, match=match):
        sv.validate(bad)


def test_a_damaged_stored_model_is_someone_elses_script():
    assert sv.read_model(sv.MARK + base64.b64encode(b'{"rules": 5}').decode()) is None
