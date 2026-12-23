"""Mail operations shared by the web UI's REST API and the MCP server."""
import hmac
import json
import logging
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

from fastapi import HTTPException

from . import db, net, tokens
from .config import config
from .errors import BadInput
from .mail import accounts, cache, imap, parse, query, smtp, sync
from .mail.imap import MailError
from .plugins import plugins
from .security import SAFE_METHODS, token_hash

log = logging.getLogger("fukumail.service")

UNIFIED = "__unified__"
UNIFIED_PREFIX = "__unified:"     # __unified:sent, __unified:archive, ...
SEARCH_ALL = "__all__"
TAG_PREFIX = "__tag:"


@dataclass
class Context:
    """Passed to plugin hooks."""
    user: object
    account: object


# --- raw message cache (one fetch serves JSON, body and attachments) ------------

class _RawCache:
    """Recently opened messages, so the reader, its body frame and its attachments need one
    fetch. Bounded by count and by total bytes (the container has 512 MB), and a message
    bigger than `max_item` isn't kept at all: it is fetched again when needed."""

    def __init__(self, size=40, max_bytes=64 * 1024 * 1024, max_item=8 * 1024 * 1024):
        self.size, self.max_bytes, self.max_item = size, max_bytes, max_item
        self.data, self.lock, self.bytes = OrderedDict(), threading.Lock(), 0

    @staticmethod
    def _len(value):
        return len(value[0]) if value and value[0] else 0

    def get(self, key):
        with self.lock:
            if key in self.data:
                self.data.move_to_end(key)
                return self.data[key]
        return None

    def put(self, key, value):
        with self.lock:
            self._pop(key)
            if self._len(value) > self.max_item:
                return
            self.data[key] = value
            self.bytes += self._len(value)
            while len(self.data) > self.size or self.bytes > self.max_bytes:
                _, old = self.data.popitem(last=False)
                self.bytes -= self._len(old)

    def _pop(self, key):
        old = self.data.pop(key, None)
        if old is not None:
            self.bytes -= self._len(old)

    def drop(self, account_id, folder, uids):
        with self.lock:
            for uid in uids:
                self._pop((account_id, folder, int(uid)))

    def drop_folder(self, account_id, folder):
        with self.lock:
            for key in [k for k in self.data if k[0] == account_id and k[1] == folder]:
                self._pop(key)

    def drop_account(self, account_id):
        with self.lock:
            for key in [k for k in self.data if k[0] == account_id]:
                self._pop(key)


raw_cache = _RawCache()


def mail_errors(fn):
    """Turn mail-server failures into 502 responses with a readable message."""
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except MailError as exc:
            raise HTTPException(502, str(exc)) from exc
    wrapper.__name__ = fn.__name__
    wrapper.__doc__ = fn.__doc__
    return wrapper


def _backend(user, account_id):
    try:
        account_id = int(account_id)
    except (TypeError, ValueError) as exc:
        raise BadInput("account must be a number") from exc
    acc = accounts.get(user.id, account_id)
    return acc, accounts.backend(acc)


def _raw(acc, be, folder, uid):
    key = (acc.id, folder, int(uid))
    hit = raw_cache.get(key)
    if hit:
        return hit
    raw, flags = be.fetch_raw(folder, int(uid))
    raw_cache.put(key, (raw, flags))
    return raw, flags


# --- tags -----------------------------------------------------------------------

def tags_by_msgid(user_id, msgids):
    msgids = [m for m in set(msgids) if m]
    out = {}
    for i in range(0, len(msgids), 500):
        chunk = msgids[i:i + 500]
        marks = ",".join("?" * len(chunk))
        for r in db.q(f"SELECT msgid, tag_id FROM message_tags WHERE user_id=? AND msgid IN ({marks})",
                      (user_id, *chunk)):
            out.setdefault(r["msgid"], []).append(r["tag_id"])
    return out


def _with_tags(user, items):
    tags = tags_by_msgid(user.id, [i["msgid"] for i in items])
    for item in items:
        item["tags"] = tags.get(item["msgid"], [])
    return items


def list_tags(user):
    rows = db.q(
        """SELECT t.id, t.name, t.color, COUNT(mt.msgid) AS count FROM tags t
           LEFT JOIN message_tags mt ON mt.tag_id=t.id WHERE t.user_id=? GROUP BY t.id ORDER BY t.name""",
        (user.id,))
    return [dict(r) for r in rows]


TAG_COLORS = 8


def _tag_name_ok(name):
    name = (name or "").strip()[:40]
    if not name:
        raise HTTPException(400, "Tag name is required")
    return name


def _tag_color_ok(color):
    try:
        color = int(color)
    except (TypeError, ValueError):
        color = -1
    if not 0 <= color < TAG_COLORS:
        raise HTTPException(400, f"Tag colour must be a number from 0 to {TAG_COLORS - 1}")
    return color


def create_tag(user, name, color=None):
    name = _tag_name_ok(name)
    if color is None:
        color = (db.one("SELECT COUNT(*) AS n FROM tags WHERE user_id=?", (user.id,))["n"]) % TAG_COLORS
    color = _tag_color_ok(color)
    db.run("INSERT OR IGNORE INTO tags(user_id, name, color) VALUES(?,?,?)", (user.id, name, int(color)))
    return dict(db.one("SELECT id, name, color FROM tags WHERE user_id=? AND name=?", (user.id, name)))


def update_tag(user, tag_id, name, color=None):
    """Rename a tag or change its colour. Names stay unique per person."""
    name = _tag_name_ok(name)
    if not db.one("SELECT 1 FROM tags WHERE id=? AND user_id=?", (int(tag_id), user.id)):
        raise HTTPException(404, "Tag not found")
    if db.one("SELECT 1 FROM tags WHERE user_id=? AND name=? AND id!=?", (user.id, name, int(tag_id))):
        raise HTTPException(400, f"You already have a tag called “{name}”")
    color = None if color is None else _tag_color_ok(color)
    db.run("UPDATE tags SET name=?, color=COALESCE(?, color) WHERE id=? AND user_id=?", (name, color, int(tag_id), user.id))
    return dict(db.one("SELECT id, name, color FROM tags WHERE id=?", (int(tag_id),)))


def delete_tag(user, tag_id):
    """Delete one of the person's tags (its marks on messages go with it). A tag that
    isn't theirs, or doesn't exist, is left alone."""
    db.run("DELETE FROM tags WHERE id=? AND user_id=?", (int(tag_id), user.id))


def _tag_id(user, ref, create=True):
    """A tag by id or by name. Adding a tag by name creates it on first use (handy for
    agents); removing one by a name that doesn't exist gives None, and creates nothing."""
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        row = db.one("SELECT id FROM tags WHERE id=? AND user_id=?", (int(ref), user.id))
        if not row:
            raise HTTPException(404, f"Tag {ref} not found")
        return row["id"]
    if not create:
        row = db.one("SELECT id FROM tags WHERE user_id=? AND name=?", (user.id, str(ref).strip()[:40]))
        return row["id"] if row else None
    return create_tag(user, str(ref))["id"]


def tag_messages(user, account_id, folder, uids, add=(), remove=()):
    acc = accounts.get(user.id, int(account_id))
    rows = cache.get(acc.id, folder, [int(u) for u in uids])
    msgids = [cache.stable_msgid(acc.id, folder, r["uid"], r["msgid"]) for r in rows.values()]
    for ref in add:
        tid = _tag_id(user, ref)
        for m in msgids:
            db.run("INSERT OR IGNORE INTO message_tags(user_id, tag_id, msgid) VALUES(?,?,?)", (user.id, tid, m))
    for ref in remove:
        tid = _tag_id(user, ref, create=False)
        if tid is None:
            continue
        for m in msgids:
            db.run("DELETE FROM message_tags WHERE tag_id=? AND msgid=?", (tid, m))
    return {"ok": True, "count": len(msgids)}


# --- folders and lists ----------------------------------------------------------

def folders(user):
    out = []
    for acc in accounts.for_user(user.id):
        try:
            items, error = accounts.backend(acc).folders(), None
        except MailError as exc:
            items, error = [], str(exc)
        out.append({**acc.public(), "folders": items, "error": error})
    return out


def _find_folder(folders, folder):
    found = next((f for f in folders if f["id"] == folder), None)
    if not found:
        raise HTTPException(404, "Folder not found. It may have been renamed or deleted elsewhere.")
    return found


