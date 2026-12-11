"""Configuration: built-in defaults <- config.yaml <- admin overrides (stored in SQLite).

config.yaml stays the file you edit by hand and keep in git. Anything changed from
the admin interface is saved as an override on top of it, so the file is never
rewritten and its comments survive. The admin interface can reset any section
back to what the file says.
"""
import copy
import logging
import os
import threading

import yaml

from . import db

CONFIG_PATH = os.environ.get("HALCYON_CONFIG", "/config/config.yaml")

DEFAULTS = {
    "app": {
        "name": "FukuMail",
        "base_url": "",
        "default_theme": "auto",
        "default_theme_light": "light",       # what "auto" shows in the day, unless people pick their own
        "default_theme_dark": "dark",
        "session_days": 30,
        "max_attachment_mb": 25,
        "poll_seconds": 60,
    },
    "mail": {
        "imap": {"enabled": True, "host": "", "port": 993, "security": "ssl"},
        "pop3": {"enabled": False, "host": "", "port": 995, "security": "ssl", "leave_on_server": True},
        "smtp": {"host": "", "port": 587, "security": "starttls", "auth": True},
        "tls_verify": True,
        "login_domain": "",
        "username_format": "email",
        "allow_custom_servers": False,
        # Servers typed at sign-in may not be on private networks unless this is on.
        "allow_custom_private": False,
        "save_sent": True,
        # Extra "From" addresses people may send as. The SMTP server still decides
        # what it accepts; allowed_domains limits the choice here (empty = any).
        "identities": {"enabled": True, "allowed_domains": []},
        # Extra SMTP servers people add in Settings → Accounts. FukuMail refuses servers on
        # private networks unless allow_private is on.
        "user_smtp": {"enabled": True, "allow_private": False},
    },
    "offline": {"enabled": True, "prefetch_messages": 50},
    # Live updates and the background header sync (see halcyon/mail/sync.py).
    "sync": {
        "push": True,               # IMAP IDLE on the inbox + live updates in the browser
        "active_seconds": 120,      # check every folder this often while someone has FukuMail open
        "background_minutes": 15,   # ...and this often otherwise; 0 = no background sync
        "batch": 500,               # headers fetched per round trip
    },
    "search": {"engine": "sqlite"},
    "api": {"enabled": True},
    "mcp": {"enabled": True, "allow_send": False},
    "admin": {"enabled": True},
    "plugins": {},
}

# Sections the admin interface may change.
EDITABLE_SECTIONS = ("app", "mail", "offline", "sync", "search", "api", "mcp", "plugins")


def deep_merge(base, patch):
    out = copy.deepcopy(base)
    for key, value in (patch or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


log = logging.getLogger("halcyon")

_ON = {"1", "true", "yes", "on"}
_OFF = {"0", "false", "no", "off"}


def admin_enabled_from_env():
    """ADMIN_ENABLED in the environment (.env): True, False, or None when it isn't set.
    It wins over config.yaml and the admin area's own changes, so the admin area can be
    switched off from outside it. A value it doesn't understand switches it off: a typo
    must not leave it open."""
    raw = os.environ.get("ADMIN_ENABLED")
    if raw is None or raw.strip() == "":
        return None
    value = raw.strip().lower()
    if value in _ON:
        return True
    if value not in _OFF:
        log.warning("ADMIN_ENABLED=%r is not true or false: the admin area is off", raw)
    return False


class Config:
    def __init__(self):
        self._lock = threading.Lock()
        self.file = {}
        self.overrides = {}
        self.data = copy.deepcopy(DEFAULTS)
        self.file_error = None

    def reload(self):
        with self._lock:
            self.file_error = None
            try:
                with open(CONFIG_PATH, encoding="utf-8") as fh:
                    self.file = yaml.safe_load(fh) or {}
            except FileNotFoundError:
                self.file = {}
                self.file_error = f"{CONFIG_PATH} not found, using defaults"
            except yaml.YAMLError as exc:
                self.file = {}
                self.file_error = f"{CONFIG_PATH} is not valid YAML: {exc}"
            self.overrides = db.kv_get("config_overrides", {}) or {}
            self.data = deep_merge(deep_merge(DEFAULTS, self.file), self.overrides)
            admin_on = admin_enabled_from_env()
            if admin_on is not None:
                self.data["admin"] = {**(self.data.get("admin") or {}), "enabled": admin_on}

    def get(self, dotted, default=None):
        node = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def patch(self, patch):
        unknown = [k for k in patch if k not in EDITABLE_SECTIONS]
        if unknown:
            raise ValueError(f"Not editable: {', '.join(unknown)}")
        db.kv_set("config_overrides", deep_merge(self.overrides, patch))
        self.reload()

    def reset(self, section=None):
        overrides = dict(self.overrides)
        if section:
            overrides.pop(section, None)
        else:
            overrides = {}
        db.kv_set("config_overrides", overrides)
        self.reload()


config = Config()
