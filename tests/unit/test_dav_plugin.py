"""Calendars and contacts: accounts, events, tasks, contacts and invitations, against a
CalDAV/CardDAV server kept in memory. Building and reading iCalendar and vCard data is
davlib's own code; only the network side is pretend."""
import concurrent.futures
import logging
import threading
import types

import pytest
from conftest import endpoint, hook, load_plugin, registered
from fastapi import HTTPException

from fukumail import db, security

dp = load_plugin("dav")
dl = dp.davlib
DavError = dp.DavError
ME = types.SimpleNamespace(id=1)
HOME, WORK, TODO, PEOPLE = "/dav/cal/home/", "/dav/cal/work/", "/dav/cal/todo/", "/dav/card/people/"
INVITE = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:inv-1@example.org\r\n"
          "DTSTAMP:20270101T000000Z\r\nDTSTART:20270210T140000Z\r\nDTEND:20270210T150000Z\r\nSUMMARY:Planning\r\n"
          "ORGANIZER:mailto:boss@example.org\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


def vcard(uid, fn, email="", tel="", org="", extra=""):
    return (f"BEGIN:VCARD\r\nVERSION:3.0\r\nUID:{uid}\r\nFN:{fn}\r\n" + (f"EMAIL:{email}\r\n" if email else "")
            + (f"TEL:{tel}\r\n" if tel else "") + (f"ORG:{org}\r\n" if org else "") + extra + "END:VCARD\r\n")


class Server:
    """Collections of resources {href: [etag, text]}. `down` lists collections whose queries
    fail; `fail` makes one method fail."""

    def __init__(self):
        self.password, self.cols, self.down, self.fail, self.log, self.n = "app-pw", {}, set(), {}, [], 0
        self.homes = {"calendar": ["/dav/cal/"], "addressbook": ["/dav/card/"]}
        self.etags, self.options = True, {}

    def col(self, href, kind, name, readonly=False, tasks=False):
        self.cols[href] = {"kind": kind, "name": name, "readonly": readonly, "tasks": tasks, "items": {}}

    def put(self, href, text):
        self.n += 1
        self.cols[href.rsplit("/", 1)[0] + "/"]["items"][href] = [f'"e{self.n}"', text]
        return f'"e{self.n}"'

    def items(self, href):
        if href in self.down:
            raise DavError("The server answered 503 Service Unavailable", 503)
        self.log.append(("REPORT", href))
        return self.cols[href]["items"]

    def found(self):
        return [{"href": h, "kind": c["kind"], "name": c["name"], "color": "#336699", "readonly": c["readonly"],
                 "ctag": "", "tasks": c["tasks"]} for h, c in self.cols.items()]


class Client:
    def __init__(self, srv, url, username, password):
        self.srv, self.password = srv, password
        self.base = (url if "://" in url else "https://" + url).rstrip("/") + "/"

    def request(self, method, href, body=None, headers=None, ok=(200, 201, 204, 207)):
        srv, headers = self.srv, headers or {}
        srv.log.append((method, href, headers.get("If-Match") or headers.get("If-None-Match")))
        if method in srv.fail:
            raise srv.fail.pop(method)
        col = srv.cols.get(href.rsplit("/", 1)[0] + "/")
        have = col["items"].get(href) if col else None
        if method == "GET":
            if not have:
                raise DavError(f"The server answered 404 Not Found for GET {href}", 404)
            return 200, {"etag": have[0]} if srv.etags else {}, have[1].encode(), href
        if ("If-Match" in headers and (not have or have[0] != headers["If-Match"])) or (headers.get("If-None-Match") == "*" and have):
            raise DavError(f"The server answered 412 Precondition Failed for {method} {href}", 412)
        if method == "DELETE":
            if col:
                col["items"].pop(href, None)
            return 204, {}, b"", href
        etag = srv.put(href, body)
        return 201, {"etag": etag} if srv.etags else {}, b"", href


class Now:
    """The plugin's thread pool, doing the work at once."""

    def submit(self, fn, *args):
        future = concurrent.futures.Future()
        future.set_result(fn(*args))
        return future