def _folder_name(name, delim):
    name = (name or "").strip()
    if not name or len(name) > 120:
        raise HTTPException(400, "Folder name is required")
    if delim and delim in name:
        raise HTTPException(400, f"A folder name can't contain “{delim}”. To put a folder inside another, use New subfolder.")
    return name


def _encode_name(acc, name):
    return imap.utf7_encode(name)


def _taken(folders, new_id):
    if any(f["id"].lower() == new_id.lower() for f in folders):
        raise HTTPException(400, "A folder with that name already exists here")


@mail_errors
def create_folder(user, account_id, name, parent=None):
    """Create a folder at the top level, or inside `parent` (a folder id)."""
    acc, be = _backend(user, account_id)
    folders = be.folders()
    delim = next((f.get("delim") for f in folders if f.get("delim")), "/")
    if parent:
        delim = _find_folder(folders, parent).get("delim") or delim
    name = _folder_name(name, delim)
    _taken(folders, (parent + delim if parent else "") + _encode_name(acc, name))
    new_id = be.create_folder(name, parent=parent or None, delim=delim)
    return {"ok": True, "folder": new_id}


@mail_errors
def rename_folder(user, account_id, folder, name):
    """Rename a folder in place (subfolders follow). Special folders can't be renamed."""
    acc, be = _backend(user, account_id)
    folders = be.folders()
    f = _find_folder(folders, folder)
    if f.get("role"):
        raise HTTPException(400, "Inbox, Sent, Drafts, Archive, Junk and Trash can't be renamed here")
    delim = f.get("delim") or "/"
    name = _folder_name(name, delim)
    parent = folder.rsplit(delim, 1)[0] if delim in folder else ""
    new_id = (parent + delim if parent else "") + _encode_name(acc, name)
    if new_id == folder:
        return {"ok": True, "folder": folder}
    if new_id.lower() != folder.lower():
        _taken(folders, new_id)
    be.rename_folder(folder, new_id, delim)
    _retarget_folder_prefs(user, acc.id, folder, new_id, delim)
    raw_cache.drop_folder(acc.id, folder)
    return {"ok": True, "folder": new_id}


@mail_errors
def delete_folder(user, account_id, folder):
    """Delete a folder; its messages go to Trash first. Special folders, folders used by
    Archive/Junk/Delete, and folders with subfolders are refused."""
    acc, be = _backend(user, account_id)
    folders = be.folders()
    f = _find_folder(folders, folder)
    if f.get("role"):
        raise HTTPException(400, "Inbox, Sent, Drafts, Archive, Junk and Trash can't be deleted")
    for role, chosen in folder_actions(user, acc.id).items():
        if role in ACTION_ROLES and chosen == folder:
            raise HTTPException(400, f"This is your {ACTION_ROLES[role]} folder. Choose another one in "
                                     "Settings → Folders & actions first.")
    delim = f.get("delim") or "/"
    if any(x["id"].startswith(folder + delim) for x in folders):
        raise HTTPException(400, "Delete or move its subfolders first")
    trash = action_folder(user, acc, be, "trash")
    moved = be.delete_folder(folder, trash=trash)
    raw_cache.drop_folder(acc.id, folder)
    return {"ok": True, "moved": moved, "trash": trash}


def _retarget_folder_prefs(user, account_id, old, new, delim):
    """Folders & actions settings that pointed at a renamed folder follow it."""
    prefs = dict(user.prefs)
    actions = dict(prefs.get("folder_actions") or {})
    mine = dict(actions.get(str(account_id)) or {})
    changed = False
    for role, chosen in list(mine.items()):
        if isinstance(chosen, str) and (chosen == old or chosen.startswith(old + delim)):
            mine[role] = new + chosen[len(old):]
            changed = True
    if changed:
        actions[str(account_id)] = mine
        prefs["folder_actions"] = actions
        user.prefs = prefs
        db.run("UPDATE users SET prefs=? WHERE id=?", (json.dumps(prefs), user.id))


@mail_errors
def list_messages(user, account_id, folder, offset=0, limit=50, q="", deep=False):
    limit = max(1, min(int(limit), 200))
    offset = max(0, int(offset))
    if folder == UNIFIED or folder.startswith(UNIFIED_PREFIX):
        role = folder[len(UNIFIED_PREFIX):] if folder.startswith(UNIFIED_PREFIX) else "inbox"
        return _list_unified(user, offset, limit, q, role)
    if folder == SEARCH_ALL:
        return _search_everywhere(user, q, offset, limit)
    if folder.startswith(TAG_PREFIX):
        extra = f" tag:{_tag_name(user, folder[len(TAG_PREFIX):])}"
        return _search_everywhere(user, (q or "") + extra, offset, limit)
    acc, be = _backend(user, account_id)
    result = be.list(folder, offset, limit, q or "", fulltext=_fulltext(user), deep=bool(deep))
    if not q and not imap.folder_complete(acc.id, folder):
        sync.manager.nudge(acc, folder)   # cache the whole folder, so next time it opens from the cache
    _with_tags(user, result["items"])
    return result


def _tag_name(user, tag_id):
    row = db.one("SELECT name FROM tags WHERE id=? AND user_id=?", (int(tag_id), user.id))
    if not row:
        raise HTTPException(404, "Tag not found")
    return '"' + row["name"] + '"' if " " in row["name"] else row["name"]


# Unified folders list the newest this many messages. Each page asks every account for the
# newest offset + limit, so without a limit one request could ask for whole mailboxes.
UNIFIED_DEPTH = 10_000


def _list_unified(user, offset, limit, q, role="inbox"):
    """One list over the same kind of folder (inbox, sent, archive, ...) in every account:
    the newest UNIFIED_DEPTH messages (older ones are in each account's own folder)."""
    if offset >= UNIFIED_DEPTH:
        return {"total": UNIFIED_DEPTH, "items": [], "errors": []}
    end = min(offset + limit, UNIFIED_DEPTH)
    merged, total, errors = [], 0, []
    for acc in accounts.for_user(user.id):
        be = accounts.backend(acc)
        try:
            target = action_folder(user, acc, be, role) if role in ACTION_ROLES else be.role_folder(role)
            if role == "inbox":
                target = target or "INBOX"
            if not target:
                continue
            res = be.list(target, 0, end, q or "", fulltext=_fulltext(user))
        except MailError as exc:
            errors.append(f"{acc.email}: {exc}")
            continue
        merged += res["items"]
        total += res["total"]
    merged.sort(key=lambda i: i["date"], reverse=True)
    items = _with_tags(user, merged[offset:end])
    return {"total": min(total, UNIFIED_DEPTH), "items": items, "errors": errors}


def _fulltext(user):
    """Extra full-text sources from plugins (e.g. a local body index): a function that
    takes an FTS5 query and returns [(sql selecting messages.rowid, params), ...]."""
    providers = [fn for _, fn in plugins.call("fulltext_provider", Context(user, None)) if fn]
    if not providers:
        return None

    def run(fts):
        out = []
        for fn in providers:
            try:
                res = fn(fts)
            except Exception:  # a broken plugin shouldn't break search
                continue
            if res:
                out.append(res)
        return out

    def missing(account_id, folder, limit):
        """UIDs of the folder the body index hasn't read yet (at most `limit`), or None when
        no plugin can tell; then folder searches for words go to the mail server."""
        for _, ans in plugins.call("fulltext_missing", Context(user, None), account_id, folder, limit):
            if ans is not None:
                return list(ans)
        return None
    run.missing = missing
    return run


def _search_everywhere(user, q, offset, limit):
    """Search the local header cache across every folder and account (fast, works for
    everything you've already opened or listed, and more with a body index plugin)."""
    ids = [a.id for a in accounts.for_user(user.id)]
    if not ids:
        return {"total": 0, "items": []}
    where, params = query.sql_where(query.parse(q), user_id=user.id, fulltext=_fulltext(user), everywhere=True)
    marks = ",".join("?" * len(ids))
    base = f"FROM messages m WHERE m.account_id IN ({marks}) AND {where}"
    total = db.one(f"SELECT COUNT(*) AS n {base}", (*ids, *params))["n"]
    rows = db.q(f"SELECT m.* {base} ORDER BY m.date DESC LIMIT ? OFFSET ?", (*ids, *params, limit, offset))
    return {"total": total, "items": _with_tags(user, [cache.row_to_item(r) for r in rows])}


