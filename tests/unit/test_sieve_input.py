"""Filters of the wrong shape (a hand-made request, an agent, a damaged script on the
server) get a clear 400, not a 500 from an AttributeError or ValueError."""
import base64
import json

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail.plugins import PluginAPI, PluginManager

sv = load_plugin("sieve")
FLAG = [{"type": "flag"}]


@pytest.mark.parametrize("model, match", [
    ([1], "Filters should be an object"),
    ({"rules": "x"}, "Rules should be a list"),
    ({"rules": {"a": 1}}, "Rules should be a list"),
    ({"rules": [5]}, "Rules should be a list"),
    ({"rules": [{"conditions": "x", "actions": FLAG}]}, "Conditions should be a list"),
    ({"rules": [{"actions": "flag"}]}, "Actions should be a list"),
    ({"rules": [{"actions": [{"type": ["flag"]}]}]}, "Unknown action"),
    ({"rules": [{"conditions": [{"field": ["from"]}], "actions": FLAG}]}, "Unknown condition"),
    ({"rules": [{"conditions": [{"field": "from", "op": {}, "value": "a"}], "actions": FLAG}]}, "Unknown comparison"),
    ({"rules": [{"conditions": [{"field": "header", "op": "is", "value": "a", "header": 5}], "actions": FLAG}]}, "Header names"),
    ({"vacation": "x"}, "vacation reply should be an object"),
    ({"vacation": {"days": "soon"}}, "days should be a number"),
    ({"vacation": {"days": [7]}}, "days should be a number"),
    ({"vacation": {"days": float("inf")}}, "days should be a number"),
    ({"vacation": {"addresses": "me@example.org"}}, "addresses should be a list"),
])
def test_wrong_shapes_are_refused_with_a_reason(model, match):
    with pytest.raises(sv.SieveError, match=match):
        sv.validate(model)


def test_the_right_shapes_still_pass():
    model = sv.validate({"rules": [{"conditions": [{"field": "header", "op": "is", "value": "1", "header": "X-Spam"}],
                                    "actions": FLAG}],
                         "vacation": {"days": "3", "addresses": ["me@example.org"]}})
    assert model["rules"][0]["conditions"][0]["header"] == "X-Spam"
    assert model["vacation"]["days"] == 3 and model["vacation"]["addresses"] == ["me@example.org"]


def test_a_damaged_stored_model_is_treated_as_someone_elses_script():
    script = f"# A script\n{sv.MARK}{base64.b64encode(json.dumps({'rules': 5}).encode()).decode()}\n"
    assert sv.read_model(script) is None


def test_the_preview_answers_400():
    m = PluginManager()
    m.manifests["sieve"] = {"id": "sieve", "enabled_by_default": True}
    api = PluginAPI(m, m.manifests["sieve"])
    sv.register(api)
    preview = next(r.endpoint for r in api.router.routes if r.path == "/preview")
    with pytest.raises(HTTPException) as e:
        preview(body={"rules": [{"conditions": "from me", "actions": FLAG}]}, user=None)
    assert e.value.status_code == 400 and "Conditions" in e.value.detail
