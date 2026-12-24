"""CalDAV (RFC 4791) and CardDAV (RFC 6352) client pieces for the dav plugin.

* `Client` speaks WebDAV over HTTP(S) with http.client. It resolves the host once and
  connects to that address (so a DNS answer can't change between the private-address
  check and the connection), follows redirects itself, and sends Basic or Bearer auth.
* `discover` finds the principal, the calendar and address book homes, and every
  collection in them.
* Events: `calendar_query`, `occurrences` (recurring events expanded), `build_event`.
* Tasks (VTODO): `todo_query`, `todo_fields`, `build_todo`.
* Contacts: `list_etags`, `multiget`, `parse_vcard`, `build_vcard`.

Nothing here touches the database or FukuMail users; plugin.py does that.
"""
import base64
import calendar
import datetime as dt
import hashlib
import http.client
import re
import ssl
import uuid
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urljoin, urlsplit

import icalendar
import recurring_ical_events

from fukumail import net

D, C, CARD, CS, ICAL = "DAV:", "urn:ietf:params:xml:ns:caldav", "urn:ietf:params:xml:ns:carddav", \
    "http://calendarserver.org/ns/", "http://apple.com/ns/ical/"
XMLNS = f'xmlns:d="{D}" xmlns:c="{C}" xmlns:card="{CARD}" xmlns:cs="{CS}" xmlns:ical="{ICAL}"'
USER_AGENT = "FukuMail (CalDAV/CardDAV)"


class DavError(Exception):
    def __init__(self, message, status=0):
        super().__init__(message)
        self.status = status


def text(value):
    """A value from the browser or an agent as text that can be sent: half a surrogate pair,
    which JSON can carry, becomes "?"."""
    return ("" if value is None else str(value)).encode("utf-8", "replace").decode()


def checked(fields, what):
    """`fields` with its text cleaned; anything but an object is the sender's mistake."""
    if not isinstance(fields, dict):
        raise DavError(f"{what} should be an object with its fields", 400)
    return {k: text(v) if isinstance(v, str) else v for k, v in fields.items()}


def tag(ns, name):
    return f"{{{ns}}}{name}"


# --- HTTP -------------------------------------------------------------------------------



def parse_challenge(header):
    """The parameters of a Digest WWW-Authenticate challenge, or None."""
    m = re.search(r"\bDigest\s+(.*)", header or "", re.I | re.S)
    if not m:
        return None
    params = {k.lower(): (q if q or v.startswith('"') else v)
              for k, q, v in re.findall(r'([\w-]+)\s*=\s*(?:"([^"]*)"|([^,\s]*))', m.group(1))}
    return params if params.get("nonce") else None


def digest_header(ch, username, password, method, uri, nc=1, cnonce=None):
    """An Authorization header for a Digest challenge (RFC 7616: MD5, SHA-256, -sess, qop=auth)."""
    algo = (ch.get("algorithm") or "MD5").upper()
    hname = "sha256" if algo.startswith("SHA-256") else "md5"
    h = lambda s: hashlib.new(hname, s.encode()).hexdigest()  # noqa: E731
    cnonce = cnonce or uuid.uuid4().hex[:16]
    realm, nonce = ch.get("realm", ""), ch["nonce"]
    ha1 = h(f"{username}:{realm}:{password}")
    if algo.endswith("-SESS"):
        ha1 = h(f"{ha1}:{nonce}:{cnonce}")
    ha2 = h(f"{method}:{uri}")
    qops = [q.strip() for q in (ch.get("qop") or "").split(",") if q.strip()]
    ncs = f"{nc:08x}"
    if "auth" in qops:
        response = h(f"{ha1}:{nonce}:{ncs}:{cnonce}:auth:{ha2}")
    else:
        response = h(f"{ha1}:{nonce}:{ha2}")
    esc = lambda s: str(s).replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
    parts = [f'username="{esc(username)}"', f'realm="{esc(realm)}"', f'nonce="{nonce}"', f'uri="{uri}"',
             f"algorithm={ch.get('algorithm') or 'MD5'}", f'response="{response}"']
    if "auth" in qops:
        parts += ["qop=auth", f"nc={ncs}", f'cnonce="{cnonce}"']
    if ch.get("opaque"):
        parts.append(f'opaque="{ch["opaque"]}"')
    return "Digest " + ", ".join(parts)


_PORTS = {"http": 80, "https": 443}

