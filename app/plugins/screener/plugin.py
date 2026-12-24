"""Screener: mail from people you have never exchanged mail with waits in a "New senders"
folder instead of the Inbox, until you decide.

- Let in: their waiting mail moves to the Inbox, and later mail from them stays there.
- Screen out: their mail goes to Junk. With the Sieve plugin on and a filter server, a
  filter does it on the mail server, so it works with FukuMail closed and on every device.
  Without one, FukuMail moves their new mail to Junk when it syncs.

Someone is known when you have mail from them (outside New senders and Junk), you wrote
to them, they are in your address book, or they are you. Each person turns the screener
on in Settings; it acts only on unread mail that arrives after that. IMAP accounts only.

A whole domain can be let in too: the decision is kept as "@example.org", and a decision
about one address of it wins. Big free-mail domains can't be, as that would let in nearly
everyone.
"""
import hashlib
import json
import logging
import re
import threading
import time

from fastapi import Body, Depends, HTTPException

from fukumail import db, service
from fukumail.mail import accounts, cache
from fukumail.mail.sync import sync_and_notify
from fukumail.plugins import Storage, plugins
from fukumail.security import _load_user, browser_user, current_user

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_screener_senders (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    email TEXT NOT NULL,                      -- lower case
    name TEXT NOT NULL DEFAULT '',
    decision TEXT NOT NULL,                   -- in | out
    decided INTEGER NOT NULL,
    filters TEXT NOT NULL DEFAULT '[]',       -- account ids holding a Sieve rule for it
    moved TEXT NOT NULL DEFAULT '[]',         -- [[account, folder, uid]] the decision moved, for Undo
    PRIMARY KEY (user_id, email)
);
"""

FOLDER = "New senders"
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DOMAIN = re.compile(r"^@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}$")
FREEMAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com", "yahoo.com",
            "ymail.com", "icloud.com", "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "pm.me",
            "gmx.com", "gmx.net", "gmx.de", "web.de", "mail.com", "mail.ru", "yandex.com", "yandex.ru",
            "zoho.com", "tutanota.com", "tuta.io", "fastmail.com", "hey.com", "qq.com", "163.com", "126.com",
            "yahoo.co.uk", "yahoo.gr", "hotmail.co.uk", "outlook.gr", "hotmail.gr", "windowslive.com"}
MAX_BATCH = 200
SLACK = 600                     # a Date header a few minutes before turning it on still counts
_locks, _locks_lock = {}, threading.Lock()


def _lock(user_id):
    """One change at a time for each person. Not one for everybody: the work under it talks to
    their mail server, and a slow one must not keep the others waiting."""
    with _locks_lock:
        return _locks.setdefault(user_id, threading.RLock())


log = logging.getLogger("fukumail.plugin.screener")


def norm(email):
    return str(email or "").strip().lower()


def check_email(email):
    email = norm(email)
    if not EMAIL.match(email):
        raise HTTPException(400, "That isn't an email address")
    return email


def domain_of(email):
    """The domain someone could let in for this address: '' for free-mail domains."""
    d = norm(email).rpartition("@")[2]
    return "" if not d or d in FREEMAIL else d


def check_who(text):
    """An address, or a whole domain written as "@example.org"."""
    text = norm(text)
    if not text.startswith("@"):
        return check_email(text)
    if not DOMAIN.match(text):
        raise HTTPException(400, "That isn't a domain such as @example.org")
    if text[1:] in FREEMAIL:
        raise HTTPException(400, f"Everyone at {text[1:]} would be nearly everyone: let people in one at a time")
    return text


def imap_accounts(user_id):
    return [a for a in accounts.for_user(user_id) if a.protocol == "imap"]


def folder_id(be):
    """The New senders folder's id, made if missing."""
    for f in be.folders():
        last = (f.get("name") or f["id"]).split(f.get("delim") or "/")[-1]
        if last.lower() == FOLDER.lower() or f["id"].lower() == FOLDER.lower():
            return f["id"]
    return be.create_folder(FOLDER)


def junk_id(be):
    return be.role_folder("junk", "Junk")


# --- who is known -----------------------------------------------------------------

def own_addresses(user):
    own = {norm(user.email)}
    own |= {norm(i.get("email")) for i in (user.prefs.get("identities") or []) if isinstance(i, dict)}
    for a in accounts.for_user(user.id):
        own |= {norm(a.email), norm(a.username) if "@" in (a.username or "") else ""}
    own.discard("")
    return own


