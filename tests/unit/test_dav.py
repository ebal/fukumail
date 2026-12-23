"""The dav plugin's protocol pieces: WebDAV answers, events, recurrences and vCards."""
import datetime as dt
import importlib.util
from zoneinfo import ZoneInfo

import pytest

from conftest import ROOT

_spec = importlib.util.spec_from_file_location("davlib", ROOT / "plugins" / "dav" / "davlib.py")
dl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dl)

UTC = dt.timezone.utc
ATH = ZoneInfo("Europe/Athens")

MULTISTATUS = b"""<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:card="urn:ietf:params:xml:ns:carddav"
   xmlns:ical="http://apple.com/ns/ical/">
 <d:response><d:href>/dav/calendars/me/</d:href>
  <d:propstat><d:prop><d:resourcetype><d:collection/></d:resourcetype></d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
 <d:response><d:href>/dav/calendars/me/work%20stuff/</d:href>
  <d:propstat><d:prop><d:resourcetype><d:collection/><c:calendar/></d:resourcetype><d:displayname>Work</d:displayname>
   <ical:calendar-color>#FF8800FF</ical:calendar-color>
   <d:current-user-privilege-set><d:privilege><d:read/></d:privilege><d:privilege><d:write/></d:privilege></d:current-user-privilege-set>
  </d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>
  <d:propstat><d:prop><d:sync-token/></d:prop><d:status>HTTP/1.1 404 Not Found</d:status></d:propstat></d:response>
 <d:response><d:href>/dav/calendars/me/holidays/</d:href>
  <d:propstat><d:prop><d:resourcetype><d:collection/><c:calendar/></d:resourcetype>
   <d:current-user-privilege-set><d:privilege><d:read/></d:privilege></d:current-user-privilege-set></d:prop>
   <d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
 <d:response><d:href>/dav/calendars/me/tasks/</d:href>
  <d:propstat><d:prop><d:resourcetype><d:collection/><c:calendar/></d:resourcetype>
   <c:supported-calendar-component-set><c:comp name="VTODO"/></c:supported-calendar-component-set></d:prop>
   <d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
 <d:response><d:href>/dav/addressbooks/me/contacts/</d:href>
  <d:propstat><d:prop><d:resourcetype><d:collection/><card:addressbook/></d:resourcetype><d:displayname>Contacts</d:displayname></d:prop>
   <d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>
</d:multistatus>"""


def test_collections_from_a_propfind():
    rows = dl.multistatus(MULTISTATUS, "https://dav.example.org/dav/")
    cols = [c for c in (dl.collection(r) for r in rows) if c]
    assert [(c["kind"], c["name"], c["readonly"], c["tasks"]) for c in cols] == [
        ("calendar", "Work", False, True), ("calendar", "holidays", True, True), ("tasks", "tasks", False, True),
        ("addressbook", "Contacts", False, False)]
    assert cols[0]["href"] == "/dav/calendars/me/work stuff/"     # decoded


def test_private_servers_are_refused_unless_allowed():
    with pytest.raises(dl.DavError, match="private network"):
        dl.Client("http://127.0.0.1:5232/").request("PROPFIND", "")
    assert dl.Client("radicale.lan", allow_private=True).base == "https://radicale.lan/"


def test_new_timed_event_round_trip():
    ics, uid = dl.build_event({"title": "Dentist", "start": "2027-01-12T09:30", "end": "2027-01-12T10:15",
                               "tz": "Europe/Athens", "location": "Kifisias 1", "repeat": ""})
    assert "TZID=Europe/Athens" in ics and "SUMMARY:Dentist" in ics
    f = dl.master_fields(ics)
    assert f["uid"] == uid and f["title"] == "Dentist" and not f["all_day"]
    assert f["start"].startswith("2027-01-12T09:30") and f["tz"] == "Europe/Athens"
    occ = dl.occurrences(ics, dt.datetime(2027, 1, 1, tzinfo=UTC), dt.datetime(2027, 2, 1, tzinfo=UTC))
    assert len(occ) == 1 and occ[0]["location"] == "Kifisias 1" and not occ[0]["recurring"]


def test_all_day_and_validation():
    ics, _ = dl.build_event({"title": "Holiday", "start": "2027-08-01", "end": "2027-08-01", "all_day": True})
    f = dl.master_fields(ics)
    assert f["all_day"] and f["start"] == "2027-08-01" and f["end"] == "2027-08-02"    # end is exclusive
    with pytest.raises(dl.DavError, match="title"):
        dl.build_event({"title": " ", "start": "2027-08-01"})
    with pytest.raises(dl.DavError, match="ends before"):
        dl.build_event({"title": "x", "start": "2027-08-01T10:00", "end": "2027-08-01T09:00", "tz": "UTC"})