# --- single messages ------------------------------------------------------------

def _remote_allowed(user, acc, parsed, msg):
    answers = [ans for _, ans in plugins.call("remote_content_allowed", Context(user, acc), parsed, msg)
               if ans is not None]
    return all(answers) if answers else True


@mail_errors
def get_message(user, account_id, folder, uid):
    acc, be = _backend(user, account_id)
    raw, flags = _raw(acc, be, folder, uid)
    parsed = parse.parse_message(raw)
    files = [a for a in parsed["attachments"] if not a["inline"]]
    cache.set_snippet(acc.id, folder, int(uid), parse.snippet(parsed["text"]), bool(files))
    msg = {
        "account": acc.id, "folder": folder, "uid": int(uid),
        "flags": flags, "seen": "\\Seen" in flags, "flagged": "\\Flagged" in flags,
        "draft": "\\Draft" in flags,
        **{k: v for k, v in parsed.items()
           if k not in ("html", "auth_results", "received_spf", "dkim_signatures", "headers")},
        "has_html": bool(parsed["html"]),
        "remote_content": parse.has_remote_content(parsed["html"]),
        "plugins": {},
    }
    msg["msgid"] = cache.stable_msgid(acc.id, folder, int(uid), msg["msgid"])
    msg["remote_allowed"] = _remote_allowed(user, acc, parsed, msg)
    msg["tags"] = tags_by_msgid(user.id, [msg["msgid"]]).get(msg["msgid"], [])
    for pid, extra in plugins.call("message_view", Context(user, acc), parsed, msg):
        if extra is not None:
            msg["plugins"][pid] = extra
    return msg


@mail_errors
def message_body_html(user, account_id, folder, uid, images=False):
    """The sanitised HTML document shown in the reader's sandboxed frame, plus the
    Content-Security-Policy that enforces the remote-content decision."""
    acc, be = _backend(user, account_id)
    raw, _ = _raw(acc, be, folder, uid)
    parsed = parse.parse_message(raw)
    cid_map = {a["cid"]: a["part"] for a in parsed["attachments"] if a["cid"]}

    from urllib.parse import urlencode

    def cid_url(cid):
        part = cid_map.get(cid)
        if part is None:
            return "about:blank"
        return "/api/attachment?" + urlencode(
            {"account": acc.id, "folder": folder, "uid": uid, "part": part, "inline": 1})

    body = parse.sanitize_html(parsed["html"] or "", cid_url)
    stub = {"folder": folder, "uid": int(uid), "msgid": cache.stable_msgid(acc.id, folder, int(uid), parsed["msgid"])}
    allowed = images or _remote_allowed(user, acc, parsed, stub)
    stub["remote_allowed"] = allowed
    # plugins may rewrite the sanitised HTML (tracker removal, link cleaning, ...)
    body = plugins.pipe("transform_html", body, Context(user, acc), parsed, stub)
    remote = " https: http:" if allowed else ""
    csp = (f"default-src 'none'; img-src 'self' data:{remote}; style-src 'unsafe-inline'{remote}; "
           f"font-src data:{remote}; media-src 'self'{remote}; base-uri 'none'; form-action 'none'; "
           f"frame-ancestors 'self'; {parse.FRAME_SANDBOX}")
    return parse.EMAIL_FRAME.format(body=body), csp


@mail_errors
def message_for_compose(user, account_id, folder, uid):
    """A message's HTML made safe to quote in a reply or forward, or to edit again (a draft):
    structure and simple formatting only, no styles or images (parse.sanitize_compose).
    html is "" for a plain-text message."""
    acc, be = _backend(user, account_id)
    raw, _ = _raw(acc, be, folder, uid)
    parsed = parse.parse_message(raw)
    return {"html": parse.sanitize_compose(parsed["html"]) if parsed["html"] else ""}


def _with_html(payload):
    """A message with formatting: the HTML part cleaned for sending, and a plain-text part
    made from it when the caller sent none. Without (usable) HTML, plain text only."""
    html = payload.get("html")
    if html in (None, ""):
        return {**payload, "html": None}
    if not isinstance(html, str):
        raise HTTPException(400, "html must be text")
    if len(html) > 2_000_000:
        raise HTTPException(413, "The message is too long")
    if not parse.sanitize_compose(html):
        return {**payload, "html": None}
    return {**payload, "html": parse.outgoing_html(html), "text": payload.get("text") or parse.html_to_text(html)}


@mail_errors
def attachment(user, account_id, folder, uid, part):
    acc, be = _backend(user, account_id)
    raw, _ = _raw(acc, be, folder, uid)
    found = parse.get_part(raw, int(part))
    if not found:
        raise HTTPException(404, "Attachment not found")
    return found


@mail_errors
def raw_source(user, account_id, folder, uid):
    acc, be = _backend(user, account_id)
    return _raw(acc, be, folder, uid)[0]


# --- changes --------------------------------------------------------------------

@mail_errors
def set_flags(user, account_id, folder, uids, add=(), remove=()):
    allowed = {"\\Seen", "\\Flagged", "\\Answered", "\\Draft"}
    add = [f for f in add if f in allowed]
    remove = [f for f in remove if f in allowed]
    acc, be = _backend(user, account_id)
    be.set_flags(folder, [int(u) for u in uids], add, remove)
    for uid in uids:
        hit = raw_cache.get((acc.id, folder, int(uid)))
        if hit:
            raw_cache.put((acc.id, folder, int(uid)), (hit[0], list((set(hit[1]) | set(add)) - set(remove))))
    return {"ok": True}


@mail_errors
def move(user, account_id, folder, uids, dest):
    acc, be = _backend(user, account_id)
    be.move(folder, [int(u) for u in uids], dest)
    raw_cache.drop(acc.id, folder, uids)
    return {"ok": True}


# --- preferences ----------------------------------------------------------------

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
PREFS_MAX_BYTES = 64_000


def save_prefs(user, changes):
    """Merge `changes` into the person's preferences and store them. Keys not in PREF_KEYS
    are ignored; a value of the wrong shape is refused (check_pref). Returns the prefs."""
    prefs = dict(user.prefs)
    for key, value in changes.items():
        if key in PREF_KEYS:
            check_pref(key, value)
            prefs[key] = value
    blob = json.dumps(prefs)
    if len(blob) > PREFS_MAX_BYTES:
        raise HTTPException(413, "Preferences too large")
    db.run("UPDATE users SET prefs=? WHERE id=?", (blob, user.id))
    return prefs


# The shape of preferences the server reads or that hold structure. A wrong shape would
# break sending or the folder buttons later (a 500), so it is refused when saved.
_PREF_LISTS_OF_OBJECTS = {"identities", "signatures"}
_PREF_LISTS_OF_TEXT = {"row_actions", "nav_collapsed", "folders_hidden"}
_PREF_OBJECTS_OF_OBJECTS = {"folder_actions"}
_PREF_OBJECTS = {"plugin_prefs"}        # {plugin_id: anything}: each plugin keeps its own shape
_PREF_TEXT = {"display_name"}
_PREF_CHOICES = {"reading_pane": {"right", "bottom", "off"}}


def check_pref(key, value):
    """Raise HTTPException(400) when a preference has the wrong shape. None clears it."""
    if value is None:
        return
    if key in _PREF_LISTS_OF_OBJECTS:
        ok = isinstance(value, list) and all(isinstance(i, dict) for i in value)
        what = "a list of objects"
    elif key in _PREF_LISTS_OF_TEXT:
        ok = isinstance(value, list) and all(isinstance(i, str) for i in value)
        what = "a list of text"
    elif key in _PREF_OBJECTS_OF_OBJECTS:
        ok = isinstance(value, dict) and all(isinstance(v, dict) for v in value.values())
        what = "an object of objects"
    elif key in _PREF_OBJECTS:
        ok = isinstance(value, dict)
        what = "an object"
    elif key in _PREF_TEXT:
        ok = isinstance(value, str)
        what = "text"
    else:
        ok = isinstance(value, (str, int, float, bool))
        what = "text, a number or true/false"
    if not ok:
        raise HTTPException(400, f"The preference {key} must be {what}.")
    if key in _PREF_CHOICES and value not in _PREF_CHOICES[key]:
        raise HTTPException(400, f"The preference {key} must be one of: {', '.join(sorted(_PREF_CHOICES[key]))}.")
    if key == "identities":
        for i in value:
            for field in ("name", "email", "reply_to"):
                if i.get(field) is not None and not isinstance(i[field], str):
                    raise HTTPException(400, f"An identity's {field} must be text.")


