"""Conversations: find every message of a thread across folders.

The header cache stores a thread key per message (the root Message-ID from References,
else In-Reply-To, else its own id), so a thread is one indexed lookup. Messages are only
found once they have been listed or indexed (the local-index plugin indexes everything).
"""
from fastapi import Depends, HTTPException

from fukumail import db
from fukumail.mail import accounts, cache
from fukumail.security import current_user


def thread_messages(user_id, account_id, folder, uid, limit=60):
    ids = [a.id for a in accounts.for_user(user_id)]
    if int(account_id) not in ids:
        raise HTTPException(404, "Account not found")
    row = db.one("SELECT thread, msgid, subject FROM messages WHERE account_id=? AND folder=? AND uid=?",
                 (int(account_id), folder, int(uid)))
    if not row:
        return []
    key = row["thread"] or row["msgid"]
    marks = ",".join("?" * len(ids))
    rows = db.q(f"""SELECT * FROM messages WHERE account_id IN ({marks})
                    AND (thread=? OR msgid=?) ORDER BY date ASC LIMIT ?""",
                (*ids, key, key, int(limit)))
    seen, out = set(), []
    for r in rows:
        # the same message can sit in two folders (e.g. a copy in Archive); keep one
        if r["msgid"] in seen:
            continue
        seen.add(r["msgid"])
        out.append(cache.row_to_item(r))
    return out


def register(api):
    @api.router.get("/thread")
    def thread(account: int, folder: str, uid: int, user=Depends(current_user)):
        limit = int(api.settings.get("max_messages") or 30) + 1
        return {"messages": thread_messages(user.id, account, folder, uid, limit)}

    @api.mcp_tool("get_conversation",
                  "List every message in the same conversation (thread) as one message, oldest first, "
                  "across folders including Sent. Use read_message for the text of each.",
                  {"type": "object", "properties": {"account": {"type": "integer"}, "folder": {"type": "string"},
                                                    "uid": {"type": "integer"}},
                   "required": ["account", "folder", "uid"]}, access="read")
    def get_conversation(user, args):
        items = thread_messages(user.id, args["account"], args["folder"], args["uid"])
        return [{"account": i["account"], "folder": i["folder"], "uid": i["uid"], "date": i["date"],
                 "from": i["from"], "subject": i["subject"], "snippet": i["snippet"]} for i in items]