def test_weekly_series_expands_and_one_can_be_removed():
    ics, _ = dl.build_event({"title": "Standup", "start": "2027-01-04T09:00", "end": "2027-01-04T09:15",
                             "tz": "Europe/Athens", "repeat": "WEEKLY"})
    jan = (dt.datetime(2027, 1, 1, tzinfo=UTC), dt.datetime(2027, 2, 1, tzinfo=UTC))
    occ = dl.occurrences(ics, *jan)
    assert [o["start"][:10] for o in occ] == ["2027-01-04", "2027-01-11", "2027-01-18", "2027-01-25"]
    assert all(o["recurring"] for o in occ)
    fewer = dl.exclude_occurrence(ics, "2027-01-11T09:00:00+02:00")
    assert [o["start"][:10] for o in dl.occurrences(fewer, *jan)] == ["2027-01-04", "2027-01-18", "2027-01-25"]


def test_moving_one_occurrence_moves_the_series():
    ics, _ = dl.build_event({"title": "Standup", "start": "2027-01-04T09:00", "end": "2027-01-04T09:15",
                             "tz": "Europe/Athens", "repeat": "WEEKLY"})
    # The person opened the 18 January one and moved it an hour later.
    moved, _ = dl.build_event({"title": "Standup", "start": "2027-01-18T10:00", "end": "2027-01-18T10:30",
                               "tz": "Europe/Athens"}, ics, occurrence_start="2027-01-18T09:00")
    f = dl.master_fields(moved)
    assert f["start"].startswith("2027-01-04T10:00") and f["end"].startswith("2027-01-04T10:30")
    assert f["repeat"] == "WEEKLY"
    assert "SEQUENCE:1" in moved


def test_custom_rules_are_kept_unless_changed():
    ics = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\nBEGIN:VEVENT\r\nUID:a@b\r\nDTSTAMP:20270101T000000Z\r\n"
           "DTSTART:20270104T080000Z\r\nDTEND:20270104T090000Z\r\nRRULE:FREQ=WEEKLY;BYDAY=MO,WE\r\nSUMMARY:Gym\r\n"
           "X-CUSTOM:keep me\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    assert dl.master_fields(ics)["repeat"] == "CUSTOM"
    out, uid = dl.build_event({"title": "Gym!", "repeat": "CUSTOM"}, ics)
    assert uid == "a@b" and "BYDAY=MO,WE" in out and "X-CUSTOM:keep me" in out and "SUMMARY:Gym!" in out


INVITE = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:inv-1@example.org\r\n"
          "DTSTAMP:20270101T000000Z\r\nDTSTART:20270210T140000Z\r\nDTEND:20270210T150000Z\r\nSUMMARY:Planning\r\n"
          "ORGANIZER:mailto:boss@example.org\r\nLOCATION:Room 2\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


def test_invitations():
    info = dl.invite_summary(INVITE)
    assert info["method"] == "REQUEST" and info["title"] == "Planning" and info["organizer"] == "boss@example.org"
    ics, uid = dl.event_only(INVITE)
    assert "METHOD" not in ics and uid == "inv-1@example.org"
    assert dl.invite_summary("not a calendar") is None


VCARD = ("BEGIN:VCARD\r\nVERSION:3.0\r\nUID:c1\r\nFN:Ada Lovelace\r\nN:Lovelace;Ada;;;\r\n"
         "item1.EMAIL;TYPE=INTERNET,WORK,pref:ada@example.org\r\nEMAIL;TYPE=HOME:ada@home.example\r\n"
         "TEL;TYPE=CELL,VOICE:+44 20 7946 0000\r\nORG:Analytical Engines\\, Ltd;Research\r\n"
         "NOTE:Line one\\nLine two with a very long text that has to be folded somewhere around here so th\r\n"
         " at the parser unfolds it\r\nPHOTO;ENCODING=b;TYPE=JPEG:AAAA\r\nX-SOCIAL:@ada\r\nEND:VCARD\r\n")