class Client:
    def __init__(self, url, username="", password="", token=None, allow_private=False, verify=True, timeout=20):
        if not re.match(r"^https?://", url or "", re.I):
            url = "https://" + (url or "").lstrip("/")
        self.base = url if url.endswith("/") else url + "/"
        self.username, self.password, self.token = username, password, token
        self.allow_private, self.timeout = allow_private, timeout
        self.digest, self.nc = None, 0       # the server's Digest challenge, once it sent one
        self.ctx = ssl.create_default_context()
        self.ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if not verify:
            self.ctx.check_hostname = False
            self.ctx.verify_mode = ssl.CERT_NONE

    def url(self, href):
        """The full URL for an href from the server or the browser. Only on the account's own
        server: an href naming another host or scheme would carry the password there."""
        try:
            url = urljoin(self.base, href or "")
            a, b = urlsplit(url), urlsplit(self.base)
            same = (a.scheme.lower(), a.hostname, a.port) == (b.scheme.lower(), b.hostname, b.port)
        except ValueError as exc:                       # "https://[x", or a port over 65535
            raise DavError("That server address isn't valid", 400) from exc
        if not same:
            raise DavError("That address isn't on this account's server", 400)
        return url

    def _connection(self, parts):
        host, port = parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
        if not host:
            raise DavError("That server address isn't valid")
        try:
            ip = net.resolve(host, port, self.allow_private)
        except net.BlockedAddress as exc:
            raise DavError(f"{exc}. Ask your administrator to allow private servers." if "private" in str(exc)
                           else f"Can't find the server {host}") from exc
        if parts.scheme == "https":
            return net.PinnedHTTPSConnection(host, port, ip, self.timeout, self.ctx)
        return net.PinnedHTTPConnection(host, port, ip, self.timeout)

    def request(self, method, href, body=None, headers=None, depth=None, ok=(200, 201, 204, 207)):
        url = self.url(href)
        hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
        send_auth, retried = True, False
        if depth is not None:
            hdrs["Depth"] = str(depth)
        data = body.encode() if isinstance(body, str) else body
        if data is not None and "Content-Type" not in hdrs:
            hdrs["Content-Type"] = "application/xml; charset=utf-8"
        for _ in range(6):
            parts = urlsplit(url)
            conn = self._connection(parts)
            # Hrefs are kept unquoted (multistatus unquotes them): quote them again for the wire,
            # once, so a list called "my tasks" works and "my%20tasks" doesn't become "my%2520tasks".
            path = quote(unquote(parts.path or "/"), safe=PATH_SAFE)
            if parts.query:
                path += "?" + parts.query
            auth = self._auth(method, path) if send_auth else None
            try:
                conn.request(method, path, body=data, headers={**hdrs, **({"Authorization": auth} if auth else {})})
                res = conn.getresponse()
                payload = res.read(20 * 1024 * 1024)
            except (OSError, http.client.HTTPException) as exc:
                raise DavError(f"Can't reach {parts.hostname} ({exc})") from exc
            finally:
                conn.close()
            if res.status in (301, 302, 303, 307, 308) and res.getheader("Location"):
                try:
                    new = urljoin(url, res.getheader("Location"))
                    n = urlsplit(new)
                    there = (n.scheme, n.hostname, n.port or _PORTS.get(n.scheme))
                except ValueError as exc:
                    raise DavError(f"{parts.hostname} sent an address that isn't valid") from exc
                if there != (parts.scheme, parts.hostname, parts.port or _PORTS.get(parts.scheme)):
                    send_auth = False                   # never send the password elsewhere, or over plain http
                url = new
                if res.status == 303:
                    method, data = "GET", None
                continue
            if res.status == 401:
                # Baïkal and some others use Digest: answer the challenge once (or again when the nonce went stale).
                ch = parse_challenge(", ".join(res.headers.get_all("WWW-Authenticate") or []))
                if send_auth and ch and not self.token and (not retried or ch.get("stale", "").lower() == "true"):
                    self.digest, self.nc, retried = ch, 0, True
                    continue
                raise DavError("The calendar server didn't accept the username or password. "
                               "Check them in Settings → Calendars & contacts.", 401)
            if res.status not in ok:
                raise DavError(f"The server answered {res.status} {res.reason} for {method} {urlsplit(url).path}", res.status)
            return res.status, {k.lower(): v for k, v in res.getheaders()}, payload, url
        raise DavError("Too many redirects")

    def _auth(self, method, path):
        if self.token:
            return f"Bearer {self.token}"
        if not (self.username or self.password):
            return None
        if self.digest:
            self.nc += 1
            return digest_header(self.digest, self.username, self.password, method, path, self.nc)
        return "Basic " + base64.b64encode(f"{self.username}:{self.password}".encode()).decode()

    # WebDAV
    def propfind(self, href, props, depth=0):
        body = f'<?xml version="1.0" encoding="utf-8"?><d:propfind {XMLNS}><d:prop>{props}</d:prop></d:propfind>'
        _, _, payload, final = self.request("PROPFIND", href, body, depth=depth, ok=(207,))
        return multistatus(payload, final)

    def report(self, href, body, depth=1):
        _, _, payload, final = self.request("REPORT", href, body, depth=depth, ok=(207,))
        return multistatus(payload, final)


PATH_SAFE = "/:@!$&'()*+,;="        # RFC 3986 pchar, besides letters, digits and -._~


class _NoDoctype(ET.TreeBuilder):
    """WebDAV answers never carry a DOCTYPE: refuse one in the parser, before any entity is
    declared, so the check holds in every encoding (as in attachment-preview/office.py)."""
    def doctype(self, name, pubid, system):
        raise DavError("The server sent a WebDAV answer with a DOCTYPE, which isn't accepted")


def multistatus(payload, base):
    """[{href (absolute path), status, props: {tag: element}}] from a 207 answer."""
    parser = ET.XMLParser(target=_NoDoctype())
    try:
        parser.feed(payload)
        root = parser.close()
    except ET.ParseError as exc:
        raise DavError("The server sent something that isn't WebDAV") from exc
    out = []
    for resp in root.iter(tag(D, "response")):
        href = resp.findtext(tag(D, "href")) or ""
        try:
            path = unquote(urlsplit(urljoin(base, href)).path)
        except ValueError:                              # "http://[": names nothing
            continue
        props, status = {}, resp.findtext(tag(D, "status")) or ""
        for ps in resp.findall(tag(D, "propstat")):
            if " 200 " not in (ps.findtext(tag(D, "status")) or "") + " ":
                continue
            found = ps.find(tag(D, "prop"))
            for prop in (found if found is not None else []):
                props[prop.tag] = prop
        out.append({"href": path, "status": status, "props": props})
    return out


def _text(props, ns, name):
    el = props.get(tag(ns, name))
    return (el.text or "").strip() if el is not None and el.text else ""


def _href(props, ns, name):
    el = props.get(tag(ns, name))
    h = el.find(tag(D, "href")) if el is not None else None
    return unquote(h.text.strip()) if h is not None and h.text else ""


# --- discovery ------------------------------------------------------------------------------

def discover(client):
    """Find calendars and address books starting from whatever URL the person gave:
    a server root, a /.well-known address, a principal or a collection."""
    principal = None
    # The address given, the well-known redirects, then where common servers keep DAV:
    # Baïkal (/dav.php/, or /html/dav.php/ when the web root is the install folder),
    # Nextcloud/ownCloud (/remote.php/dav/), SOGo and others (/dav/).
    for start in ("", "/.well-known/caldav", "/.well-known/carddav", "/dav.php/", "/html/dav.php/", "/remote.php/dav/", "/dav/"):
        try:
            res = client.propfind(start or client.base, "<d:current-user-principal/><d:resourcetype/>")
        except DavError as exc:
            if exc.status == 401:
                raise
            continue
        for r in res:
            principal = _href(r["props"], D, "current-user-principal") or principal
        if principal:
            break
    homes = {"calendar": [], "addressbook": []}
    if principal:
        res = client.propfind(principal, "<c:calendar-home-set/><card:addressbook-home-set/>")
        for r in res:
            for kind, ns, name in (("calendar", C, "calendar-home-set"), ("addressbook", CARD, "addressbook-home-set")):
                el = r["props"].get(tag(ns, name))
                if el is not None:
                    homes[kind] += [unquote(h.text.strip()) for h in el.findall(tag(D, "href")) if h.text]
    found, seen = [], set()
    starts = {h for v in homes.values() for h in v} or {urlsplit(client.base).path}
    starts.add(urlsplit(client.base).path)
    for home in sorted(starts):
        try:
            rows = client.propfind(home, COLLECTION_PROPS, depth=1)
        except DavError as exc:
            if exc.status == 401:
                raise
            continue
        for r in rows:
            col = collection(r)
            if col and col["href"] not in seen:
                seen.add(col["href"])
                found.append(col)
    if not found and not principal:
        raise DavError("No calendars or address books found there. Check the address: it's often "
                       "https://server/remote.php/dav (Nextcloud), https://server/dav.php (Baïkal) or https://server/ (Radicale).")
    return {"principal": principal, "homes": homes, "collections": found}


