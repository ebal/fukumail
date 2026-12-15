"""REST API used by the web UI. Also usable by scripts with an API token:
    Authorization: Bearer fukumail_...
Interactive docs: /api/docs
"""
import asyncio
import json
import logging
import re
import time
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import __version__, db, service, themes, tokens
from .config import config
from .mail import accounts
from .mail import imap as imapmod
from .mail import smtp as smtpmod
from .mail import sync
from .mail.imap import MailError
from .plugins import plugins
from .security import (SESSION_COOKIE, User, browser_user, client_ip, create_session, current_user, drop_session,
                       login_check, login_failed, login_ok, set_cookie)

router = APIRouter(prefix="/api")
log = logging.getLogger("fukumail.api")


# --- sign in --------------------------------------------------------------------

class Server(BaseModel):
    host: str = ""
    port: int = 0
    security: str = "ssl"


class LoginBody(BaseModel):
    email: str
    password: str
    protocol: Optional[str] = None
    incoming: Optional[Server] = None
    smtp: Optional[Server] = None
    # Set when sending (SMTP) uses a different password; left out, the stored choice stays.
    smtp_password: Optional[str] = None
    # The second step (an authenticator code or a recovery code), when a plugin asks for one.
    code: str = ""


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response):
    ip = client_ip(request)
    email, username = accounts.normalise_login(body.email)
    if not email or not body.password:
        raise HTTPException(400, "Enter your email address and password")
    login_check(ip, email)
    if body.protocol and body.protocol != "imap":
        raise HTTPException(400, accounts.NO_POP3)
    protocol = "imap"
    incoming, smtp_cfg = {}, {}
    if config.get("mail.allow_custom_servers") and body.incoming and body.incoming.host:
        for typed in (body.incoming, body.smtp):
            if typed and typed.host and typed.security.strip().lower() not in imapmod.SECURITY:
                raise HTTPException(400, "Security must be SSL/TLS, STARTTLS or none")
        incoming = body.incoming.model_dump()
        smtp_cfg = body.smtp.model_dump() if body.smtp and body.smtp.host else {}
        # FukuMail knows people by address: a server the visitor chose must not sign them in
        # as someone who reads mail elsewhere (it would accept any password).
        if accounts.signs_in_elsewhere(email, protocol, incoming):
            login_failed(ip, email)
            raise HTTPException(401, "This address already uses FukuMail with a different mail server. "
                                     "Sign in with that server, or ask your administrator.")
    # "_custom": connections to a server the visitor typed get the private-address check.
    server = {**incoming, "_custom": True} if incoming else dict(config.get(f"mail.{protocol}", {}))
    verify = bool(config.get("mail.tls_verify", True))
    try:
        imapmod.connect(server, username, body.password, verify).logout()
    except MailError as exc:
        login_failed(ip, email)
        raise HTTPException(401, str(exc)) from exc
    if body.smtp_password:
        out = {**smtp_cfg, "_custom": True} if smtp_cfg else dict(config.get("mail.smtp", {}))
        if out.get("host") and out.get("auth", True):
            try:
                smtpmod.check(out, out.get("username") or username, body.smtp_password, verify, extra=False)
            except MailError as exc:
                login_failed(ip, email)
                raise HTTPException(401, f"Reading mail works, but sending doesn't: {exc}") from exc
    existing = db.one("SELECT id FROM users WHERE email=?", (email,))
    # The administrator's server just accepted this address, but its FukuMail user was made
    # through a server someone typed (which may take any password): start afresh, so nothing
    # that user set up (API tokens, sending servers, a second step) carries over. Checked
    # before the second step, which that user may have turned on too.
    if existing and not incoming and accounts.typed_elsewhere(email, protocol):
        log.warning("%s signed in through the configured server; removing the FukuMail user made "
                    "for it through a server typed at sign-in", email)
        service.remove_user(existing["id"])
        existing = None
    # 428: the password is right, and a second step is needed (or that code was wrong). The
    # step belongs to the mailbox: a new address for it is asked too.
    need = service.second_step(existing["id"] if existing else None, protocol, incoming, username, body.code)
    if need:
        if body.code:
            login_failed(ip, email)
        raise HTTPException(428, need)
    login_ok(ip, email)

    now = int(time.time())
    # A different password than the one stored: the old one may have leaked, so whoever
    # signed in with it is signed out.
    if existing and service.mail_password_changed(existing["id"], email, body.password):
        service.end_sessions(existing["id"])
    db.run("INSERT INTO users(email, created_at, last_login) VALUES(?,?,?) "
           "ON CONFLICT(email) DO UPDATE SET last_login=excluded.last_login", (email, now, now))
    user_id = db.one("SELECT id FROM users WHERE email=?", (email,))["id"]
    accounts.save(user_id, email, username, protocol, body.password, incoming, smtp_cfg, body.smtp_password or None)
    imapmod.pool.drop(db.one("SELECT id FROM accounts WHERE user_id=? AND email=?", (user_id, email))["id"])
    days = config.get("app.session_days", 30)
    token = create_session(user_id, "user", days, request.headers.get("user-agent", ""))
    set_cookie(response, request, SESSION_COOKIE, token, days)
    return {"ok": True}