def test_parse_vcard():
    c = dl.parse_vcard(VCARD)
    assert c["fn"] == "Ada Lovelace" and c["uid"] == "c1"
    assert c["emails"] == [{"value": "ada@example.org", "type": "work"}, {"value": "ada@home.example", "type": "home"}]
    assert c["phones"] == [{"value": "+44 20 7946 0000", "type": "cell"}]
    assert c["org"] == "Analytical Engines, Ltd, Research"
    assert c["note"].startswith("Line one\nLine two") and c["note"].endswith("so that the parser unfolds it")
    assert dl.parse_vcard("BEGIN:VCARD\r\nN:Doe;Jane;;;\r\nEND:VCARD")["fn"] == "Jane Doe"


def test_build_vcard_keeps_what_it_does_not_edit():
    out, uid = dl.build_vcard({"fn": "Ada King", "emails": [{"value": "ada@example.org", "type": "work"}],
                               "phones": [], "note": "Ελληνικά, και; άλλα\nδεύτερη"}, VCARD)
    assert uid == "c1"
    assert "PHOTO;ENCODING=b;TYPE=JPEG:AAAA" in out and "X-SOCIAL:@ada" in out
    assert "ada@home.example" not in out and "TEL" not in out
    back = dl.parse_vcard(out)
    assert back["fn"] == "Ada King" and back["note"] == "Ελληνικά, και; άλλα\nδεύτερη"
    assert all(len(line.encode()) <= 75 for line in out.split("\r\n"))
    with pytest.raises(dl.DavError, match="name or an email"):
        dl.build_vcard({"fn": "", "emails": []})


def test_folding_keeps_characters_whole():
    line = "NOTE:" + "αβγ" * 40
    folded = dl._fold(line)
    assert folded.replace("\r\n ", "") == line
    assert all(len(p.encode()) <= 75 for p in folded.split("\r\n"))


def test_digest_matches_the_rfc_example():
    ch = dl.parse_challenge('Digest realm="testrealm@host.com", qop="auth,auth-int", '
                            'nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", opaque="5ccc069c403ebaf9f0171e9517f40e41"')
    hdr = dl.digest_header(ch, "Mufasa", "Circle Of Life", "GET", "/dir/index.html", nc=1, cnonce="0a4f113b")
    assert 'response="6629fae49393a05397450978507c4ef1"' in hdr and "qop=auth" in hdr and "nc=00000001" in hdr
    assert dl.parse_challenge('Basic realm="x"') is None