def _in_address_book(user, acc, email):
    try:
        for _pid, found in plugins.call("contact_suggestions", service.Context(user, acc), email, 5):
            if any(norm(c.get("email")) == email for c in found or [] if isinstance(c, dict)):
                return True
    except Exception:       # an address book that is down must not stop the screener
        return False
    return False


def is_known(user, acc, email, own, skip=(), new_uids=()):
    """True when the person has exchanged mail with `email` before.
    `skip`: folder ids of `acc` that don't count (New senders, Junk); `new_uids`: the Inbox
    messages being screened, which don't count either."""
    if not email or email in own:
        return True
    skip_sql = "".join(" AND NOT (m.account_id=? AND m.folder=?)" for _ in skip)
    new_sql = f" AND NOT (m.account_id=? AND m.folder='INBOX' AND m.uid IN ({','.join('?' * len(new_uids))}))" if new_uids else ""
    params = [user.id, email]
    for f in skip:
        params += [acc.id, f]
    if new_uids:
        params += [acc.id, *new_uids]
    if db.one(f"""SELECT 1 FROM messages m JOIN accounts a ON a.id=m.account_id
                  WHERE a.user_id=? AND m.from_addr=? COLLATE NOCASE{skip_sql}{new_sql} LIMIT 1""", params):
        return True
    mine = sorted(own)
    if mine and db.one(f"""SELECT 1 FROM messages m JOIN accounts a ON a.id=m.account_id
                           WHERE a.user_id=? AND lower(m.from_addr) IN ({','.join('?' * len(mine))})
                             AND m.to_addrs LIKE ? ESCAPE '\\' LIMIT 1""",
                       [user.id, *mine, '%"' + email.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + '"%']):
        return True
    return _in_address_book(user, acc, email)


def decision(user_id, email):
    """'in', 'out' or None: the address's own decision, else its domain's."""
    email = norm(email)
    row = db.one("SELECT decision FROM plugin_screener_senders WHERE user_id=? AND email=?", (user_id, email))
    if not row and "@" in email:
        row = db.one("SELECT decision FROM plugin_screener_senders WHERE user_id=? AND email=?",
                     (user_id, "@" + email.rpartition("@")[2]))
    return row["decision"] if row else None


# --- sorting new mail ---------------------------------------------------------------

def screen_new(user, acc, be, count, since):
    """Look at the `count` Inbox messages that just came (and any that came since): hold first-time senders in New senders,
    send screened-out senders to Junk. Returns {"held": n, "junked": n}."""
    first = cache.first_new_uid(accounts_store(user.id), acc.id, "INBOX", count)
    rows = db.q("""SELECT uid, from_addr, flags, date FROM messages WHERE account_id=? AND folder='INBOX'
                   AND uid>=? ORDER BY uid DESC LIMIT ?""", (acc.id, first, MAX_BATCH))
    fresh = [r for r in rows if "\\Seen" not in (r["flags"] or "") and (r["date"] or 0) >= since - SLACK]
    if not fresh:
        return {"held": 0, "junked": 0}
    new_uids = [r["uid"] for r in rows]
    own = own_addresses(user)
    held, junked, verdicts, skip = [], [], {}, None
    for r in fresh:
        email = norm(r["from_addr"])
        if email not in verdicts:
            said = decision(user.id, email)
            if said == "in":
                verdicts[email] = "inbox"
            elif said == "out":
                verdicts[email] = "junk"
            else:
                if skip is None:
                    skip = [f for f in (folder_id(be), junk_id(be)) if f]
                verdicts[email] = "inbox" if is_known(user, acc, email, own, skip, new_uids) else "hold"
        (held if verdicts[email] == "hold" else junked if verdicts[email] == "junk" else []).append(r["uid"])
    if held:
        dest = folder_id(be)
        accounts_store(user.id).set(f"folder:{acc.id}", dest)
        service.move(user, acc.id, "INBOX", held, dest)
    if junked:
        service.move(user, acc.id, "INBOX", junked, junk_id(be))
    if held or junked:
        sync_and_notify(acc, "INBOX", be)
    return {"held": len(held), "junked": len(junked)}


def accounts_store(user_id):
    return Storage("screener", user_id)


# --- waiting senders ----------------------------------------------------------------