ACTION_ROLES = {"archive": "Archive", "junk": "Junk", "trash": "Trash"}


def folder_actions(user, account_id):
    """The person's choices for the Archive / Junk / Delete buttons on one account:
    {"archive": folder, "junk": folder, "trash": folder, "delete": "trash"|"permanent",
     "junk_keywords": bool}. Empty folder = the server's special folder."""
    all_prefs = user.prefs.get("folder_actions") or {}
    return dict(all_prefs.get(str(account_id)) or {})


def action_folder(user, acc, be, role):
    chosen = folder_actions(user, acc.id).get(role)
    if chosen:
        return chosen
    return be.role_folder(role, create_name=ACTION_ROLES[role])


def _keywords(be, folder, uids, add=(), remove=()):
    """$Junk / $NotJunk help server-side spam filters learn. Not every server allows
    keywords, so failures are ignored."""
    try:
        be.set_flags(folder, uids, list(add), list(remove))
    except Exception:  # noqa: BLE001 - optional, server-dependent
        pass


@mail_errors
def delete(user, account_id, folder, uids, permanent=None):
    """Delete as the person chose: move to their Trash folder, or remove for good.
    Deleting inside the Trash folder is always permanent."""
    acc, be = _backend(user, account_id)
    uids = [int(u) for u in uids]
    prefs = folder_actions(user, acc.id)
    trash = action_folder(user, acc, be, "trash")
    if permanent is None:
        permanent = prefs.get("delete") == "permanent"
    if permanent or folder == trash:
        be.delete(folder, uids, trash=folder)
        permanent = True
    else:
        be.move(folder, uids, trash)
    raw_cache.drop(acc.id, folder, uids)
    return {"ok": True, "permanent": bool(permanent), "folder": None if permanent else trash}


EMPTYABLE_ROLES = ("trash", "junk")


def emptyable_role(user, acc, be, folder):
    """'trash' or 'junk' when `folder` is the person's chosen (or the server's) Trash or
    Junk folder; None otherwise. Only those folders may be emptied."""
    chosen = folder_actions(user, acc.id)
    server_role = next((f["role"] for f in be.folders() if f["id"] == folder), None)
    for role in EMPTYABLE_ROLES:
        if chosen.get(role) == folder or server_role == role:
            return role
    return None


@mail_errors
def empty_folder(user, account_id, folder):
    """Delete every message in the Trash or Junk folder for good. Other folders are refused."""
    acc, be = _backend(user, account_id)
    role = emptyable_role(user, acc, be, folder)
    if not role:
        raise HTTPException(400, "Only the Trash and Junk folders can be emptied")
    count = be.empty(folder)
    raw_cache.drop_folder(acc.id, folder)
    return {"ok": True, "deleted": count, "role": role, "folder": folder}


@mail_errors
def archive(user, account_id, folder, uids):
    acc, be = _backend(user, account_id)
    dest = action_folder(user, acc, be, "archive")
    be.move(folder, [int(u) for u in uids], dest)
    raw_cache.drop(acc.id, folder, uids)
    return {"ok": True, "folder": dest}


@mail_errors
def junk(user, account_id, folder, uids, is_junk=True):
    """Report as junk (move to the junk folder) or as not junk (back to the inbox)."""
    acc, be = _backend(user, account_id)
    uids = [int(u) for u in uids]
    keywords = folder_actions(user, acc.id).get("junk_keywords", True)
    if is_junk:
        dest = action_folder(user, acc, be, "junk")
        if keywords:
            _keywords(be, folder, uids, add=["$Junk"], remove=["$NotJunk"])
    else:
        dest = be.role_folder("inbox") or "INBOX"
        if keywords:
            _keywords(be, folder, uids, add=["$NotJunk"], remove=["$Junk"])
    be.move(folder, uids, dest)
    raw_cache.drop(acc.id, folder, uids)
    return {"ok": True, "folder": dest}


# --- sending --------------------------------------------------------------------

def _display_name(user):
    return user.prefs.get("display_name") or user.display_name or ""


def identity(user, acc, ref=None):
    """The From identity for a message: one of the person's identities (by id or email),
    or their account address. Returns {"name", "email", "reply_to", "smtp"}; smtp is the
    sending server chosen for that address ("" = the account's default)."""
    default = {"name": _display_name(user), "email": acc.email, "reply_to": "", "smtp": ""}
    if not ref:
        found = next((i for i in user.prefs.get("identities") or [] if i.get("default")), None)
        if not found:
            return default
    else:
        found = next((i for i in user.prefs.get("identities") or []
                      if str(i.get("id")) == str(ref) or (i.get("email") or "").lower() == str(ref).lower()), None)
        if not found and str(ref).lower() == acc.email.lower():
            return default          # the account's own address is always allowed
        if not found:
            raise HTTPException(400, "Unknown sender identity")
    email = (found.get("email") or "").strip()
    if not email or email.lower() == acc.email.lower():
        return {"name": found.get("name") or default["name"], "email": acc.email, "reply_to": found.get("reply_to") or "",
                "smtp": found.get("smtp") or ""}
    policy = config.get("mail.identities") or {}
    if not policy.get("enabled", True):
        raise HTTPException(403, "Sending from other addresses is turned off by the administrator")
    allowed = [d.lower().lstrip("@") for d in policy.get("allowed_domains") or []]
    if allowed and email.rsplit("@", 1)[-1].lower() not in allowed:
        raise HTTPException(403, f"{email} isn't in a domain you may send from")
    return {"name": found.get("name") or "", "email": email, "reply_to": found.get("reply_to") or "",
            "smtp": found.get("smtp") or ""}


def check_may_send(user, what="send mail"):
    """Refuses an API token that wasn't created to send. Anything that makes mail go out calls
    this: sending, scheduling, and filters (which can forward) or the vacation reply. A browser
    session, and FukuMail sending on someone's behalf later, may always."""
    if not getattr(user, "can_send", True):
        raise HTTPException(403, f"This API token may not {what}. Create a token with “Allow sending mail” "
                                 "in Settings → API & agents.")


def _forwarded_attachments(user, ref):
    acc, be = _backend(user, ref["account"])
    raw, _ = _raw(acc, be, ref["folder"], ref["uid"])
    parsed = parse.parse_message(raw)
    out = []
    for a in parsed["attachments"]:
        if a["inline"]:
            continue
        part = parse.get_part(raw, a["part"])
        out.append((part["filename"], part["content_type"], part["data"]))
    return out


def _notify_refused(acc, be, msg, refused):
    """Put a "Not delivered" notice in the Inbox, like a bounce. The message may have gone out
    long after Send was pressed (undo send, send later, the outbox), with nobody looking."""
    people = "\n".join(f"  {r['email']}\n    {r['reason']}" for r in refused)
    text = (f"Your message was sent, but the mail server refused these recipients:\n\n{people}\n\n"
            f"Subject: {msg['Subject']}\nSent: {msg['Date']}\n\n"
            "Everyone else was accepted. Check the addresses, and send it again only to the ones above.\n")
    note = smtp.build(acc, {"name": "FukuMail", "email": acc.email},
                      {"to": [acc.email], "subject": f"Not delivered: {msg['Subject'] or '(no subject)'}", "text": text,
                       "in_reply_to": msg["Message-ID"]})
    note["Auto-Submitted"] = "auto-generated"
    be.append(be.role_folder("inbox") or "INBOX", note.as_bytes(), ())


def _unsent_notice(acc, be, msg, text, maybe):
    """Say in the Inbox that a message wasn't sent (or, with `maybe`, that nobody can tell):
    it may be long after Send was pressed. Never raises: the message itself is in Drafts."""
    try:
        note = smtp.build(acc, {"name": "FukuMail", "email": acc.email},
                          {"to": [acc.email], "subject": f"{'Maybe not sent' if maybe else 'Not sent'}: {msg['Subject'] or '(no subject)'}",
                           "text": f"{text}\n\nTo: {msg['To'] or msg['Cc'] or msg['Bcc']}\nSubject: {msg['Subject']}\n"})
        note["Auto-Submitted"] = "auto-generated"
        be.append(be.role_folder("inbox") or "INBOX", note.as_bytes(), ())
    except Exception as exc:
        log.warning("Couldn't save the notice about an unsent message: %s", exc)