def test_discovers_a_baikal_behind_digest_in_a_subfolder():
    """Like a Baïkal whose web root is its install folder: DAV only under /html/dav.php/,
    the well-known address redirects to a 404, and only Digest is accepted."""
    import hashlib
    import http.server
    import re
    import threading

    nonce = "abc123"
    base = "/html/dav.php"

    def valid(handler):
        auth = handler.headers.get("Authorization", "")
        if not auth.startswith("Digest "):
            return False
        p = dict(re.findall(r'(\w+)="?([^",]*)"?', auth[7:]))
        md5 = lambda s: hashlib.md5(s.encode()).hexdigest()  # noqa: E731
        ha1, ha2 = md5("me:BaikalDAV:pw"), md5(f"{handler.command}:{p['uri']}")
        return p["uri"] == handler.path and p["response"] == md5(f"{ha1}:{nonce}:{p['nc']}:{p['cnonce']}:auth:{ha2}")

    def ms(*responses):
        return ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" '
                f'xmlns:card="urn:ietf:params:xml:ns:carddav">{"".join(responses)}</d:multistatus>').encode()

    def resp(href, props):
        return f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{props}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>"

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body=b"", **hdr):
            self.send_response(code)
            for k, v in hdr.items():
                self.send_header(k.replace("_", "-"), v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_PROPFIND(self):  # noqa: N802
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.startswith("/.well-known/"):
                return self.send(302, Location="/dav.php")
            if not self.path.startswith(base):
                return self.send(404)
            if not valid(self):
                return self.send(401, WWW_Authenticate=f'Digest realm="BaikalDAV",qop="auth",nonce="{nonce}",opaque="o"')
            if self.path == base + "/":
                return self.send(207, ms(resp(self.path, f"<d:current-user-principal><d:href>{base}/principals/me/</d:href></d:current-user-principal>")))
            if self.path == base + "/principals/me/":
                return self.send(207, ms(resp(self.path, f"<c:calendar-home-set><d:href>{base}/calendars/me/</d:href></c:calendar-home-set>"
                                                         f"<card:addressbook-home-set><d:href>{base}/addressbooks/me/</d:href></card:addressbook-home-set>")))
            if self.path == base + "/calendars/me/":
                return self.send(207, ms(resp(self.path, "<d:resourcetype><d:collection/></d:resourcetype>"),
                                         resp(self.path + "default/", "<d:resourcetype><d:collection/><c:calendar/></d:resourcetype>"
                                                                      "<d:displayname>Default</d:displayname>")))
            if self.path == base + "/addressbooks/me/":
                return self.send(207, ms(resp(self.path + "default/", "<d:resourcetype><d:collection/><card:addressbook/></d:resourcetype>")))
            return self.send(404)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/"
        found = dl.discover(dl.Client(url, "me", "pw", allow_private=True))
        assert sorted((c["kind"], c["name"]) for c in found["collections"]) == [("addressbook", "default"), ("calendar", "Default")]
        assert found["homes"]["calendar"] == [base + "/calendars/me/"]
        with pytest.raises(dl.DavError, match="username or password"):
            dl.discover(dl.Client(url, "me", "wrong", allow_private=True))
    finally:
        srv.shutdown()


@pytest.mark.parametrize("href", ["https://evil.example/x", "//evil.example/x", "http://dav.example.org/x",
                                  "https://dav.example.org:8443/x"])
def test_hrefs_never_leave_the_accounts_server(href):
    """An href comes from the browser or an agent; the password goes with the request."""
    c = dl.Client("https://dav.example.org/dav.php/", "me", "secret")
    with pytest.raises(dl.DavError) as e:
        c.url(href)
    assert e.value.status == 400


def test_hrefs_on_the_same_server_are_fine():
    c = dl.Client("https://dav.example.org/dav.php/", "me", "secret")
    assert c.url("/dav.php/calendars/me/x.ics") == "https://dav.example.org/dav.php/calendars/me/x.ics"
    assert c.url("calendars/me/") == "https://dav.example.org/dav.php/calendars/me/"
    assert c.url("HTTPS://DAV.example.org/dav.php/").lower() == "https://dav.example.org/dav.php/"


# --- tasks ---------------------------------------------------------------------------------

OTHER_APP_TODO = """BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//Other//EN\r
BEGIN:VTODO\r
UID:abc-1\r
DTSTAMP:20261201T080000Z\r
SUMMARY:Pay the bill\r
STATUS:NEEDS-ACTION\r
CATEGORIES:home,money\r
CATEGORIES:urgent\r
X-OTHER-APP-ORDER:7\r
BEGIN:VALARM\r
ACTION:DISPLAY\r
TRIGGER:-PT15M\r
DESCRIPTION:Reminder\r
END:VALARM\r
END:VTODO\r
END:VCALENDAR\r
"""


def test_new_task_round_trip():
    ics, uid = dl.build_todo({"title": "Reply to Ana", "notes": "About the trip", "due": "2027-01-31", "priority": 1,
                              "labels": ["mail", "mail", " "], "message_id": "<x1@example.org>"})
    f = dl.todo_fields(ics)
    assert f["uid"] == uid and f["title"] == "Reply to Ana" and f["notes"] == "About the trip"
    assert f["status"] == "NEEDS-ACTION" and f["due"] == "2027-01-31" and f["priority"] == 1
    assert f["labels"] == ["mail"] and f["message_id"] == "x1@example.org"


def test_moving_a_card_sets_the_standard_fields():
    ics, _ = dl.build_todo({"title": "A"})
    done, _ = dl.build_todo({"status": "COMPLETED"}, ics)
    assert "COMPLETED:" in done and "PERCENT-COMPLETE:100" in done and dl.todo_fields(done)["status"] == "COMPLETED"
    back, _ = dl.build_todo({"status": "IN-PROCESS"}, done)
    assert "COMPLETED:" not in back and "PERCENT-COMPLETE:50" in back and "SEQUENCE:2" in back
    with pytest.raises(dl.DavError):
        dl.build_todo({"status": "DONE"}, ics)


def test_on_hold_is_an_open_task_with_our_mark():
    ics, _ = dl.build_todo({"title": "A", "status": "IN-PROCESS"})
    held, _ = dl.build_todo({"status": "ON-HOLD"}, ics)
    assert "X-FUKUMAIL-STATUS:ON-HOLD" in held and "STATUS:IN-PROCESS" in held      # other apps: still started
    assert dl.todo_fields(held)["status"] == "ON-HOLD"
    fresh, _ = dl.build_todo({"title": "B", "status": "ON-HOLD"})
    assert "STATUS:NEEDS-ACTION" in fresh and dl.todo_fields(fresh)["status"] == "ON-HOLD"
    back, _ = dl.build_todo({"status": "NEEDS-ACTION"}, held)
    assert "X-FUKUMAIL-STATUS" not in back and dl.todo_fields(back)["status"] == "NEEDS-ACTION"
    # Finished in another app, which kept our mark: done wins.
    done_elsewhere = held.replace("STATUS:IN-PROCESS", "STATUS:COMPLETED")
    assert dl.todo_fields(done_elsewhere)["status"] == "COMPLETED"


def test_other_apps_fields_are_kept():
    f = dl.todo_fields(OTHER_APP_TODO)
    assert f["labels"] == ["home", "money", "urgent"] and f["title"] == "Pay the bill"
    ics, uid = dl.build_todo({"status": "IN-PROCESS", "title": "Pay the bill today"}, OTHER_APP_TODO)
    assert uid == "abc-1" and "X-OTHER-APP-ORDER:7" in ics and "BEGIN:VALARM" in ics and "TRIGGER:-PT15M" in ics
    assert dl.todo_fields(ics)["labels"] == ["home", "money", "urgent"]     # untouched unless sent


def test_an_event_is_never_written_as_a_task():
    ev = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:e1\r\nDTSTART:20270101T100000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    assert dl.todo_fields(ev) is None
    with pytest.raises(dl.DavError, match="isn't a task"):
        dl.build_todo({"status": "COMPLETED"}, ev)


@pytest.mark.parametrize("fields", [{"title": ""}, {"title": "x", "due": "soon"}, {"title": "x", "message_id": "a b"},
                                    {"title": "x", "priority": "high"}])
def test_task_input_is_checked(fields):
    with pytest.raises(dl.DavError) as e:
        dl.build_todo(fields)
    assert e.value.status == 400


def test_apps_that_only_set_completed_count_as_done():
    ics = OTHER_APP_TODO.replace("STATUS:NEEDS-ACTION\r\n", "COMPLETED:20261202T090000Z\r\n")
    assert dl.todo_fields(ics)["status"] == "COMPLETED"


def test_a_redirect_to_another_port_gets_no_password():
    """Same host, other port (or scheme): the password stays home."""
    import http.server
    import threading

    seen = []

    class Other(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    other = http.server.HTTPServer(("127.0.0.1", 0), Other)

    class Home(Other):
        def do_GET(self):  # noqa: N802
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{other.server_port}/dav/")
            self.send_header("Content-Length", "0")
            self.end_headers()

    home = http.server.HTTPServer(("127.0.0.1", 0), Home)
    for s in (other, home):
        threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        c = dl.Client(f"http://127.0.0.1:{home.server_port}/", "me", "pw", allow_private=True)
        c.request("GET", "/", ok=(200,))
        assert seen == [None]
    finally:
        other.shutdown()
        home.shutdown()


def test_hrefs_with_spaces_and_odd_characters_reach_the_server():
    """multistatus gives hrefs unquoted ("/cal/my tasks/a b.ics"): they're quoted again on
    the wire, and an href that is already quoted isn't quoted twice."""
    import http.server
    import threading

    paths = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            paths.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = dl.Client(f"http://127.0.0.1:{srv.server_port}/dav.php/", "me", "pw", allow_private=True)
        c.request("GET", "/dav.php/calendars/me/my tasks/a b.ics", ok=(200,))
        c.request("GET", "/dav.php/calendars/me/my%20tasks/caf%C3%A9.ics", ok=(200,))
        c.request("GET", "/dav.php/calendars/me@example.com/ünï 50%.ics", ok=(200,))
        assert paths == ["/dav.php/calendars/me/my%20tasks/a%20b.ics", "/dav.php/calendars/me/my%20tasks/caf%C3%A9.ics",
                         "/dav.php/calendars/me@example.com/%C3%BCn%C3%AF%2050%25.ics"]
    finally:
        srv.shutdown()


def test_a_wrong_calendar_password_is_not_a_fukumail_sign_out():
    """The browser takes any 401 as "you're signed out of FukuMail"."""
    from fastapi import HTTPException
    _spec2 = importlib.util.spec_from_file_location("dav_plugin", ROOT / "plugins" / "dav" / "plugin.py")
    mod = importlib.util.module_from_spec(_spec2)
    _spec2.loader.exec_module(mod)
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_PROPFIND(self):  # noqa: N802
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="dav"')
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = mod.davlib.Client(f"http://127.0.0.1:{srv.server_port}/", "me", "wrong", allow_private=True)
        with pytest.raises(mod.DavError) as d:
            c.propfind("/", "<d:resourcetype/>")
        assert d.value.status == 401                                  # discovery still tells it apart
        with pytest.raises(HTTPException) as e:
            mod._fail(d.value)
        assert e.value.status_code == 400 and "calendar server" in e.value.detail and "Settings" in e.value.detail
    finally:
        srv.shutdown()


def test_suggest_todo_reads_due_and_priority():
    today = dt.date(2026, 12, 13)                                    # a Sunday
    assert dl.suggest_todo("Report by friday", today=today) == ("2026-12-18", None)
    assert dl.suggest_todo("Quick one", "can you look tomorrow?", today=today) == ("2026-12-14", None)
    assert dl.suggest_todo("Book for 2027-01-31", today=today) == ("2027-01-31", None)
    assert dl.suggest_todo("by next week", today=today) == ("2026-12-20", None)
    assert dl.suggest_todo("URGENT: fix the build", today=today) == (None, 1)
    assert dl.suggest_todo("Nice weather", "enjoy the sun", today=today) == (None, None)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_answer_with_a_doctype_is_refused(encoding):
    bomb = ('<?xml version="1.0" encoding="%s"?><!DOCTYPE d [<!ENTITY a "aaaaaaaaaa">'
            '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
            '<d:multistatus xmlns:d="DAV:"><d:response><d:href>&b;</d:href></d:response></d:multistatus>') % encoding
    with pytest.raises(dl.DavError, match="DOCTYPE"):
        dl.multistatus(bomb.encode(encoding), "https://dav.example.org/dav/")


# --- odd events, series that move, and contacts that keep what they had ------------------------

def event(*lines, uid="a@x"):
    return "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:x", "BEGIN:VEVENT", *([f"UID:{uid}"] if uid else []), *lines,
                        "END:VEVENT", "END:VCALENDAR", ""])