def waiting(user, sync=True):
    """People waiting in New senders, newest first, with their messages."""
    out = {}
    for acc in imap_accounts(user.id):
        folder = accounts_store(user.id).get(f"folder:{acc.id}")
        if not folder:
            continue
        if sync:
            try:
                sync_and_notify(acc, folder)
            except Exception as exc:     # the server is down: show what the cache has
                log.info("Screener: sync of %s/%s failed: %s", acc.id, folder, exc)
        for r in db.q("""SELECT uid, from_addr, from_name, subject, snippet, date, flags FROM messages
                         WHERE account_id=? AND folder=? ORDER BY date DESC""", (acc.id, folder)):
            email = norm(r["from_addr"])
            s = out.setdefault(email, {"email": email, "name": r["from_name"] or "", "count": 0, "unread": 0,
                                       "date": r["date"], "messages": [], "domain": domain_of(email)})
            s["count"] += 1
            s["unread"] += "\\Seen" not in (r["flags"] or "")
            s["messages"].append({"account": acc.id, "folder": folder, "uid": r["uid"],
                                  "subject": r["subject"], "snippet": r["snippet"], "date": r["date"]})
            s["date"] = max(s["date"] or 0, r["date"] or 0)
    for s in out.values():
        s["messages"] = s["messages"][:5]
    return sorted(out.values(), key=lambda s: -(s["date"] or 0))


def decided(user_id):
    return [dict(r, filters=json.loads(r["filters"])) for r in db.q(
        "SELECT email, name, decision, decided, filters FROM plugin_screener_senders WHERE user_id=? ORDER BY decided DESC",
        (user_id,))]


def _messages_from(acc, folder, who):
    """UIDs from an address, or from anyone at a domain ("@example.org")."""
    if who.startswith("@"):
        pattern = "%" + who.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return [r["uid"] for r in db.q("SELECT uid FROM messages WHERE account_id=? AND folder=? AND from_addr LIKE ? ESCAPE '\\'",
                                       (acc.id, folder, pattern))]
    return [r["uid"] for r in db.q("SELECT uid FROM messages WHERE account_id=? AND folder=? AND from_addr=? COLLATE NOCASE",
                                   (acc.id, folder, who))]


def _top_uid(acc, folder):
    row = db.one("SELECT MAX(uid) n FROM messages WHERE account_id=? AND folder=?", (acc.id, folder))
    return row["n"] or 0


def _move_waiting(user, email, dest_of):
    """Move this sender's mail out of New senders, in every account. `dest_of(be)` names the
    folder. Returns [[account, folder, uid]] of the moved copies, for Undo."""
    moved = []
    for acc in imap_accounts(user.id):
        folder = accounts_store(user.id).get(f"folder:{acc.id}")
        if not folder:
            continue
        be = accounts.backend(acc)
        sync_and_notify(acc, folder, be)
        uids = _messages_from(acc, folder, email)
        if not uids:
            continue
        dest = dest_of(be)
        sync_and_notify(acc, dest, be)
        top = _top_uid(acc, dest)            # the moved copies get UIDs above this
        service.move(user, acc.id, folder, uids, dest)
        sync_and_notify(acc, dest, be)
        moved += [[acc.id, dest, uid] for uid in _messages_from(acc, dest, email) if uid > top]
    return moved


# --- Sieve rules ----------------------------------------------------------------------

def rule_id(email):
    return "screener-" + hashlib.sha1(email.encode()).hexdigest()[:12]


def exact(rule):
    """A screener rule from before 0.31 matched From "contains" the address, which also
    caught longer addresses (xbad@x.org for bad@x.org): make it match the address only."""
    if str(rule.get("id", "")).startswith("screener-"):
        for c in rule.get("conditions") or []:
            if c.get("field") == "from" and c.get("op") == "contains" and "@" in str(c.get("value", "")):
                c["op"] = "address_is"
    return rule


def add_rule(user, account_id, email, junk):
    """Put a "screened out" rule on the account's filter server. Returns '' or why not."""
    sieve = plugins.exported("sieve")
    if not sieve:
        return "Filters are off, so FukuMail moves their mail to Junk when it syncs."
    try:
        state = sieve["read"](user, account_id)
        if not state.get("available"):
            return "Your mail server has no filters, so FukuMail moves their mail to Junk when it syncs."
        model = state["model"]
        rid = rule_id(email)
        rules = [exact(r) for r in model["rules"] if r.get("id") != rid]
        rules.append({"id": rid, "name": f"Screened out: {email}", "enabled": True, "match": "all",
                      "conditions": [{"field": "from", "op": "address_is", "value": email}],
                      "actions": [{"type": "move", "folder": junk}], "stop": True})
        sieve["write"](user, {"rules": rules, "vacation": model["vacation"]}, account_id)
        return ""
    except HTTPException as exc:
        return f"The filter wasn't saved ({exc.detail}), so FukuMail moves their mail to Junk when it syncs."