ASK_FIRST = "It's in Drafts. Ask the recipient before you send it again."


def _unconfirmed(user, acc, be, payload, files, msg):
    """The server got the message but never confirmed it. Sending it again could deliver it
    twice, so that is up to the person: keep it in Drafts and say so. Returns the answer to
    give; raises when it can't be saved to Drafts (the caller still has the message)."""
    text = f"The mail server didn't confirm your message, so it may or may not have been sent. {ASK_FIRST}"
    save_draft(user, {**payload, "include_attachments": False}, files)
    _unsent_notice(acc, be, msg, text, maybe=True)
    return {"ok": True, "message_id": msg["Message-ID"], "warning": text, "refused": [], "unconfirmed": True}


@mail_errors
def keep_unsent(user, payload, uploads, why, maybe):
    """Save a message that wasn't sent (`maybe`: that may have been) to Drafts, with a notice
    in the Inbox. Raises when it can't be saved."""
    save_draft(user, payload, uploads)
    acc, be = _backend(user, payload.get("account"))
    msg = smtp.build(acc, identity(user, acc, payload.get("identity")), payload, [])
    _unsent_notice(acc, be, msg, f"{why} {ASK_FIRST if maybe else 'It is in Drafts.'}", maybe)


_background_slots = threading.BoundedSemaphore(8)


def in_background(fn, *args):
    """Run fn(*args) in a thread, a few at a time. For mail that goes out without anyone
    waiting: a server that is slow to answer must not hold up everyone else's."""
    def run():
        with _background_slots:
            try:
                fn(*args)
            except Exception:
                log.exception("Background job failed")
    threading.Thread(target=run, name="background", daemon=True).start()


SEND_ID_KEEP = 30 * 86400     # how long a send_id is remembered
SEND_ID_WAIT = 45             # longer than undo send holds a message (30 s at most)


def claim_send(user, send_id, wait=SEND_ID_WAIT):
    """Claim a send_id before sending. None: it's yours, so send, then finish_send or
    release_send. Otherwise the message was sent before, and this is that answer. The browser
    sends a message again with the same id when the connection broke before it heard back.
    While the first one is still going out (or held by undo send), wait for how it ends."""
    until = time.monotonic() + wait
    db.run("DELETE FROM send_ids WHERE at<?", (int(time.time()) - SEND_ID_KEEP,))
    while True:
        if db.run("INSERT OR IGNORE INTO send_ids(user_id, send_id, at) VALUES (?,?,?)", (user.id, send_id, int(time.time()))).rowcount:
            return None
        row = db.one("SELECT state, result FROM send_ids WHERE user_id=? AND send_id=?", (user.id, send_id))
        if row and row["state"] == "sent":
            return json.loads(row["result"])
        if row and time.monotonic() >= until:
            raise HTTPException(409, "This message is already on its way. Check Sent before sending it again.")
        time.sleep(0.25)


def finish_send(user, send_id, result):
    """Remember the answer. Never raises: the message is out. If this fails the id stays
    claimed, and a repeat is told to check Sent."""
    try:
        db.run("UPDATE send_ids SET state='sent', result=? WHERE user_id=? AND send_id=?", (json.dumps(result), user.id, send_id))
    except Exception as exc:
        log.warning("Couldn't record a sent message: %s", exc)


def release_send(user, send_id):
    """It wasn't sent (it failed, or was taken back): the id may be used again."""
    db.run("DELETE FROM send_ids WHERE user_id=? AND send_id=? AND state!='sent'", (user.id, send_id))


@mail_errors
def send(user, payload, uploads=()):
    """Send a message. With a send_id, a message that was already sent isn't sent again."""
    check_may_send(user)
    send_id = smtp.check_payload(payload).get("send_id")
    if not send_id:
        return _send(user, payload, uploads)
    before = claim_send(user, send_id)
    if before:
        return before
    try:
        res = _send(user, payload, uploads)
    except Exception:
        release_send(user, send_id)
        raise
    finish_send(user, send_id, res)
    return res


def _send(user, payload, uploads=()):
    payload = _with_html(payload)
    acc, be = _backend(user, payload.get("account"))
    if not smtp.recipients_present(payload):
        raise HTTPException(400, "Add at least one recipient")
    files = list(uploads)
    fwd = payload.get("forward_of")
    if fwd and payload.get("include_attachments", True):
        files += _forwarded_attachments(user, fwd)
    limit = int(config.get("app.max_attachment_mb", 25)) * 1024 * 1024
    if sum(len(f[2]) for f in files) > limit:
        raise HTTPException(413, f"Attachments are larger than {limit // 1048576} MB")
    sender = identity(user, acc, payload.get("identity"))
    msg = smtp.build(acc, sender, payload, files)
    for _, result in plugins.call("before_send", Context(user, acc), msg, payload):
        if isinstance(result, str):
            raise HTTPException(400, result)
    # The sending server: the one asked for, else the From address's, else the account's default.
    try:
        refused = smtp.send(acc, msg, payload.get("smtp") if payload.get("smtp") not in (None, "") else (sender.get("smtp") or None))
    except smtp.Unconfirmed as exc:
        try:
            return _unconfirmed(user, acc, be, payload, files, msg)
        except Exception as draft_exc:
            log.warning("Couldn't save an unconfirmed message to Drafts: %s", getattr(draft_exc, "detail", draft_exc))
            raise MailError(f"{exc}. It may have been sent: ask the recipient before you send it again") from exc
    # The message is out. Whatever goes wrong from here on must not look like a failed send,
    # or the same message is sent again.
    warnings = []
    if refused:
        warnings.append("Sent, but not to " + ", ".join(f"{r['email']} ({r['reason']})" for r in refused))
        try:
            _notify_refused(acc, be, msg, refused)
        except Exception as exc:
            log.warning("Couldn't save the notice about refused recipients: %s", exc)
    if config.get("mail.save_sent", True):
        try:
            sent = be.role_folder("sent", create_name="Sent")
            be.append(sent, msg.as_bytes(), ("\\Seen",))
        except Exception as exc:
            log.warning("Couldn't save a sent message to Sent: %s", exc)
            warnings.append(f"Sent, but couldn't save a copy to Sent: {exc}")
    reply = payload.get("reply_of")
    if reply:
        try:
            set_flags(user, reply["account"], reply["folder"], [reply["uid"]], add=["\\Answered"])
        except Exception as exc:
            log.warning("Couldn't mark the message as answered: %s", getattr(exc, "detail", exc))
    if payload.get("draft_uid"):
        try:
            drafts = be.role_folder("drafts")
            if drafts:
                be.delete(drafts, [int(payload["draft_uid"])], trash=drafts)
        except Exception as exc:
            log.warning("Couldn't remove the draft of a sent message: %s", exc)
    plugins.call("after_send", Context(user, acc), msg)
    return {"ok": True, "message_id": msg["Message-ID"], "warning": ". ".join(warnings) or None, "refused": refused}


@mail_errors
def save_draft(user, payload, uploads=()):
    payload = _with_html(smtp.check_payload(payload))
    acc, be = _backend(user, payload.get("account"))
    files, warning = list(uploads), None
    fwd = payload.get("forward_of")
    if fwd and payload.get("include_attachments", True):
        # A draft doesn't remember which message it forwards, so it carries the files itself.
        # When they can't be read, the text is still worth saving.
        try:
            files += _forwarded_attachments(user, fwd)
        except (MailError, HTTPException, KeyError, TypeError, ValueError) as exc:
            log.warning("Draft saved without the forwarded attachments: %s", exc)
            warning = "Draft saved, but without the forwarded attachments"
    msg = smtp.build(acc, identity(user, acc, payload.get("identity")), payload, files)
    drafts = be.role_folder("drafts", create_name="Drafts")
    uid = be.append(drafts, msg.as_bytes(), ("\\Draft", "\\Seen"))
    if payload.get("draft_uid"):
        try:
            be.delete(drafts, [int(payload["draft_uid"])], trash=drafts)
        except MailError:
            pass
    return {"ok": True, "folder": drafts, "uid": uid, "warning": warning}


SENT_WEIGHT = 3          # writing to someone says more than being written to


