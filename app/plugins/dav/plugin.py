"""Calendars and contacts over CalDAV and CardDAV.

Each person adds one or more DAV accounts (URL, username, password or app password).
FukuMail discovers every calendar, task list and address book in them; the person picks
which to show and a colour for each. Events are read from the server for the range on
screen (cached for a minute); contacts are copied locally and kept in step by ETag, so
address suggestions in the composer are instant.

Tasks (VTODO) live on the server too, so phones and other apps see the same board. The
board's columns are the standard STATUS values plus On hold (an open task with FukuMail's
own mark, which other apps ignore); a card made from an email keeps a
`mid:` link (RFC 2392) to its Message-ID.

The protocol pieces are in davlib.py. Passwords are encrypted with APP_SECRET.
"""
import base64
import datetime as dt
import importlib.util
import logging
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlsplit

from fastapi import Body, Depends, HTTPException

from fukumail.security import browser_user, current_user, decrypt, encrypt

_spec = importlib.util.spec_from_file_location("fukumail_dav_lib", os.path.join(os.path.dirname(__file__), "davlib.py"))
davlib = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(davlib)
DavError = davlib.DavError

log = logging.getLogger("fukumail.plugin.dav")
COLOURS = 8
CONTACTS_FRESH = 300        # seconds before contacts are checked again
EVENTS_FRESH = 60
TASKS_FRESH = 30
pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="dav")


def _fail(exc):
    # The calendar server's 401 becomes a 400: the browser takes any 401 as "signed out of FukuMail".
    if isinstance(exc, DavError):
        raise HTTPException(400 if exc.status in (400, 401) else 409 if exc.status == 412 else 502, str(exc)) from exc
    raise exc


def _day(value, name):
    try:
        d = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, f"{name} must be a date like 2027-01-31") from exc
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


UNSENDABLE = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff]")       # line breaks, control characters, half a surrogate pair


def _one_item(href, what):
    """`href` when it can name one event or contact. An empty one is the account's own address,
    and one ending in "/" a whole calendar or address book: deleting that would lose everything."""
    last = unquote(urlsplit(str(href or "").strip()).path).rsplit("/", 1)[-1].strip()
    if last in ("", ".", ".."):
        raise HTTPException(400, f"Which {what}?")
    return href


def _texts(body, *names):
    """The named values of a request, each text or None. They become addresses and headers for
    the calendar server, which can't carry anything else."""
    out = []
    for name in names:
        value = body.get(name)
        if value is not None and (not isinstance(value, str) or UNSENDABLE.search(value)
                                  or name == "etag" and not value.isascii()):
            raise HTTPException(400, f"{name} should be plain text on one line")
        out.append(value)
    return out


def _numbers(body, message, *names):
    try:
        return [int(body.get(name)) for name in names]
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(400, message) from exc


EDITED = ("fn", "emails", "phones", "org", "title", "note", "bday", "adr", "url")


def _edited(card):
    """The parts of a parsed vCard that FukuMail's editor changes."""
    return {k: card.get(k) for k in EDITED}


