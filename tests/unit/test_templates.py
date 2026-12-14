"""Templates: saved per person, cleaned like composer HTML, edited and deleted by id, a
limit on how many, and the MCP tool for agents."""
import logging
from types import SimpleNamespace

import pytest
from conftest import load_plugin
from fastapi import APIRouter, HTTPException

from fukumail import db

tpl = load_plugin("templates")


class FakeApi:
    def __init__(self):
        self.settings, self.enabled, self.log, self.router, self.tools = {}, True, logging.getLogger("t"), APIRouter(), {}

    def storage(self, user_id):
        from fukumail.plugins import Storage
        return Storage("templates", user_id)

    def mcp_tool(self, name, description, schema=None, access="change"):
        def deco(fn):
            self.tools[name] = fn
            return fn
        return deco

    def route(self, path):
        return next(r.endpoint for r in self.router.routes if r.path == path)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0), (2, 'other@example.com', 0)")
    api = FakeApi()
    tpl.register(api)
    yield SimpleNamespace(api=api, me=SimpleNamespace(id=1), other=SimpleNamespace(id=2),
                          save=api.route("/save"), list=api.route("/list"), delete=api.route("/delete"))
    db._local.conn.close()
    db._local.conn = None


def test_save_cleans_and_keeps_formatting(env):
    res = env.save({"name": " Thanks ", "subject": "Re: your order",
                    "html": '<div style="color:red">Hi {first_name}, <b>thanks</b>!<img src="https://t.example/x"><script>x()</script></div>'}, env.me)
    t = res["templates"][0]
    assert t["id"] == res["id"] and t["name"] == "Thanks" and t["subject"] == "Re: your order"
    assert t["html"] == "<div>Hi {first_name}, <b>thanks</b>!</div>"
    assert t["text"] == "Hi {first_name}, thanks!"                          # made from the HTML
    assert env.list(env.me)["templates"] == res["templates"]
    assert env.list(env.other)["templates"] == []                           # each person has their own


def test_edit_and_delete_by_id(env):
    tid = env.save({"name": "A", "text": "one"}, env.me)["id"]
    env.save({"name": "B", "text": "two"}, env.me)
    env.save({"id": tid, "name": "A2", "text": "uno"}, env.me)
    assert [(t["name"], t["text"]) for t in env.list(env.me)["templates"]] == [("A2", "uno"), ("B", "two")]
    with pytest.raises(HTTPException) as e:
        env.save({"id": "gone", "name": "X", "text": "x"}, env.me)
    assert e.value.status_code == 404
    assert [t["name"] for t in env.delete({"id": tid}, env.me)["templates"]] == ["B"]
    with pytest.raises(HTTPException):                                       # someone else's id: not theirs to change
        env.save({"id": env.list(env.me)["templates"][0]["id"], "name": "Mine now", "text": "x"}, env.other)


@pytest.mark.parametrize("body, status", [
    ({"name": "", "text": "x"}, 400),
    ({"name": "Empty", "text": "  "}, 400),
    ({"name": "Only junk", "html": "<img src=x><script>y</script>"}, 400),
    ({"name": "Bad", "html": ["no"]}, 400),
    ({"name": "Huge", "text": "x" * 60_000}, 413),
])
def test_bad_templates_are_refused(env, body, status):
    with pytest.raises(HTTPException) as e:
        env.save(body, env.me)
    assert e.value.status_code == status


def test_there_is_a_limit(env, monkeypatch):
    monkeypatch.setattr(tpl, "MAX", 2)
    env.save({"name": "1", "text": "a"}, env.me)
    env.save({"name": "2", "text": "b"}, env.me)
    with pytest.raises(HTTPException) as e:
        env.save({"name": "3", "text": "c"}, env.me)
    assert "Delete one first" in e.value.detail


def test_agents_can_list_them(env):
    env.save({"name": "Thanks", "subject": "S", "html": "<b>Hi</b>"}, env.me)
    assert env.api.tools["list_templates"](env.me, {}) == {"templates": [{"name": "Thanks", "subject": "S", "text": "Hi"}]}
