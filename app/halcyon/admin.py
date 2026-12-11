"""Admin interface API: settings, plugins, connection tests, users."""
import os
import time
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from . import __version__, db, themes
from .config import CONFIG_PATH, config
from .mail import imap as imapmod
from .mail import smtp as smtpmod
from .mail.imap import MailError
from .plugins import plugins
from .security import (ADMIN_COOKIE, check_admin_code, check_admin_password, client_ip, create_session, current_admin,
                       drop_session, login_limiter, set_cookie)

router = APIRouter(prefix="/api/admin")


class Password(BaseModel):
    password: str
    code: str = ""      # from an authenticator app, when ADMIN_TOTP_SECRET is set


@router.post("/login")
def admin_login(body: Password, request: Request, response: Response):
    if not config.get("admin.enabled", True):
        raise HTTPException(404, "Admin interface is disabled")
    if not os.environ.get("ADMIN_PASSWORD"):
        raise HTTPException(503, "Set ADMIN_PASSWORD in .env and restart to use the admin interface")
    key = "admin:" + client_ip(request)
    login_limiter.check(key)
    if not check_admin_password(body.password):
        login_limiter.fail(key)
        raise HTTPException(401, "Wrong admin password")
    # 428: the password is right, and a code from the authenticator app is needed too.
    ok = check_admin_code(body.code)
    if ok is False:
        if body.code:
            login_limiter.fail(key)
            raise HTTPException(428, "That code isn't right. Use the newest one from your authenticator app.")
        raise HTTPException(428, "Enter the 6-digit code from your authenticator app.")
    login_limiter.ok(key)
    token = create_session(0, "admin", 1, request.headers.get("user-agent", ""))
    set_cookie(response, request, ADMIN_COOKIE, token, 1)
    return {"ok": True}


@router.post("/logout")
def admin_logout(request: Request, response: Response):
    drop_session(request.cookies.get(ADMIN_COOKIE))
    response.delete_cookie(ADMIN_COOKIE, path="/")
    return {"ok": True}


@router.get("/overview", dependencies=[Depends(current_admin)])
def overview(request: Request):
    db_size = os.path.getsize(db.DB_PATH) if os.path.exists(db.DB_PATH) else 0
    configured = bool(config.get("mail.imap.host"))
    return {
        "version": __version__,
        "config_path": CONFIG_PATH,
        "config_error": config.file_error,
        "users": db.one("SELECT COUNT(*) AS n FROM users")["n"],
        "accounts": db.one("SELECT COUNT(*) AS n FROM accounts")["n"],
        "cached_messages": db.one("SELECT COUNT(*) AS n FROM messages")["n"],
        "api_tokens": db.one("SELECT COUNT(*) AS n FROM api_tokens")["n"],
        "db_bytes": db_size,
        "plugins_enabled": len(plugins.enabled_ids()),
        "plugins_total": len(plugins.manifests),
        "checklist": [
            {"id": "server", "label": "Mail server configured", "done": configured},
            {"id": "smtp", "label": "Outgoing (SMTP) server configured", "done": bool(config.get("mail.smtp.host"))},
            {"id": "tls", "label": "Certificate verification on", "done": bool(config.get("mail.tls_verify"))},
            _https_item(request),
            {"id": "user", "label": "Someone has signed in", "done": db.one("SELECT 1 FROM users LIMIT 1") is not None},
            *_two_step_item(),
        ],
    }


def _https_item(request):
    """Offline mode and app install need the browser on https://. Behind a reverse proxy
    FukuMail itself speaks plain HTTP: the proxy's X-Forwarded-Proto (trusted for the
    addresses in FORWARDED_ALLOW_IPS) tells it this page came over HTTPS, the same check
    that marks cookies Secure. A Public URL with https:// counts too, for an admin who
    opens this page on the LAN."""
    done = request.url.scheme == "https" or str(config.get("app.base_url") or "").startswith("https://")
    item = {"id": "https", "label": "Served over HTTPS (offline mode and app install need it)", "done": done}
    if not done:
        item["hint"] = ("Open FukuMail at an https:// address, through a reverse proxy such as Caddy or Traefik. "
                        "If you already do, add the proxy's address to FORWARDED_ALLOW_IPS in .env and restart.")
    return item


def _two_step_item():
    """A decision to make once: two-step sign-in required, optional or not now. Any choice is
    stored as plugins.totp.enabled, so the step is done once it is set either way."""
    if "totp" not in plugins.manifests:
        return []
    chosen = ((config.get("plugins", {}) or {}).get("totp", {}) or {}).get("enabled")
    if chosen is None:
        return [{"id": "totp", "label": "Decide on two-step sign-in (a code from an app after the password)", "done": False,
                 "choices": [["required", "Required for everyone"], ["optional", "Optional"], ["off", "Not now"]]}]
    mode = plugins.settings("totp").get("require") if chosen else "off"
    label = {"required": "Two-step sign-in: required for everyone", "optional": "Two-step sign-in: optional"}.get(mode, "Two-step sign-in: off")
    return [{"id": "totp", "label": label, "done": True}]


