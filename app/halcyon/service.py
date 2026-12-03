"""Mail operations shared by the web UI's REST API and the MCP server."""
import json
import threading
from collections import OrderedDict
from dataclasses import dataclass

from fastapi import HTTPException

from . import db
from .config import config
from .mail import accounts, cache, imap, parse, query, smtp, sync
from .mail.imap import MailError
from .plugins import plugins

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
    def __init__(self, size=40):
        self.size, self.data, self.lock = size, OrderedDict(), threading.Lock()

    def get(self, key):
        with self.lock:
            if key in self.data:
                self.data.move_to_end(key)
                return self.data[key]
        return None

    def put(self, key, value):
        with self.lock:
            self.data[key] = value
            self.data.move_to_end(key)
            while len(self.data) > self.size:
                self.data.popitem(last=False)

    def drop(self, account_id, folder, uids):
        with self.lock:
            for uid in uids:
                self.data.pop((account_id, folder, int(uid)), None)

    def drop_folder(self, account_id, folder):
        with self.lock:
            for key in [k for k in self.data if k[0] == account_id and k[1] == folder]:
                del self.data[key]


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
    acc = accounts.get(user.id, int(account_id))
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


def create_tag(user, name, color=None):
    name = (name or "").strip()[:40]
    if not name:
        raise HTTPException(400, "Tag name is required")
    if color is None:
        color = (db.one("SELECT COUNT(*) AS n FROM tags WHERE user_id=?", (user.id,))["n"]) % 8
    db.run("INSERT OR IGNORE INTO tags(user_id, name, color) VALUES(?,?,?)", (user.id, name, int(color)))
    return dict(db.one("SELECT id, name, color FROM tags WHERE user_id=? AND name=?", (user.id, name)))


def _tag_id(user, ref):
    """A tag by id or by name; names are created on first use (handy for agents)."""
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        row = db.one("SELECT id FROM tags WHERE id=? AND user_id=?", (int(ref), user.id))
        if not row:
            raise HTTPException(404, f"Tag {ref} not found")
        return row["id"]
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
        tid = _tag_id(user, ref)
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
    return imap.utf7_encode(name) if acc.protocol == "imap" else name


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
def list_messages(user, account_id, folder, offset=0, limit=50, q=""):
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
    result = be.list(folder, offset, limit, q or "", fulltext=_fulltext(user))
    if acc.protocol == "imap" and not q and not imap.folder_complete(acc.id, folder):
        sync.manager.nudge(acc, folder)   # cache the whole folder, so next time it opens from the cache
    _with_tags(user, result["items"])
    return result


def _tag_name(user, tag_id):
    row = db.one("SELECT name FROM tags WHERE id=? AND user_id=?", (int(tag_id), user.id))
    if not row:
        raise HTTPException(404, "Tag not found")
    return '"' + row["name"] + '"' if " " in row["name"] else row["name"]


def _list_unified(user, offset, limit, q, role="inbox"):
    """One list over the same kind of folder (inbox, sent, archive, ...) in every account."""
    merged, total, errors = [], 0, []
    for acc in accounts.for_user(user.id):
        be = accounts.backend(acc)
        try:
            target = action_folder(user, acc, be, role) if role in ACTION_ROLES else be.role_folder(role)
            if role == "inbox":
                target = target or "INBOX"
            if not target:
                continue
            res = be.list(target, 0, offset + limit, q or "", fulltext=_fulltext(user))
        except MailError as exc:
            errors.append(f"{acc.email}: {exc}")
            continue
        merged += res["items"]
        total += res["total"]
    merged.sort(key=lambda i: i["date"], reverse=True)
    items = _with_tags(user, merged[offset:offset + limit])
    return {"total": total, "items": items, "errors": errors}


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
           f"frame-ancestors 'self'")
    return parse.EMAIL_FRAME.format(body=body), csp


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
    or their account address. Returns {"name", "email", "reply_to"}."""
    default = {"name": _display_name(user), "email": acc.email, "reply_to": ""}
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
        return {"name": found.get("name") or default["name"], "email": acc.email, "reply_to": found.get("reply_to") or ""}
    policy = config.get("mail.identities") or {}
    if not policy.get("enabled", True):
        raise HTTPException(403, "Sending from other addresses is turned off by the administrator")
    allowed = [d.lower().lstrip("@") for d in policy.get("allowed_domains") or []]
    if allowed and email.rsplit("@", 1)[-1].lower() not in allowed:
        raise HTTPException(403, f"{email} isn't in a domain you may send from")
    return {"name": found.get("name") or "", "email": email, "reply_to": found.get("reply_to") or ""}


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


@mail_errors
def send(user, payload, uploads=()):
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
    msg = smtp.build(acc, identity(user, acc, payload.get("identity")), payload, files)
    for _, result in plugins.call("before_send", Context(user, acc), msg, payload):
        if isinstance(result, str):
            raise HTTPException(400, result)
    smtp.send(acc, msg)
    warning = None
    if config.get("mail.save_sent", True):
        try:
            sent = be.role_folder("sent", create_name="Sent")
            be.append(sent, msg.as_bytes(), ("\\Seen",))
        except MailError as exc:
            warning = f"Sent, but couldn't save a copy to Sent: {exc}"
    reply = payload.get("reply_of")
    if reply:
        try:
            set_flags(user, reply["account"], reply["folder"], [reply["uid"]], add=["\\Answered"])
        except HTTPException:
            pass
    if payload.get("draft_uid"):
        try:
            drafts = be.role_folder("drafts")
            if drafts:
                be.delete(drafts, [int(payload["draft_uid"])], trash=drafts)
        except MailError:
            pass
    plugins.call("after_send", Context(user, acc), msg)
    return {"ok": True, "message_id": msg["Message-ID"], "warning": warning}


@mail_errors
def save_draft(user, payload, uploads=()):
    acc, be = _backend(user, payload.get("account"))
    msg = smtp.build(acc, identity(user, acc, payload.get("identity")), payload, list(uploads))
    drafts = be.role_folder("drafts", create_name="Drafts")
    uid = be.append(drafts, msg.as_bytes(), ("\\Draft", "\\Seen"))
    if payload.get("draft_uid"):
        try:
            be.delete(drafts, [int(payload["draft_uid"])], trash=drafts)
        except MailError:
            pass
    return {"ok": True, "folder": drafts, "uid": uid}


def suggest_contacts(user, q, limit=8):
    """Address suggestions: plugins' address books first (contact_suggestions hook),
    then people you've had mail from, most frequent first."""
    if not q:
        return []
    out, seen = [], set()
    for _, found in plugins.call("contact_suggestions", Context(user, None), q, limit):
        for c in found or []:
            if c.get("email") and c["email"].lower() not in seen:
                seen.add(c["email"].lower())
                out.append({"name": c.get("name") or "", "email": c["email"]})
    ids = [a.id for a in accounts.for_user(user.id)]
    if not ids or len(out) >= limit:
        return out[:limit]
    marks = ",".join("?" * len(ids))
    rows = db.q(
        f"""SELECT from_name AS name, from_addr AS email, COUNT(*) AS n FROM messages
            WHERE account_id IN ({marks}) AND from_addr != '' AND (from_addr LIKE ? OR from_name LIKE ?)
            GROUP BY lower(from_addr) ORDER BY n DESC LIMIT ?""",
        (*ids, f"%{q}%", f"%{q}%", limit))
    for r in rows:
        if r["email"].lower() not in seen and len(out) < limit:
            seen.add(r["email"].lower())
            out.append({"name": r["name"], "email": r["email"]})
    return out