JAN = (dt.datetime(2027, 1, 1, tzinfo=UTC), dt.datetime(2027, 2, 1, tzinfo=UTC))
MONDAYS = event("SUMMARY:Gym", "DTSTART;TZID=Europe/Athens:20270104T100000", "DTEND;TZID=Europe/Athens:20270104T110000",
                "RRULE:FREQ=WEEKLY;BYDAY=MO")
GYM = {"title": "Gym", "tz": "Europe/Athens", "repeat": "CUSTOM"}


def starts(ics, window=JAN):
    return [e["start"][:16] for e in dl.occurrences(ics, *window)]


@pytest.mark.parametrize("rule,first", [("FREQ=SECONDLY", "20270101T100000Z"), ("FREQ=MINUTELY", "20270101T100000Z"),
                                        ("FREQ=HOURLY", "19000101T100000Z"),
                                        ("FREQ=DAILY;BYMONTH=2;BYMONTHDAY=30", "19000101T100000Z"),
                                        ("FREQ=DAILY;COUNT=5;BYMONTH=2;BYMONTHDAY=30", "20270101T100000Z")])
def test_a_rule_that_never_ends_does_not_keep_the_server_busy(rule, first):
    began = dt.datetime.now()
    assert len(starts(event("SUMMARY:x", f"DTSTART:{first}", f"RRULE:{rule}"))) <= 1
    assert (dt.datetime.now() - began).total_seconds() < 3