COLLECTION_PROPS = ("<d:resourcetype/><d:displayname/><ical:calendar-color/><c:supported-calendar-component-set/>"
                    "<cs:getctag/><d:sync-token/><d:current-user-privilege-set/><c:calendar-description/>")


def collection(r):
    rt = r["props"].get(tag(D, "resourcetype"))
    if rt is None:
        return None
    tasks = False
    if rt.find(tag(C, "calendar")) is not None:
        comps = r["props"].get(tag(C, "supported-calendar-component-set"))
        # Not stated means any kind (RFC 4791 5.2.3); Baïkal and Nextcloud state it.
        names = {c.get("name", "").upper() for c in comps} if comps is not None else {"VEVENT", "VTODO"}
        tasks = "VTODO" in names
        if "VEVENT" in names:
            kind = "calendar"
        elif tasks:
            kind = "tasks"      # a task list only
        else:
            return None         # journals
    elif rt.find(tag(CARD, "addressbook")) is not None:
        kind = "addressbook"
    else:
        return None
    privs = r["props"].get(tag(D, "current-user-privilege-set"))
    readonly = False
    if privs is not None:
        granted = {p.tag for priv in privs.findall(tag(D, "privilege")) for p in priv}
        readonly = not granted & {tag(D, "write"), tag(D, "write-content"), tag(D, "all"), tag(D, "bind")}
    color = _text(r["props"], ICAL, "calendar-color")[:7]
    href = r["href"] if r["href"].endswith("/") else r["href"] + "/"
    name = _text(r["props"], D, "displayname") or href.rstrip("/").rsplit("/", 1)[-1]
    return {"href": href, "kind": kind, "name": name, "color": color if re.match(r"^#[0-9a-fA-F]{6}$", color) else "",
            "readonly": readonly, "ctag": _text(r["props"], CS, "getctag") or _text(r["props"], D, "sync-token"),
            "tasks": tasks}


def make_collection(client, home, kind, name, color=""):
    """Create a calendar or task list (MKCALENDAR) or an address book (extended MKCOL) under `home`."""
    href = home.rstrip("/") + "/" + uuid.uuid4().hex[:12] + "/"
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;")  # noqa: E731
    if kind in ("calendar", "tasks"):
        comp = "VEVENT" if kind == "calendar" else "VTODO"
        body = (f'<?xml version="1.0" encoding="utf-8"?><c:mkcalendar {XMLNS}><d:set><d:prop>'
                f"<d:displayname>{esc(name)}</d:displayname>"
                + (f"<ical:calendar-color>{esc(color)}</ical:calendar-color>" if color else "")
                + f'<c:supported-calendar-component-set><c:comp name="{comp}"/></c:supported-calendar-component-set>'
                "</d:prop></d:set></c:mkcalendar>")
        client.request("MKCALENDAR", href, body, ok=(201,))
    else:
        body = (f'<?xml version="1.0" encoding="utf-8"?><d:mkcol {XMLNS}><d:set><d:prop>'
                f"<d:resourcetype><d:collection/><card:addressbook/></d:resourcetype>"
                f"<d:displayname>{esc(name)}</d:displayname></d:prop></d:set></d:mkcol>")
        client.request("MKCOL", href, body, ok=(201,))
    return href


# --- events --------------------------------------------------------------------------------

