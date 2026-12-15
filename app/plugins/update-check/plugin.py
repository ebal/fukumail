"""New version check: once a day, the newest release tag (vX.Y.Z) from the address in the
settings, compared with the version this server runs. Admin → Welcome says whether a newer
one is out and how to update; with "show to users", Settings → About says it too.

Off by default: the request tells GitHub (or whoever the address points to) this server's
address. Only a version number is kept from the answer, and nothing here updates FukuMail:
that would need the Docker socket, which is root on the host.
"""
import http.client
import json
import re
import threading
import time

from fastapi import Depends

from fukumail import __version__, db, net
from fukumail.security import current_admin

KEY = "update-check"          # kv: {"source", "checked_at", "latest", "error"}
EVERY = 86400                 # a day between checks
RETRY = 6 * 3600              # after a failed check
TICK = 60                     # how often the thread looks whether a check is due
MAX_BYTES = 512 * 1024        # GitHub answers about 20 KB for 100 tags
VERSION = re.compile(r"^v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})$")
UPDATE_STEPS = "To update: git pull --ff-only, then docker compose up -d --build."


def parse_version(text):
    """(major, minor, patch) for "v1.2.3" or "1.2.3"; None for anything else, pre-releases too."""
    m = VERSION.match(str(text or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def show(version):
    return ".".join(str(x) for x in version)


def newest(tags):
    """The highest release in a tags answer: a list of objects with a "name"."""
    found = [parse_version(t.get("name")) for t in tags if isinstance(t, dict)]
    found = [v for v in found if v]
    return max(found) if found else None


def fetch(url, allow_private=False, timeout=10):
    """The newest release tag at `url`, as (major, minor, patch). Raises ValueError with a
    short reason; the connection goes to the address that was checked, without redirects."""
    if not str(url).lower().startswith(("https://", "http://")):
        raise ValueError("the tags address must start with https:// or http://")
    try:
        conn, path = net.connection(url, allow_private=allow_private, timeout=timeout)
    except net.BlockedAddress as exc:
        raise ValueError(str(exc)) from exc
    except OSError as exc:                       # a name that doesn't resolve, say
        raise ValueError(f"couldn't reach it ({exc})") from exc
    try:
        conn.request("GET", path, headers={"User-Agent": "FukuMail", "Accept": "application/json"})
        res = conn.getresponse()
        if res.status != 200:
            raise ValueError(f"the server answered {res.status}")
        body = res.read(MAX_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise ValueError(f"couldn't reach it ({exc})") from exc
    finally:
        conn.close()
    if len(body) > MAX_BYTES:
        raise ValueError("the answer is too large")
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise ValueError("the answer isn't JSON") from exc
    if not isinstance(data, list):
        raise ValueError("the answer isn't a list of tags")
    found = newest(data)
    if not found:
        raise ValueError("no release tags (vX.Y.Z) found")
    return found


def due(state, source, now):
    if not state or state.get("source") != source:
        return True
    wait = RETRY if state.get("error") else EVERY
    return now - (state.get("checked_at") or 0) >= wait


def ago(seconds):
    if seconds < 3600:
        return "less than an hour ago"
    if seconds < 86400:
        hours = int(seconds // 3600)
        return f"{hours} hour{'s' if hours > 1 else ''} ago"
    days = int(seconds // 86400)
    return f"{days} day{'s' if days > 1 else ''} ago"


CHECK_NOW = {"label": "Check now", "post": "/api/plugins/update-check/check"}


def notices(state, settings, audience, current=__version__, now=None):
    """What Admin → Welcome ("admin") or Settings → About ("user") shows. The admin's notes
    have a Check now button (not while the first check is still to come)."""
    now = now or time.time()
    notes = str(settings.get("notes") or "")
    link = {"href": notes, "label": "What's new"} if notes.lower().startswith(("https://", "http://")) else None
    running = parse_version(current)
    latest = parse_version(state.get("latest")) if state else None
    newer = bool(latest and running and latest > running)
    if audience == "user":
        if not (newer and settings.get("show_to_users")):
            return []
        return [{"title": f"FukuMail {show(latest)} is out", "text": "Your administrator can update FukuMail.",
                 "level": "info", "link": link}]
    if not state:
        return [{"title": "Checking for a new version", "text": "The first check runs within a minute.", "level": "info"}]
    if newer:
        return [{"title": f"FukuMail {show(latest)} is out",
                 "text": f"This server runs {current}. {UPDATE_STEPS}", "level": "info", "link": link, "action": CHECK_NOW}]
    if state.get("error"):
        return [{"title": "Couldn't check for a new version",
                 "text": f"{state['error']}. FukuMail tries again in a few hours.", "level": "warn", "action": CHECK_NOW}]
    return [{"title": "FukuMail is up to date",
             "text": f"{current} is the newest release (checked {ago(now - (state.get('checked_at') or now))}).",
             "level": "ok", "action": CHECK_NOW}]


def register(api):
    lock = threading.Lock()

    def check():
        """Look the tags up now and keep the result. Never raises."""
        with lock:
            source = str(api.settings.get("source") or "")
            state = {"source": source, "checked_at": int(time.time()), "latest": None, "error": None}
            try:
                state["latest"] = show(fetch(source, bool(api.settings.get("allow_private"))))
                api.log.info("Newest FukuMail release: %s (this server runs %s)", state["latest"], __version__)
            except ValueError as exc:
                state["error"] = str(exc)[:200]
                api.log.info("New version check failed: %s", state["error"])
            db.kv_set(KEY, state)
            return state

    def loop():
        time.sleep(30)
        while True:
            try:
                if api.enabled and due(db.kv_get(KEY), str(api.settings.get("source") or ""), time.time()):
                    check()
            except Exception:  # noqa: BLE001 - the database was busy: try at the next tick
                api.log.exception("New version check failed")
            time.sleep(TICK)

    @api.hook("startup")
    def start():
        threading.Thread(target=loop, name="update-check", daemon=True).start()

    @api.hook("notices")
    def show_notices(audience):
        return notices(db.kv_get(KEY), api.settings, audience)

    @api.router.get("/", dependencies=[Depends(current_admin)])        # → GET /api/plugins/update-check/
    def status():
        state = db.kv_get(KEY) or {}
        return {"current": __version__, **state}

    @api.router.post("/check", dependencies=[Depends(current_admin)])
    def check_now():                 # the core answers 404 while the plugin is off
        return {"current": __version__, **check()}