@pytest.fixture
def dav(empty_db, monkeypatch):
    monkeypatch.setenv("APP_SECRET", "d" * 40)
    monkeypatch.setattr(security, "_fernet", None)
    db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (1, 'me@example.com', '', '{}')")
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES (5, 1, 'me@example.com', 'me', 'imap', '{}', '{}', x'00')""")
    srv = Server()
    srv.col(HOME, "calendar", "Home", tasks=True)
    srv.col(WORK, "calendar", "Work", readonly=True)
    srv.col(TODO, "tasks", "To do", tasks=True)
    srv.col(PEOPLE, "addressbook", "People")

    def client(url, username, password, allow_private, verify):
        srv.options = {"allow_private": allow_private, "verify": verify, "password": password}
        return Client(srv, url, username, password)

    def discover(c):
        if "discover" in srv.fail:
            raise srv.fail.pop("discover")
        if c.password != srv.password:
            raise DavError("The calendar server didn't accept the username or password.", 401)
        return {"principal": "/dav/p/", "homes": srv.homes, "collections": srv.found()}

    def make_collection(c, home, kind, name):
        if "MKCOL" in srv.fail:
            raise srv.fail.pop("MKCOL")
        href = f"{home}new{len(srv.cols)}/"
        srv.col(href, kind, name, tasks=kind == "tasks")
        return href

    for name, fn in {
        "Client": client, "discover": discover, "make_collection": make_collection,
        "calendar_query": lambda c, href, s, e: [(h, *v) for h, v in srv.items(href).items() if "VEVENT" in v[1]],
        "todo_query": lambda c, href: [(h, *v) for h, v in srv.items(href).items() if "VTODO" in v[1]],
        "list_etags": lambda c, href: {h: v[0] for h, v in srv.items(href).items()},
        "multiget": lambda c, href, hrefs: {h: tuple(srv.cols[href]["items"][h]) for h in hrefs},
    }.items():
        monkeypatch.setattr(dl, name, fn)
    monkeypatch.setattr(dp, "pool", Now())
    monkeypatch.setattr(dp, "threading", types.SimpleNamespace(
        Lock=threading.Lock, Thread=lambda target, args, daemon: types.SimpleNamespace(start=lambda: target(*args))))
    settings = {}
    manager, api = registered("dav", dp, settings)

    def call(path, method="GET", **kwargs):
        return endpoint(api, path, method)(user=ME, **kwargs)

    def refused(path, method="GET", **kwargs):
        with pytest.raises(HTTPException) as err:
            call(path, method, **kwargs)
        return err.value.status_code, err.value.detail
    return types.SimpleNamespace(srv=srv, settings=settings, manager=manager, api=api, call=call, refused=refused,
                                 tool=lambda name, args: manager.mcp_tools[name]["fn"](ME, args))


def add(dav, **body):
    return dav.call("/accounts", "POST", body={"url": "dav.example.org", "username": "me", "password": "app-pw", **body})


# --- accounts ---------------------------------------------------------------------------------

def test_adding_an_account(dav, caplog):
    assert dav.refused("/accounts", "POST", body={"url": " "}) == (400, "Enter the server address")
    status, detail = dav.refused("/accounts", "POST", body={"url": "dav.example.org", "password": "wrong"})
    assert status == 400 and "didn't accept" in detail                      # never a 401: that means signed out of FukuMail
    assert "Adding a CalDAV/CardDAV account at 'dav.example.org' failed" in caplog.text
    dav.srv.put(PEOPLE + "ada.vcf", vcard("c1", "Ada Lovelace", "ada@example.org"))
    dav.settings.update(allow_private=True, tls_verify=False)
    acc = add(dav)
    assert "secret" not in acc and acc["label"] == "dav.example.org" and acc["url"] == "https://dav.example.org/"
    assert sorted(c["colour"] for c in acc["collections"]) == [0, 1, 2, 3] and all(c["enabled"] for c in acc["collections"])
    assert dav.srv.options == {"allow_private": True, "verify": False, "password": "app-pw"}
    listed = dav.call("/accounts")
    assert listed["allow_private"] is True and [a["id"] for a in listed["accounts"]] == [acc["id"]]
    assert [c["fn"] for c in dav.call("/contacts")["contacts"]] == ["Ada Lovelace"]          # read at once


def test_refreshing_keeps_choices_and_says_what_failed(dav, caplog):
    acc = add(dav, label="Mine")
    assert dav.call("/collections", "PUT", body={"account": acc["id"], "href": HOME, "colour": 13, "label": " Family ",
                                                 "enabled": False})["colour"] == 5
    with pytest.raises(HTTPException, match="isn't there any more"):
        dav.call("/collections", "PUT", body={"account": acc["id"], "href": "/nope/"})
    del dav.srv.cols[WORK]
    dav.srv.col("/dav/cal/new/", "calendar", "New")
    dav.srv.fail["discover"] = DavError("The server answered 503 Service Unavailable", 503)
    assert dav.refused("/accounts/{acc_id}/refresh", "POST", acc_id=acc["id"])[0] == 502
    assert dav.call("/accounts")["accounts"][0]["error"].startswith("The server answered 503")
    assert "Checking the CalDAV/CardDAV account Mine failed" in caplog.text
    dav.srv.password = "new-pw"
    out = dav.call("/accounts/{acc_id}", "PUT", acc_id=acc["id"], body={"label": "Renamed", "password": "new-pw"})
    cols = {c["href"]: c for c in out["collections"]}
    assert "error" not in out and out["label"] == "Renamed" and WORK not in cols
    assert (cols[HOME]["colour"], cols[HOME]["label"], cols[HOME]["enabled"]) == (5, "Family", False)    # kept
    assert cols["/dav/cal/new/"]["colour"] not in {cols[h]["colour"] for h in (TODO, PEOPLE, HOME)}        # a free colour
    dav.call("/accounts/{acc_id}/refresh", "POST", acc_id=acc["id"])
    assert dav.srv.options["password"] == "new-pw"                                                       # the new one was kept
    assert dav.refused("/accounts/{acc_id}/refresh", "POST", acc_id="gone") == (404, "That account isn't there any more")
    assert dav.call("/accounts/{acc_id}", "DELETE", acc_id=acc["id"]) == {"ok": True}
    assert dav.call("/accounts")["accounts"] == []


def test_new_calendars_task_lists_and_address_books(dav):
    acc = add(dav)
    assert dav.refused("/collections", "POST", body={"account": acc["id"], "kind": "journal", "name": "x"})[0] == 400
    assert dav.refused("/collections", "POST", body={"account": acc["id"], "kind": "tasks", "name": " "}) == (400, "Give it a name")
    dav.srv.fail["MKCOL"] = DavError("The server answered 403 Forbidden", 403)
    assert dav.refused("/collections", "POST", body={"account": acc["id"], "kind": "calendar", "name": "Trips"})[0] == 502
    out = dav.call("/collections", "POST", body={"account": acc["id"], "kind": "tasks", "name": "Chores", "colour": 6})
    assert [c["name"] for c in out["collections"]][-1] == "Chores"
    assert dav.call("/accounts")["accounts"][0]["collections"][-1]["colour"] == 6
    dav.srv.homes = {"calendar": [], "addressbook": []}
    dav.call("/accounts/{acc_id}/refresh", "POST", acc_id=acc["id"])
    assert "make it on the server itself" in dav.refused("/collections", "POST", body={"account": acc["id"], "kind": "addressbook",
                                                                                       "name": "Club"})[1]


# --- events ---------------------------------------------------------------------------------

EVENT = {"title": "Dentist", "start": "2027-01-12T09:30", "end": "2027-01-12T10:15", "tz": "Europe/Athens"}


def test_events_in_a_range_from_every_shown_calendar(dav):
    acc = add(dav)
    for start, end, why in (("soon", "2027-02-01", "start must be a date"), ("2027-02-01", "2027-01-01", "at most 400 days"),
                            ("2027-01-01", "2028-03-01", "at most 400 days")):
        assert why in dav.refused("/events", start=start, end=end)[1]
    dav.call("/event", "PUT", body={"account": acc["id"], "calendar": HOME, "fields": EVENT})
    dav.call("/event", "PUT", body={"account": acc["id"], "calendar": HOME,
                                    "fields": {"title": "Holiday", "start": "2027-01-12", "end": "2027-01-12", "all_day": True}})
    dav.srv.put(WORK + "w.ics", dl.build_event({"title": "Review", "start": "2027-01-20T10:00", "end": "2027-01-20T11:00", "tz": "UTC"})[0])
    out = dav.call("/events", start="2027-01-01", end="2027-02-01")
    assert [(e["title"], e["readonly"]) for e in out["events"]] == [("Holiday", False), ("Dentist", False), ("Review", True)]
    assert out["errors"] == []
    asked = len(dav.srv.log)
    dav.call("/events", start="2027-01-01", end="2027-02-01")
    assert len(dav.srv.log) == asked                                   # a minute's cache
    dav.call("/collections", "PUT", body={"account": acc["id"], "href": WORK, "label": "Office"})
    dav.srv.down.add(WORK)
    assert dav.call("/events", start="2027-01-01", end="2027-02-01")["errors"] == ["Office: The server answered 503 Service Unavailable"]
    assert dav.tool("list_events", {"start": "2027-01-01", "end": "2027-02-01"})["errors"]


def test_opening_changing_and_moving_an_event(dav):
    acc = add(dav)
    saved = dav.call("/event", "PUT", body={"account": acc["id"], "calendar": HOME, "fields": EVENT})
    opened = dav.call("/event", account=acc["id"], href=saved["href"])
    assert (opened["title"], opened["etag"], opened["account"]) == ("Dentist", '"e1"', acc["id"])
    assert dav.refused("/event", account=acc["id"], href=HOME + "gone.ics")[0] == 502
    changed = {**EVENT, "title": "Dentist (moved)"}
    dav.call("/event", "PUT", body={"account": acc["id"], "calendar": HOME, "fields": changed, "href": saved["href"], "etag": opened["etag"]})
    assert ("PUT", saved["href"], '"e1"') in dav.srv.log
    status, detail = dav.refused("/event", "PUT", body={"account": acc["id"], "calendar": HOME, "fields": changed,
                                                        "href": saved["href"], "etag": '"e1"'})
    assert status == 409 and "Someone changed this event" in detail
    assert dav.refused("/event", "PUT", body={"account": acc["id"], "calendar": WORK, "fields": EVENT}) == (403, "That calendar is read-only")
    assert dav.refused("/event", "PUT", body={"account": acc["id"], "calendar": TODO, "fields": EVENT})[0] == 404
    assert "Give the event a title" in dav.refused("/event", "PUT", body={"account": acc["id"], "calendar": HOME, "fields": {"title": ""}})[1]
    dav.srv.col("/dav/cal/trips/", "calendar", "Trips")
    dav.call("/accounts/{acc_id}/refresh", "POST", acc_id=acc["id"])
    moved = dav.call("/event", "PUT", body={"account": acc["id"], "calendar": "/dav/cal/trips/", "fields": changed, "href": saved["href"]})
    assert moved["href"].startswith("/dav/cal/trips/") and not dav.srv.cols[HOME]["items"]
    dav.srv.fail["DELETE"] = DavError("The server answered 403 Forbidden", 403)
    assert dav.refused("/event", "PUT", body={"account": acc["id"], "calendar": HOME, "fields": changed, "href": moved["href"]})[0] == 502
    assert list(dav.srv.cols[HOME]["items"]) == [] and len(dav.srv.cols["/dav/cal/trips/"]["items"]) == 1    # no copy left behind


def test_deleting_an_event_or_one_occurrence(dav):
    acc = add(dav)
    series = dav.call("/event", "PUT", body={"account": acc["id"], "calendar": HOME,
                                             "fields": {**EVENT, "start": "2027-01-04T09:00", "end": "2027-01-04T09:15", "repeat": "WEEKLY"}})
    dav.call("/event/delete", "POST", body={"account": acc["id"], "href": series["href"], "occurrence_start": "2027-01-11T09:00:00+02:00"})
    days = [e["start"][:10] for e in dav.call("/events", start="2027-01-01", end="2027-01-20")["events"]]
    assert days == ["2027-01-04", "2027-01-18"]
    dav.srv.etags = False                                                # a server that sends no ETag
    assert "Not a repeating event" in dav.refused("/event/delete", "POST", body={
        "account": acc["id"], "href": dav.call("/event", "PUT", body={"account": acc["id"], "calendar": HOME, "fields": EVENT})["href"],
        "occurrence_start": "2027-01-12T09:30:00+02:00"})[1]
    dav.srv.etags = True
    assert dav.refused("/event/delete", "POST", body={"account": acc["id"], "href": series["href"], "etag": '"old"'})[0] == 409
    assert dav.call("/event/delete", "POST", body={"account": acc["id"], "href": series["href"]}) == {"ok": True}
    assert series["href"] not in dav.srv.cols[HOME]["items"]


def test_agents_list_calendars_and_add_events(dav):
    acc = add(dav)
    kinds = {c["href"]: (c["kind"], c["readonly"]) for c in dav.tool("list_calendars", {})["collections"]}
    assert kinds[WORK] == ("calendar", True) and kinds[PEOPLE] == ("addressbook", False)
    made = dav.tool("create_event", {**EVENT, "calendar": "/not/mine/"})
    assert made["calendar"] == HOME                                      # the first writable one
    with pytest.raises(HTTPException, match="Give the event a title"):
        dav.tool("create_event", {"title": "", "start": "x"})
    dav.call("/collections", "PUT", body={"account": acc["id"], "href": HOME, "enabled": False})
    with pytest.raises(HTTPException, match="No writable calendar"):
        dav.tool("create_event", EVENT)


# --- tasks -----------------------------------------------------------------------------------

def test_the_task_board(dav):
    acc = add(dav)
    assert dav.refused("/task", "PUT", body={"account": acc["id"], "list": WORK, "fields": {"title": "x"}})[0] == 404
    first = dav.call("/task", "PUT", body={"account": acc["id"], "list": TODO, "fields": {"title": "Pay rent", "priority": 5, "colour": "x"}})
    urgent = dav.call("/task", "PUT", body={"account": acc["id"], "list": HOME, "fields": {"title": "Call Ana", "priority": 1}})
    assert first["etag"] == '"e1"' and first["href"].startswith(TODO)
    dav.srv.put(HOME + "e.ics", dl.build_event(EVENT)[0])               # events in the same calendar aren't cards
    board = dav.call("/tasks")
    assert [t["title"] for t in board["tasks"]] == ["Call Ana", "Pay rent"]
    assert [lst["kind"] for lst in board["lists"]] == ["tasks", "calendar"]          # task lists first
    dav.srv.put(TODO + "late.ics", dl.build_todo({"title": "Added elsewhere"})[0])
    assert len(dav.call("/tasks")["tasks"]) == 2 and len(dav.call("/tasks", fresh=True)["tasks"]) == 3      # cached briefly
    moved = dav.call("/task", "PUT", body={"account": acc["id"], "list": TODO, "href": first["href"], "etag": first["etag"],
                                           "fields": {"status": "IN-PROCESS"}})
    assert moved["status"] == "IN-PROCESS"
    status, detail = dav.refused("/task", "PUT", body={"account": acc["id"], "list": TODO, "href": first["href"], "etag": first["etag"],
                                                       "fields": {"status": "COMPLETED"}})
    assert status == 409 and "changed elsewhere" in detail
    assert dav.refused("/task", "PUT", body={"account": acc["id"], "list": TODO, "fields": {"title": ""}}) == (400, "Give the task a title")
    assert dav.tool("list_tasks", {"status": "in-process"})["tasks"][0]["title"] == "Pay rent"
    assert dav.tool("move_task", {"account": acc["id"], "list": HOME, "href": urgent["href"], "status": "COMPLETED"})["status"] == "COMPLETED"
    dav.srv.down.add(HOME)
    assert dav.call("/tasks", fresh=True)["errors"] == ["Home: The server answered 503 Service Unavailable"]


@pytest.mark.parametrize("href", [WORK + "x.ics", TODO + "sub/x.ics", TODO + "..%2Fx.ics", TODO + "a\\b.ics", TODO + "x" * 1000])
def test_a_task_must_be_a_file_in_its_own_list(dav, href):
    acc = add(dav)
    assert dav.refused("/task/delete", "POST", body={"account": acc["id"], "list": TODO, "href": href}) == (400, "That task isn't in this list")


def test_deleting_tasks(dav):
    acc = add(dav)
    task = dav.call("/task", "PUT", body={"account": acc["id"], "list": HOME, "fields": {"title": "Old"}})
    event = dav.call("/event", "PUT", body={"account": acc["id"], "calendar": HOME, "fields": EVENT})
    assert dav.refused("/task/delete", "POST", body={"account": acc["id"], "list": HOME, "href": event["href"]}) == (400, "That isn't a task")
    assert dav.refused("/task/delete", "POST", body={"account": acc["id"], "list": HOME, "href": task["href"], "etag": '"old"'})[0] == 409
    assert dav.refused("/task/delete", "POST", body={"account": acc["id"], "list": HOME, "href": HOME + "gone.ics"})[0] == 502
    assert dav.call("/task/delete", "POST", body={"account": acc["id"], "list": HOME, "href": task["href"], "etag": task["etag"]}) == {"ok": True}
    dav.srv.cols[HOME]["readonly"] = True
    dav.call("/accounts/{acc_id}/refresh", "POST", acc_id=acc["id"])
    assert dav.refused("/task/delete", "POST", body={"account": acc["id"], "list": HOME, "href": event["href"]}) == (403, "That task list is read-only")


def test_lists_from_before_tasks_existed_are_looked_at_again(dav):
    acc = add(dav)
    old = dav.api.storage(1).get("accounts")
    for c in old[0]["collections"]:
        c.pop("tasks")
    dav.api.storage(1).set("accounts", old)
    dav.srv.fail["discover"] = DavError("The server answered 503 Service Unavailable", 503)
    dav.call("/tasks")
    assert all(c["tasks"] is False for c in dav.api.storage(1).get("accounts")[0]["collections"])     # asked once, not every visit
    dav.call("/accounts/{acc_id}/refresh", "POST", acc_id=acc["id"])
    assert {c["href"]: c["tasks"] for c in dav.call("/accounts")["accounts"][0]["collections"]}[TODO] is True


def test_a_card_from_an_email_and_back(dav, monkeypatch):
    from fukumail import service
    with pytest.raises(HTTPException, match="There is no task list yet"):
        dav.tool("create_task", {"title": "x"})
    acc = add(dav)
    msg = {"subject": "Urgent: send the report by tomorrow", "from": {"name": "Ana", "email": "ana@example.org"},
           "date": 1800000000, "text": "word " * 400, "msgid": "<r1@example.org>"}
    monkeypatch.setattr(service, "get_message", lambda user, account, folder, uid: msg)
    assert dav.refused("/task/from-mail", "POST", body={"mail_account": "five", "uid": 1}) == (400, "Which email?")
    card = dav.call("/task/from-mail", "POST", body={"mail_account": 5, "folder": "INBOX", "uid": 3})
    assert card["title"] == msg["subject"] and card["priority"] == 1 and card["due"] and card["message_id"] == "r1@example.org"
    assert card["notes"].startswith("From: Ana <ana@example.org>\nDate: 2027-01-15 08:00 UTC\n\nword word") and card["notes"].endswith("…")
    assert dav.api.storage(1).get("last_tasklist") == [acc["id"], TODO]
    msg.update(subject="", **{"from": {"email": "ana@example.org"}}, date=0, text="")
    plain = dav.call("/task/from-mail", "POST", body={"mail_account": 5, "uid": 4, "account": acc["id"], "list": HOME})
    assert (plain["title"], plain["notes"], plain["list"]) == ("(no subject)", "From: ana@example.org", HOME)
    made = dav.tool("create_task", {"title": "From an agent", "labels": ["mine"]})
    assert made["labels"] == ["mine", "agent"] and made["list"] == HOME           # the list used last
    assert dav.refused("/task/mail", message_id=" ") == (400, "This task has no email")
    assert dav.refused("/task/mail", message_id="r1@example.org")[0] == 404
    db.run("INSERT INTO messages(account_id, folder, uid, msgid, date) VALUES (5, 'Archive', 9, '<r1@example.org>', 1)")
    assert dav.call("/task/mail", message_id="<r1@example.org>") == {"account": 5, "folder": "Archive", "uid": 9}


# --- contacts --------------------------------------------------------------------------------

def test_contacts_are_copied_kept_in_step_and_searched(dav, caplog):
    dav.srv.put(PEOPLE + "ada.vcf", vcard("c1", "Ada Lovelace", "ada@example.org", org="Engines"))
    dav.srv.put(PEOPLE + "bob.vcf", vcard("c2", "Bob", "bob@example.org", tel="+30 210 000"))
    acc = add(dav)
    assert [c["fn"] for c in dav.call("/contacts", q="engines")["contacts"]] == ["Ada Lovelace"]
    assert [c["fn"] for c in dav.call("/contacts", q="210")["contacts"]] == ["Bob"]
    assert [c["fn"] for c in dav.call("/contacts", q="BOB@")["contacts"]] == ["Bob"]
    dav.srv.put(PEOPLE + "ada.vcf", vcard("c1", "Ada King", "ada@example.org"))
    del dav.srv.cols[PEOPLE]["items"][PEOPLE + "bob.vcf"]
    assert [c["fn"] for c in dav.call("/contacts", refresh=True)["contacts"]] == ["Ada King"]
    dav.srv.down.add(PEOPLE)
    dav.call("/contacts", refresh=True)
    assert "Contacts sync of dav.example.org failed" in caplog.text and len(dav.call("/contacts")["contacts"]) == 1
    dav.srv.down.clear()
    inner = {}
    real = dl.multiget

    def multiget(c, href, hrefs):
        inner.update(dav.call("/contacts", refresh=True))             # a second sync meanwhile waits for this one
        return real(c, href, hrefs)
    dl.multiget = multiget
    try:
        dav.srv.put(PEOPLE + "cy.vcf", vcard("c3", "Cy", "cy@example.org"))
        dav.call("/contacts", refresh=True)
    finally:
        dl.multiget = real
    assert inner["syncing"] is True
    dav.call("/collections", "PUT", body={"account": acc["id"], "href": PEOPLE, "enabled": False})
    assert dav.call("/contacts")["contacts"] == []                     # a hidden book's cards go


def test_contacts_in_address_suggestions(dav, monkeypatch):
    suggest = hook(dav.manager, "contact_suggestions")
    ctx = types.SimpleNamespace(user=ME)
    assert suggest(ctx, "ada", 5) == []
    for n in range(3):
        dav.srv.put(PEOPLE + f"a{n}.vcf", vcard(f"c{n}", f"Ada {n}", f"ada{n}@example.org"))
    add(dav)
    assert [s["email"] for s in suggest(ctx, "ADA", 2)] == ["ada0@example.org", "ada1@example.org"]
    monkeypatch.setattr(dp, "CONTACTS_FRESH", -1)                      # stale: read again, in the background
    asked = len(dav.srv.log)
    assert len(suggest(ctx, "example", 10)) == 3 and len(dav.srv.log) > asked
    dav.call("/contacts")
    assert len(dav.tool("search_contacts", {"query": "ada 1"})["contacts"]) == 1


def test_saving_and_deleting_contacts(dav):
    acc = add(dav)
    new = dav.call("/contact", "PUT", body={"account": acc["id"], "book": PEOPLE, "fields": {"fn": "Cy", "emails": [{"value": "cy@x.org"}]}})
    assert new["fn"] == "Cy" and new["etag"] == '"e1"' and ("PUT", new["href"], "*") in dav.srv.log
    edit = {"fn": "Cy Young", "emails": [{"value": "cy@x.org"}]}
    out = dav.call("/contact", "PUT", body={"account": acc["id"], "book": PEOPLE, "fields": edit, "href": new["href"], "etag": new["etag"]})
    assert out["fn"] == "Cy Young" and ("PUT", new["href"], '"e1"') in dav.srv.log
    text = dav.srv.cols[PEOPLE]["items"][new["href"]][1]
    dav.srv.put(new["href"], text.replace("END:VCARD", "PHOTO:AAAA\r\nEND:VCARD"))                  # Mac Contacts rewrote it
    again = dav.call("/contact", "PUT", body={"account": acc["id"], "book": PEOPLE, "fields": {**edit, "note": "hi"},
                                              "href": new["href"], "etag": out["etag"]})
    assert again["note"] == "hi"
    dav.srv.put(new["href"], dav.srv.cols[PEOPLE]["items"][new["href"]][1].replace("Cy Young", "C. Young"))   # a real change
    assert dav.refused("/contact", "PUT", body={"account": acc["id"], "book": PEOPLE, "fields": edit, "href": new["href"],
                                                "etag": again["etag"]})[0] == 409
    dav.srv.fail["PUT"] = DavError("The server answered 412 Precondition Failed", 412)
    assert dav.refused("/contact", "PUT", body={"account": acc["id"], "book": PEOPLE, "fields": edit})[0] == 409
    assert "name or an email" in dav.refused("/contact", "PUT", body={"account": acc["id"], "book": PEOPLE, "fields": {"fn": ""}})[1]
    assert dav.refused("/contact", "PUT", body={"account": acc["id"], "book": HOME, "fields": edit})[0] == 404
    dav.srv.fail["DELETE"] = DavError("The server answered 403 Forbidden", 403)
    assert dav.refused("/contact/delete", "POST", body={"account": acc["id"], "href": new["href"]})[0] == 502
    current = dav.srv.cols[PEOPLE]["items"][new["href"]][0]
    assert dav.call("/contact/delete", "POST", body={"account": acc["id"], "href": new["href"], "etag": current}) == {"ok": True}
    assert dav.call("/contacts")["contacts"] == []
    dav.srv.cols[PEOPLE]["readonly"] = True
    dav.call("/accounts/{acc_id}/refresh", "POST", acc_id=acc["id"])
    assert dav.refused("/contact", "PUT", body={"account": acc["id"], "book": PEOPLE, "fields": edit}) == (403, "That address book is read-only")


# --- invitations -------------------------------------------------------------------------------

def test_invitations_in_mail(dav, monkeypatch, caplog):
    from fukumail import service
    caplog.set_level(logging.DEBUG)
    acc = add(dav)
    files = {1: INVITE.encode(), 2: b"not a calendar", 3: None}

    def attachment(user, account, folder, uid, part):
        if files[part] is None:
            raise LookupError("gone")
        return {"data": files[part]}
    monkeypatch.setattr(service, "attachment", attachment)
    view = hook(dav.manager, "message_view")
    msg = {"account": 5, "folder": "INBOX", "uid": 7}

    def parsed(part, size=900, name="invite.ics", ctype="application/octet-stream"):
        return {"attachments": [{"content_type": "text/plain", "filename": "a.txt", "size": 1, "part": 9},
                                {"content_type": ctype, "filename": name, "size": size, "part": part}]}
    ctx = types.SimpleNamespace(user=ME)
    banner = view(ctx, parsed(1), msg)
    assert banner["invite"]["title"] == "Planning" and banner["invite"]["part"] == 1 and banner["has_calendars"] is True
    assert view(ctx, {"attachments": []}, msg) is None
    assert view(ctx, parsed(1, size=600 * 1024), msg) is None           # too big to read for a banner
    assert view(ctx, parsed(2, name="x.bin", ctype="text/calendar"), msg) is None
    assert view(ctx, parsed(3), msg) is None and "Invitation not readable" in caplog.text
    added = dav.call("/invitation", "POST", body={"mail_account": "5", "folder": "INBOX", "uid": "7", "part": "1",
                                                  "account": acc["id"], "calendar": HOME})
    assert added == {"href": HOME + "inv-1example.org.ics", "calendar": "Home"}       # named after its UID, made safe
    assert dav.refused("/invitation", "POST", body={"mail_account": 5, "folder": "INBOX", "uid": 7, "part": 2,
                                                    "account": acc["id"], "calendar": HOME}) == (400, "This invitation can't be read")
    dav.srv.fail["PUT"] = DavError("The server answered 507 Insufficient Storage", 507)
    assert dav.refused("/invitation", "POST", body={"mail_account": 5, "folder": "INBOX", "uid": 7, "part": 1,
                                                    "account": acc["id"], "calendar": HOME})[0] == 502


# --- odd input: the person's mistake is a 400, only the calendar server's failure a 502 --------

ODD = [None, True, 5, -1, 1.5, 10 ** 400, float("inf"), "", "x", "a\r\nb", "\ud800", [], ["x"], [None], {}, {"a": 1}, [{"value": 5}],
       [{"value": {"a": 1}, "type": ["x"]}]]


def odd_bodies(good):
    """The good body with one value at a time (also inside `fields`) replaced by each odd one."""
    for key in good:
        for odd in ODD:
            yield {**good, key: odd}
    for key in good.get("fields") or {}:
        for odd in ODD:
            yield {**good, "fields": {**good["fields"], key: odd}}


def test_no_odd_value_is_a_server_error(dav, monkeypatch):
    from fukumail import service
    a = add(dav)["id"]
    monkeypatch.setattr(service, "get_message", lambda *args: {"subject": "Hi", "text": "Hello", "date": 0})
    monkeypatch.setattr(service, "attachment", lambda *args: {"data": INVITE.encode()})
    when = {"title": "Lunch", "start": "2027-01-04T12:00", "end": "2027-01-04T13:00", "all_day": False, "tz": "Europe/Athens",
            "location": "Here", "description": "Food", "repeat": "WEEKLY", "uid": "u"}
    person = {"fn": "Ada", "emails": [{"value": "ada@example.org", "type": "home"}], "phones": [{"value": "1", "type": "cell"}],
              "org": "x", "title": "x", "note": "x", "bday": "2000-01-01", "adr": "x", "url": "https://example.org", "uid": "u"}
    todo = {"title": "Call", "notes": "x", "status": "NEEDS-ACTION", "priority": 1, "due": "2027-01-31", "labels": ["a"], "message_id": "a@b"}
    event, card, task = HOME + "e.ics", PEOPLE + "c.vcf", TODO + "t.ics"
    good = [("/event", "PUT", {"account": a, "calendar": HOME, "fields": when}),
            ("/event", "PUT", {"account": a, "calendar": HOME, "fields": when, "href": event, "etag": "", "occurrence_start": "2027-01-04T12:00",
                               "from_account": a}),
            ("/event/delete", "POST", {"account": a, "href": event, "etag": "", "occurrence_start": "2027-01-04T12:00", "tz": "UTC"}),
            ("/contact", "PUT", {"account": a, "book": PEOPLE, "fields": person}),
            ("/contact", "PUT", {"account": a, "book": PEOPLE, "fields": person, "href": card, "etag": ""}),
            ("/contact/delete", "POST", {"account": a, "href": card, "etag": ""}),
            ("/task", "PUT", {"account": a, "list": TODO, "fields": todo}),
            ("/task", "PUT", {"account": a, "list": TODO, "fields": todo, "href": task, "etag": ""}),
            ("/task/delete", "POST", {"account": a, "list": TODO, "href": task, "etag": ""}),
            ("/task/from-mail", "POST", {"mail_account": 5, "folder": "INBOX", "uid": 1, "account": a, "list": TODO}),
            ("/invitation", "POST", {"mail_account": 5, "folder": "INBOX", "uid": 1, "part": 2, "account": a, "calendar": HOME})]
    errors = []
    for path, method, body in good:
        for sent in [body, *odd_bodies(body)]:
            dav.srv.put(event, dl.build_event(when)[0])
            dav.srv.put(card, vcard("c", "Ada", "ada@example.org"))
            dav.srv.put(task, dl.build_todo(todo)[0])
            try:
                dav.call(path, method, body=sent)
            except HTTPException as exc:
                if exc.status_code >= 500 and "answered 404" not in exc.detail or sent is body:
                    errors.append((path, exc.status_code, exc.detail, sent))
            except Exception as exc:  # noqa: BLE001 - what the test looks for: it would be a 500
                errors.append((path, type(exc).__name__, str(exc)[:80], {k: v for k, v in sent.items() if v != body[k]}))
    assert not errors, f"{len(errors)} server errors:\n" + "\n".join(str(e)[:260] for e in errors[:400])


def test_mistakes_say_what_is_wrong(dav):
    a = add(dav)["id"]
    new = {"account": a, "calendar": HOME}
    lunch = {"title": "Lunch", "start": "2027-01-04T12:00", "tz": "UTC"}
    for fields, says in (({**lunch, "title": " "}, "Give the event a title"), ({**lunch, "end": "2027-01-04T11:00"}, "ends before"),
                         ({**lunch, "start": "tomorrow at noon"}, "Dates look like"), (["Lunch"], "should be an object"),
                         ({**lunch, "start": "9999-12-31", "all_day": True}, "too far away")):
        code, detail = dav.refused("/event", "PUT", body={**new, "fields": fields})
        assert code == 400 and says in detail, (fields, code, detail)
    for fields, says in (({"org": "x"}, "a name or an email"), ({"fn": "Ada", "emails": "ada@example.org"}, "Emails should be a list"),
                         ({"fn": "Ada", "phones": ["1"]}, "Phones should be a list")):
        code, detail = dav.refused("/contact", "PUT", body={"account": a, "book": PEOPLE, "fields": fields})
        assert code == 400 and says in detail, (fields, code, detail)
    assert dav.refused("/invitation", "POST", body={"mail_account": 5, "uid": "x", "part": 2}) == (400, "Which invitation?")
    assert dav.refused("/event/delete", "POST", body={"account": a, "href": HOME + "e.ics", "etag": "\u20ac"})[0] == 400
    dav.srv.fail["PUT"] = DavError("The server answered 503 Service Unavailable", 503)
    assert dav.refused("/event", "PUT", body={**new, "fields": lunch})[0] == 502                      # the server's failure stays one


@pytest.mark.parametrize("path", ["/event/delete", "/contact/delete"])
@pytest.mark.parametrize("href", [None, "", " ", "/", ".", "..", "?x", "#x", HOME, PEOPLE, HOME + "%20", HOME + ".."])
def test_only_one_item_can_be_deleted_never_a_whole_calendar(dav, path, href):
    a = add(dav)["id"]
    dav.srv.log.clear()
    assert dav.refused(path, "POST", body={"account": a, "href": href})[0] == 400
    assert not [x for x in dav.srv.log if x[0] == "DELETE"]


def test_a_contact_cannot_smuggle_in_a_line(dav):
    card, _ = dl.build_vcard({"fn": "Ada", "emails": [{"value": "ada@example.org", "type": "home\r\nNOTE:x"}],
                              "url": "https://example.org\r\nNOTE:y", "uid": "u\r\nNOTE:z"})
    assert "\r\nNOTE" not in card and "URL:https://example.org" in card


def test_another_apps_own_type_is_kept_on_an_unchanged_line():
    line = "TEL;TYPE=_$!<Main>!$_:123"
    old = vcard("c", "Ada", extra=line + "\r\n")
    was = dl.parse_vcard(old)["phones"][0]
    assert line in dl.build_vcard({"fn": "Ada", "phones": [was]}, old)[0]