def _utc(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def calendar_query(client, href, start, end):
    """[(href, etag, ics)] of events in [start, end) (aware datetimes)."""
    body = (f'<?xml version="1.0" encoding="utf-8"?><c:calendar-query {XMLNS}><d:prop><d:getetag/><c:calendar-data/>'
            f'</d:prop><c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
            f'<c:time-range start="{_utc(start)}" end="{_utc(end)}"/></c:comp-filter></c:comp-filter></c:filter>'
            "</c:calendar-query>")
    out = []
    for r in client.report(href, body):
        data = _text(r["props"], C, "calendar-data")
        if data:
            out.append((r["href"], _text(r["props"], D, "getetag"), data))
    return out


def _iso(value):
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return None


MAX_STEPS, MAX_SHOWN = 200_000, 12_000
STEPS_A_DAY = {"SECONDLY": 86400, "MINUTELY": 1440, "HOURLY": 24, "DAILY": 1, "WEEKLY": 1 / 7, "MONTHLY": 1 / 30, "YEARLY": 1 / 365}


def _bound_rule(ev, start, end):
    """Keep one event's repeat rule from running for minutes: one that repeats every few
    seconds, or never falls on a real date, counts as a single event."""
    rule = ev.get("RRULE")
    if rule is None:
        return
    try:
        first = ev.get("DTSTART").dt
        day = first.date() if isinstance(first, dt.datetime) else first
        rate = STEPS_A_DAY[str(rule["FREQ"][0]).upper()] / max(1, int((rule.get("INTERVAL") or [1])[0]))
        for part in ("BYHOUR", "BYMINUTE", "BYSECOND"):
            rate *= max(1, len(rule.get(part) or []))
        if rate * max(0, (end.date() - day).days) > MAX_STEPS or rate * (end - start).days > MAX_SHOWN:
            raise ValueError("repeats too often")
        months, dates = rule.get("BYMONTH") or range(1, 13), rule.get("BYMONTHDAY") or [1]
        if all(abs(int(d)) > calendar.monthrange(2028, int(m))[1] for m in months for d in dates):
            raise ValueError("on dates that don't exist, such as 30 February")       # searched up to the year 9999
    except (AttributeError, KeyError, IndexError, TypeError, ValueError, OverflowError):
        ev.pop("RRULE", None)


def occurrences(ics, start, end):
    """Expanded occurrences of the events in one .ics resource within [start, end). An event
    that can't be read is left out."""
    try:
        cal = icalendar.Calendar.from_ical(ics)
    except ValueError:
        return []
    # recurring_ical_events stamps every occurrence with a RECURRENCE-ID, so whether an
    # event repeats is read from the source components.
    series = {str(c.get("UID")) for c in cal.walk("VEVENT")
              if c.get("RRULE") or c.get("RDATE") or c.get("RECURRENCE-ID") is not None}
    for c in cal.walk("VEVENT"):
        _bound_rule(c, start, end)
    out = []
    try:
        events = recurring_ical_events.of(cal).between(start, end)
    except Exception:  # noqa: BLE001 - a broken RRULE: show what we can
        events = [c for c in cal.walk("VEVENT")]
    for ev in events:
        try:
            out.append(_occurrence(ev, series))
        except (AttributeError, TypeError, ValueError, OverflowError):     # no usable start, two starts...
            continue
    return out


def _occurrence(ev, series):
    s = ev.get("DTSTART").dt
    if not isinstance(s, dt.date):
        raise ValueError("no start")
    e = ev.get("DTEND").dt if ev.get("DTEND") is not None else None
    if e is None:
        dur = ev.get("DURATION")
        e = s + (dur.dt if dur is not None else (dt.timedelta(days=1) if not isinstance(s, dt.datetime) else dt.timedelta()))
    uid = str(ev.get("UID") or "")
    return {
        "uid": uid,
        "title": str(ev.get("SUMMARY") or ""),
        "start": _iso(s), "end": _iso(e),
        "all_day": not isinstance(s, dt.datetime),
        "location": str(ev.get("LOCATION") or ""),
        "description": str(ev.get("DESCRIPTION") or ""),
        "recurring": uid in series,
        "status": str(ev.get("STATUS") or ""),
        "organizer": str(ev.get("ORGANIZER") or "").replace("mailto:", "").replace("MAILTO:", ""),
    }


FREQS = {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}


def _when(value, all_day, tz):
    try:
        if all_day:
            return dt.date.fromisoformat(value[:10])
        t = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise DavError("Dates look like 2027-01-31, or 2027-01-31T09:30 with a time", 400) from exc
    if t.tzinfo is None:
        try:
            from zoneinfo import ZoneInfo
            t = t.replace(tzinfo=ZoneInfo(tz or "UTC"))
        except Exception:  # noqa: BLE001 - unknown zone name
            t = t.replace(tzinfo=dt.timezone.utc)
    return t


def _calendar(ics):
    """The parsed resource, when every event in it has a start that can be read."""
    try:
        cal = icalendar.Calendar.from_ical(ics)
        for ev in cal.walk("VEVENT"):
            if not isinstance(ev.get("DTSTART").dt, dt.date):
                raise ValueError("no start")
    except (AttributeError, ValueError) as exc:
        raise DavError("This event is damaged on the calendar server, so it can't be opened here", 400) from exc
    return cal


def master_fields(ics):
    """The editable fields of the main event in a resource (for the editor)."""
    cal = _calendar(ics)
    ev = next((c for c in cal.walk("VEVENT") if c.get("RECURRENCE-ID") is None), None)
    if ev is None:
        raise DavError("This event can't be edited here", 400)
    s = ev.get("DTSTART").dt
    e = ev.get("DTEND").dt if ev.get("DTEND") is not None else s
    rrule = ev.get("RRULE")
    freq = ""
    if rrule:
        freq = (rrule.get("FREQ") or [""])[0]
        if set(rrule) - {"FREQ"}:
            freq = "CUSTOM"     # BYDAY, COUNT, UNTIL...: kept as it is unless changed
    tzname = getattr(getattr(s, "tzinfo", None), "key", "") or ""
    return {"uid": str(ev.get("UID") or ""), "title": str(ev.get("SUMMARY") or ""), "start": _iso(s), "end": _iso(e),
            "all_day": not isinstance(s, dt.datetime), "location": str(ev.get("LOCATION") or ""),
            "description": str(ev.get("DESCRIPTION") or ""), "repeat": freq, "tz": tzname}


RULE_DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


def _dates(ev, prop):
    """Every date in EXDATE or RDATE, however many lines they are on."""
    value = ev.get(prop)
    return [d.dt for one in (value if isinstance(value, list) else [value] if value is not None else []) for d in one.dts]


def _move_series(cal, ev, start, end, occurrence_start, tz):
    """The new (start, end) of a series when one occurrence now starts at `start`: all of it
    moves by the same amount, with its deleted and its separately changed occurrences."""
    base, all_day = ev.get("DTSTART").dt, not isinstance(start, dt.datetime)
    was_all_day = not isinstance(base, dt.datetime)
    if occurrence_start:
        old = _when(occurrence_start, was_all_day, tz)
    else:
        old = base
    length = end - start
    if not all_day and not was_all_day and base.tzinfo is None:          # floating time
        old, start = old.replace(tzinfo=None), start.replace(tzinfo=None)
    if all_day or was_all_day:
        day = lambda t: t.date() if isinstance(t, dt.datetime) else t  # noqa: E731
        days = by = day(start) - day(old)

        def move(value):
            if all_day:
                return day(value) + by
            if isinstance(value, dt.datetime):
                return value + by
            return dt.datetime.combine(value + by, start.time(), start.tzinfo)
    else:
        if start.tzinfo is not None and old.tzinfo is not None:
            old = old.astimezone(start.tzinfo)                           # so the clock time moves, not UTC
        by = start - old
        days = (base + by).date() - base.date()

        def move(value):
            return value + by
    if not by and all_day == was_all_day:
        return (move(base), move(base) + length)
    rule = ev.get("RRULE")
    if days:
        if rule.get("BYDAY"):
            names = [str(d).upper() for d in rule["BYDAY"]]
            if str(rule["FREQ"][0]).upper() != "WEEKLY" or not all(d in RULE_DAYS for d in names):
                raise DavError("This event repeats on set days, so it can't move to another day here. You can change its time.", 400)
            rule["BYDAY"] = [RULE_DAYS[(RULE_DAYS.index(d) + days.days) % 7] for d in names]
        if any(rule.get(k) for k in ("BYMONTHDAY", "BYYEARDAY", "BYWEEKNO", "BYMONTH")):
            raise DavError("This event repeats on set dates, so it can't move to another day here. You can change its time.", 400)
    until = (rule.get("UNTIL") or [None])[0]
    if until is not None:
        if all_day:
            rule["UNTIL"] = [(until.date() if isinstance(until, dt.datetime) else until) + by]
        elif isinstance(until, dt.datetime):
            rule["UNTIL"] = [until + by]
        else:                                                           # a last day: all of it counts
            rule["UNTIL"] = [dt.datetime.combine(until + days, dt.time(23, 59, 59), dt.timezone.utc)]
    for prop in ("EXDATE", "RDATE"):
        dates = [d for d in _dates(ev, prop) if isinstance(d, dt.date)]
        ev.pop(prop, None)
        for d in dates:
            ev.add(prop.lower(), move(d))
    for other in cal.walk("VEVENT"):
        if other.get("RECURRENCE-ID") is None or str(other.get("UID")) != str(ev.get("UID")):
            continue
        for prop in ("RECURRENCE-ID", "DTSTART", "DTEND"):
            if other.get(prop) is not None:
                value = other.get(prop).dt
                other.pop(prop)
                other.add(prop.lower(), move(value))
    return move(base), move(base) + length


def build_event(fields, existing=None, occurrence_start=None):
    """An .ics for a new event, or `existing` changed. With `occurrence_start` (one
    occurrence of a repeating event was edited), a change of time moves the whole series
    by the same amount."""
    fields = checked(fields, "The event")
    now = dt.datetime.now(dt.timezone.utc)
    if existing:
        cal = _calendar(existing)
        ev = next((c for c in cal.walk("VEVENT") if c.get("RECURRENCE-ID") is None), None)
        if ev is None:
            raise DavError("This event can't be edited here", 400)
    else:
        cal = icalendar.Calendar()
        cal.add("prodid", "-//FukuMail//EN")
        cal.add("version", "2.0")
        ev = icalendar.Event()
        ev.add("uid", str(fields.get("uid") or f"{uuid.uuid4()}@fukumail"))
        ev.add("created", now)
        cal.add_component(ev)
    title = str(fields.get("title") or "").strip()
    if not title:
        raise DavError("Give the event a title", 400)
    for key, prop in (("title", "SUMMARY"), ("location", "LOCATION"), ("description", "DESCRIPTION")):
        if key in fields:
            ev.pop(prop, None)
            if str(fields[key] or "").strip():
                ev.add(prop, str(fields[key]).strip() if key != "description" else str(fields[key]))
    if fields.get("start"):
        all_day = bool(fields.get("all_day"))
        start = _when(fields["start"], all_day, fields.get("tz"))
        end = _when(fields.get("end") or fields["start"], all_day, fields.get("tz"))
        if all_day and end <= start:
            end = start + dt.timedelta(days=1)
        if not all_day and end < start:
            raise DavError("The event ends before it starts", 400)
        if existing and ev.get("RRULE"):
            if fields.get("repeat") not in (None, "CUSTOM"):        # a new rule: the old one's days don't matter
                for part in [k for k in ev["RRULE"] if k.upper().startswith("BY")]:
                    ev["RRULE"].pop(part)
            start, end = _move_series(cal, ev, start, end, occurrence_start, fields.get("tz"))
        for prop in ("DTSTART", "DTEND", "DURATION"):
            ev.pop(prop, None)
        ev.add("dtstart", start)
        ev.add("dtend", end)
    repeat = fields.get("repeat")
    if repeat is not None and repeat != "CUSTOM":
        ev.pop("RRULE", None)
        if isinstance(repeat, str) and repeat in FREQS:
            ev.add("rrule", {"FREQ": repeat})
    for prop in ("DTSTAMP", "LAST-MODIFIED"):
        ev.pop(prop, None)
    ev.add("dtstamp", now)
    ev.add("last-modified", now)
    seq = int(ev.get("SEQUENCE") or 0)
    ev.pop("SEQUENCE", None)
    ev.add("sequence", seq + 1 if existing else 0)
    if hasattr(cal, "add_missing_timezones"):
        try:
            cal.add_missing_timezones()
        except Exception:  # noqa: BLE001 - VTIMEZONE is a nicety; servers accept TZID alone
            pass
    return cal.to_ical().decode(), str(ev.get("UID"))


def exclude_occurrence(ics, occurrence_start, tz=None):
    """Delete one occurrence of a repeating event (adds an EXDATE). `tz` is the zone of an
    `occurrence_start` that doesn't say; without it, the event's own."""
    cal = _calendar(ics)
    ev = next((c for c in cal.walk("VEVENT") if c.get("RECURRENCE-ID") is None), None)
    if ev is None or not (ev.get("RRULE") or ev.get("RDATE")):
        raise DavError("Not a repeating event", 400)
    base = ev.get("DTSTART").dt
    zone = getattr(base, "tzinfo", None)

    def moment(like):
        when = _when(occurrence_start, not isinstance(like, dt.datetime), tz or getattr(zone, "key", "") or "")
        if isinstance(when, dt.datetime):
            return when.astimezone(like.tzinfo) if like.tzinfo else when.replace(tzinfo=None)
        return when

    when = moment(base)
    # One that was changed on its own is a component of its own: that goes, and so does the
    # date it stood for in the series.
    for other in cal.walk("VEVENT"):
        if other.get("RECURRENCE-ID") is not None and other.get("DTSTART").dt == moment(other.get("DTSTART").dt):
            when = other.get("RECURRENCE-ID").dt
            cal.subcomponents.remove(other)
            break
    ev.add("exdate", when)
    return cal.to_ical().decode()


def invite_summary(ics):
    """What an invitation (.ics attached to a mail) is about, for a banner."""
    try:
        cal = icalendar.Calendar.from_ical(ics)
    except ValueError:
        return None
    ev = next(iter(cal.walk("VEVENT")), None)
    if ev is None or ev.get("DTSTART") is None:
        return None
    s = ev.get("DTSTART").dt
    e = ev.get("DTEND").dt if ev.get("DTEND") is not None else None
    return {"uid": str(ev.get("UID") or ""), "title": str(ev.get("SUMMARY") or "(no title)"), "start": _iso(s),
            "end": _iso(e) if e else None, "all_day": not isinstance(s, dt.datetime),
            "location": str(ev.get("LOCATION") or ""), "method": str(cal.get("METHOD") or "PUBLISH").upper(),
            "organizer": str(ev.get("ORGANIZER") or "").replace("mailto:", "").replace("MAILTO:", ""),
            "recurring": bool(ev.get("RRULE"))}


def event_only(ics):
    """An invitation stripped of METHOD, ready to store in a calendar."""
    cal = icalendar.Calendar.from_ical(ics)
    cal.pop("METHOD", None)
    events = cal.walk("VEVENT")
    uid = str(next(iter(events)).get("UID") or "").strip()
    if not uid:         # required, but some senders leave it out: the same file always gets the same one
        uid = hashlib.sha256(ics.encode()).hexdigest()[:32] + "@fukumail"
        for ev in events:
            ev.pop("UID", None)
            ev.add("uid", uid)
    return cal.to_ical().decode(), uid


# --- tasks ----------------------------------------------------------------------------------

RFC_STATUSES = ("NEEDS-ACTION", "IN-PROCESS", "COMPLETED", "CANCELLED")
# The board's columns. RFC 5545 has no "on hold": FukuMail keeps STATUS open (so other apps
# see an open task) and marks it with its own property, which other apps keep and ignore.
HOLD, HOLD_PROP = "ON-HOLD", "X-FUKUMAIL-STATUS"
TODO_STATUSES = ("NEEDS-ACTION", "IN-PROCESS", HOLD, "COMPLETED", "CANCELLED")
MAX_TITLE, MAX_NOTES, MAX_LABELS = 300, 20000, 20


def todo_query(client, href):
    """[(href, etag, ics)] of every task in a collection."""
    body = (f'<?xml version="1.0" encoding="utf-8"?><c:calendar-query {XMLNS}><d:prop><d:getetag/><c:calendar-data/>'
            '</d:prop><c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VTODO"/></c:comp-filter></c:filter>'
            "</c:calendar-query>")
    out = []
    for r in client.report(href, body):
        data = _text(r["props"], C, "calendar-data")
        if data:
            out.append((r["href"], _text(r["props"], D, "getetag"), data))
    return out


def _the_todo(cal):
    """The task in a resource: the one without RECURRENCE-ID (a repeating task keeps its
    overrides next to it)."""
    todos = [c for c in cal.walk("VTODO")]
    return next((t for t in todos if t.get("RECURRENCE-ID") is None), todos[0] if todos else None)


def _labels(value):
    """CATEGORIES as a list, however the server wrote it (one property or several)."""
    out = []
    for v in value if isinstance(value, list) else [value] if value is not None else []:
        cats = getattr(v, "cats", None)
        out += [str(c) for c in cats] if cats is not None else [s.strip() for s in str(v).split(",")]
    return [c for c in dict.fromkeys(c.strip() for c in out) if c]


def todo_fields(ics):
    """A task's fields for the board, or None when the resource holds no task."""
    try:
        cal = icalendar.Calendar.from_ical(ics)
    except ValueError:
        return None
    t = _the_todo(cal)
    if t is None or any(True for _ in cal.walk("VEVENT")):
        return None
    status = str(t.get("STATUS") or "NEEDS-ACTION").upper()
    if status not in RFC_STATUSES:
        status = "NEEDS-ACTION"
    if status == "NEEDS-ACTION" and t.get("COMPLETED") is not None:
        status = "COMPLETED"            # some apps only set COMPLETED
    if status in ("NEEDS-ACTION", "IN-PROCESS") and str(t.get(HOLD_PROP) or "").upper() == HOLD:
        status = HOLD                   # done or cancelled in another app wins over the mark
    due = t.get("DUE")
    url = str(t.get("URL") or "")
    try:
        priority = int(t.get("PRIORITY") or 0)
    except (TypeError, ValueError):
        priority = 0
    stamp = t.get("LAST-MODIFIED") or t.get("DTSTAMP") or t.get("CREATED")
    return {"uid": str(t.get("UID") or ""), "title": str(t.get("SUMMARY") or ""), "notes": str(t.get("DESCRIPTION") or ""),
            "status": status, "priority": priority if 0 <= priority <= 9 else 0,
            "due": _iso(due.dt) if due is not None else None,
            "labels": _labels(t.get("CATEGORIES")),
            "message_id": url[4:] if url.lower().startswith("mid:") else "",
            "repeats": t.get("RRULE") is not None,
            "changed": _iso(stamp.dt) if stamp is not None else None}


def _due(value):
    """'' or None: no due date; 'YYYY-MM-DD': a date; an ISO date-time: that moment."""
    if not value:
        return None
    try:
        if len(str(value)) == 10:
            return dt.date.fromisoformat(str(value))
        d = dt.datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise DavError("The due date must look like 2027-01-31", 400) from exc
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


WEEKDAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}
_URGR = re.compile(r"\b(urgent|asap|as soon as possible|high priority|top priority)\b")
_ISO = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_PRE = re.compile(r"\b(?:by|due|before|until)\s+(today|tomorrow|next week|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b")
_REL = re.compile(r"\b(today|tomorrow|next week)\b")