def register(api):
    events_cache, cache_lock, syncing = {}, threading.Lock(), set()
    tasks_cache = {}

    def store(user):
        return api.storage(user.id)

    def load(user):
        return store(user).get("accounts", [])

    def save(user, accs):
        store(user).set("accounts", accs)

    def public(acc):
        return {k: v for k, v in acc.items() if k not in ("secret",)}

    def find(user, acc_id):
        for a in load(user):
            if a["id"] == acc_id:
                return a
        raise HTTPException(404, "That account isn't there any more")

    def client(acc, password=None):
        s = api.settings
        if password is None:
            password = decrypt(base64.b64decode(acc["secret"])) if acc.get("secret") else ""
        return davlib.Client(acc["url"], acc.get("username", ""), password,
                             allow_private=bool(s.get("allow_private")), verify=s.get("tls_verify", True) is not False)

    def merge(old, found):
        """New discovery results, keeping the person's choices (shown, colour, name)."""
        prev = {c["href"]: c for c in old}
        out, used = [], {c.get("colour") for c in old}
        for i, c in enumerate(found):
            p = prev.get(c["href"])
            if p:
                c.update(enabled=p.get("enabled", True), colour=p.get("colour", i % COLOURS), label=p.get("label", ""))
            else:
                free = [n for n in range(COLOURS) if n not in used] or [i % COLOURS]
                c.update(enabled=True, colour=free[0], label="")
                used.add(free[0])
            c.pop("color", None)
            out.append(c)
        return out

    def forget_events(user_id, acc_id=None):
        with cache_lock:
            for k in [k for k in events_cache if k[0] == user_id and (acc_id is None or k[1] == acc_id)]:
                events_cache.pop(k, None)

    # --- accounts ----------------------------------------------------------------------

    def add_account(user, url, username, password, label=""):
        url = (url or "").strip()
        if not url:
            raise HTTPException(400, "Enter the server address")
        acc = {"id": uuid.uuid4().hex[:10], "url": url, "username": (username or "").strip(),
               "label": (label or "").strip(), "collections": []}
        try:
            c = client(acc, password or "")
            found = davlib.discover(c)
        except DavError as exc:
            host = acc["url"].split("://")[-1].split("/")[0].split("@")[-1][:200]
            log.warning("Adding a CalDAV/CardDAV account at %r failed: %s", host, exc)
            _fail(exc)
        acc["url"] = c.base
        acc["homes"] = found["homes"]
        acc["collections"] = merge([], found["collections"])
        acc["secret"] = base64.b64encode(encrypt(password or "")).decode()
        acc["label"] = acc["label"] or (davlib.urlsplit(c.base).hostname or "Account")
        accs = load(user)
        accs.append(acc)
        save(user, accs)
        threading.Thread(target=sync_contacts, args=(user, acc["id"]), daemon=True).start()
        return public(acc)

    def refresh_account(user, acc_id, changes=None):
        accs = load(user)
        acc = next((a for a in accs if a["id"] == acc_id), None)
        if acc is None:
            raise HTTPException(404, "That account isn't there any more")
        password = None
        for key in ("url", "username", "label"):
            if changes and changes.get(key) is not None:
                acc[key] = str(changes[key]).strip()
        if changes and changes.get("password"):
            password = changes["password"]
        try:
            c = client(acc, password)
            found = davlib.discover(c)
        except DavError as exc:
            log.warning("Checking the CalDAV/CardDAV account %s failed: %s", acc.get("label"), exc)
            acc["error"] = str(exc)
            save(user, accs)
            _fail(exc)
        acc.pop("error", None)
        if password is not None:
            acc["secret"] = base64.b64encode(encrypt(password)).decode()
        acc["homes"] = found["homes"]
        acc["collections"] = merge(acc.get("collections", []), found["collections"])
        save(user, accs)
        forget_events(user.id, acc_id)
        return public(acc)

    def set_collection(user, acc_id, href, enabled=None, colour=None, label=None):
        try:
            colour = None if colour is None else int(colour) % COLOURS
        except (TypeError, ValueError, OverflowError) as exc:
            raise HTTPException(400, f"colour is a number from 0 to {COLOURS - 1}") from exc
        accs = load(user)
        for a in accs:
            if a["id"] != acc_id:
                continue
            for c in a["collections"]:
                if c["href"] == href:
                    if enabled is not None:
                        c["enabled"] = bool(enabled)
                    if colour is not None:
                        c["colour"] = colour
                    if label is not None:
                        c["label"] = str(label).strip()[:80]
                    save(user, accs)
                    forget_events(user.id, acc_id)
                    if c["kind"] == "addressbook":
                        threading.Thread(target=sync_contacts, args=(user, acc_id), daemon=True).start()
                    return c
        raise HTTPException(404, "That calendar or address book isn't there any more")

    def new_collection(user, acc_id, kind, name, colour=None):
        if kind not in ("calendar", "tasks", "addressbook"):
            raise HTTPException(400, "kind is calendar, tasks or addressbook")
        name = (name or "").strip()
        if not name:
            raise HTTPException(400, "Give it a name")
        acc = find(user, acc_id)
        homes = acc.get("homes", {}).get("calendar" if kind == "tasks" else kind) or []
        if not homes:
            raise HTTPException(400, "This server doesn't say where new ones go, so make it on the server itself")
        try:
            href = davlib.make_collection(client(acc), homes[0], kind, name)
        except DavError as exc:
            _fail(exc)
        out = refresh_account(user, acc_id)
        if colour is not None:
            set_collection(user, acc_id, href, colour=colour)
        return out

    def calendars(user, writable=False):
        out = []
        for a in load(user):
            for c in a.get("collections", []):
                if c["kind"] == "calendar" and c.get("enabled", True) and not (writable and c.get("readonly")):
                    out.append((a, c))
        return out

    def calendar_of(user, acc_id, href):
        acc = find(user, acc_id)
        col = next((c for c in acc["collections"] if c["href"] == href and c["kind"] == "calendar"), None)
        if col is None:
            raise HTTPException(404, "That calendar isn't there any more")
        if col.get("readonly"):
            raise HTTPException(403, "That calendar is read-only")
        return acc, col

    # --- events --------------------------------------------------------------------------

    def events(user, start, end):
        s, e = _day(start, "start"), _day(end, "end")
        if e <= s or e - s > dt.timedelta(days=400):
            raise HTTPException(400, "Ask for at most 400 days at a time")

        def one(acc, col):
            key = (user.id, acc["id"], col["href"], s.isoformat(), e.isoformat())
            with cache_lock:
                hit = events_cache.get(key)
            if hit and time.time() - hit[0] < EVENTS_FRESH:
                return hit[1], None
            try:
                rows = davlib.calendar_query(client(acc), col["href"], s, e)
            except (DavError, HTTPException) as exc:
                return [], f"{col.get('label') or col['name']}: {getattr(exc, 'detail', None) or exc}"
            out = []
            for href, etag, ics in rows:
                try:
                    found = davlib.occurrences(ics, s, e)
                except Exception:  # noqa: BLE001 - one odd event must not hide the whole calendar
                    log.exception("An event in %s can't be read: %s", col["name"], href)
                    continue
                for ev in found:
                    out.append({**ev, "href": href, "etag": etag, "account": acc["id"], "calendar": col["href"],
                                "colour": col.get("colour", 0), "readonly": bool(col.get("readonly"))})
            with cache_lock:
                events_cache[key] = (time.time(), out)
                if len(events_cache) > 400:
                    events_cache.pop(next(iter(events_cache)))
            return out, None

        jobs = [pool.submit(one, a, c) for a, c in calendars(user)]
        out, errors = [], []
        for j in jobs:
            evs, err = j.result()
            out += evs
            if err:
                errors.append(err)
        out.sort(key=lambda x: (x["start"][:10], not x["all_day"], x["start"]))
        return {"events": out, "errors": errors}

    def get_event(user, acc_id, href):
        acc = find(user, acc_id)
        try:
            _, headers, body, _ = client(acc).request("GET", href, ok=(200,))
            fields = davlib.master_fields(body.decode("utf-8", "replace"))
        except DavError as exc:
            _fail(exc)
        return {**fields, "etag": headers.get("etag", ""), "href": href, "account": acc_id}

    def save_event(user, acc_id, calendar, fields, href=None, etag=None, occurrence_start=None, from_account=None):
        acc, col = calendar_of(user, acc_id, calendar)
        c = client(acc)
        existing, moving = None, False
        try:
            if href:
                _one_item(href, "event")
                src_acc = find(user, from_account or acc_id)
                _, headers, body, _ = client(src_acc).request("GET", href, ok=(200,))
                existing, etag = body.decode("utf-8", "replace"), etag or headers.get("etag")
                moving = (from_account or acc_id) != acc_id or not href.startswith(calendar)
            ics, uid = davlib.build_event(fields, existing, occurrence_start)
            if href and not moving:
                c.request("PUT", href, ics, headers={"Content-Type": "text/calendar; charset=utf-8",
                                                     **({"If-Match": etag} if etag else {})}, ok=(200, 201, 204))
                target = href
            else:
                target = calendar.rstrip("/") + "/" + uuid.uuid4().hex + ".ics"
                c.request("PUT", target, ics, headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"},
                          ok=(200, 201, 204))
                if moving:
                    try:
                        client(src_acc).request("DELETE", href, headers={"If-Match": etag} if etag else {}, ok=(200, 204, 404))
                    except DavError:
                        c.request("DELETE", target, ok=(200, 204, 404))     # don't leave a copy behind
                        raise
        except OverflowError as exc:
            raise HTTPException(400, "That date is too far away") from exc
        except DavError as exc:
            if exc.status == 412:
                raise HTTPException(409, "Someone changed this event meanwhile. Open it again to see the new version.") from exc
            _fail(exc)
        forget_events(user.id)
        return {"href": target, "uid": uid, "account": acc_id, "calendar": calendar}

    def delete_event(user, acc_id, href, etag=None, occurrence_start=None, tz=None):
        _one_item(href, "event")
        acc = find(user, acc_id)
        c = client(acc)
        try:
            if occurrence_start:
                _, headers, body, _ = c.request("GET", href, ok=(200,))
                ics = davlib.exclude_occurrence(body.decode("utf-8", "replace"), occurrence_start, tz)
                hdrs = {"Content-Type": "text/calendar; charset=utf-8"}
                if headers.get("etag"):
                    hdrs["If-Match"] = headers["etag"]
                c.request("PUT", href, ics, headers=hdrs, ok=(200, 201, 204))
            else:
                c.request("DELETE", href, headers={"If-Match": etag} if etag else {}, ok=(200, 204, 404))
        except OverflowError as exc:
            raise HTTPException(400, "That date is too far away") from exc
        except DavError as exc:
            if exc.status == 412:
                raise HTTPException(409, "Someone changed this event meanwhile. Reload and try again.") from exc
            _fail(exc)
        forget_events(user.id)
        return {"ok": True}

    # --- tasks ---------------------------------------------------------------------------

    def holds_tasks(c):
        return c["kind"] == "tasks" or (c["kind"] == "calendar" and c.get("tasks", False))

    def tasklists(user, writable=False):
        """(account, collection) for every shown collection that can hold tasks; task-only
        lists first, so a new card goes there rather than into a calendar."""
        out = [(a, c) for a in load(user) for c in a.get("collections", [])
               if holds_tasks(c) and c.get("enabled", True) and not (writable and c.get("readonly"))]
        return sorted(out, key=lambda ac: ac[1]["kind"] != "tasks")

    def tasklist_of(user, acc_id, href, writable=True):
        acc = find(user, acc_id)
        col = next((c for c in acc["collections"] if c["href"] == href and holds_tasks(c)), None)
        if col is None:
            raise HTTPException(404, "That task list isn't there any more")
        if writable and col.get("readonly"):
            raise HTTPException(403, "That task list is read-only")
        return acc, col

    def inside(col, href):
        """A task's href must be a file directly in its list: never another collection's."""
        href = str(href or "")
        plain = unquote(href)
        if (not href.startswith(col["href"]) or "/" in plain[len(unquote(col["href"])):] or ".." in plain
                or "\\" in plain or len(href) > 1000):
            raise HTTPException(400, "That task isn't in this list")
        return _one_item(href, "task")

    def forget_tasks(user_id):
        with cache_lock:
            tasks_cache.pop(user_id, None)

    def upgrade_accounts(user):
        """Accounts added before tasks existed don't know which calendars hold tasks: look
        again once."""
        for a in load(user):
            if any("tasks" not in c for c in a.get("collections", []) if c["kind"] != "addressbook"):
                try:
                    refresh_account(user, a["id"])
                except HTTPException:       # server down: don't ask on every visit; "Refresh" asks again
                    accs = load(user)
                    for acc in accs:
                        if acc["id"] == a["id"]:
                            for c in acc.get("collections", []):
                                c.setdefault("tasks", False)
                    save(user, accs)

    def all_tasks(user, fresh=False):
        with cache_lock:
            hit = tasks_cache.get(user.id)
        if hit and not fresh and time.time() - hit[0] < TASKS_FRESH:
            return hit[1]
        upgrade_accounts(user)

        def one(acc, col):
            try:
                rows = davlib.todo_query(client(acc), col["href"])
            except (DavError, HTTPException) as exc:
                return [], f"{col.get('label') or col['name']}: {getattr(exc, 'detail', None) or exc}"
            out = []
            for href, etag, ics in rows:
                f = davlib.todo_fields(ics)
                if f:
                    out.append({**f, "href": href, "etag": etag, "account": acc["id"], "list": col["href"],
                                "colour": col.get("colour", 0), "readonly": bool(col.get("readonly"))})
            return out, None

        lists = tasklists(user)
        jobs = [pool.submit(one, a, c) for a, c in lists]
        out, errors = [], []
        for j in jobs:
            items, err = j.result()
            out += items
            if err:
                errors.append(err)
        # Urgent first (1 is highest, 0 is none), then the nearest due date, then the newest.
        out.sort(key=lambda t: (t["priority"] or 10, t["due"] or "9999", ""), reverse=False)
        result = {"tasks": out, "errors": errors,
                  "lists": [{"account": a["id"], "href": c["href"], "name": c.get("label") or c["name"],
                             "colour": c.get("colour", 0), "readonly": bool(c.get("readonly")), "kind": c["kind"]}
                            for a, c in lists]}
        with cache_lock:
            tasks_cache[user.id] = (time.time(), result)
        return result

    def save_task(user, acc_id, list_href, fields, href=None, etag=None):
        """A new task in a list, or changes to one (only the fields sent). `etag` is the
        version the person saw: if the task changed elsewhere since, nothing is written."""
        acc, col = tasklist_of(user, acc_id, list_href)
        c = client(acc)
        hdrs = {"Content-Type": "text/calendar; charset=utf-8"}
        try:
            if href:
                inside(col, href)
                _, headers, body, _ = c.request("GET", href, ok=(200,))
                current = headers.get("etag", "")
                if etag and current and etag != current:
                    raise DavError("changed", 412)
                ics, uid = davlib.build_todo(fields, body.decode("utf-8", "replace"))
                _, put, _, _ = c.request("PUT", href, ics, headers={**hdrs, **({"If-Match": current} if current else {})},
                                         ok=(200, 201, 204))
                target = href
            else:
                ics, uid = davlib.build_todo(fields)
                target = col["href"] + uuid.uuid4().hex + ".ics"
                _, put, _, _ = c.request("PUT", target, ics, headers={**hdrs, "If-None-Match": "*"}, ok=(200, 201, 204))
        except DavError as exc:
            if exc.status == 412:
                raise HTTPException(409, "This task was changed elsewhere meanwhile. The board is reloaded with the new version.") from exc
            _fail(exc)
        forget_tasks(user.id)
        # The new version, when the server says it (some don't for a body they changed): the
        # board sends it with the next change, so a card can move twice in a row.
        return {"href": target, "uid": uid, "account": acc_id, "list": col["href"], "etag": put.get("etag", ""),
                **davlib.todo_fields(ics)}

    def delete_task(user, acc_id, list_href, href, etag=None):
        acc, col = tasklist_of(user, acc_id, list_href)
        inside(col, href)
        c = client(acc)
        try:
            _, headers, body, _ = c.request("GET", href, ok=(200,))
            if davlib.todo_fields(body.decode("utf-8", "replace")) is None:
                raise HTTPException(400, "That isn't a task")
            current = headers.get("etag", "")
            if etag and current and etag != current:
                raise DavError("changed", 412)
            c.request("DELETE", href, headers={"If-Match": current} if current else {}, ok=(200, 204, 404))
        except DavError as exc:
            if exc.status == 412:
                raise HTTPException(409, "This task was changed elsewhere meanwhile. Reload and try again.") from exc
            _fail(exc)
        forget_tasks(user.id)
        return {"ok": True}

    def default_list(user, acc_id=None, list_href=None):
        if acc_id and list_href:
            return tasklist_of(user, acc_id, list_href)
        lists = tasklists(user, writable=True)
        if not lists:
            raise HTTPException(400, "There is no task list yet. Add a CalDAV account in Settings → Calendars & contacts.")
        last = store(user).get("last_tasklist")
        return next(((a, c) for a, c in lists if last == [a["id"], c["href"]]), lists[0])

    def task_from_mail(user, mail_account, folder, uid, acc_id=None, list_href=None):
        """A card from an email: its subject, who sent it and when, the start of the text, and
        a link back to the message."""
        from fukumail import service
        msg = service.get_message(user, mail_account, folder, uid)
        acc, col = default_list(user, acc_id, list_href)
        sender = msg.get("from") or {}
        who = f"{sender.get('name')} <{sender.get('email')}>" if sender.get("name") else sender.get("email") or ""
        when = dt.datetime.fromtimestamp(msg["date"], dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if msg.get("date") else ""
        text = " ".join((msg.get("text") or "").split())
        notes = "\n".join(x for x in (f"From: {who}" if who else "", f"Date: {when}" if when else "") if x)
        if text:
            notes += "\n\n" + (text[:1200] + "…" if len(text) > 1200 else text)
        # What the words of the mail suggest, as fields on the card: announced in the toast
        # and editable on the board, never silent.
        due, prio = davlib.suggest_todo(msg.get("subject") or "", text)
        fields = {"title": msg.get("subject") or "(no subject)", "notes": notes, "message_id": msg.get("msgid") or ""}
        if due:
            fields["due"] = due
        if prio:
            fields["priority"] = prio
        out = save_task(user, acc["id"], col["href"], fields)
        store(user).set("last_tasklist", [acc["id"], col["href"]])
        return out

    def find_mail(user, message_id):
        """Where the email behind a card is, among the messages FukuMail has seen."""
        from fukumail import db
        mid = str(message_id or "").strip().strip("<>")
        if not mid:
            raise HTTPException(400, "This task has no email")
        row = db.one("""SELECT m.account_id, m.folder, m.uid FROM messages m JOIN accounts a ON a.id = m.account_id
                        WHERE a.user_id = ? AND m.msgid IN (?, ?) ORDER BY m.date DESC LIMIT 1""",
                     (user.id, f"<{mid}>", mid))
        if row is None:
            raise HTTPException(404, "That email isn't here any more (it may have been deleted)")
        return {"account": row["account_id"], "folder": row["folder"], "uid": row["uid"]}

    # --- contacts -----------------------------------------------------------------------

    def books(user):
        return [(a, c) for a in load(user) for c in a.get("collections", [])
                if c["kind"] == "addressbook" and c.get("enabled", True)]

    def sync_contacts(user, acc_id=None):
        """Bring the local copy of every shown address book up to date (by ETag)."""
        key = (user.id, acc_id)
        if key in syncing:
            return
        syncing.add(key)
        try:
            st = store(user)
            for acc in load(user):
                if acc_id and acc["id"] != acc_id:
                    continue
                cards = st.get(f"cards:{acc['id']}", {})
                shown = {c["href"] for c in acc.get("collections", []) if c["kind"] == "addressbook" and c.get("enabled", True)}
                cards = {h: v for h, v in cards.items() if v.get("book") in shown}
                try:
                    c = client(acc)
                    for book in shown:
                        remote = davlib.list_etags(c, book)
                        mine = {h for h, v in cards.items() if v["book"] == book}
                        for h in mine - set(remote):
                            cards.pop(h, None)
                        stale = [h for h, etag in remote.items() if h not in cards or cards[h]["etag"] != etag]
                        for h, (etag, vcard) in davlib.multiget(c, book, stale).items():
                            cards[h] = {"etag": etag, "book": book, "card": davlib.parse_vcard(vcard)}
                except (DavError, HTTPException) as exc:
                    log.warning("Contacts sync of %s failed: %s", acc.get("label"), getattr(exc, "detail", exc))
                    continue
                st.set(f"cards:{acc['id']}", cards)
                st.set(f"synced:{acc['id']}", time.time())
        finally:
            syncing.discard(key)

    def all_cards(user):
        st = store(user)
        out = []
        for acc in load(user):
            names = {c["href"]: c.get("label") or c["name"] for c in acc.get("collections", [])}
            for h, v in st.get(f"cards:{acc['id']}", {}).items():
                out.append({**v["card"], "href": h, "etag": v["etag"], "account": acc["id"], "book": v["book"],
                            "book_name": names.get(v["book"], ""),
                            "readonly": any(c.get("readonly") for c in acc["collections"] if c["href"] == v["book"])})
        return out

    def stale(user):
        st = store(user)
        return any(time.time() - (st.get(f"synced:{a['id']}") or 0) > CONTACTS_FRESH for a in load(user))

    def contacts(user, q="", refresh=False):
        if refresh:
            sync_contacts(user)
        elif stale(user):
            threading.Thread(target=sync_contacts, args=(user,), daemon=True).start()
        q = (q or "").strip().lower()
        out = all_cards(user)
        if q:
            out = [c for c in out if q in c["fn"].lower() or q in c["org"].lower()
                   or any(q in e["value"].lower() for e in c["emails"]) or any(q in p["value"] for p in c["phones"])]
        out.sort(key=lambda c: (c["fn"] or "~").lower())
        return out

    def save_contact(user, acc_id, book, fields, href=None, etag=None):
        acc = find(user, acc_id)
        col = next((c for c in acc["collections"] if c["href"] == book and c["kind"] == "addressbook"), None)
        if col is None:
            raise HTTPException(404, "That address book isn't there any more")
        if col.get("readonly"):
            raise HTTPException(403, "That address book is read-only")
        c = client(acc)
        st = store(user)
        cards = st.get(f"cards:{acc_id}", {})
        try:
            existing = None
            if href:
                _, headers, body, _ = c.request("GET", href, ok=(200,))
                existing, current = body.decode("utf-8", "replace"), headers.get("etag")
                if etag and current and current != etag:
                    # Changed elsewhere since it was opened (Mac Contacts often rewrites cards).
                    # Fine if only fields FukuMail doesn't edit changed; otherwise a real conflict.
                    base = (cards.get(href) or {}).get("card")
                    if base is None or _edited(davlib.parse_vcard(existing)) != _edited(base):
                        log.info("Contact %s changed on the server meanwhile; not overwriting", href)
                        raise HTTPException(409, "Someone changed this contact meanwhile. Reload and try again.")
                etag = current or etag
            vcard, uid = davlib.build_vcard(fields, existing)
            target = href or book.rstrip("/") + "/" + uuid.uuid4().hex + ".vcf"
            hdrs = {"Content-Type": "text/vcard; charset=utf-8"}
            hdrs.update({"If-Match": etag} if href and etag else {} if href else {"If-None-Match": "*"})
            c.request("PUT", target, vcard, headers=hdrs, ok=(200, 201, 204))
            # Read the saved card back so the local copy has its new ETag right away.
            _, headers, body, _ = c.request("GET", target, ok=(200,))
        except DavError as exc:
            if exc.status == 412:
                raise HTTPException(409, "Someone changed this contact meanwhile. Reload and try again.") from exc
            _fail(exc)
        cards = st.get(f"cards:{acc_id}", {})
        cards[target] = {"etag": headers.get("etag", ""), "book": book, "card": davlib.parse_vcard(body.decode("utf-8", "replace"))}
        st.set(f"cards:{acc_id}", cards)
        return next((x for x in all_cards(user) if x["href"] == target), {"href": target, "uid": uid})

    def delete_contact(user, acc_id, href, etag=None):
        _one_item(href, "contact")
        acc = find(user, acc_id)
        try:
            client(acc).request("DELETE", href, headers={"If-Match": etag} if etag else {}, ok=(200, 204, 404))
        except DavError as exc:
            _fail(exc)
        st = store(user)
        cards = st.get(f"cards:{acc_id}", {})
        cards.pop(href, None)
        st.set(f"cards:{acc_id}", cards)
        return {"ok": True}

    # --- hooks --------------------------------------------------------------------------

    @api.hook("contact_suggestions")
    def suggest(ctx, q, limit):
        if not load(ctx.user):
            return []
        if stale(ctx.user):
            threading.Thread(target=sync_contacts, args=(ctx.user,), daemon=True).start()
        q = q.lower()
        out = []
        for c in all_cards(ctx.user):
            for e in c["emails"]:
                if q in e["value"].lower() or q in c["fn"].lower():
                    out.append({"name": c["fn"], "email": e["value"]})
                    if len(out) >= limit:
                        return out
        return out

    @api.hook("message_view")
    def invitation(ctx, parsed, msg):
        part = next((a for a in parsed.get("attachments", [])
                     if a["content_type"] in ("text/calendar", "application/ics")
                     or a["filename"].lower().endswith(".ics")), None)
        if part is None or part["size"] > 512 * 1024:
            return None
        from fukumail import service
        try:
            found = service.attachment(ctx.user, msg["account"], msg["folder"], msg["uid"], part["part"])
            info = davlib.invite_summary(found["data"].decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001 - a broken invitation just gets no banner
            log.debug("Invitation not readable", exc_info=True)
            return None
        if not info:
            return None
        return {"invite": {**info, "part": part["part"]}, "has_calendars": bool(calendars(ctx.user, writable=True))}

    def add_invitation(user, account, folder, uid, part, acc_id, calendar):
        from fukumail import service
        acc, col = calendar_of(user, acc_id, calendar)
        found = service.attachment(user, account, folder, uid, part)
        try:
            ics, ev_uid = davlib.event_only(found["data"].decode("utf-8", "replace"))
        except (ValueError, StopIteration) as exc:
            raise HTTPException(400, "This invitation can't be read") from exc
        c = client(acc)
        name = "".join(ch for ch in ev_uid if ch.isalnum() or ch in "-_.")[:80] or uuid.uuid4().hex
        target = calendar.rstrip("/") + "/" + name + ".ics"
        try:
            c.request("PUT", target, ics, headers={"Content-Type": "text/calendar; charset=utf-8"}, ok=(200, 201, 204))
        except DavError as exc:
            _fail(exc)
        forget_events(user.id)
        return {"href": target, "calendar": col.get("label") or col["name"]}

    # --- routes ---------------------------------------------------------------------------

    r = api.router

    @r.get("/accounts")
    def r_accounts(user=Depends(current_user)):
        return {"accounts": [public(a) for a in load(user)], "allow_private": bool(api.settings.get("allow_private"))}

    @r.post("/accounts")
    def r_add(body: dict = Body(...), user=Depends(browser_user)):
        return add_account(user, body.get("url"), body.get("username"), body.get("password"), body.get("label"))

    @r.put("/accounts/{acc_id}")
    def r_edit(acc_id: str, body: dict = Body(...), user=Depends(browser_user)):
        return refresh_account(user, acc_id, body)

    @r.post("/accounts/{acc_id}/refresh")
    def r_refresh(acc_id: str, user=Depends(current_user)):
        out = refresh_account(user, acc_id)
        sync_contacts(user, acc_id)
        return out

    @r.delete("/accounts/{acc_id}")
    def r_remove(acc_id: str, user=Depends(browser_user)):
        save(user, [a for a in load(user) if a["id"] != acc_id])
        st = store(user)
        st.delete(f"cards:{acc_id}")
        st.delete(f"synced:{acc_id}")
        forget_events(user.id, acc_id)
        return {"ok": True}

    @r.put("/collections")
    def r_collection(body: dict = Body(...), user=Depends(browser_user)):
        return set_collection(user, body.get("account"), body.get("href"), body.get("enabled"), body.get("colour"),
                              body.get("label"))

    @r.post("/collections")
    def r_new_collection(body: dict = Body(...), user=Depends(current_user)):
        return new_collection(user, body.get("account"), body.get("kind"), body.get("name"), body.get("colour"))

    @r.get("/events")
    def r_events(start: str, end: str, user=Depends(current_user)):
        return events(user, start, end)

    @r.get("/event")
    def r_event(account: str, href: str, user=Depends(current_user)):
        return get_event(user, account, href)

    @r.put("/event")
    def r_save_event(body: dict = Body(...), user=Depends(current_user)):
        acc_id, calendar, href, etag, from_account = _texts(body, "account", "calendar", "href", "etag", "from_account")
        try:
            return save_event(user, acc_id, calendar, body.get("fields") or {}, href, etag, body.get("occurrence_start"), from_account)
        except DavError as exc:
            raise HTTPException(400, str(exc)) from exc

    @r.post("/event/delete")
    def r_delete_event(body: dict = Body(...), user=Depends(current_user)):
        acc_id, href, etag, tz = _texts(body, "account", "href", "etag", "tz")
        try:
            return delete_event(user, acc_id, href, etag, body.get("occurrence_start"), tz)
        except DavError as exc:
            raise HTTPException(400, str(exc)) from exc

    @r.get("/tasks")
    def r_tasks(fresh: bool = False, user=Depends(current_user)):
        return all_tasks(user, fresh)

    @r.put("/task")
    def r_save_task(body: dict = Body(...), user=Depends(current_user)):
        acc_id, list_href, href, etag = _texts(body, "account", "list", "href", "etag")
        fields = body.get("fields") or {}
        if not isinstance(fields, dict):
            raise HTTPException(400, "The task should be an object with its fields")
        fields = {k: v for k, v in fields.items() if k in ("title", "notes", "status", "priority", "due", "labels", "message_id")}
        out = save_task(user, acc_id, list_href, fields, href, etag)
        store(user).set("last_tasklist", [out["account"], out["list"]])
        return out

    @r.post("/task/delete")
    def r_delete_task(body: dict = Body(...), user=Depends(current_user)):
        return delete_task(user, *_texts(body, "account", "list", "href", "etag"))

    @r.post("/task/from-mail")
    def r_task_from_mail(body: dict = Body(...), user=Depends(current_user)):
        mail_account, uid = _numbers(body, "Which email?", "mail_account", "uid")
        folder, acc_id, list_href = _texts(body, "folder", "account", "list")
        return task_from_mail(user, mail_account, folder or "", uid, acc_id, list_href)

    @r.get("/task/mail")
    def r_task_mail(message_id: str, user=Depends(current_user)):
        return find_mail(user, message_id)

    @r.get("/contacts")
    def r_contacts(q: str = "", refresh: bool = False, user=Depends(current_user)):
        return {"contacts": contacts(user, q, refresh), "syncing": any(k[0] == user.id for k in syncing)}

    @r.put("/contact")
    def r_save_contact(body: dict = Body(...), user=Depends(current_user)):
        acc_id, book, href, etag = _texts(body, "account", "book", "href", "etag")
        try:
            return save_contact(user, acc_id, book, body.get("fields") or {}, href, etag)
        except DavError as exc:
            raise HTTPException(400, str(exc)) from exc

    @r.post("/contact/delete")
    def r_delete_contact(body: dict = Body(...), user=Depends(current_user)):
        return delete_contact(user, *_texts(body, "account", "href", "etag"))

    @r.post("/invitation")
    def r_invitation(body: dict = Body(...), user=Depends(current_user)):
        mail_account, uid, part = _numbers(body, "Which invitation?", "mail_account", "uid", "part")
        folder, acc_id, calendar = _texts(body, "folder", "account", "calendar")
        return add_invitation(user, mail_account, folder, uid, part, acc_id, calendar)

    # --- MCP --------------------------------------------------------------------------------

    @api.mcp_tool("list_calendars", "List the user's calendars and address books (CalDAV/CardDAV).", access="read")
    def mcp_calendars(user, args):
        return {"collections": [{"account": a["id"], "account_label": a.get("label"), "href": c["href"], "kind": c["kind"],
                                 "name": c.get("label") or c["name"], "shown": c.get("enabled", True),
                                 "readonly": bool(c.get("readonly"))} for a in load(user) for c in a.get("collections", [])]}

    @api.mcp_tool("list_events", "Events in the user's shown calendars between two ISO dates (end exclusive).", {
        "type": "object", "properties": {"start": {"type": "string"}, "end": {"type": "string"}}, "required": ["start", "end"]}, access="read")
    def mcp_events(user, args):
        return events(user, args["start"], args["end"])

    @api.mcp_tool("create_event",
                  "Add an event. start/end are ISO date-times in the user's zone (or dates with all_day). "
                  "calendar is an href from list_calendars; without it the first writable calendar is used.", {
                      "type": "object", "properties": {
                          "title": {"type": "string"}, "start": {"type": "string"}, "end": {"type": "string"},
                          "all_day": {"type": "boolean"}, "location": {"type": "string"}, "description": {"type": "string"},
                          "tz": {"type": "string", "description": "IANA zone, e.g. Europe/Athens"},
                          "repeat": {"type": "string", "enum": ["", "DAILY", "WEEKLY", "MONTHLY", "YEARLY"]},
                          "account": {"type": "string"}, "calendar": {"type": "string"}},
                      "required": ["title", "start"]})
    def mcp_create(user, args):
        cals = calendars(user, writable=True)
        pick = next(((a, c) for a, c in cals if c["href"] == args.get("calendar")
                     and (not args.get("account") or a["id"] == args["account"])), cals[0] if cals else None)
        if pick is None:
            raise HTTPException(400, "No writable calendar is set up")
        try:
            return save_event(user, pick[0]["id"], pick[1]["href"], args)
        except DavError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.mcp_tool("list_tasks", "The user's tasks (CalDAV VTODO) from every shown task list. status filters: "
                  "NEEDS-ACTION (to do), IN-PROCESS, ON-HOLD, COMPLETED or CANCELLED.", {
                      "type": "object", "properties": {"status": {"type": "string",
                                                                  "enum": ["", *davlib.TODO_STATUSES]}}}, access="read")
    def mcp_tasks(user, args):
        data = all_tasks(user)
        want = (args.get("status") or "").upper()
        keep = ("title", "notes", "status", "priority", "due", "labels", "account", "list", "href", "etag")
        return {"tasks": [{k: t[k] for k in keep} for t in data["tasks"] if not want or t["status"] == want],
                "lists": data["lists"], "errors": data["errors"]}

    @api.mcp_tool("create_task",
                  "Add a task for the user to review (it gets the label \"agent\"). due is a date like 2027-01-31; "
                  "priority 1 (high) to 9 (low); list and account come from list_tasks (default: the last list used).", {
                      "type": "object", "properties": {
                          "title": {"type": "string"}, "notes": {"type": "string"}, "due": {"type": "string"},
                          "priority": {"type": "integer"}, "labels": {"type": "array", "items": {"type": "string"}},
                          "account": {"type": "string"}, "list": {"type": "string"}},
                      "required": ["title"]})
    def mcp_create_task(user, args):
        acc, col = default_list(user, args.get("account"), args.get("list"))
        labels = args.get("labels") or []
        if not isinstance(labels, list):
            raise HTTPException(400, "Labels should be a list")
        labels = [*labels, "agent"]
        return save_task(user, acc["id"], col["href"], {"title": args.get("title"), "notes": args.get("notes") or "",
                                                         "due": args.get("due"), "priority": args.get("priority") or 0,
                                                         "labels": labels})

    @api.mcp_tool("move_task", "Move a task to another column: NEEDS-ACTION, IN-PROCESS, ON-HOLD, COMPLETED or CANCELLED.", {
        "type": "object", "properties": {"account": {"type": "string"}, "list": {"type": "string"}, "href": {"type": "string"},
                                         "status": {"type": "string", "enum": list(davlib.TODO_STATUSES)}},
        "required": ["account", "list", "href", "status"]})
    def mcp_move_task(user, args):
        return save_task(user, args["account"], args["list"], {"status": args["status"]}, args["href"])

    @api.mcp_tool("search_contacts", "Search the user's contacts (CardDAV) by name, email, phone or company.", {
        "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}, access="read")
    def mcp_contacts(user, args):
        return {"contacts": [{k: c[k] for k in ("fn", "emails", "phones", "org", "title")}
                             for c in contacts(user, args.get("query", ""))[:50]]}