def suggest_contacts(user, q, limit=8):
    """Address suggestions: plugins' address books first (contact_suggestions hook), then
    the people you wrote to and the people you've had mail from, the most frequent first
    (a message you sent counts three times). Your own addresses are left out."""
    if not q:
        return []
    out, seen = [], set()
    for _, found in plugins.call("contact_suggestions", Context(user, None), q, limit):
        for c in found or []:
            if c.get("email") and c["email"].lower() not in seen:
                seen.add(c["email"].lower())
                out.append({"name": c.get("name") or "", "email": c["email"]})
    accs = accounts.for_user(user.id)
    ids = [a.id for a in accs]
    if not ids or len(out) >= limit:
        return out[:limit]
    own = {a.email.lower() for a in accs} | {(i.get("email") or "").lower() for i in user.prefs.get("identities") or []}
    own.discard("")
    marks, like, needle = ",".join("?" * len(ids)), f"%{q}%", q.casefold()
    found = {}

    def add(name, email, score):
        key = (email or "").lower()
        if not key or key in seen or key in own:
            return
        c = found.setdefault(key, {"name": "", "email": email, "score": 0})
        c["score"] += score
        if name and not c["name"]:
            c["name"] = name

    sent = db.q(f"""SELECT to_addrs FROM messages WHERE account_id IN ({marks}) AND lower(from_addr) IN ({",".join("?" * len(own))})
                    AND to_addrs LIKE ? ORDER BY date DESC LIMIT 2000""", (*ids, *own, like)) if own else []
    for r in sent:
        try:
            people = json.loads(r["to_addrs"] or "[]")
        except ValueError:
            continue
        for x in people:
            if needle in (x.get("email") or "").casefold() or needle in (x.get("name") or "").casefold():
                add(x.get("name") or "", x.get("email") or "", SENT_WEIGHT)
    rows = db.q(
        f"""SELECT from_name AS name, from_addr AS email, COUNT(*) AS n FROM messages
            WHERE account_id IN ({marks}) AND from_addr != '' AND (from_addr LIKE ? OR from_name LIKE ?)
            GROUP BY lower(from_addr) ORDER BY n DESC LIMIT ?""",
        (*ids, like, like, limit * 3))
    for r in rows:
        add(r["name"], r["email"], r["n"])
    for c in sorted(found.values(), key=lambda c: (-c["score"], c["email"].lower()))[:max(0, limit - len(out))]:
        out.append({"name": c["name"], "email": c["email"]})
    return out


# --- passwords and sending servers -------------------------------------------------

SECURITY = ("ssl", "starttls", "none")


def _checked(fn, *args, **kwargs):
    """A sign-in check on input the person typed: failures are a 400 with the reason."""
    try:
        return fn(*args, **kwargs)
    except MailError as exc:
        raise HTTPException(400, str(exc)) from exc


# --- unread counts (GET /api/unread) ---------------------------------------------------

UNREAD_TTL = 60             # seconds a folder's count is answered from memory
NAMES_TTL = 600             # seconds the account's folder names are
MAX_UNREAD_FOLDERS = 20
_unread_cache = {}          # (account id, folder id) -> (time, unread)
_names_cache = {}           # account id -> (time, {name or id: folder id})


def _account_for(user, account):
    """An account by id or address; the first one when none is named."""
    mine = accounts.for_user(user.id)
    if not mine:
        raise HTTPException(400, "No mail account yet")
    if account in (None, ""):
        return mine[0]
    text = str(account).strip()
    found = next((a for a in mine if str(a.id) == text or a.email.lower() == text.lower()), None)
    if not found:
        raise HTTPException(400, f"No account {text}")
    return found


def _folder_names(acc, be, fresh=False):
    hit = _names_cache.get(acc.id)
    if hit and not fresh and time.time() - hit[0] < NAMES_TTL:
        return hit[1]
    names = {}
    for f in be.folders():
        names[f["id"]] = names[f["path"]] = names[f["path"].lower()] = f["id"]
    _names_cache[acc.id] = (time.time(), names)
    return names


@mail_errors
def unread_counts(user, account=None, folders=()):
    """Unread mail in some folders of one account: {"account", "folders": {name: n}, "total"}.
    Folders by name ("Work/Projects") or id; none means the Inbox. Each count is at most a
    minute old, so a dashboard polling it doesn't load the mail server."""
    wanted = list(dict.fromkeys(str(f).strip() for f in folders if str(f).strip())) or ["INBOX"]
    if len(wanted) > MAX_UNREAD_FOLDERS:
        raise HTTPException(400, f"Ask for at most {MAX_UNREAD_FOLDERS} folders")
    acc = _account_for(user, account)
    be = accounts.backend(acc)
    out = {}
    for name in wanted:
        if name.upper() == "INBOX":
            fid = "INBOX"
        else:
            names = _folder_names(acc, be)
            fid = names.get(name) or names.get(name.lower())
            if fid is None:             # made or renamed since: look once more
                names = _folder_names(acc, be, fresh=True)
                fid = names.get(name) or names.get(name.lower())
            if fid is None:
                raise HTTPException(400, f"No folder called {name}")
        hit = _unread_cache.get((acc.id, fid))
        if hit and time.time() - hit[0] < UNREAD_TTL:
            out[name] = hit[1]
        else:
            out[name] = be.unread_count(fid)[0]
            _unread_cache[(acc.id, fid)] = (time.time(), out[name])
    return {"account": acc.id, "folders": out, "total": sum(out.values())}


_quota_cache = {}
QUOTA_TTL = 600             # seconds: the server is asked at most every 10 minutes per account


def quota(user, account_id):
    """How full the mailbox is: {known, used, limit, percent}. known is False when the
    server doesn't say (no QUOTA extension, no limit, or it can't be reached)."""
    acc = accounts.get(user.id, int(account_id))
    hit = _quota_cache.get(acc.id)
    if hit and time.time() - hit[0] < QUOTA_TTL:
        return hit[1]
    try:
        found = accounts.backend(acc).quota()
    except (MailError, BadInput) as exc:
        log.info("Quota of account %s unknown: %s", acc.id, exc)
        found = None
    out = {"account": acc.id, "known": False}
    if found:
        used, limit = found
        out = {"account": acc.id, "known": True, "used": used, "limit": limit, "percent": min(100, round(100 * used / limit))}
    _quota_cache[acc.id] = (time.time(), out)
    return out


def sending(user, account_id):
    """Everything Settings → Accounts shows. Never includes a password."""
    acc = accounts.get(user.id, int(account_id))
    incoming = acc.incoming
    own = acc.smtp
    return {
        "account": acc.id, "email": acc.email, "protocol": acc.protocol, "username": acc.username,
        "incoming": {"host": incoming.get("host") or "", "port": incoming.get("port"), "security": incoming.get("security")},
        "own": {"id": 0, "label": accounts.own_label(acc), "host": own.get("host") or "", "port": own.get("port"),
                "security": own.get("security"), "auth": bool(own.get("auth", True)),
                "username": acc.smtp_username or own.get("username") or acc.username,
                "same_password": acc.smtp_secret is None},
        "servers": [{"id": r["id"], "label": r["label"], "host": r["host"], "port": r["port"], "security": r["security"],
                     "auth": bool(r["auth"]), "username": r["username"] or acc.username, "same_password": r["secret"] is None}
                    for r in accounts.smtp_rows(acc.id)],
        "default": acc.smtp_default,
        "can_add": bool(config.get("mail.user_smtp.enabled", True)),
    }


def change_password(user, account_id, password, current_token=None):
    """The mail (incoming) password changed on the server: check the new one, then keep it.
    Every other session ends: whoever had the old password may have signed in with it."""
    acc = accounts.get(user.id, int(account_id))
    if not password:
        raise HTTPException(400, "Enter the new password")
    verify = acc.tls_verify
    if acc.protocol != "imap":
        raise HTTPException(400, accounts.NO_POP3)
    try:
        imap.connect(acc.incoming, acc.username, password, verify).logout()
    except imap.SignInRefused as exc:
        raise HTTPException(400, f"The mail server didn't accept that password: {exc}") from exc
    except MailError as exc:
        raise HTTPException(503, f"The password wasn't checked or changed here: {exc}") from exc
    accounts.set_password(acc, password)
    imap.pool.drop(acc.id)
    sync.manager.reconnect(user.id, acc.id)
    ended = end_sessions(user.id, keep_token=current_token if user.via == "cookie" else None)
    return {**sending(user, acc.id), "sessions_ended": ended}


# --- API tokens ------------------------------------------------------------------