def suggest_todo(subject, text="", today=None):
    """(due, priority) read from the words of a mail, as suggestions for a card from it:
    due is a 'YYYY-MM-DD' string or None, priority is 1 (High) when the mail says urgent,
    else None. Only what the words say; the card stays editable, so a guess costs nothing."""
    today = today or dt.date.today()
    hay = f"{subject or ''}\n{text or ''}".lower()
    due = None
    m = _ISO.search(hay)
    if m:
        try:
            due = dt.date.fromisoformat(m.group(1)).isoformat()
        except ValueError:
            due = None
    if due is None:
        m = _PRE.search(hay) or _REL.search(hay)
        if m:
            word = m.group(1)
            if word == "today":
                due = today.isoformat()
            elif word == "tomorrow":
                due = (today + dt.timedelta(days=1)).isoformat()
            elif word == "next week":
                due = (today + dt.timedelta(days=7)).isoformat()
            else:
                due = (today + dt.timedelta(days=(WEEKDAYS[word] - today.weekday()) % 7)).isoformat()
    return due, (1 if _URGR.search(hay) else None)


def build_todo(fields, existing=None):
    """(ics, uid) for a new task, or `existing` with the board's fields changed. Every
    property FukuMail doesn't edit (alarms, subtasks, other apps' own fields) is kept."""
    fields = checked(fields, "The task")
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    if existing:
        cal = icalendar.Calendar.from_ical(existing)
        t = _the_todo(cal)
        if t is None or any(True for _ in cal.walk("VEVENT")):
            raise DavError("That isn't a task", 400)
        uid = str(t.get("UID"))
        t["SEQUENCE"] = int(t.get("SEQUENCE") or 0) + 1
    else:
        cal = icalendar.Calendar()
        cal.add("PRODID", "-//FukuMail//Tasks//EN")
        cal.add("VERSION", "2.0")
        t = icalendar.Todo()
        uid = f"{uuid.uuid4()}@fukumail"
        t.add("UID", uid)
        t.add("CREATED", now)
        cal.add_component(t)

    def put(name, value):
        t.pop(name, None)
        if value not in (None, "", []):
            t.add(name, value)

    if "title" in fields or not existing:
        title = str(fields.get("title") or "").strip()[:MAX_TITLE]
        if not title:
            raise DavError("Give the task a title", 400)
        put("SUMMARY", title)
    if "notes" in fields:
        put("DESCRIPTION", str(fields.get("notes") or "")[:MAX_NOTES])
    if "priority" in fields:
        try:
            p = int(fields.get("priority") or 0)
        except (TypeError, ValueError, OverflowError) as exc:
            raise DavError("Priority is a number from 0 to 9", 400) from exc
        put("PRIORITY", p if 1 <= p <= 9 else None)
    if "due" in fields:
        put("DUE", _due(fields.get("due")))
        if t.get("DUE") is not None and t.get("DTSTART") is not None and \
                type(t["DTSTART"].dt) is not type(t["DUE"].dt):
            t.pop("DTSTART")             # a start of the other kind would make the task invalid
    if "labels" in fields:
        labels = fields.get("labels") or []
        if not isinstance(labels, list):
            raise DavError("Labels should be a list", 400)
        labels = [text(x).strip()[:60] for x in labels if text(x).strip()][:MAX_LABELS]
        put("CATEGORIES", list(dict.fromkeys(labels)) or None)
    if "message_id" in fields:
        mid = str(fields.get("message_id") or "").strip().strip("<>")
        if mid and not re.fullmatch(r"[\x21-\x7e]{1,500}", mid):
            raise DavError("That isn't a Message-ID", 400)
        put("URL", f"mid:{mid}" if mid else None)
    if "status" in fields or not existing:
        status = str(fields.get("status") or "NEEDS-ACTION").upper()
        if status not in TODO_STATUSES:
            raise DavError("Status is NEEDS-ACTION, IN-PROCESS, ON-HOLD, COMPLETED or CANCELLED", 400)
        put(HOLD_PROP, HOLD if status == HOLD else None)
        if status == HOLD:              # keep a started task started; anything else is to do
            status = "IN-PROCESS" if str(t.get("STATUS") or "").upper() == "IN-PROCESS" else "NEEDS-ACTION"
        put("STATUS", status)
        if status == "COMPLETED":
            if t.get("COMPLETED") is None:
                t.add("COMPLETED", now)
            put("PERCENT-COMPLETE", 100)
        else:
            t.pop("COMPLETED", None)
            if status == "NEEDS-ACTION":
                t.pop("PERCENT-COMPLETE", None)
            elif int(t.get("PERCENT-COMPLETE") or 0) >= 100:
                put("PERCENT-COMPLETE", 50)
    put("DTSTAMP", now)
    put("LAST-MODIFIED", now)
    return cal.to_ical().decode(), uid


