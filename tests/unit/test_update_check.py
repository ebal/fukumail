"""New version check: which tag is newest, what the admin and people are told, and that
the answer from the network is treated as untrusted."""
import http.client
import json
import types

import pytest
from conftest import endpoint, hook, load_plugin, registered

from fukumail import __version__, db, net
from fukumail.plugins import PluginAPI, PluginManager

uc = load_plugin("update-check")
ON = {"notes": "https://example.org/CHANGELOG.md", "show_to_users": True}


def test_versions_compare_as_numbers_and_skip_others():
    assert uc.parse_version("v0.10.0") > uc.parse_version("v0.9.0")
    assert uc.parse_version("1.2.3") == (1, 2, 3)
    for bad in ("v1.0.0-rc.1", "latest", "v1.0", "", None, "v1.2.3\n<b>", "v99999.0.0"):
        assert uc.parse_version(bad) is None
    tags = [{"name": "v0.9.0"}, {"name": "v0.38.0"}, {"name": "v1.0.0-rc.1"}, {"name": "nightly"}, "junk", {"x": 1}]
    assert uc.newest(tags) == (0, 38, 0)
    assert uc.newest([{"name": "nightly"}]) is None


def test_admin_hears_of_a_newer_release_with_the_steps():
    state = {"source": "s", "checked_at": 1000, "latest": "0.39.0", "error": None}
    [n] = uc.notices(state, ON, "admin", current="0.38.0", now=2000)
    assert n["title"] == "FukuMail 0.39.0 is out" and "0.38.0" in n["text"] and "git pull" in n["text"]
    assert n["link"]["href"] == ON["notes"]


def test_up_to_date_failed_and_not_yet_checked():
    ok = {"source": "s", "checked_at": 1000, "latest": "0.38.0", "error": None}
    assert uc.notices(ok, ON, "admin", current="0.38.0", now=1000 + 7200)[0]["level"] == "ok"
    assert "2 hours ago" in uc.notices(ok, ON, "admin", current="0.38.0", now=1000 + 7200)[0]["text"]
    # A build newer than the newest tag (main between releases) is up to date too.
    assert uc.notices(ok, ON, "admin", current="0.39.0", now=2000)[0]["level"] == "ok"
    failed = {"source": "s", "checked_at": 1000, "latest": None, "error": "couldn't reach it"}
    assert uc.notices(failed, ON, "admin", current="0.38.0")[0]["level"] == "warn"
    assert uc.notices(None, ON, "admin")[0]["title"] == "Checking for a new version"


def test_people_hear_only_when_allowed_and_only_of_a_newer_release():
    newer = {"source": "s", "checked_at": 1, "latest": "0.39.0", "error": None}
    assert uc.notices(newer, ON, "user", current="0.38.0")[0]["text"] == "Your administrator can update FukuMail."
    assert uc.notices(newer, {**ON, "show_to_users": False}, "user", current="0.38.0") == []
    assert uc.notices({**newer, "latest": "0.38.0"}, ON, "user", current="0.38.0") == []
    assert uc.notices(None, ON, "user") == []


def test_a_bad_notes_link_is_left_out():
    newer = {"source": "s", "checked_at": 1, "latest": "0.39.0", "error": None}
    assert uc.notices(newer, {"notes": "javascript:alert(1)"}, "admin", current="0.38.0")[0]["link"] is None


def test_due_daily_sooner_after_a_failure_and_at_once_for_a_new_source():
    state = {"source": "a", "checked_at": 0, "error": None}
    assert uc.due(None, "a", 10)
    assert not uc.due(state, "a", uc.EVERY - 1) and uc.due(state, "a", uc.EVERY)
    assert uc.due({**state, "error": "x"}, "a", uc.RETRY)
    assert uc.due(state, "b", 10)


class FakeConn:
    def __init__(self, status=200, body=b"[]"):
        self.status, self.body, self.sent = status, body, None

    def request(self, method, path, headers=None):
        self.sent = (method, path, headers)

    def getresponse(self):
        conn = self

        class Res:
            status = conn.status

            def read(self, n):
                return conn.body[:n]
        return Res()

    def close(self):
        pass


def fake(monkeypatch, **kw):
    conn = FakeConn(**kw)
    seen = {}

    def connection(url, allow_private=False, timeout=10, verify=True):
        seen.update(url=url, allow_private=allow_private)
        return conn, "/tags"
    monkeypatch.setattr(net, "connection", connection)
    return conn, seen