def api_tokens(user):
    """The person's API tokens, newest last, without the tokens themselves."""
    now = int(time.time())
    out = []
    for r in db.q("SELECT * FROM api_tokens WHERE user_id=? ORDER BY id", (user.id,)):
        level = tokens.level_of(r)
        out.append({"id": r["id"], "name": r["name"], "prefix": r["prefix"], "created_at": r["created_at"],
                    "last_used": r["last_used"], "access": level, "label": tokens.LABELS[level],
                    "can_send": level == "send", "expires_at": r["expires_at"],
                    "expired": bool(r["expires_at"] and r["expires_at"] <= now), "migrated": bool(r["migrated"])})
    return {"tokens": out, "levels": [{"id": k, "label": tokens.LABELS[k]} for k in tokens.LEVELS],
            "max_days": tokens.MAX_DAYS, "allowed": tokens.allowed_most()}


# --- what agents did --------------------------------------------------------------
ACTIVITY_DAYS = 90
_SKIP_ARGS = {"body", "html", "text"}      # never stored: what an agent writes stays out of the log
_pruned = {"at": 0}


def record_activity(user, kind, action, target="", ok=True, detail=""):
    """One line of the activity log: an MCP tool call or a change made with an API token.
    Never raises: the log must not break what it records."""
    if not getattr(user, "token_id", None):
        return
    now = int(time.time())
    try:
        db.run("""INSERT INTO agent_activity(user_id, token_id, token_name, at, kind, action, target, ok, detail)
                  VALUES(?,?,?,?,?,?,?,?,?)""",
               (user.id, user.token_id, user.token_name[:60], now, kind, str(action)[:120], str(target)[:300],
                int(bool(ok)), str(detail)[:300]))
        if now - _pruned["at"] > 3600:          # an hour between clean-ups
            _pruned["at"] = now
            db.run("DELETE FROM agent_activity WHERE at < ?", (now - ACTIVITY_DAYS * 86400,))
    except Exception:  # noqa: BLE001
        log.exception("Activity log write failed")


def record_token_change(user, method, path, query, status):
    """Log a request made with an API token when it changes something (not GET) under /api/.
    Reads aren't logged: agents that poll would drown the log. MCP logs its own tool calls."""
    if method not in SAFE_METHODS and path.startswith("/api/"):
        record_activity(user, "api", f"{method} {path}", query, status < 400, str(status))


def tool_target(args):
    """A short, content-free summary of an MCP call's arguments for the activity log."""
    keep = {k: v for k, v in (args or {}).items() if k not in _SKIP_ARGS}
    return json.dumps(keep, ensure_ascii=False, default=str, separators=(",", ":"))[:300] if keep else ""


def agent_activity(user, limit=100):
    """The newest lines of the activity log, for Settings → API & agents."""
    rows = db.q("""SELECT token_id, token_name, at, kind, action, target, ok, detail FROM agent_activity
                   WHERE user_id=? ORDER BY at DESC, id DESC LIMIT ?""", (user.id, max(1, min(int(limit), 500))))
    return {"items": [dict(r, ok=bool(r["ok"])) for r in rows], "days": ACTIVITY_DAYS}


def new_api_token(user, name, level, days):
    level, expires = tokens.check_level(level), tokens.expires_in(days)
    most = tokens.allowed_most()
    if most is None:
        raise HTTPException(403, "API tokens are turned off by the administrator")
    if tokens.RANK[level] > tokens.RANK[most]:
        raise HTTPException(400, "Your administrator allows only “Counts only” tokens")
    token = "fukumail_" + secrets.token_urlsafe(32)   # older prefixes still work: see legacy.TOKEN_PREFIX
    db.run("""INSERT INTO api_tokens(user_id, name, token_hash, prefix, created_at, can_send, access, expires_at)
              VALUES(?,?,?,?,?,?,?,?)""",
           (user.id, str(name or "").strip()[:60] or "API token", token_hash(token), token[:13], int(time.time()),
            int(level == "send"), level, expires))
    return {"token": token, "access": level, "expires_at": expires}


def renew_api_token(user, token_id, days):
    expires = tokens.expires_in(days)
    if not db.one("SELECT 1 FROM api_tokens WHERE id=? AND user_id=?", (int(token_id), user.id)):
        raise HTTPException(404, "No such token")
    db.run("UPDATE api_tokens SET expires_at=?, migrated=0 WHERE id=? AND user_id=?", (expires, int(token_id), user.id))
    return {"ok": True, "expires_at": expires}


def revoke_api_token(user, token_id):
    """Delete one of the person's API tokens; it stops working at once. A token that isn't
    theirs, or doesn't exist, is left alone."""
    db.run("DELETE FROM api_tokens WHERE id=? AND user_id=?", (int(token_id), user.id))


def _browser_only(user):
    """Sending-server settings decide where the mail password is sent, so a stolen API token
    must not reach them: only a signed-in browser may change them."""
    if user.via != "cookie":
        raise HTTPException(403, "Change sending servers in Settings → Accounts, in the web app")


def _confirm_mail_password(acc, f, existing=None):
    """Sharing the mail password with a server: needs the password itself when the server is
    new, its address changes, or it didn't use the mail password before. Without this, anyone
    holding a session could point a server at a machine they control and read the password."""
    if not f["auth"] or not f["same_password"]:
        return
    if existing is not None and existing["secret"] is None and existing["auth"] \
            and existing["host"] == f["host"] and int(existing["port"]) == f["port"]:
        return
    given = f.get("current_password") or ""
    if not given:
        raise HTTPException(400, "Enter your mail password to use it with this server")
    if not hmac.compare_digest(given.encode(), acc.password.encode()):
        raise HTTPException(400, "That isn't your mail password")


def set_own_smtp(user, account_id, body):
    """Username and password for the account's own SMTP server: the mail password, or its own."""
    _browser_only(user)
    acc = accounts.get(user.id, int(account_id))
    same = bool(body.get("same_password", True))
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    if not same and not password and acc.smtp_secret is None:
        raise HTTPException(400, "Enter the sending password, or use the same password as for reading mail")
    server = acc.smtp
    if server.get("host") and server.get("auth", True):
        trial = password if not same and password else (acc.password if same else accounts.decrypt(acc.smtp_secret))
        _checked(smtp.check, server, username or server.get("username") or acc.username, trial, acc.tls_verify, extra=False)
    accounts.set_own_smtp(acc, "" if username in ("", acc.username) else username, password, same)
    return sending(user, acc.id)


def _public_host(host, port):
    """True when every address of host is public. A relay on the local network may take a
    password without TLS (if the administrator allows private servers); the internet may not.
    This is only the early, friendly answer for the form: smtp.refuse_plaintext_password
    decides on the exact address each connection uses."""
    try:
        net.resolve(host, port, allow_private=False)
    except net.BlockedAddress:
        return False        # private, or not found: the sign-in check reports that
    return True


def _server_fields(acc, body, existing=None):
    if not config.get("mail.user_smtp.enabled", True):
        raise HTTPException(403, "Your administrator doesn't allow adding sending servers")
    host = (body.get("host") or "").strip().lower()
    if not host or any(c in host for c in " /@:"):
        raise HTTPException(400, "Enter the server's name, e.g. smtp.example.com")
    security = body.get("security") or "starttls"
    if security not in SECURITY:
        raise HTTPException(400, "Security must be SSL/TLS, STARTTLS or none")
    try:
        port = int(body.get("port") or (465 if security == "ssl" else 587))
    except (TypeError, ValueError):
        port = 0
    if not 0 < port < 65536:
        raise HTTPException(400, "The port must be a number from 1 to 65535")
    auth = bool(body.get("auth", True))
    if auth and security == "none" and _public_host(host, port):
        raise HTTPException(400, "Signing in without SSL/TLS or STARTTLS would send your password unencrypted "
                                 "over the internet. Choose SSL/TLS or STARTTLS.")
    same = bool(body.get("same_password", False))
    password = body.get("password") or ""
    if auth and not same and not password and (existing is None or existing["secret"] is None):
        raise HTTPException(400, "Enter the password for this server, or use the same password as for reading mail")
    return {"label": (body.get("label") or "").strip()[:60] or host, "host": host, "port": port, "security": security,
            "auth": auth, "username": (body.get("username") or "").strip(), "same_password": same or not auth, "password": password,
            "current_password": body.get("current_password") or ""}


