"""Pin to top: keep a few messages at the top of their folder until you unpin them.

A pin names the message by its Message-ID (UIDs change when a server renumbers a folder),
or by its UID when it has none. Pinned messages that are no longer in the folder are
hidden, and forgotten once the folder is fully cached and they still aren't there.
"""
import time

from fastapi import Body, Depends, HTTPException

from fukumail import db, service
from fukumail.mail import accounts, cache, imap
from fukumail.security import current_user

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_pin_messages (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL,
    folder TEXT NOT NULL,
    ref TEXT NOT NULL,                  -- the Message-ID, or "uid:<n>" for a message without one
    pinned INTEGER NOT NULL,
    PRIMARY KEY (user_id, account_id, folder, ref)
);
"""
MAX_PINS = 50                           # per person; pinning more unpins the oldest


def _ref(row):
    return row["msgid"] or f"uid:{row['uid']}"


def _row(account_id, folder, uid):
    return db.one("SELECT * FROM messages WHERE account_id=? AND folder=? AND uid=?", (int(account_id), folder, int(uid)))


def _find(account_id, folder, ref):
    """The cached message a pin names, or None."""
    if ref.startswith("uid:"):
        return _row(account_id, folder, ref[4:]) if ref[4:].isdigit() else None
    return db.one("SELECT * FROM messages WHERE account_id=? AND folder=? AND msgid=? ORDER BY uid DESC LIMIT 1",
                  (int(account_id), folder, ref))


def _message(user, account_id, folder, uid):
    accounts.get(user.id, int(account_id))                 # 404 for an account that isn't theirs
    row = _row(account_id, folder, uid)
    if not row:
        raise HTTPException(404, "That message isn't here any more. Refresh and try again")
    return row


def is_pinned(user_id, account_id, folder, uid):
    row = _row(account_id, folder, uid)
    return bool(row) and db.one("SELECT 1 FROM plugin_pin_messages WHERE user_id=? AND account_id=? AND folder=? AND ref=?",
                                (user_id, int(account_id), folder, _ref(row))) is not None


def pin(user, account_id, folder, uid, pinned=True):
    row = _message(user, account_id, folder, uid)
    key = (user.id, int(account_id), folder, _ref(row))
    if not pinned:
        db.run("DELETE FROM plugin_pin_messages WHERE user_id=? AND account_id=? AND folder=? AND ref=?", key)
        return {"ok": True, "pinned": False}
    db.run("INSERT OR REPLACE INTO plugin_pin_messages (user_id, account_id, folder, ref, pinned) VALUES (?,?,?,?,?)",
           (*key, int(time.time())))
    db.run("""DELETE FROM plugin_pin_messages WHERE user_id=? AND rowid NOT IN
              (SELECT rowid FROM plugin_pin_messages WHERE user_id=? ORDER BY pinned DESC, rowid DESC LIMIT ?)""",
           (user.id, user.id, MAX_PINS))
    return {"ok": True, "pinned": True}


def pinned_items(user, account_id, folder):
    """The pinned messages of one folder, most recently pinned first, as list items."""
    accounts.get(user.id, int(account_id))
    pins = db.q("SELECT ref FROM plugin_pin_messages WHERE user_id=? AND account_id=? AND folder=? ORDER BY pinned DESC, rowid DESC",
                (user.id, int(account_id), folder))
    items, gone = [], []
    for p in pins:
        row = _find(account_id, folder, p["ref"])
        if row:
            items.append(cache.row_to_item(row, int(account_id)))
        else:
            gone.append(p["ref"])
    if gone and imap.folder_complete(int(account_id), folder):    # moved or deleted: forget it
        marks = ",".join("?" * len(gone))
        db.run(f"DELETE FROM plugin_pin_messages WHERE user_id=? AND account_id=? AND folder=? AND ref IN ({marks})",
               (user.id, int(account_id), folder, *gone))
    tags = service.tags_by_msgid(user.id, [i["msgid"] for i in items])
    for i in items:
        i["tags"] = tags.get(i["msgid"], [])
    return items


def _which(data):
    try:
        return int(data["account"]), str(data["folder"]), int(data["uid"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, "Say which message: account, folder and uid") from exc


def register(api):
    db.conn().executescript(SCHEMA)

    @api.hook("message_view")
    def view(ctx, parsed, msg):
        return {"pinned": is_pinned(ctx.user.id, msg["account"], msg["folder"], msg["uid"])}

    @api.router.get("/pinned")                 # → GET /api/plugins/pin/pinned?account=1&folder=INBOX
    def get_pinned(account: int, folder: str, user=Depends(current_user)):
        return {"items": pinned_items(user, account, folder)}

    @api.router.post("/pin")
    def post_pin(body: dict = Body(...), user=Depends(current_user)):
        return pin(user, *_which(body), pinned=body.get("pinned", True) is not False)

    @api.mcp_tool("pin_message", "Pin a message to the top of its folder, or unpin it (pin: false). "
                  "Pinned messages stay above the others until they are unpinned.",
                  {"type": "object", "properties": {"account": {"type": "integer"}, "folder": {"type": "string"},
                                                    "uid": {"type": "integer"},
                                                    "pin": {"type": "boolean", "default": True}},
                   "required": ["account", "folder", "uid"]})
    def mcp_pin(user, args):
        return pin(user, *_which(args), pinned=args.get("pin", True) is not False)

    @api.mcp_tool("list_pinned", "List the messages pinned to the top of a folder, most recently pinned first.",
                  {"type": "object", "properties": {"account": {"type": "integer"}, "folder": {"type": "string"}},
                   "required": ["account", "folder"]}, access="read")
    def mcp_list(user, args):
        try:
            account, folder = int(args["account"]), str(args["folder"])
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(400, "Say which folder: account and folder") from exc
        return [{"account": i["account"], "folder": i["folder"], "uid": i["uid"], "date": i["date"],
                 "from": i["from"], "subject": i["subject"], "seen": i["seen"]} for i in pinned_items(user, account, folder)]