def remove_rule(user, account_id, email):
    sieve = plugins.exported("sieve")
    if not sieve:
        return
    try:
        state = sieve["read"](user, account_id)
        if not state.get("available"):
            return
        model = state["model"]
        rules = [r for r in model["rules"] if r.get("id") != rule_id(email)]
        if len(rules) != len(model["rules"]):
            sieve["write"](user, {"rules": rules, "vacation": model["vacation"]}, account_id)
    except HTTPException:
        pass


# --- decisions -------------------------------------------------------------------------

def _save(user, email, said, filters=(), moved=(), name=""):
    db.run("""INSERT INTO plugin_screener_senders(user_id, email, name, decision, decided, filters, moved)
              VALUES(?,?,?,?,?,?,?)
              ON CONFLICT(user_id, email) DO UPDATE SET name=excluded.name, decision=excluded.decision,
                  decided=excluded.decided, filters=excluded.filters, moved=excluded.moved""",
           (user.id, email, name[:200], said, int(time.time()), json.dumps(list(filters)), json.dumps(list(moved))))


def _name_of(user, email):
    for s in waiting(user, sync=False):
        if s["email"] == email:
            return s["name"]
    return ""


def let_in(user, email):
    email = check_who(email)
    with _lock(user.id):
        name = _name_of(user, email)
        old = db.one("SELECT filters FROM plugin_screener_senders WHERE user_id=? AND email=?", (user.id, email))
        for aid in json.loads(old["filters"]) if old else []:
            remove_rule(user, aid, email)
        _save(user, email, "in", name=name)
        moved = _move_waiting(user, email, lambda be: "INBOX")
        db.run("UPDATE plugin_screener_senders SET moved=? WHERE user_id=? AND email=?", (json.dumps(moved), user.id, email))
    return {"ok": True, "moved": len(moved)}


def screen_out(user, email):
    if norm(email).startswith("@"):
        raise HTTPException(400, "Screen out one address at a time")
    email = check_email(email)
    accs = imap_accounts(user.id)
    if not accs:
        raise HTTPException(400, "The screener needs an IMAP account")
    with _lock(user.id):
        name = _name_of(user, email)
        waiting_in = {m["account"] for s in waiting(user, sync=False) if s["email"] == email for m in s["messages"]}
        filters, notes = [], []
        for acc in [a for a in accs if a.id in waiting_in] or accs[:1]:
            note = add_rule(user, acc.id, email, junk_id(accounts.backend(acc)))
            if note:
                notes.append(note)
            else:
                filters.append(acc.id)
        _save(user, email, "out", filters=filters, name=name)
        moved = _move_waiting(user, email, junk_id)
        db.run("UPDATE plugin_screener_senders SET moved=? WHERE user_id=? AND email=?", (json.dumps(moved), user.id, email))
    return {"ok": True, "moved": len(moved), "filter": bool(filters), "note": notes[0] if notes else ""}


def forget(user, email, undo=False):
    """Drop a decision. With undo, the mail it moved goes back to New senders."""
    email = norm(email)
    with _lock(user.id):
        row = db.one("SELECT * FROM plugin_screener_senders WHERE user_id=? AND email=?", (user.id, email))
        if not row:
            raise HTTPException(404, "No decision for that sender")
        for aid in json.loads(row["filters"]):
            remove_rule(user, aid, email)
        db.run("DELETE FROM plugin_screener_senders WHERE user_id=? AND email=?", (user.id, email))
        back = 0
        if undo:
            by = {}
            for aid, folder, uid in json.loads(row["moved"]):
                by.setdefault((aid, folder), []).append(int(uid))
            for (aid, folder), uids in by.items():
                try:
                    acc = accounts.get(user.id, aid)
                except HTTPException:
                    continue
                be = accounts.backend(acc)
                sync_and_notify(acc, folder, be)
                still = set(_messages_from(acc, folder, email)) & set(uids)     # not moved or deleted since
                if still:
                    dest = folder_id(be)
                    accounts_store(user.id).set(f"folder:{acc.id}", dest)
                    service.move(user, aid, folder, sorted(still), dest)
                    sync_and_notify(acc, dest, be)
                    back += len(still)
    return {"ok": True, "back": back}