# --- contacts -----------------------------------------------------------------------------

def list_etags(client, href):
    """{href: etag} of the resources in a collection."""
    rows = client.propfind(href, "<d:getetag/><d:resourcetype/>", depth=1)
    base = unquote(urlsplit(client.url(href)).path).rstrip("/") + "/"
    return {r["href"]: _text(r["props"], D, "getetag") for r in rows if r["href"].rstrip("/") + "/" != base}


def multiget(client, href, hrefs):
    """{href: (etag, vcard)} fetched 50 at a time."""
    out = {}
    hrefs = list(hrefs)
    for i in range(0, len(hrefs), 50):
        items = "".join(f"<d:href>{quote(h)}</d:href>" for h in hrefs[i:i + 50])
        body = (f'<?xml version="1.0" encoding="utf-8"?><card:addressbook-multiget {XMLNS}>'
                f"<d:prop><d:getetag/><card:address-data/></d:prop>{items}</card:addressbook-multiget>")
        for r in client.report(href, body):
            data = _text(r["props"], CARD, "address-data")
            if data:
                out[r["href"]] = (_text(r["props"], D, "getetag"), data)
    return out


def _unfold(text):
    return re.sub(r"\r?\n[ \t]", "", text.replace("\r\n", "\n")).split("\n")