def test_fetch_reads_tags_and_says_nothing_about_the_server(monkeypatch):
    conn, seen = fake(monkeypatch, body=json.dumps([{"name": "v0.38.0"}, {"name": "v0.40.1"}]).encode())
    assert uc.fetch("https://api.example/tags") == (0, 40, 1)
    assert conn.sent[2]["User-Agent"] == "FukuMail" and seen["allow_private"] is False


@pytest.mark.parametrize(("kw", "reason"), [
    ({"status": 404}, "answered 404"),
    ({"body": b"<html>"}, "isn't JSON"),
    ({"body": b'{"name": "v1.0.0"}'}, "isn't a list"),
    ({"body": b'[{"name": "nightly"}]'}, "no release tags"),
    ({"body": b"[" + b" " * (600 * 1024) + b"]"}, "too large"),
])
def test_fetch_refuses_bad_answers(monkeypatch, kw, reason):
    fake(monkeypatch, **kw)
    with pytest.raises(ValueError, match=reason):
        uc.fetch("https://api.example/tags")


def test_fetch_refuses_other_schemes_and_private_addresses(monkeypatch):
    with pytest.raises(ValueError, match="must start with"):
        uc.fetch("file:///etc/passwd")

    def blocked(*a, **k):
        raise net.BlockedAddress("gitea.lan is on a private network")
    monkeypatch.setattr(net, "connection", blocked)
    with pytest.raises(ValueError, match="private network"):
        uc.fetch("http://gitea.lan/api/v1/repos/x/y/tags")

    def unknown(*a, **k):
        raise OSError("Name or service not known")
    monkeypatch.setattr(net, "connection", unknown)
    with pytest.raises(ValueError, match="couldn't reach it"):
        uc.fetch("https://no-such-host.invalid/tags")


def test_core_notices_keep_only_safe_shapes(monkeypatch):
    m = PluginManager()
    m.manifests["p"] = {"id": "p", "enabled_by_default": True}
    api = PluginAPI(m, m.manifests["p"])

    @api.hook("notices")
    def give(audience):
        return [
            {"title": "Fine", "text": "ok", "level": "ok", "link": {"href": "https://example.org/x", "label": "More"}},
            {"title": "Bad link", "link": {"href": "javascript:alert(1)"}},
            {"title": "Odd level", "level": "<script>"},
            {"text": "no title"}, "not a dict", {"title": "   "},
        ]
    monkeypatch.setattr(m, "is_enabled", lambda pid: True)
    out = m.notices("admin")
    assert [n["title"] for n in out] == ["Fine", "Bad link", "Odd level"]
    assert out[0]["link"]["href"] == "https://example.org/x" and "link" not in out[1]
    assert out[2]["level"] == "info"
    monkeypatch.setattr(m, "is_enabled", lambda pid: False)
    assert m.notices("admin") == []           # a plugin that's off says nothing


def test_notice_actions_are_for_admins_and_own_routes(monkeypatch):
    m = PluginManager()
    m.manifests["p"] = {"id": "p", "enabled_by_default": True}
    api = PluginAPI(m, m.manifests["p"])

    @api.hook("notices")
    def give(audience):
        return [
            {"title": "Mine", "action": {"label": "Check now", "post": "/api/plugins/p/check"}},
            {"title": "Someone else's", "action": {"label": "Go", "post": "/api/plugins/other/wipe"}},
            {"title": "Core", "action": {"label": "Go", "post": "/api/admin/users"}},
            {"title": "Climbing", "action": {"label": "Go", "post": "/api/plugins/p/../../admin/x"}},
            {"title": "Elsewhere", "action": {"label": "Go", "post": "https://example.org/api/plugins/p/x"}},
        ]
    monkeypatch.setattr(m, "is_enabled", lambda pid: True)
    out = m.notices("admin")
    assert out[0]["action"] == {"label": "Check now", "post": "/api/plugins/p/check"}
    assert all("action" not in n for n in out[1:])
    assert all("action" not in n for n in m.notices("user"))       # people get no buttons


