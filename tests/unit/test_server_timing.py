"""Server-Timing: an API response says where its time went (database, IMAP, SMTP, plugin
hooks), nested measurements count once, and nothing is measured outside a request."""
import asyncio
import re
import threading
import time

import pytest

from fukumail import db, timing


ENTRY = re.compile(r'([\w-]+);dur=([\d.]+)(?:;desc="([^"]*)")?')


def entries(header):
    """{name: (milliseconds, desc)} from a Server-Timing header (a desc may hold commas)."""
    found = {m.group(1): (float(m.group(2)), m.group(3) or "") for m in ENTRY.finditer(header)}
    assert ", ".join(m.group(0) for m in ENTRY.finditer(header)) == header, header
    return found


def test_nothing_measured_outside_a_request():
    with timing.measure("db"):
        pass                                     # no request: no error, nothing kept
    assert timing._current.get() is None


def test_kinds_counts_and_nesting():
    timings, token = timing.start()
    try:
        with timing.measure("db"):
            time.sleep(0.002)
        with timing.measure("db"):
            pass
        with timing.measure("imap"):             # opening a connection...
            with timing.measure("imap"):         # ...with STARTTLS inside: counted once
                time.sleep(0.002)
        with timing.measure("plugins", "sender-trust", "message_view"):
            with timing.measure("plugins", "vip", "message_view"):     # a hook inside a hook
                time.sleep(0.001)
            time.sleep(0.003)
        with timing.measure("plugins", "sender-trust", "transform_html"):
            pass
    finally:
        timing.stop(token)
    got = entries(timings.header())
    assert got["db"][1] == "2 queries" and got["db"][0] >= 2
    assert got["imap"][1] == "1 command"
    assert got["plugins"][1] == "2 hook calls"          # the nested one isn't counted twice
    assert got["plugin-sender-trust"][1] == "message_view, transform_html"
    assert got["plugin-sender-trust"][0] >= got["plugin-vip"][0] > 0
    assert got["total"][0] >= got["db"][0]
    assert "smtp" not in got                            # nothing spent there: no entry


def test_only_the_slowest_plugins_are_named():
    timings, token = timing.start()
    try:
        for n in range(timing.TOP_PLUGINS + 3):
            timings.add("plugins", n / 1000, f"p{n}", "message_view")
    finally:
        timing.stop(token)
    names = [k for k in entries(timings.header()) if k.startswith("plugin-")]
    assert len(names) == timing.TOP_PLUGINS
    assert "plugin-p0" not in names and "plugin-p10" in names


def test_names_stay_header_tokens():
    timings, token = timing.start()
    try:
        timings.add("plugins", 0.001, 'bad id";x', 'hook" name')
    finally:
        timing.stop(token)
    header = timings.header()
    assert re.search(r'plugin-bad_id__x;dur=[\d.]+;desc="hookname"', header), header


def test_threads_of_one_request_share_it():
    timings, token = timing.start()
    try:
        def work():
            with timing.measure("db"):
                pass
        import contextvars
        t = threading.Thread(target=contextvars.copy_context().run, args=(work,))   # as run_in_threadpool does
        t.start()
        t.join()
    finally:
        timing.stop(token)
    assert entries(timings.header())["db"][1] == "1 query"


# --- through an app -------------------------------------------------------------------
# A small app with FastAPI's own threads, not main.app: importing main starts FukuMail's
# background workers, which would keep running into the other tests.

@pytest.fixture
def app(tmp_path, monkeypatch):
    from fastapi import Depends, FastAPI

    monkeypatch.setenv("APP_SECRET", "x" * 40)
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    app = FastAPI()
    app.middleware("http")(timing.server_timing)

    def who():                                   # a sync dependency, like current_user
        return db.one("SELECT 1 AS n")["n"]

    @app.get("/api/probe")
    def probe(n: int = Depends(who)):            # a sync route: FastAPI's worker threads
        return {"rows": len(db.q("SELECT 1 UNION SELECT 2"))}

    @app.get("/healthz")
    def health():
        db.one("SELECT 1")
        return {"ok": True}

    yield app
    if db._local.conn is not None:
        db._local.conn.close()
        db._local.conn = None


def call(app, path):
    """One GET through the whole ASGI app; returns (status, {header: value})."""
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
             "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
             "root_path": "", "headers": [], "client": ("127.0.0.1", 1234), "server": ("testserver", 80)}
    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    return start["status"], {k.decode().lower(): v.decode() for k, v in start["headers"]}


def test_api_responses_carry_it(app):
    status, headers = call(app, "/api/probe")
    assert status == 200
    got = entries(headers["server-timing"])
    assert got["db"][1] == "2 queries"           # the dependency's and the route's, from worker threads
    assert got["total"][0] >= got["db"][0]
    assert timing._current.get() is None         # nothing left behind after the request


def test_other_paths_dont(app):
    status, headers = call(app, "/healthz")
    assert status == 200 and "server-timing" not in headers


@pytest.mark.parametrize("path, yes", [("/api/me", True), ("/mcp", True), ("/app", False), ("/static/js/app.js", False),
                                       ("/plugins/vip/plugin.js", False), ("/mcpx", False)])
def test_which_paths(path, yes):
    assert timing.timed(path) is yes
