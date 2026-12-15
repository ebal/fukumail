"""VIP senders: a short list of people who matter. Their mail is marked in the list, the
sidebar's VIP view shows their mail in every Inbox, and push notifications can be limited to
them. Addresses are kept lower-case; a sender is a VIP when the From address matches.
"""
import re
import time

from fastapi import Body, Depends, HTTPException

from fukumail import db
from fukumail.plugins import Storage
from fukumail.security import current_user

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_vip_senders (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    email TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    added INTEGER NOT NULL,
    PRIMARY KEY (user_id, email)
);
"""
# A few people, not an address book: the VIP view is one search with every address in it.
MAX_VIPS = 40
EMAIL = re.compile(r"^[^\s@<>()\"',;:]{1,64}@[^\s@<>()\"',;:]{1,190}$")


def clean_email(value):
    email = str(value or "").strip().lower()
    if not EMAIL.match(email):
        raise HTTPException(400, "That doesn't look like an email address")
    return email


def listing(user_id):
    return [dict(r) for r in db.q("SELECT email, name, added FROM plugin_vip_senders WHERE user_id=? ORDER BY name COLLATE NOCASE, email",
                                  (user_id,))]


def vips(user_id, emails=None):
    """The VIP addresses of this person (or which of `emails` are VIPs), lower-case."""
    if emails is None:
        return {r["email"] for r in db.q("SELECT email FROM plugin_vip_senders WHERE user_id=?", (user_id,))}
    wanted = {str(e or "").lower() for e in emails if e}
    if not wanted:
        return set()
    marks = ",".join("?" * len(wanted))
    return {r["email"] for r in db.q(f"SELECT email FROM plugin_vip_senders WHERE user_id=? AND email IN ({marks})", (user_id, *wanted))}


def set_vip(user, email, vip=True, name=""):
    email = clean_email(email)
    if not vip:
        if not db.run("DELETE FROM plugin_vip_senders WHERE user_id=? AND email=?", (user.id, email)).rowcount:
            raise HTTPException(404, "That sender isn't a VIP")
        return {"ok": True, "email": email, "vip": False}
    exists = db.one("SELECT 1 FROM plugin_vip_senders WHERE user_id=? AND email=?", (user.id, email))
    if not exists and db.one("SELECT COUNT(*) n FROM plugin_vip_senders WHERE user_id=?", (user.id,))["n"] >= MAX_VIPS:
        raise HTTPException(400, f"You can have up to {MAX_VIPS} VIPs. Remove one first")
    name = str(name or "").strip()[:120]
    if exists:
        if name:
            db.run("UPDATE plugin_vip_senders SET name=? WHERE user_id=? AND email=?", (name, user.id, email))
    else:
        db.run("INSERT INTO plugin_vip_senders (user_id, email, name, added) VALUES (?,?,?,?)", (user.id, email, name, int(time.time())))
    return {"ok": True, "email": email, "vip": True}


def push_filter(user_id, rows):
    """For push: with "only VIPs" on, keep the rows from VIPs; otherwise all of them."""
    if not settings_of(user_id).get("push_only"):
        return rows
    mine = vips(user_id, [r["from_addr"] for r in rows])
    return [r for r in rows if (r["from_addr"] or "").lower() in mine]


def settings_of(user_id):
    return Storage("vip", user_id).get("settings") or {}


def register(api):
    db.conn().executescript(SCHEMA)
    api.export(push_filter=push_filter)            # push asks before it notifies

    @api.hook("message_view")
    def view(ctx, parsed, msg):
        sender = ((msg.get("from") or {}).get("email") or "").lower()
        return {"email": sender, "vip": bool(sender and vips(ctx.user.id, [sender]))} if sender else None

    @api.router.get("/")                           # → GET /api/plugins/vip/
    def get_all(user=Depends(current_user)):
        return {"vips": listing(user.id), "max": MAX_VIPS, "push_only": bool(settings_of(user.id).get("push_only"))}

    @api.router.post("/set")
    def post_set(body: dict = Body(...), user=Depends(current_user)):
        return set_vip(user, body.get("email"), body.get("vip", True) is not False, body.get("name") or "")

    @api.router.post("/settings")
    def post_settings(body: dict = Body(...), user=Depends(current_user)):
        store = api.storage(user.id)
        mine = dict(store.get("settings") or {})
        if "push_only" in body:
            mine["push_only"] = bool(body["push_only"])
        store.set("settings", mine)
        return {"ok": True, **mine}

    @api.mcp_tool("list_vips", "List the person's VIP senders (people whose mail matters most).", {"type": "object", "properties": {}},
                  access="read")
    def mcp_list(user, args):
        return listing(user.id)

    @api.mcp_tool("set_vip", "Add a sender to the VIP list, or remove one (vip: false). VIP mail is marked in the list "
                  "and can be the only mail that sends push notifications.",
                  {"type": "object", "properties": {"email": {"type": "string"}, "name": {"type": "string"},
                                                    "vip": {"type": "boolean", "default": True}},
                   "required": ["email"]})
    def mcp_set(user, args):
        return set_vip(user, args.get("email"), args.get("vip", True) is not False, args.get("name") or "")