def _unescape(v):
    return re.sub(r"\\([nN,;\\])", lambda m: "\n" if m.group(1) in "nN" else m.group(1), v)


def _escape(v):
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")


def _lines(text):
    """[(name, params, value)] of a vCard, unfolded; group prefixes dropped."""
    out = []
    for line in _unfold(text):
        if ":" not in line:
            continue
        head, value = line.split(":", 1)
        name, *params = head.split(";")
        out.append((name.split(".")[-1].upper(), params, value))
    return out


def _types(params):
    t = []
    for p in params:
        k, _, v = p.partition("=")
        if k.upper() == "TYPE":
            t += [x.lower() for x in v.strip('"').split(",")]
        elif not v:
            t.append(k.lower())
    return [x for x in t if x not in ("internet", "pref", "voice")]


def parse_vcard(text):
    c = {"uid": "", "fn": "", "n": "", "emails": [], "phones": [], "org": "", "title": "", "note": "", "bday": "",
         "adr": "", "url": ""}
    for name, params, value in _lines(text):
        if name == "UID":
            c["uid"] = value.strip()
        elif name == "FN":
            c["fn"] = _unescape(value).strip()
        elif name == "N":
            parts = [_unescape(x) for x in re.split(r"(?<!\\);", value)] + [""] * 5
            c["n"] = " ".join(x for x in (parts[3], parts[1], parts[2], parts[0], parts[4]) if x).strip()
        elif name == "EMAIL":
            c["emails"].append({"value": _unescape(value).strip(), "type": ",".join(_types(params))})
        elif name == "TEL":
            c["phones"].append({"value": _unescape(value).replace("tel:", "").strip(), "type": ",".join(_types(params))})
        elif name == "ORG":
            c["org"] = ", ".join(x for x in (_unescape(p) for p in re.split(r"(?<!\\);", value)) if x)
        elif name in ("TITLE", "NOTE", "BDAY", "URL"):
            c[name.lower()] = _unescape(value).strip()
        elif name == "ADR" and not c["adr"]:
            parts = [_unescape(x).strip() for x in re.split(r"(?<!\\);", value)]
            c["adr"] = ", ".join(x for x in parts if x)
    if not c["fn"]:
        c["fn"] = c["n"] or (c["emails"][0]["value"] if c["emails"] else "") or c["org"]
    return c