@router.get("/config", dependencies=[Depends(current_admin)])
def get_config():
    return {"effective": config.data, "file": config.file, "overrides": config.overrides,
            "config_path": CONFIG_PATH, "config_error": config.file_error}


@router.put("/config", dependencies=[Depends(current_admin)])
def patch_config(patch: dict):
    try:
        config.patch(patch)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "effective": config.data}


@router.delete("/config/overrides", dependencies=[Depends(current_admin)])
def reset_config(section: Optional[str] = None):
    config.reset(section)
    return {"ok": True, "effective": config.data}


@router.post("/config/reload", dependencies=[Depends(current_admin)])
def reload_config():
    config.reload()
    return {"ok": True, "config_error": config.file_error}


class Probe(BaseModel):
    kind: str
    host: str
    port: int
    security: str = "ssl"


@router.post("/test", dependencies=[Depends(current_admin)])
def test_connection(body: Probe):
    server = {"host": body.host, "port": body.port, "security": body.security}
    verify = bool(config.get("mail.tls_verify", True))
    fn = {"imap": imapmod.probe, "smtp": smtpmod.probe}.get(body.kind)
    if not fn:
        raise HTTPException(400, "kind must be imap or smtp")
    try:
        return fn(server, verify)
    except MailError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.get("/plugins", dependencies=[Depends(current_admin)])
def list_plugins():
    return {"plugins": [plugins.describe(pid) for pid in plugins.manifests], "errors": plugins.errors}


class PluginUpdate(BaseModel):
    enabled: Optional[bool] = None
    settings: Optional[dict] = None


@router.put("/plugins/{pid}", dependencies=[Depends(current_admin)])
def update_plugin(pid: str, body: PluginUpdate):
    if pid not in plugins.manifests:
        raise HTTPException(404, "Unknown plugin")
    entry = {}
    if body.enabled is not None:
        entry["enabled"] = body.enabled
    if body.settings is not None:
        known = {s["key"] for s in plugins.manifests[pid].get("settings", [])}
        entry["settings"] = {k: v for k, v in body.settings.items() if k in known}
    config.patch({"plugins": {pid: entry}})
    return plugins.describe(pid)


@router.get("/users", dependencies=[Depends(current_admin)])
def users():
    rows = db.q("""SELECT u.id, u.email, u.created_at, u.last_login,
                          (SELECT COUNT(*) FROM api_tokens t WHERE t.user_id=u.id) AS tokens,
                          (SELECT GROUP_CONCAT(protocol) FROM accounts a WHERE a.user_id=u.id) AS protocols
                   FROM users u ORDER BY u.last_login DESC""")
    out = [dict(r) for r in rows]
    for u in out:
        # What plugins let the admin do for this person (reset two-step sign-in).
        u["actions"] = [{**a, "plugin": pid} for pid, acts in plugins.call("admin_user_actions", u["id"]) for a in acts or []]
    return {"users": out}


class UserAction(BaseModel):
    plugin: str
    action: str


@router.post("/users/{user_id}/action", dependencies=[Depends(current_admin)])
def user_action(user_id: int, body: UserAction):
    """Runs one of the actions a plugin offers for a person (admin_user_action hook)."""
    if not db.one("SELECT 1 FROM users WHERE id=?", (user_id,)):
        raise HTTPException(404, "No such user")
    for pid, fn in plugins.hooks.get("admin_user_action", []):
        if pid == body.plugin and plugins.is_enabled(pid):
            out = fn(user_id, body.action)
            if out is None:
                break
            return out
    raise HTTPException(400, "That action isn't available")


@router.delete("/users/{user_id}", dependencies=[Depends(current_admin)])
def delete_user(user_id: int):
    """Removes the stored credentials, sessions, tokens, tags and cache. Mail on the server is untouched."""
    ids = [r["id"] for r in db.q("SELECT id FROM accounts WHERE user_id=?", (user_id,))]
    for aid in ids:
        db.run("DELETE FROM messages WHERE account_id=?", (aid,))
        if db.one("SELECT 1 FROM sqlite_master WHERE name='local_messages'"):    # POP3 mail, before 0.31
            db.run("DELETE FROM local_messages WHERE account_id=?", (aid,))
        db.run("DELETE FROM folder_state WHERE account_id=?", (aid,))
        imapmod.pool.drop(aid)
    db.run("DELETE FROM sessions WHERE user_id=? AND kind='user'", (user_id,))
    db.run("DELETE FROM message_tags WHERE user_id=?", (user_id,))
    db.run("DELETE FROM plugin_data WHERE user_id=?", (user_id,))
    db.run("DELETE FROM users WHERE id=?", (user_id,))
    return {"ok": True}


@router.get("/themes", dependencies=[Depends(current_admin)])
def admin_themes():
    return {"themes": themes.list_themes(), "user_dir": themes.USER_THEMES}


@router.get("/session")
def session_state(request: Request):
    try:
        current_admin(request)
        return {"admin": True, "time": int(time.time())}
    except HTTPException:
        return {"admin": False}