@router.post("/logout")
def logout(request: Request, response: Response):
    drop_session(request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")
    # Attachments are kept in the browser's HTTP cache for a day; drop them with the session.
    # ("cache" only: "storage" would also delete unsent drafts and the outbox.)
    response.headers["Clear-Site-Data"] = '"cache"'
    return {"ok": True}


@router.get("/public-config")
def public_config():
    """What the sign-in page needs before anyone is signed in."""
    return {
        "name": config.get("app.name"),
        "version": __version__,
        "default_theme": config.get("app.default_theme"),
        "login_domain": config.get("mail.login_domain"),
        "allow_custom_servers": bool(config.get("mail.allow_custom_servers")),
        "configured": bool(config.get("mail.imap.host")),
    }


# --- me -------------------------------------------------------------------------

@router.get("/me")
def me(user: User = Depends(current_user)):
    return {
        "user": {"id": user.id, "email": user.email, "display_name": user.prefs.get("display_name") or ""},
        "prefs": user.prefs,
        "accounts": [a.public() for a in accounts.for_user(user.id)],
        "app": {
            "name": config.get("app.name"), "version": __version__,
            "default_theme": config.get("app.default_theme"),
            "default_theme_light": config.get("app.default_theme_light") or "light",
            "default_theme_dark": config.get("app.default_theme_dark") or "dark",
            "poll_seconds": config.get("app.poll_seconds", 60),
            "push": bool(config.get("sync.push", True)),
            "max_attachment_mb": config.get("app.max_attachment_mb", 25),
            "offline": config.get("offline"),
            "api_enabled": bool(config.get("api.enabled")),
            "api_tokens": tokens.allowed_most(),       # None (off), "counts" or "send"
            "mcp_enabled": bool(config.get("mcp.enabled")),
            "base_url": config.get("app.base_url") or "",
            "identities": config.get("mail.identities") or {"enabled": True, "allowed_domains": []},
            "user_smtp": bool(config.get("mail.user_smtp.enabled", True)),
        },
        "plugins": plugins.frontend_assets(),
        "notices": plugins.notices("user"),
        "themes": themes.list_themes(),
    }


# --- passwords and sending servers (Settings → Accounts) --------------------------

class PasswordBody(BaseModel):
    password: str


class OwnSmtpBody(BaseModel):
    username: str = ""
    same_password: bool = True
    password: str = ""


class SmtpBody(BaseModel):
    label: str = ""
    host: str
    port: int = 0
    security: str = "starttls"
    auth: bool = True
    username: str = ""
    same_password: bool = False
    password: str = ""
    # The mail password, needed to share it with a new server (same_password) or one whose
    # address changed. Only a signed-in browser may add or change sending servers.
    current_password: str = ""
    default: bool = False


class DefaultSmtpBody(BaseModel):
    id: int = 0


@router.get("/unread")
def get_unread(folder: List[str] = Query(default=[]), account: Optional[str] = None, user: User = Depends(current_user)):
    """Unread counts: `?folder=INBOX&folder=Work` (one per folder, at most 20; none = the Inbox),
    `account=` id or address (default the first). The one route Counts only tokens reach."""
    if user.access == "counts":
        tokens.counts_limit.check(user.id)
    return service.unread_counts(user, account, folder)


@router.get("/accounts/{account_id}/quota")
def get_quota(account_id: int, user: User = Depends(current_user)):
    """How full the mailbox is, when the mail server says (IMAP QUOTA). Asked at most every 10 minutes."""
    return service.quota(user, account_id)


@router.get("/accounts/{account_id}/sending")
def get_sending(account_id: int, user: User = Depends(current_user)):
    """The account's mail server and sending servers. Never returns a password."""
    return service.sending(user, account_id)


@router.put("/accounts/{account_id}/password")
def put_password(account_id: int, body: PasswordBody, request: Request, user: User = Depends(browser_user)):
    """Store a new mail password, after the mail server accepted it. Signs out every other
    session (`sessions_ended`)."""
    return service.change_password(user, account_id, body.password, request.cookies.get(SESSION_COOKIE))


@router.get("/me/sessions")
def my_sessions(request: Request, user: User = Depends(current_user)):
    """Where you're signed in: browser sessions, newest first (`current` is this one)."""
    return {"sessions": service.sessions(user, request.cookies.get(SESSION_COOKIE))}


@router.post("/me/sessions/sign-out-others")
def sign_out_others(request: Request, user: User = Depends(browser_user)):
    """Sign out everywhere else. Returns how many sessions `ended`. API tokens stay."""
    return service.sign_out_others(user, request.cookies.get(SESSION_COOKIE))


@router.put("/accounts/{account_id}/smtp/0")
def put_own_smtp(account_id: int, body: OwnSmtpBody, user: User = Depends(browser_user)):
    """The account's own SMTP server: same password as for reading mail, or its own."""
    return service.set_own_smtp(user, account_id, body.model_dump())


@router.post("/accounts/{account_id}/smtp")
def post_smtp(account_id: int, body: SmtpBody, user: User = Depends(browser_user)):
    """Add a sending server. FukuMail signs in to it once before saving. Signing in needs SSL/TLS
    or STARTTLS, and `same_password` needs `current_password`. Not with an API token."""
    return service.add_smtp(user, account_id, body.model_dump())


@router.put("/accounts/{account_id}/smtp/{server_id}")
def put_smtp(account_id: int, server_id: int, body: SmtpBody, user: User = Depends(browser_user)):
    """Change a sending server. A blank password keeps the stored one."""
    return service.update_smtp(user, account_id, server_id, body.model_dump())


@router.delete("/accounts/{account_id}/smtp/{server_id}")
def delete_smtp(account_id: int, server_id: int, user: User = Depends(browser_user)):
    return service.delete_smtp(user, account_id, server_id)


@router.put("/accounts/{account_id}/smtp-default")
def put_smtp_default(account_id: int, body: DefaultSmtpBody, user: User = Depends(browser_user)):
    """Which sending server new mail uses (0 = the account's own)."""
    return service.default_smtp(user, account_id, body.id)


# What the browser may store per person. Keep in step with docs/architecture.md.
PREF_KEYS = {"theme", "font_scale", "density", "view_mode", "display_name", "signature", "reading_font",
             "mark_read", "prefetch", "plugin_prefs",
             "folder_actions",      # {account_id: {archive, junk, trash, delete, junk_keywords}}
             "confirm_delete",      # ask before deleting for good
             "identities",          # [{id, name, email, reply_to, signature, default}]
             "signatures",          # [{id, name, text}]
             "row_actions",         # quick actions on list rows (hover)
             "after_action",        # "next" | "previous" | "list"
             "theme_light", "theme_dark",  # what the light/dark toggle switches between
             "nav_rail",            # true: the sidebar is collapsed to icons (wide screens)
             "time_format",         # "auto" | "24" | "12": how times are shown everywhere
             "compose_format",      # "html" (formatted, the default) | "text": how new messages start
             "nav_collapsed",       # ["<account>:<folder>", "acc:<id>", "tags", "apps", "sec:<id>"] folded in the sidebar
             "folders_hidden",      # ["<account>:<folder>"] left out of the sidebar
             "reading_pane",        # "right" (the default) | "bottom" | "off": where an open message shows
             }


@router.put("/me/prefs")
def update_prefs(body: dict, user: User = Depends(browser_user)):
    prefs = dict(user.prefs)
    for key, value in body.items():
        if key in PREF_KEYS:
            service.check_pref(key, value)
            prefs[key] = value
    blob = json.dumps(prefs)
    if len(blob) > 64_000:
        raise HTTPException(413, "Preferences too large")
    db.run("UPDATE users SET prefs=? WHERE id=?", (blob, user.id))
    return {"ok": True, "prefs": prefs}


# --- folders & messages ---------------------------------------------------------

@router.get("/folders")
def get_folders(user: User = Depends(current_user)):
    return {"accounts": service.folders(user)}


class FolderBody(BaseModel):
    account: int
    name: str
    parent: Optional[str] = None     # create inside this folder id


@router.post("/folders")
def create_folder(body: FolderBody, user: User = Depends(current_user)):
    """Create a folder (inside `parent` when given). Returns its id as `folder`."""
    return service.create_folder(user, body.account, body.name, body.parent)


class RenameFolderBody(BaseModel):
    account: int
    folder: str
    name: str


@router.post("/folders/rename")
def rename_folder(body: RenameFolderBody, user: User = Depends(current_user)):
    """Rename a folder in place; subfolders follow. Returns the new id as `folder`."""
    return service.rename_folder(user, body.account, body.folder, body.name)


class FolderRef(BaseModel):
    account: int
    folder: str


@router.post("/folders/delete")
def delete_folder(body: FolderRef, user: User = Depends(current_user)):
    """Delete a folder. Its messages are moved to Trash first (`moved`)."""
    return service.delete_folder(user, body.account, body.folder)


class EmptyBody(BaseModel):
    account: int
    folder: str


@router.post("/folders/empty")
def empty_folder(body: EmptyBody, user: User = Depends(current_user)):
    """Delete every message in the Trash or Junk folder for good. Returns `deleted`."""
    return service.empty_folder(user, body.account, body.folder)


# --- live updates & sync ---------------------------------------------------------

@router.get("/events")
async def events(request: Request, user: User = Depends(current_user)):
    """Server-sent events for the signed-in user. `event: mail` with
    `{account, folder, new, gone, changed}` when a folder changed on the server
    (new mail arrives within a second or two through IMAP IDLE). A comment line is
    sent every 25 s so proxies keep the connection open."""
    if not config.get("sync.push", True):
        raise HTTPException(404, "Live updates are turned off")
    sub = sync.bus.subscribe(user.id)

    async def stream():
        try:
            yield "retry: 5000\nevent: hello\ndata: {}\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(sub.queue.get(), 25)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        break
                    yield ": ping\n\n"
                    continue
                if event.get("type") == "bye":
                    break
                yield f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
        finally:
            sync.bus.unsubscribe(sub)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.get("/sync/status")
def sync_status(user: User = Depends(current_user)):
    """How complete the local header cache is per folder, and whether IDLE is on."""
    return sync.status(user)


@router.post("/sync/run")
def sync_run(user: User = Depends(current_user)):
    """Sync every folder of the user's accounts now (in the background)."""
    for acc in accounts.for_user(user.id):
        sync.manager.last_sync.pop(acc.id, None)
    sync.manager.wake.set()
    return {"ok": True}


@router.get("/messages")
def list_messages(folder: str = "INBOX", account: Optional[int] = None, offset: int = 0, limit: int = 50,
                  q: str = "", deep: int = 0, user: User = Depends(current_user)):
    if account is None and not folder.startswith("__"):
        accs = accounts.for_user(user.id)
        if not accs:
            raise HTTPException(404, "No mail account")
        account = accs[0].id
    return service.list_messages(user, account, folder, offset, limit, q, deep=bool(deep))


@router.get("/message")
def get_message(account: int, folder: str, uid: int, user: User = Depends(current_user)):
    return service.get_message(user, account, folder, uid)


@router.get("/message/body")
def message_body(account: int, folder: str, uid: int, images: int = 0, user: User = Depends(current_user)):
    html, csp = service.message_body_html(user, account, folder, uid, bool(images))
    return Response(html, media_type="text/html; charset=utf-8", headers={
        "Content-Security-Policy": csp, "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer", "Cache-Control": "private, no-cache",
    })


@router.get("/message/compose")
def message_for_compose(account: int, folder: str, uid: int, user: User = Depends(current_user)):
    """The message's HTML, cleaned to quote in a reply or forward, or to edit a draft again."""
    return service.message_for_compose(user, account, folder, uid)


@router.get("/message/source")
def message_source(account: int, folder: str, uid: int, user: User = Depends(current_user)):
    raw = service.raw_source(user, account, folder, uid)
    return Response(raw, media_type="text/plain; charset=utf-8",
                    headers={"Content-Disposition": f'inline; filename="message-{uid}.eml"'})


SAFE_INLINE = {"image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf", "text/plain"}


@router.get("/attachment")
def get_attachment(account: int, folder: str, uid: int, part: int, inline: int = 0,
                   user: User = Depends(current_user)):
    found = service.attachment(user, account, folder, uid, part)
    ctype = found["content_type"]
    name = re.sub(r'[\r\n"\\]', "_", found["filename"])
    show_inline = inline and ctype in SAFE_INLINE
    from urllib.parse import quote as urlquote
    disposition = ("inline" if show_inline else "attachment") + f"; filename*=UTF-8''{urlquote(name)}"
    media = ctype if show_inline or ctype.startswith("image/") else "application/octet-stream"
    return Response(found["data"], media_type=media,
                    headers={"Content-Disposition": disposition, "X-Content-Type-Options": "nosniff",
                             "Content-Security-Policy": "default-src 'none'; img-src 'self' data:; sandbox",
                             "Cache-Control": "private, max-age=86400"})


class Selection(BaseModel):
    account: int
    folder: str
    uids: List[int] = Field(min_length=1, max_length=5000)


class FlagBody(Selection):
    add: List[str] = []
    remove: List[str] = []


class MoveBody(Selection):
    dest: str


class TagBody(Selection):
    add: List[str] = []
    remove: List[str] = []


@router.post("/messages/flags")
def flags(body: FlagBody, user: User = Depends(current_user)):
    return service.set_flags(user, body.account, body.folder, body.uids, body.add, body.remove)


@router.post("/messages/move")
def move(body: MoveBody, user: User = Depends(current_user)):
    return service.move(user, body.account, body.folder, body.uids, body.dest)


class DeleteBody(Selection):
    permanent: Optional[bool] = None   # None = the person's setting


@router.post("/messages/delete")
def delete(body: DeleteBody, user: User = Depends(current_user)):
    """Move to the Trash folder, or delete for good (per setting, `permanent`, or when
    already in Trash)."""
    return service.delete(user, body.account, body.folder, body.uids, body.permanent)


@router.post("/messages/junk")
def junk(body: Selection, user: User = Depends(current_user)):
    """Report as junk: moves to the chosen junk folder and sets the $Junk keyword."""
    return service.junk(user, body.account, body.folder, body.uids, True)


@router.post("/messages/notjunk")
def not_junk(body: Selection, user: User = Depends(current_user)):
    """Not junk: moves back to the inbox and sets $NotJunk."""
    return service.junk(user, body.account, body.folder, body.uids, False)


@router.post("/messages/archive")
def archive(body: Selection, user: User = Depends(current_user)):
    return service.archive(user, body.account, body.folder, body.uids)


@router.post("/messages/tags")
def tag(body: TagBody, user: User = Depends(current_user)):
    return service.tag_messages(user, body.account, body.folder, body.uids, body.add, body.remove)


# --- tags -----------------------------------------------------------------------

class TagDef(BaseModel):
    name: str
    color: Optional[int] = None


@router.get("/tags")
def get_tags(user: User = Depends(current_user)):
    return {"tags": service.list_tags(user)}


@router.post("/tags")
def new_tag(body: TagDef, user: User = Depends(current_user)):
    return service.create_tag(user, body.name, body.color)


@router.put("/tags/{tag_id}")
def edit_tag(tag_id: int, body: TagDef, user: User = Depends(current_user)):
    """Rename a tag or change its colour (0-7). Returns the tag; 400 if the name is empty or taken."""
    return {"ok": True, "tag": service.update_tag(user, tag_id, body.name, body.color)}


@router.delete("/tags/{tag_id}")
def remove_tag(tag_id: int, user: User = Depends(current_user)):
    db.run("DELETE FROM tags WHERE id=? AND user_id=?", (tag_id, user.id))
    return {"ok": True}


# --- compose --------------------------------------------------------------------

async def _compose_form(request: Request):
    form = await request.form()
    try:
        payload = json.loads(form.get("message") or "{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(400, "Invalid message JSON") from exc
    uploads = []
    for key, value in form.multi_items():
        if key == "attachments" and hasattr(value, "read"):
            uploads.append((value.filename or "attachment", value.content_type or "application/octet-stream",
                            await value.read()))
    return payload, uploads


@router.post("/send")
async def send(request: Request, user: User = Depends(current_user)):
    payload, uploads = await _compose_form(request)
    return await run_in_threadpool(service.send, user, payload, uploads)


@router.post("/drafts")
async def draft(request: Request, user: User = Depends(current_user)):
    payload, uploads = await _compose_form(request)
    return await run_in_threadpool(service.save_draft, user, payload, uploads)


@router.get("/contacts/suggest")
def suggest(q: str = "", user: User = Depends(current_user)):
    return {"contacts": service.suggest_contacts(user, q)}


# --- API tokens -----------------------------------------------------------------

class TokenBody(BaseModel):
    name: str = "API token"
    # counts | read | change | send (see tokens.py). Without it, the older can_send picks
    # send or change.
    access: str | None = None
    can_send: bool = False
    days: int = tokens.MAX_DAYS


class RenewBody(BaseModel):
    days: int = tokens.MAX_DAYS


@router.get("/tokens")
def list_tokens(user: User = Depends(current_user)):
    """Your API tokens, without the tokens themselves: level, expiry and last use."""
    return service.api_tokens(user)


@router.get("/tokens/activity")
def token_activity(limit: int = 100, user: User = Depends(browser_user)):
    """What agents and scripts did with your tokens: every MCP tool call and every change made
    over the API, newest first, for the last 90 days. Only from the web app."""
    return service.agent_activity(user, limit)


@router.post("/tokens")
def new_token(body: TokenBody, user: User = Depends(browser_user)):
    """A new API token at a level, lasting `days` (at most 90). Only from the web app."""
    return service.new_api_token(user, body.name, body.access or ("send" if body.can_send else tokens.DEFAULT_LEVEL), body.days)


@router.post("/tokens/{token_id}/renew")
def renew_token(token_id: int, body: RenewBody, user: User = Depends(browser_user)):
    """Another `days` (at most 90) from today. Only from the web app."""
    return service.renew_api_token(user, token_id, body.days)


@router.delete("/tokens/{token_id}")
def revoke_token(token_id: int, user: User = Depends(browser_user)):
    db.run("DELETE FROM api_tokens WHERE id=? AND user_id=?", (token_id, user.id))
    return {"ok": True}


@router.get("/themes")
def get_themes():
    return {"themes": themes.list_themes()}