MANAGED = {"FN", "N", "EMAIL", "TEL", "ORG", "TITLE", "NOTE", "BDAY", "URL", "ADR", "REV", "PRODID", "VERSION", "UID",
           "BEGIN", "END"}


# The types the contact editor can show: others look like "no type" there.
EDITOR_TYPES = {"EMAIL": ("home", "work", "other"), "TEL": ("home", "work", "cell", "other")}


def _same(a, b):
    """Is a field of the editor unchanged? Its one-line boxes drop line breaks."""
    return re.sub(r"[\r\n]+", "", str(a or "")).strip() == re.sub(r"[\r\n]+", "", str(b or "")).strip()


def _one_line(value):
    """For the parts of a vCard that can't carry a line break."""
    return re.sub(r"[\r\n]+", "", str(value or "")).strip()


def _entries(rows, what):
    """The {type, value} rows of the contact editor, without the empty ones."""
    if not rows:
        return []
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise DavError(f"{what} should be a list of objects with a type and a value", 400)
    out = [{"value": text(r.get("value")).strip(), "type": text(r.get("type")).strip().lower()} for r in rows]
    return [r for r in out if r["value"]]


def build_vcard(fields, existing=None):
    """A vCard with these fields. From `existing`, everything FukuMail doesn't edit (photos,
    custom fields) is kept, and so is every line whose field didn't change: a second address
    or website, the parts of a name, types and labels."""
    fields = checked(fields, "The contact")
    fn = str(fields.get("fn") or "").strip()
    emails, phones = _entries(fields.get("emails"), "Emails"), _entries(fields.get("phones"), "Phones")
    if not fn and not emails:
        raise DavError("Give the contact a name or an email address", 400)
    keep, uid, version, had = [], _one_line(fields.get("uid")), "3.0", {}
    old = parse_vcard(existing) if existing else {}
    for line in _unfold(existing) if existing else []:
        if ":" not in line:
            continue
        head, value = line.split(":", 1)
        name = head.split(";")[0].split(".")[-1].upper()
        if name == "UID":
            uid = uid or value.strip()
        elif name == "VERSION":
            version = value.strip() if value.strip() in ("3.0", "4.0") else version
        elif name not in MANAGED:
            keep.append(line)
        else:
            had.setdefault(name, []).append(line)
    uid = uid or str(uuid.uuid4())
    fn = fn or emails[0]["value"]
    out = ["BEGIN:VCARD", f"VERSION:{version}", "PRODID:-//FukuMail//EN", f"UID:{uid}"]

    if had.get("N") and _same(fn, old["fn"]):
        out += had.get("FN") or [f"FN:{_escape(fn)}"]
        out += had["N"]
    else:
        first, _, last = fn.rpartition(" ") if " " in fn else ("", "", fn)
        out += [f"FN:{_escape(fn)}", f"N:{_escape(last)};{_escape(first)};;;"]

    def rows(prop, entries, before, line):
        """One line per row of the editor: the old one where the row is unchanged."""
        left = list(zip(had.get(prop, []), before, strict=True))
        for e in entries:
            value, kind = e["value"], e["type"]
            for i, (raw, was) in enumerate(left):
                shown = was["type"].split(",")[0]
                if was["value"] == value and kind in (was["type"], shown if shown in EDITOR_TYPES[prop] else ""):
                    out.append(raw)
                    del left[i]
                    break
            else:
                out.append(line(re.sub(r"[^A-Z0-9,-]", "", kind.upper()), _escape(value)))

    rows("EMAIL", emails, old.get("emails", []), lambda t, v: f"EMAIL;TYPE=INTERNET{',' + t if t else ''}:{v}")
    rows("TEL", phones, old.get("phones", []),
         lambda t, v: f"TEL{';TYPE=' + t if t else ''}:{v}")
    for key, prop in (("org", "ORG"), ("title", "TITLE"), ("note", "NOTE"), ("bday", "BDAY"), ("url", "URL"), ("adr", "ADR")):
        v, lines = str(fields.get(key) or "").strip(), had.get(prop, [])
        if lines and (_same(v, old[key]) if key != "note" else v.replace("\r\n", "\n") == old[key]):
            out += lines
            continue
        # The editor shows one of them (parse_vcard: the first address that says something,
        # the last of the others). Only that one changed.
        if key == "adr":
            at = next((i for i, x in enumerate(lines) if parse_vcard(x)["adr"]), 0)
        else:
            at = len(lines) - 1
        new = []
        if v:
            new = [f"ADR:;;{_escape(v)};;;;" if prop == "ADR" else f"{prop}:{_one_line(v) if prop == 'URL' else _escape(v)}"]
        out += lines[:max(at, 0)] + new + lines[at + 1:]
    out += keep
    out.append("REV:" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    out.append("END:VCARD")
    return "\r\n".join(_fold(x) for x in out) + "\r\n", uid


def _fold(line):
    """Fold long lines at 75 octets without splitting a UTF-8 character."""
    raw = line.encode()
    if len(raw) <= 75:
        return line
    parts, cur = [], b""
    for ch in line:
        b = ch.encode()
        if len(cur) + len(b) > (75 if not parts else 74):
            parts.append(cur.decode())
            cur = b""
        cur += b
    parts.append(cur.decode())
    return "\r\n ".join(parts)