def test_usual_rules_still_expand():
    assert len(starts(event("DTSTART:19700101T100000Z", "RRULE:FREQ=DAILY"))) == 31
    assert len(starts(event("DTSTART;VALUE=DATE:20200101", "RRULE:FREQ=WEEKLY;UNTIL=20270115"))) == 2
    assert len(starts(event("DTSTART:20270101T100000", "RRULE:FREQ=DAILY;COUNT=3"))) == 3
    assert len(starts(event("DTSTART:20270101T000000Z", "RRULE:FREQ=HOURLY"))) == 744


@pytest.mark.parametrize("lines", [["DTSTART:20270105T100000Z", "DTSTART:20270106T100000Z"], ["DTSTART:tomorrow"], ["SUMMARY:x"]])
def test_an_event_without_a_usable_start_is_left_out(lines):
    assert dl.occurrences(event(*lines), *JAN) == []
    with pytest.raises(dl.DavError) as err:
        dl.master_fields(event(*lines))
    assert err.value.status == 400


def test_a_weekly_series_moves_to_another_day():
    ics, _ = dl.build_event({**GYM, "start": "2027-01-12T10:00", "end": "2027-01-12T11:00"}, MONDAYS, "2027-01-11T10:00:00")
    assert starts(ics) == ["2027-01-05T10:00", "2027-01-12T10:00", "2027-01-19T10:00", "2027-01-26T10:00"]