def test_admin_notes_offer_check_now():
    newer = {"latest": "0.39.0", "checked_at": 1000}
    assert uc.notices(newer, ON, "admin", current="0.38.0")[0]["action"] == uc.CHECK_NOW
    assert uc.notices({"error": "Down", "checked_at": 1000}, ON, "admin", current="0.38.0")[0]["action"] == uc.CHECK_NOW
    assert uc.notices({"latest": "0.38.0", "checked_at": 1000}, ON, "admin", current="0.38.0", now=1100)[0]["action"] == uc.CHECK_NOW
    assert "action" not in uc.notices(None, ON, "admin")[0]                        # the first check is on its way
    assert "action" not in uc.notices(newer, ON, "user", current="0.38.0")[0]


def test_a_connection_dropped_mid_answer(monkeypatch):
    conn, _ = fake(monkeypatch)

    def dropped(*a, **k):
        raise http.client.RemoteDisconnected("closed")
    conn.request = dropped
    with pytest.raises(ValueError, match="couldn't reach it"):
        uc.fetch("https://api.example/tags")


def test_ago_in_days():
    assert [uc.ago(s) for s in (3600, 86400, 3 * 86400 + 5)] == ["1 hour ago", "1 day ago", "3 days ago"]


@pytest.fixture
def plugin(empty_db, monkeypatch):
    settings = {"source": "https://api.example/tags"}
    m, api = registered("update-check", uc, settings)
    monkeypatch.setattr(m, "is_enabled", lambda pid: True)
    return types.SimpleNamespace(m=m, api=api, settings=settings)


def test_check_now_keeps_the_answer(plugin, monkeypatch):
    fake(monkeypatch, body=json.dumps([{"name": "v99.0.0"}]).encode())
    assert endpoint(plugin.api, "/")() == {"current": __version__}               # not checked yet
    out = endpoint(plugin.api, "/check", "POST")()
    assert (out["current"], out["source"], out["latest"], out["error"]) == (__version__, "https://api.example/tags", "99.0.0", None)
    assert endpoint(plugin.api, "/")()["latest"] == "99.0.0"
    assert hook(plugin.m, "notices")("admin") == uc.notices(db.kv_get(uc.KEY), plugin.settings, "admin")


def test_a_failed_check_keeps_the_reason(plugin, monkeypatch):
    fake(monkeypatch, status=503)
    plugin.settings["source"] = "https://api.example/tags?" + "x" * 300
    state = endpoint(plugin.api, "/check", "POST")()
    assert state["latest"] is None and state["error"] == "the server answered 503"
    assert db.kv_get(uc.KEY)["error"] == "the server answered 503"
    assert hook(plugin.m, "notices")("user") == []


class Stop(Exception):
    pass


def one_round(monkeypatch, plugin):
    """Run the background loop once: its first wait, one look, and out at the next wait."""
    waits = []

    def sleep(s):
        waits.append(s)
        if len(waits) > 1:
            raise Stop
    monkeypatch.setattr(uc, "time", types.SimpleNamespace(sleep=sleep, time=lambda: 10**9))
    started = []
    monkeypatch.setattr(uc.threading, "Thread", lambda target, **kw: types.SimpleNamespace(start=lambda: started.append(target)))
    hook(plugin.m, "startup")()
    with pytest.raises(Stop):
        started[0]()
    return waits


def test_the_loop_checks_when_due(plugin, monkeypatch):
    fake(monkeypatch, body=json.dumps([{"name": "v1.2.3"}]).encode())
    assert one_round(monkeypatch, plugin) == [30, uc.TICK]
    assert db.kv_get(uc.KEY)["latest"] == "1.2.3" and db.kv_get(uc.KEY)["checked_at"] == 10**9
    db.kv_set(uc.KEY, {**db.kv_get(uc.KEY), "latest": "kept"})
    one_round(monkeypatch, plugin)                                   # checked a moment ago: not again
    assert db.kv_get(uc.KEY)["latest"] == "kept"


def test_the_loop_waits_while_off_and_survives_a_busy_database(plugin, monkeypatch, caplog):
    fake(monkeypatch, body=json.dumps([{"name": "v1.2.3"}]).encode())
    monkeypatch.setattr(plugin.m, "is_enabled", lambda pid: False)
    one_round(monkeypatch, plugin)
    assert db.kv_get(uc.KEY) is None
    monkeypatch.setattr(plugin.m, "is_enabled", lambda pid: True)

    def busy(key, default=None):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(uc.db, "kv_get", busy)
    one_round(monkeypatch, plugin)
    assert "New version check failed" in caplog.text
