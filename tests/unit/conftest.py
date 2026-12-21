"""Shared helpers. Tests run inside the FukuMail image (see scripts/test.sh), where
the app lives in /app; locally, set PYTHONPATH=app."""
import importlib.util
import os
import pathlib
import sys

import pytest

ROOT = pathlib.Path(os.environ.get("FUKUMAIL_APP", pathlib.Path(__file__).resolve().parents[2] / "app"))
sys.path.insert(0, str(ROOT))


def load_plugin(plugin_id):
    """Import app/plugins/<id>/plugin.py as a module (plugin folders have dashes)."""
    path = ROOT / "plugins" / plugin_id / "plugin.py"
    spec = importlib.util.spec_from_file_location(f"plugin_{plugin_id.replace('-', '_')}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def asgi(app, method, path, query=b"", headers=(), json=None, scheme="http", body=b""):
    """(status, headers, body) of one request to an ASGI app: routes are called the way a
    browser calls them, without httpx and without importing fukumail.main."""
    import asyncio
    import json as jsonlib
    json_type = [(b"content-type", b"application/json")] if json is not None else []
    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": query,
             "headers": [(b"host", b"test"), *headers, *json_type], "client": ("203.0.113.9", 4000),
             "server": ("test", 80), "scheme": scheme, "root_path": "", "http_version": "1.1"}
    out = {"body": b""}
    data = body if json is None else jsonlib.dumps(json).encode()

    sent = []

    async def receive():
        # The request once; then (a streaming response listens for this) the client stays
        # until the answer is complete, and leaves.
        if not sent:
            sent.append(True)
            return {"type": "http.request", "body": data, "more_body": False}
        while not out.get("done"):
            await asyncio.sleep(0.001)
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            out["status"] = message["status"]
            out["headers"] = {k.decode().lower(): v.decode() for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            out["body"] += message.get("body", b"")
            out["done"] = not message.get("more_body", False)
    asyncio.run(app(scope, receive, send))
    return out["status"], out["headers"], out["body"]


def close_every_connection(monkeypatch):
    """Record the SQLite connections opened from now on, in any thread (FastAPI runs sync
    routes in worker threads, each with its own connection), and return a function that
    closes them."""
    import sqlite3
    opened, connect = [], sqlite3.connect

    def recording(*args, **kwargs):
        opened.append(connect(*args, **{**kwargs, "check_same_thread": False}))   # so close() may close it
        return opened[-1]
    monkeypatch.setattr(sqlite3, "connect", recording)

    def close():
        for c in opened:
            c.close()
    return close


@pytest.fixture
def empty_db(tmp_path, monkeypatch):
    """A new database with every migration, in this test's folder; closed afterwards."""
    from fukumail import db
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    yield db
    db._local.conn.close()
    db._local.conn = None


def registered(plugin_id, module, settings=None):
    """(manager, api) once `module.register` has run, with these plugin settings (the same
    dict, so a test may change it afterwards)."""
    from fukumail.plugins import PluginAPI, PluginManager
    settings = {} if settings is None else settings
    manager = PluginManager()
    manager.manifests[plugin_id] = {"id": plugin_id}
    manager.settings = lambda pid: settings
    api = PluginAPI(manager, manager.manifests[plugin_id])
    module.register(api)
    return manager, api


def hook(manager, name):
    """The one function registered for a hook."""
    (fn,) = [fn for _, fn in manager.hooks.get(name, [])]
    return fn


def endpoint(api, path, method="GET"):
    """The function behind one of a plugin's routes."""
    return next(r.endpoint for r in api.router.routes if r.path == path and method in r.methods)