def _check_server(acc, f, existing=None):
    if not f["auth"]:
        trial = ""
    elif f["same_password"]:
        trial = acc.password
    elif f["password"]:
        trial = f["password"]
    else:
        trial = accounts.decrypt(existing["secret"])
    server = {"host": f["host"], "port": f["port"], "security": f["security"], "auth": f["auth"]}
    _checked(smtp.check, server, f["username"] or acc.username, trial, acc.tls_verify,
             bool(config.get("mail.user_smtp.allow_private")))


def add_smtp(user, account_id, body):
    """Adds a sending server after signing in to it once."""
    _browser_only(user)
    acc = accounts.get(user.id, int(account_id))
    f = _server_fields(acc, body)
    _confirm_mail_password(acc, f)
    _check_server(acc, f)
    sid = accounts.save_smtp(acc, f)
    if body.get("default"):
        accounts.set_default_smtp(acc, sid)
    return sending(user, acc.id)


def update_smtp(user, account_id, server_id, body):
    _browser_only(user)
    acc = accounts.get(user.id, int(account_id))
    existing = accounts.smtp_row(acc.id, int(server_id))
    f = _server_fields(acc, body, existing)
    _confirm_mail_password(acc, f, existing)
    _check_server(acc, f, existing)
    accounts.save_smtp(acc, f, int(server_id))
    return sending(user, acc.id)


def delete_smtp(user, account_id, server_id):
    _browser_only(user)
    acc = accounts.get(user.id, int(account_id))
    accounts.delete_smtp(acc, int(server_id))
    return sending(user, acc.id)


def default_smtp(user, account_id, server_id):
    _browser_only(user)
    acc = accounts.get(user.id, int(account_id))
    accounts.set_default_smtp(acc, int(server_id or 0))
    return sending(user, acc.id)


# --- where you're signed in ------------------------------------------------------

def _browser_session(user):
    if user.via != "cookie":
        raise HTTPException(403, "Manage where you're signed in from the web app")


def sessions(user, current_token=None):
    """The person's browser sessions, newest first, without their tokens. `current` marks
    the one asking."""
    _browser_session(user)
    from .security import token_hash
    mine = token_hash(current_token) if current_token else None
    rows = db.q("""SELECT token_hash, created_at, expires_at, user_agent FROM sessions
                   WHERE user_id=? AND kind='user' AND expires_at>? ORDER BY created_at DESC""",
                (user.id, int(time.time())))
    return [{"created_at": r["created_at"], "expires_at": r["expires_at"], "user_agent": r["user_agent"] or "",
             "current": r["token_hash"] == mine} for r in rows]


def user_for_sign_in(email, protocol, incoming):
    """The id of the FukuMail user for an address whose mail password was just accepted, or
    None for someone new.

    The administrator's server accepted this address, but its FukuMail user was made through
    a server someone typed (which may take any password): that user is removed, so nothing
    they set up (API tokens, sending servers, a second step) carries over, and None is
    returned. Called before the second step, which that user may have turned on too."""
    existing = db.one("SELECT id FROM users WHERE email=?", (email,))
    if not existing:
        return None
    if not incoming and accounts.typed_elsewhere(email, protocol):
        log.warning("%s signed in through the configured server; removing the FukuMail user made "
                    "for it through a server typed at sign-in", email)
        remove_user(existing["id"])
        return None
    return existing["id"]


def finish_sign_in(existing_id, email, username, protocol, password, incoming, smtp_cfg, smtp_password=None):
    """Store a sign-in that passed every check: the user (made on first sign-in), the account
    with its encrypted passwords, and a fresh mail connection. Returns the user id.

    A different password than the one stored means the old one may have leaked, so whoever
    signed in with it is signed out."""
    if existing_id and mail_password_changed(existing_id, email, password):
        end_sessions(existing_id)
    now = int(time.time())
    db.run("INSERT INTO users(email, created_at, last_login) VALUES(?,?,?) "
           "ON CONFLICT(email) DO UPDATE SET last_login=excluded.last_login", (email, now, now))
    user_id = db.one("SELECT id FROM users WHERE email=?", (email,))["id"]
    accounts.save(user_id, email, username, protocol, password, incoming, smtp_cfg, smtp_password or None)
    account_id = db.one("SELECT id FROM accounts WHERE user_id=? AND email=?", (user_id, email))["id"]
    imap.pool.drop(account_id)
    sync.manager.reconnect(user_id, account_id)
    return user_id


def second_step(user_id, protocol, incoming, username, code):
    """'' when the sign-in may go ahead, else what to ask for (a code is needed, or that one
    was wrong). The second step belongs to the mailbox, not to the address: an address of its
    own that reaches the same mailbox (see accounts.same_mailbox_users) needs a code too. One
    with its own step takes only its own code; one without takes the code of any user who
    turned the step on for that mailbox. Plugins answer code '' without side effects."""
    others = [u for u in accounts.same_mailbox_users(protocol, incoming, username) if u != user_id]
    own = plugins.login_check(user_id, "") if user_id else ""
    guarded = [user_id] if own else [u for u in others if plugins.login_check(u, "")]
    if not guarded:
        return ""
    if not code:
        return own or plugins.login_check(guarded[0], "")
    need = ""
    for uid in guarded:
        need = plugins.login_check(uid, code)
        if not need:
            return ""
    return need


def end_sessions(user_id, keep_token=None):
    """Signs the person out everywhere, except the session `keep_token` (if given).
    Returns how many sessions ended."""
    from .security import token_hash
    if keep_token:
        cur = db.run("DELETE FROM sessions WHERE user_id=? AND kind='user' AND token_hash!=?",
                     (user_id, token_hash(keep_token)))
    else:
        cur = db.run("DELETE FROM sessions WHERE user_id=? AND kind='user'", (user_id,))
    return cur.rowcount


def remove_user(user_id):
    """Forgets a person: stored passwords, sessions, tokens, tags, the header cache and what
    plugins keep for them (tables that reference users go with the row; `user_removed` lets
    plugins clear what they keep per account). Mail on the server is untouched."""
    ids = [r["id"] for r in db.q("SELECT id FROM accounts WHERE user_id=?", (user_id,))]
    for aid in ids:
        db.run("DELETE FROM messages WHERE account_id=?", (aid,))
        if db.one("SELECT 1 FROM sqlite_master WHERE name='local_messages'"):    # POP3 mail, before 0.31
            db.run("DELETE FROM local_messages WHERE account_id=?", (aid,))
        db.run("DELETE FROM folder_state WHERE account_id=?", (aid,))
        db.run("DELETE FROM messages_recheck WHERE account_id=?", (aid,))
        imap.pool.drop(aid)
        forget_account(aid)
    # Account ids can be given out again, so per-account plugin data must go now.
    plugins.call("user_removed", user_id, ids)
    db.run("DELETE FROM sessions WHERE user_id=? AND kind='user'", (user_id,))
    db.run("DELETE FROM message_tags WHERE user_id=?", (user_id,))
    db.run("DELETE FROM plugin_data WHERE user_id=?", (user_id,))
    db.run("DELETE FROM users WHERE id=?", (user_id,))


def forget_account(account_id):
    """Drops what is kept in memory for an account: SQLite may give its id to the next
    account made, which must not see this one's mail, folders or counts. Its IDLE watcher
    stops too, so it can't fill the reused id's cache from the old server."""
    raw_cache.drop_account(account_id)
    _names_cache.pop(account_id, None)
    _quota_cache.pop(account_id, None)
    for key in [k for k in _unread_cache if k[0] == account_id]:
        _unread_cache.pop(key, None)
    sync.manager.forget(account_id)
    imap.refused_passwords.forget(account_id)


def sign_out_others(user, current_token):
    """"Sign out everywhere else": every other browser session ends. API tokens stay (they
    are listed, and revoked, in Settings → API & agents)."""
    _browser_session(user)
    return {"ok": True, "ended": end_sessions(user.id, keep_token=current_token)}


def mail_password_changed(user_id, email, password):
    """True when `password` differs from the one stored for this address (or none can be
    read). A new password means the old one may have leaked: other sessions should end."""
    acc = next((a for a in accounts.for_user(user_id) if a.email.lower() == email.lower()), None)
    if acc is None:
        return False
    try:
        return not hmac.compare_digest(acc.password.encode(), password.encode())
    except Exception:  # noqa: BLE001 - unreadable (APP_SECRET changed): treat as changed
        return True