def test_a_series_on_set_dates_only_changes_its_time():
    ics = MONDAYS.replace("WEEKLY;BYDAY=MO", "MONTHLY;BYDAY=1MO")
    with pytest.raises(dl.DavError, match="set days"):
        dl.build_event({**GYM, "start": "2027-01-05T10:00", "end": "2027-01-05T11:00"}, ics, "2027-01-04T10:00:00")
    out, _ = dl.build_event({**GYM, "start": "2027-01-04T12:00", "end": "2027-01-04T13:00"}, ics, "2027-01-04T10:00:00")
    assert starts(out) == ["2027-01-04T12:00"]


def test_a_new_rule_and_a_new_day_together():
    ics = MONDAYS.replace("WEEKLY;BYDAY=MO", "MONTHLY;BYDAY=1MO")
    out, _ = dl.build_event({**GYM, "repeat": "WEEKLY", "start": "2027-01-05T10:00", "end": "2027-01-05T11:00"}, ics, "2027-01-04T10:00:00")
    assert starts(out) == ["2027-01-05T10:00", "2027-01-12T10:00", "2027-01-19T10:00", "2027-01-26T10:00"]


def test_the_day_is_the_one_where_the_event_is():
    # Seen from New York the time stays on Sunday, but in Athens the event moves from Monday to Sunday.
    f = {**GYM, "tz": "America/New_York", "start": "2027-01-03T16:00", "end": "2027-01-03T17:00"}
    ics = MONDAYS.replace("20270104T100000", "20270104T010000").replace("20270104T110000", "20270104T020000")
    out, _ = dl.build_event(f, ics, "2027-01-03T18:00:00")
    assert starts(out) == ["2027-01-03T23:00", "2027-01-10T23:00", "2027-01-17T23:00", "2027-01-24T23:00", "2027-01-31T23:00"]


def test_making_a_later_one_all_day_keeps_the_earlier_ones():
    ics, _ = dl.build_event({**GYM, "all_day": True, "start": "2027-01-18", "end": "2027-01-19"}, MONDAYS, "2027-01-18T10:00:00")
    assert starts(ics) == ["2027-01-04", "2027-01-11", "2027-01-18", "2027-01-25"]
    back, _ = dl.build_event({**GYM, "start": "2027-01-18T09:00", "end": "2027-01-18T10:00"}, ics, "2027-01-18")
    assert starts(back) == ["2027-01-04T09:00", "2027-01-11T09:00", "2027-01-18T09:00", "2027-01-25T09:00"]


def test_deleted_and_changed_occurrences_move_with_the_series():
    ics = dl.exclude_occurrence(MONDAYS, "2027-01-11T10:00:00", "Europe/Athens")
    changed = "\r\n".join(["BEGIN:VEVENT", "UID:a@x", "SUMMARY:Gym late", "RECURRENCE-ID;TZID=Europe/Athens:20270118T100000",
                           "DTSTART;TZID=Europe/Athens:20270118T180000", "DTEND;TZID=Europe/Athens:20270118T190000", "END:VEVENT",
                           "END:VCALENDAR"])
    ics = ics.replace("END:VCALENDAR", changed)
    assert starts(ics) == ["2027-01-04T10:00", "2027-01-18T18:00", "2027-01-25T10:00"]
    out, _ = dl.build_event({**GYM, "start": "2027-01-05T11:00", "end": "2027-01-05T12:00"}, ics, "2027-01-04T10:00:00")
    assert starts(out) == ["2027-01-05T11:00", "2027-01-19T19:00", "2027-01-26T11:00"]
    # Saving without moving anything keeps them too, and the one changed on its own can be deleted.
    same, _ = dl.build_event({**GYM, "start": "2027-01-04T10:00", "end": "2027-01-04T10:30"}, ics, "2027-01-04T10:00:00")
    assert starts(same) == starts(ics)
    assert starts(dl.exclude_occurrence(ics, "2027-01-18T18:00:00", "Europe/Athens")) == ["2027-01-04T10:00", "2027-01-25T10:00"]


def test_a_series_that_ends_keeps_its_length_when_it_moves():
    ics = MONDAYS.replace("BYDAY=MO", "BYDAY=MO;UNTIL=20270118T080000Z")
    out, _ = dl.build_event({**GYM, "start": "2027-01-06T12:00", "end": "2027-01-06T13:00"}, ics, "2027-01-04T10:00:00")
    assert starts(out) == ["2027-01-06T12:00", "2027-01-13T12:00", "2027-01-20T12:00"]


