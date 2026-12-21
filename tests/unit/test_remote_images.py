"""Remote images: blocked by default, allowed per message, sender or domain, and the rules
each person keeps."""
import types

import pytest
from conftest import endpoint, hook, load_plugin, registered
from fastapi import HTTPException

from fukumail.plugins import Storage

ri = load_plugin("remote-images")
ADA = types.SimpleNamespace(id=1)
GRACE = types.SimpleNamespace(id=2)
CTX = types.SimpleNamespace(user=ADA)
ANN = {"from": {"email": "Ann@Shop.example"}, "msgid": "<p1@shop.example>"}


@pytest.fixture
def plugin(empty_db):
    settings = {}
    m, api = registered("remote-images", ri, settings)
    return types.SimpleNamespace(settings=settings, allowed=hook(m, "remote_content_allowed"),
                                 add=lambda kind, value, user=ADA: endpoint(api, "/rules", "POST")(ri.Rule(kind=kind, value=value), user=user),
                                 remove=lambda kind, value, user=ADA: endpoint(api, "/rules", "DELETE")(kind=kind, value=value, user=user),
                                 rules=lambda user=ADA: endpoint(api, "/rules")(user=user))


def test_blocked_until_allowed(plugin):
    assert plugin.allowed(CTX, ANN, None) is False
    assert plugin.allowed(CTX, {}, None) is False                    # no sender, no id
    plugin.settings["block_by_default"] = False
    assert plugin.allowed(CTX, ANN, None) is True


@pytest.mark.parametrize("kind, value", [("domain", " SHOP.example "), ("sender", "ann@shop.EXAMPLE"), ("message", "<p1@shop.example>")])
def test_each_kind_of_rule(plugin, kind, value):
    plugin.add(kind, value)
    assert plugin.allowed(CTX, ANN, None) is True
    assert plugin.allowed(types.SimpleNamespace(user=GRACE), ANN, None) is False   # only for whoever added it


def test_the_message_id_of_the_list_entry_wins(plugin):
    plugin.add("message", "<listed@x>")
    assert plugin.allowed(CTX, ANN, {"msgid": "<listed@x>"}) is True


def test_trusted_domains_from_the_admin(plugin):
    plugin.settings["trusted_domains"] = [" Shop.Example "]
    assert plugin.allowed(CTX, ANN, None) is True


def test_rules_are_tidied(plugin):
    plugin.add("sender", " Ann@Shop.Example ")
    plugin.add("sender", "ann@shop.example")
    plugin.add("message", " <MixedCase@x> ")
    assert plugin.rules() == {"message": ["<MixedCase@x>"], "sender": ["ann@shop.example"], "domain": []}
    assert plugin.rules(GRACE) == {"message": [], "sender": [], "domain": []}


def test_only_the_newest_2000_are_kept(plugin):
    Storage("remote-images", 1).set("allow", {"sender": [f"s{i}@x.example" for i in range(2000)]})
    plugin.add("sender", "newest@x.example")
    kept = plugin.rules()["sender"]
    assert len(kept) == 2000 and kept[0] == "s1@x.example" and kept[-1] == "newest@x.example"


@pytest.mark.parametrize("kind, value", [("folder", "INBOX"), ("sender", "   ")])
def test_bad_rules(plugin, kind, value):
    with pytest.raises(HTTPException) as e:
        plugin.add(kind, value)
    assert e.value.status_code == 400


def test_remove(plugin):
    plugin.add("domain", "shop.example")
    assert plugin.remove("domain", "other.example")["domain"] == ["shop.example"]   # not there: nothing changes
    assert plugin.remove("folder", "shop.example")["domain"] == ["shop.example"]
    assert plugin.remove("domain", "shop.example")["domain"] == []
    assert plugin.allowed(CTX, ANN, None) is False