def checks(user, account_id, folder, uid):
    """Sender-trust and phishing-check results for one waiting message, from the normal
    message view (it doesn't mark the message read)."""
    msg = service.get_message(user, account_id, folder, uid)
    trust, phish = msg["plugins"].get("sender-trust") or {}, msg["plugins"].get("phishing-check") or {}
    domain = trust.get("domain") or {}
    return {"auth_level": trust.get("auth_level"), "auth": trust.get("auth") or {},
            "domain": domain.get("name"), "grade": domain.get("grade"), "domain_level": domain.get("level"),
            "phishing_checked": plugins.is_enabled("phishing-check"),
            "phishing": {"level": phish["level"], "warnings": [w.get("text", "") for w in phish.get("warnings", [])][:3]} if phish else None}


def register(api):
    db.conn().executescript(SCHEMA)

    def is_on(user_id):
        return bool(api.storage(user_id).get("on"))

    def state(user):
        on = is_on(user.id)
        return {"on": on, "imap": bool(imap_accounts(user.id)), "waiting": waiting(user) if on else [],
                "decided": decided(user.id), "filters": bool(plugins.exported("sieve"))}

    def run_screen(acc, count):
        try:
            with _lock(acc.user_id):
                store = api.storage(acc.user_id)
                user = _load_user(acc.user_id, "screener")
                if user and store.get("on"):
                    res = screen_new(user, acc, accounts.backend(acc), count, int(store.get("since") or 0))
                    if res["held"] or res["junked"]:
                        api.log.info("Screener: account %s held %s, sent %s to Junk", acc.id, res["held"], res["junked"])
        except Exception:
            api.log.exception("Screener: sorting new mail failed")

    @api.hook("new_mail")
    def new_mail(acc, folder, count):
        if folder.upper() == "INBOX" and acc.protocol == "imap" and is_on(acc.user_id):
            threading.Thread(target=run_screen, args=(acc, count), name="screener", daemon=True).start()

    @api.router.get("/state")                     # → GET /api/plugins/screener/state
    def get_state(user=Depends(current_user)):
        return state(user)

    @api.router.put("/me")
    def put_me(body: dict = Body(...), user=Depends(browser_user)):
        on = body.get("on")
        if not isinstance(on, bool):
            raise HTTPException(400, "Say on: true or false")
        if on and not imap_accounts(user.id):
            raise HTTPException(400, "The screener needs an IMAP account")
        store = api.storage(user.id)
        if on and not store.get("on"):
            store.set("since", int(time.time()))
            for acc in imap_accounts(user.id):
                cache.mark_looked_at(store, acc.id, "INBOX")
        store.set("on", on)
        return state(user)

    @api.router.post("/decide")
    def decide(body: dict = Body(...), user=Depends(current_user)):
        said = body.get("decision")
        if said not in ("in", "out"):
            raise HTTPException(400, "Decision is in or out")
        return let_in(user, body.get("email")) if said == "in" else screen_out(user, body.get("email"))

    @api.router.post("/forget")
    def forget_route(body: dict = Body(...), user=Depends(current_user)):
        return forget(user, body.get("email"), undo=bool(body.get("undo")))

    @api.router.get("/check")
    def check_route(account: int, folder: str, uid: int, user=Depends(current_user)):
        return checks(user, account, folder, uid)

    @api.mcp_tool("list_new_senders", "List people waiting in the screener (first-time senders held out of the "
                  "Inbox), with their latest messages.", {"type": "object", "properties": {}}, access="read")
    def mcp_list(user, args):
        if not is_on(user.id):
            return {"on": False, "waiting": []}
        return {"on": True, "waiting": waiting(user)}

    @api.mcp_tool("screen_sender", "Decide about a sender in the screener: 'in' lets them into the Inbox, "
                  "'out' sends their mail to Junk from now on. With 'in', the email can be a whole domain "
                  "such as '@example.org' (not a free-mail domain).",
                  {"type": "object", "properties": {"email": {"type": "string"},
                                                    "decision": {"type": "string", "enum": ["in", "out"]}},
                   "required": ["email", "decision"]})
    def mcp_screen(user, args):
        if args.get("decision") not in ("in", "out"):
            raise HTTPException(400, "Decision is in or out")
        return let_in(user, args.get("email")) if args["decision"] == "in" else screen_out(user, args.get("email"))