def test_a_deleted_occurrence_is_written_in_the_events_own_time():
    out = dl.exclude_occurrence(MONDAYS, "2027-01-11T09:00:00", "Europe/Berlin")      # 10:00 in Athens
    assert "EXDATE;TZID=Europe/Athens:20270111T100000" in out
    assert "EXDATE;TZID=Europe/Athens:20270111T100000" in dl.exclude_occurrence(MONDAYS, "2027-01-11T10:00:00")


def test_invitations_without_a_uid_do_not_overwrite_each_other():
    one, two = (dl.event_only(event(f"SUMMARY:{t}", "DTSTART:20270105T100000Z", uid="")) for t in ("One", "Two"))
    assert one[1] and one[1] != "None" and one[1] != two[1]
    assert f"UID:{one[1]}" in one[0]


CARD = "\r\n".join([
    "BEGIN:VCARD", "VERSION:3.0", "UID:7", "FN:Dr. Maria van der Berg", "N:van der Berg;Maria;;Dr.;", "ORG:Acme;Sales",
    "TITLE:Boss", "EMAIL;TYPE=INTERNET,WORK,PREF:maria@acme.org", "EMAIL;TYPE=INTERNET,HOME:maria@home.org",
    "TEL;TYPE=WORK,FAX:+30 1", "TEL;TYPE=PAGER:+30 2", "item1.ADR;TYPE=HOME:;;Main 1;Athens;;10555;Greece", "item1.X-ABLABEL:Home",
    "ADR;TYPE=WORK:;;Side 2\\nFloor 3;Patras;;26221;Greece", "URL:https://one.example", "URL:https://two.example",
    "BDAY:--05-12", "NOTE:Likes\\, tea", "X-CUSTOM:1", "END:VCARD", ""])


def lines_of(vcard):
    return {x for x in dl._unfold(vcard) if x and not x.startswith(("REV:", "PRODID:"))}


def as_edited(card):
    """What the contact editor sends back for a card nobody changed."""
    c = dl.parse_vcard(card)
    for kind in ("emails", "phones"):
        for e in c[kind]:
            first = e["type"].split(",")[0]
            e["type"] = first if first in ("home", "work", "cell", "other") else ""
    return {**c, "uid": "", "adr": c["adr"].replace("\n", "")}


def test_saving_an_unchanged_contact_changes_nothing():
    assert lines_of(dl.build_vcard(as_edited(CARD), CARD)[0]) == lines_of(CARD)
    v4 = CARD.replace("VERSION:3.0", "VERSION:4.0")
    assert lines_of(dl.build_vcard(as_edited(v4), v4)[0]) == lines_of(v4)


@pytest.mark.parametrize("change,gone,new", [
    ({"fn": "Maria Berg"}, ["FN:Dr. Maria van der Berg", "N:van der Berg;Maria;;Dr.;"], ["FN:Maria Berg", "N:Berg;Maria;;;"]),
    ({"org": "Other"}, ["ORG:Acme;Sales"], ["ORG:Other"]),
    ({"url": "https://three.example"}, ["URL:https://two.example"], ["URL:https://three.example"]),
    ({"url": ""}, ["URL:https://two.example"], []),
    ({"adr": "New 5"}, ["item1.ADR;TYPE=HOME:;;Main 1;Athens;;10555;Greece"], ["ADR:;;New 5;;;;"]),
    ({"note": "Likes coffee"}, ["NOTE:Likes\\, tea"], ["NOTE:Likes coffee"]),
    ({"bday": "1980-05-12"}, ["BDAY:--05-12"], ["BDAY:1980-05-12"]),
])
def test_a_changed_field_changes_only_itself(change, gone, new):
    out = lines_of(dl.build_vcard({**as_edited(CARD), **change}, CARD)[0])
    assert out == (lines_of(CARD) - set(gone)) | set(new)


def test_changed_email_rows():
    fields = as_edited(CARD)
    fields["emails"] = [{"value": "new@acme.org", "type": "work"}, fields["emails"][1]]
    out = lines_of(dl.build_vcard(fields, CARD)[0])
    assert "EMAIL;TYPE=INTERNET,WORK:new@acme.org" in out and "EMAIL;TYPE=INTERNET,HOME:maria@home.org" in out
    assert not any("maria@acme.org" in x for x in out)
