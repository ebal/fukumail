"""Plugin manager.

A plugin is a folder with a plugin.yaml manifest and, optionally:
  plugin.py   - backend code: def register(api) receives a PluginAPI
  plugin.js   - frontend code: FukuMail.plugin('<id>', (app, settings) => { ... })
  plugin.css  - extra styles

Built-in plugins live in /app/plugins, your own in /data/plugins. Every plugin is
loaded at start-up; enabling or disabling one in the admin interface takes effect
immediately because every hook, route and MCP tool checks the switch when called.
See docs/plugins.md.
"""
import importlib.util
import json
import logging
import os
import re

import yaml
from fastapi import APIRouter, Depends, HTTPException

from . import db
from .config import config
from .timing import measure

log = logging.getLogger("fukumail.plugins")
NOTICE_LEVELS = ("info", "ok", "warn")
SAFE_LINK = re.compile(r"^(https?://[^\s<>\"']+|/[^/\s<>\"'][^\s<>\"']*)$")

BUILTIN_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "plugins")
USER_DIR = os.path.join(os.environ.get("FUKUMAIL_DATA", "/data"), "plugins")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
ASSET_TYPES = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png",
               ".json": "application/json", ".woff2": "font/woff2", ".webp": "image/webp"}


def asset_version(path):
    """A plugin file's version for its address: its modification time in milliseconds."""
    return str(os.stat(path).st_mtime_ns // 1_000_000)


class Storage:
    """Per-user key/value storage for a plugin (JSON values)."""

    def __init__(self, plugin_id, user_id):
        self.plugin_id, self.user_id = plugin_id, user_id

    def get(self, key, default=None):
        row = db.one("SELECT value FROM plugin_data WHERE plugin=? AND user_id=? AND key=?",
                     (self.plugin_id, self.user_id, key))
        return json.loads(row["value"]) if row else default

    def set(self, key, value):
        db.run("INSERT INTO plugin_data(plugin, user_id, key, value) VALUES(?,?,?,?) "
               "ON CONFLICT(plugin, user_id, key) DO UPDATE SET value=excluded.value",
               (self.plugin_id, self.user_id, key, json.dumps(value)))

    def delete(self, key):
        db.run("DELETE FROM plugin_data WHERE plugin=? AND user_id=? AND key=?",
               (self.plugin_id, self.user_id, key))


class PluginAPI:
    """What a plugin's register(api) function receives."""

    def __init__(self, manager, manifest):
        self._manager = manager
        self.id = manifest["id"]
        self.manifest = manifest
        self.router = APIRouter()
        self.log = logging.getLogger(f"fukumail.plugin.{self.id}")
        self.exports = {}

    @property
    def settings(self):
        return self._manager.settings(self.id)

    @property
    def enabled(self):
        return self._manager.is_enabled(self.id)

    def storage(self, user_id) -> Storage:
        return Storage(self.id, user_id)

    def export(self, **functions):
        """Offer functions to other plugins (see PluginManager.exported)."""
        self.exports.update(functions)

    def hook(self, name):
        def deco(fn):
            self._manager.hooks.setdefault(name, []).append((self.id, fn))
            return fn
        return deco

    def mcp_tool(self, name, description, input_schema=None, access="change"):
        """An agent tool. `access` is the token level it needs: "read" for a tool that only
        reads, "change" (the default, so a tool nobody marked never reaches a Read token)
        or "send" for one that makes mail go out."""
        if access not in ("read", "change", "send"):
            raise ValueError(f"mcp_tool {name}: access is read, change or send")

        def deco(fn):
            self._manager.mcp_tools[name] = {
                "plugin": self.id, "fn": fn, "description": description, "access": access,
                "inputSchema": input_schema or {"type": "object", "properties": {}},
            }
            return fn
        return deco


class PluginManager:
    def __init__(self):
        self.manifests = {}
        self.dirs = {}
        self.hooks = {}
        self.mcp_tools = {}
        self.apis = {}
        self.errors = {}

    def discover(self):
        for base, origin in ((BUILTIN_DIR, "builtin"), (USER_DIR, "user")):
            if not os.path.isdir(base):
                continue
            for name in sorted(os.listdir(base)):
                path = os.path.join(base, name)
                manifest_path = os.path.join(path, "plugin.yaml")
                if not os.path.isfile(manifest_path):
                    continue
                try:
                    with open(manifest_path, encoding="utf-8") as fh:
                        manifest = yaml.safe_load(fh) or {}
                except yaml.YAMLError as exc:
                    self.errors[name] = f"plugin.yaml: {exc}"
                    continue
                pid = manifest.get("id") or name
                if not ID_RE.match(pid):
                    self.errors[name] = f"invalid plugin id '{pid}'"
                    continue
                if pid in self.manifests and origin == "user":
                    self.errors[pid] = "a built-in plugin already uses this id"
                    continue
                manifest["id"] = pid
                manifest["origin"] = origin
                manifest.setdefault("settings", [])
                self.manifests[pid] = manifest
                self.dirs[pid] = path

    def load(self, app):
        for pid, manifest in self.manifests.items():
            api = PluginAPI(self, manifest)
            self.apis[pid] = api
            code = os.path.join(self.dirs[pid], manifest.get("backend") or "plugin.py")
            if os.path.isfile(code):
                try:
                    spec = importlib.util.spec_from_file_location(f"fukumail_plugin_{pid.replace('-', '_')}", code)
                    module = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(module)
                    if hasattr(module, "register"):
                        module.register(api)
                except Exception as exc:
                    log.exception("Plugin %s failed to load", pid)
                    self.errors[pid] = f"{type(exc).__name__}: {exc}"
                    continue
            if api.router.routes:
                app.include_router(api.router, prefix=f"/api/plugins/{pid}",
                                   dependencies=[Depends(self._guard(pid))], tags=[f"plugin:{pid}"])

    def _guard(self, pid):
        def guard():
            if not self.is_enabled(pid):
                raise HTTPException(404, f"Plugin {pid} is disabled")
        return guard

    def exported(self, pid):
        """The functions plugin `pid` offers with api.export(), or {} while it is off or failed."""
        api = self.apis.get(pid)
        return dict(api.exports) if api and self.is_enabled(pid) else {}

    # -- state --
    def is_enabled(self, pid):
        if pid not in self.manifests or pid in self.errors:
            return False
        return self.config_enabled(pid)

    def config_enabled(self, pid):
        """Switched on (in Admin, or by default), whether or not it loaded."""
        entry = config.get("plugins", {}).get(pid, {}) or {}
        if "enabled" in entry:
            return bool(entry["enabled"])
        return bool(self.manifests[pid].get("enabled_by_default", False))

    def settings(self, pid):
        manifest = self.manifests.get(pid, {})
        values = {s["key"]: s.get("default") for s in manifest.get("settings", [])}
        values.update((config.get("plugins", {}).get(pid, {}) or {}).get("settings", {}) or {})
        return values

    def enabled_ids(self):
        return [pid for pid in self.manifests if self.is_enabled(pid)]

    def describe(self, pid):
        m = self.manifests[pid]
        d = self.dirs[pid]
        return {
            "id": pid, "name": m.get("name", pid), "description": m.get("description", ""),
            "version": m.get("version", ""), "author": m.get("author", ""), "origin": m["origin"],
            "category": m.get("category", "general"), "enabled": self.is_enabled(pid),
            "error": self.errors.get(pid), "settings_schema": m.get("settings", []),
            "settings": self.settings(pid),
            "has_backend": os.path.isfile(os.path.join(d, m.get("backend") or "plugin.py")),
            "has_frontend": os.path.isfile(os.path.join(d, m.get("frontend", {}).get("script", "plugin.js"))),
        }

    def frontend_assets(self):
        out = []
        for pid in self.enabled_ids():
            m, d = self.manifests[pid], self.dirs[pid]
            fe = m.get("frontend", {}) or {}
            script, style = fe.get("script", "plugin.js"), fe.get("style", "plugin.css")
            secret = {s["key"] for s in m.get("settings", []) if s.get("secret")}
            public = {k: v for k, v in self.settings(pid).items() if k not in secret}
            out.append({
                "id": pid, "name": m.get("name", pid),
                "script": self._asset_url(pid, d, script),
                "style": self._asset_url(pid, d, style),
                "settings": public,
            })
        return out

    @staticmethod
    def _asset_url(pid, d, rel):
        """/plugins/<id>/<file>?v=<when the file last changed>, or None when there is no such
        file. The version lets browsers keep it for a year: a changed file has a new address."""
        path = os.path.join(d, rel)
        return f"/plugins/{pid}/{rel}?v={asset_version(path)}" if os.path.isfile(path) else None

    def asset_path(self, pid, rel):
        if pid not in self.dirs:
            return None
        base = os.path.realpath(self.dirs[pid])
        path = os.path.realpath(os.path.join(base, rel))
        if not path.startswith(base + os.sep) or os.path.splitext(path)[1] not in ASSET_TYPES:
            return None
        return path if os.path.isfile(path) else None

    # -- hooks --
    def call(self, name, *args, **kwargs):
        results = []
        for pid, fn in self.hooks.get(name, []):
            if not self.is_enabled(pid):
                continue
            try:
                with measure("plugins", pid, name):
                    results.append((pid, fn(*args, **kwargs)))
            except Exception:
                log.exception("Plugin %s hook %s failed", pid, name)
        return results

    def notices(self, audience):
        """Short notes plugins want shown (the `notices` hook): `audience` is "admin" (Admin →
        Welcome) or "user" (Settings → About). Each is {title, text, level, link, action};
        anything else is left out, and a link must be http(s) or a path in FukuMail. An action
        ({label, post}) is a button for admins only: it POSTs to one of the plugin's own routes
        (/api/plugins/<id>/...), and the page is drawn again with the answer."""
        out = []
        for pid, found in self.call("notices", audience):
            for n in found or []:
                if not isinstance(n, dict) or not isinstance(n.get("title"), str) or not n["title"].strip():
                    continue
                item = {"plugin": pid, "title": n["title"][:120], "text": str(n.get("text") or "")[:400],
                        "level": n.get("level") if n.get("level") in NOTICE_LEVELS else "info"}
                link = n.get("link")
                if isinstance(link, dict) and isinstance(link.get("href"), str) and SAFE_LINK.match(link["href"]):
                    item["link"] = {"href": link["href"][:500], "label": str(link.get("label") or "Open")[:60]}
                action = n.get("action")
                own = f"/api/plugins/{pid}/"
                if (audience == "admin" and isinstance(action, dict) and isinstance(action.get("post"), str)
                        and action["post"].startswith(own) and SAFE_LINK.match(action["post"]) and ".." not in action["post"]):
                    item["action"] = {"post": action["post"][:300], "label": str(action.get("label") or "Run")[:40]}
                out.append(item)
        return out[:10]


    def login_check(self, user_id, code):
        """A second sign-in step from plugins (the totp plugin): '' when the sign-in may go
        ahead, else the message to show (a code is needed, or that one was wrong). Unlike
        call(), a hook that fails stops the sign-in: a broken check must not let anyone in.
        So does a plugin marked `sign_in_step` that failed to load, for anyone it holds data
        for, and for everyone when its `require` setting is "required" (switching it off in
        Admin is the deliberate way to turn the step off)."""
        for pid in self.errors:
            if self.manifests.get(pid, {}).get("sign_in_step") and self.config_enabled(pid) and (
                    self.settings(pid).get("require") == "required" or db.one(
                    "SELECT 1 FROM plugin_data WHERE plugin=? AND user_id=? LIMIT 1", (pid, user_id))):
                log.error("Plugin %s failed to load; refusing sign-in for user %s", pid, user_id)
                raise HTTPException(503, "Two-step sign-in isn't working right now. Ask your administrator.")
        for pid, fn in self.hooks.get("login_check", []):
            if not self.is_enabled(pid):
                continue
            try:
                with measure("plugins", pid, "login_check"):
                    msg = fn(user_id, code)
            except HTTPException:
                raise
            except Exception:
                log.exception("Plugin %s hook login_check failed; refusing the sign-in", pid)
                raise HTTPException(503, "Two-step sign-in isn't working right now. Ask your administrator.") from None
            if msg:
                return str(msg)
        return ""

    def access_gate(self, user):
        """(plugin id, message) when a plugin needs the signed-in person to finish something
        before FukuMail opens (the totp plugin: set up two-step sign-in), else None. Until then
        a browser session reaches only that plugin's routes and the /step page. Like
        login_check, a hook that fails closes FukuMail rather than skipping the step."""
        for pid, fn in self.hooks.get("access_check", []):
            if not self.is_enabled(pid):
                continue
            try:
                with measure("plugins", pid, "access_check"):
                    msg = fn(user)
            except HTTPException:
                raise
            except Exception:
                log.exception("Plugin %s hook access_check failed; refusing access", pid)
                raise HTTPException(503, "Sign-in checks aren't working right now. Ask your administrator.") from None
            if msg:
                return pid, str(msg)
        return None

    def gate_script(self, pid):
        """The script and style a plugin shows on the /step page (`frontend.gate` in plugin.yaml)."""
        m, d = self.manifests.get(pid, {}), self.dirs.get(pid)
        fe = m.get("frontend", {}) or {}
        if not d or not fe.get("gate"):
            return None, None
        return self._asset_url(pid, d, fe["gate"]), self._asset_url(pid, d, fe.get("gate_style", "gate.css"))

    def pipe(self, name, value, *args, **kwargs):
        """Pass a value through every enabled plugin's hook in turn; a hook returns the
        new value (or None to leave it unchanged)."""
        for pid, fn in self.hooks.get(name, []):
            if not self.is_enabled(pid):
                continue
            try:
                with measure("plugins", pid, name):
                    out = fn(value, *args, **kwargs)
                if out is not None:
                    value = out
            except Exception:
                log.exception("Plugin %s hook %s failed", pid, name)
        return value

    def start(self):
        """Run every plugin's startup hook once (background workers check is_enabled)."""
        for pid, fn in self.hooks.get("startup", []):
            try:
                fn()
            except Exception:
                log.exception("Plugin %s startup failed", pid)


plugins = PluginManager()
