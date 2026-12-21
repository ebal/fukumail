"""The plugin manager on a folder of small plugins: what it loads and refuses, the switch
in front of each plugin's routes, its settings and files, and hooks that fail."""
import types

import pytest
from conftest import asgi
from fastapi import FastAPI, HTTPException

from fukumail import plugins as pm

GOOD = """
def register(api):
    @api.router.get("/ping")
    def ping():
        return {"pong": True}
"""


def plugin(base, name, yaml, code=None, **files):
    d = base / name
    d.mkdir(parents=True)
    (d / "plugin.yaml").write_text(yaml)
    if code is not None:
        (d / "plugin.py").write_text(code)
    for fname, text in files.items():
        (d / fname.replace("_", ".")).write_text(text)


@pytest.fixture
def manager(tmp_path, monkeypatch):
    builtin, user = tmp_path / "builtin", tmp_path / "user"
    plugin(builtin, "good", "id: good\nenabled_by_default: true\nsettings:\n  - {key: color, default: red}\n"
           "  - {key: token, secret: true, default: s3cret}\nfrontend: {gate: gate.js}\n", GOOD, plugin_js="", gate_js="")
    plugin(builtin, "broken-yaml", "id: [unclosed\n")
    plugin(builtin, "Bad_Name", "name: no id, and the folder name is not one\n")
    plugin(builtin, "crashes", "id: crashes\nenabled_by_default: true\n", "raise RuntimeError('boom')\n")
    (builtin / "no-manifest").mkdir()
    plugin(user, "good", "id: good\n")                                    # a built-in has this id
    plugin(user, "mine", "id: mine\n")                                    # no code: a frontend-only plugin
    monkeypatch.setattr(pm, "BUILTIN_DIR", str(builtin))
    monkeypatch.setattr(pm, "USER_DIR", str(user))
    conf = {"plugins": {"mine": {"enabled": True, "settings": {"color": "blue"}}}}
    monkeypatch.setattr(pm, "config", types.SimpleNamespace(get=lambda key, default=None: conf.get(key, default)))
    m = pm.PluginManager()
    m.discover()
    app = FastAPI()
    m.load(app)
    return types.SimpleNamespace(m=m, app=app, conf=conf, builtin=builtin)


def test_what_loads_and_what_is_refused(manager):
    m = manager.m
    assert sorted(m.manifests) == ["crashes", "good", "mine"]
    assert m.manifests["mine"]["origin"] == "user" and m.manifests["good"]["origin"] == "builtin"
    assert set(m.errors) == {"broken-yaml", "Bad_Name", "good", "crashes"}
    assert m.errors["broken-yaml"].startswith("plugin.yaml:") and "invalid plugin id" in m.errors["Bad_Name"]
    assert m.errors["crashes"] == "RuntimeError: boom" and not m.is_enabled("crashes")
    assert not m.is_enabled("nobody")


def test_the_switch_in_front_of_the_routes(manager):
    assert asgi(manager.app, "GET", "/api/plugins/good/ping")[0] == 404           # see errors: a user plugin shares its id
    manager.m.errors.pop("good")
    assert asgi(manager.app, "GET", "/api/plugins/good/ping")[:3:2] == (200, b'{"pong":true}')
    manager.conf["plugins"]["good"] = {"enabled": False}
    status, _, body = asgi(manager.app, "GET", "/api/plugins/good/ping")
    assert status == 404 and b"Plugin good is disabled" in body


def test_settings_files_and_the_gate(manager):
    m = manager.m
    m.errors.pop("good")
    assert m.settings("good") == {"color": "red", "token": "s3cret"} and m.settings("mine") == {"color": "blue"}
    assets = {a["id"]: a for a in m.frontend_assets()}
    assert set(assets) == {"good", "mine"} and assets["good"]["settings"] == {"color": "red"}        # never the secret
    assert assets["good"]["script"].startswith("/plugins/good/plugin.js?v=") and assets["good"]["style"] is None
    assert assets["mine"]["script"] is None
    d = m.describe("mine")
    assert (d["enabled"], d["has_backend"], d["has_frontend"], d["settings"]) == (True, False, False, {"color": "blue"})
    script, style = m.gate_script("good")
    assert script.startswith("/plugins/good/gate.js?v=") and style is None
    assert m.gate_script("mine") == (None, None) and m.gate_script("nobody") == (None, None)
    assert m.asset_path("nobody", "plugin.js") is None
    assert m.asset_path("good", "plugin.js") == str((manager.builtin / "good" / "plugin.js").resolve())


def hooks(m, name, *fns):
    m.hooks[name] = [(pid, fn) for pid, fn in fns]


def test_a_failing_access_check_closes_the_door(manager):
    m = manager.m

    def broken(user):
        raise KeyError("x")
    hooks(m, "access_check", ("crashes", lambda user: "never asked"), ("mine", broken))
    with pytest.raises(HTTPException) as e:
        m.access_gate(None)
    assert e.value.status_code == 503

    def refuses(user):
        raise HTTPException(403, "no")
    hooks(m, "access_check", ("mine", refuses))
    with pytest.raises(HTTPException) as e:
        m.access_gate(None)
    assert e.value.status_code == 403
    hooks(m, "access_check", ("mine", lambda user: None), ("mine", lambda user: "Set up two-step sign-in"))
    assert m.access_gate(None) == ("mine", "Set up two-step sign-in")
    hooks(m, "login_check", ("mine", lambda user_id, code: refuses(user_id)))
    with pytest.raises(HTTPException) as e:
        m.login_check(1, "123456")
    assert e.value.status_code == 403


def test_pipe_and_startup_carry_on_past_a_broken_plugin(manager, caplog):
    m = manager.m

    def broken(*a):
        raise ValueError("bad")
    hooks(m, "transform_html", ("mine", broken), ("crashes", lambda v: "skipped: off"), ("mine", lambda v: v + "!"))
    assert m.pipe("transform_html", "hi") == "hi!" and "Plugin mine hook transform_html failed" in caplog.text
    ran = []
    hooks(m, "startup", ("mine", broken), ("crashes", lambda: ran.append(1)))
    m.start()
    assert ran == [1] and "Plugin mine startup failed" in caplog.text
