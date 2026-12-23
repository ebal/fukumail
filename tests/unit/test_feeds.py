"""The feeds plugin: parsing RSS/Atom, finding a site's feed, OPML, the safe fetcher
(private addresses, redirects, 304, gzip bombs) and the plugin's routes against a small
local web server."""
import gzip
import http.server
import threading
import time
import zlib
from types import SimpleNamespace

import pytest
from conftest import load_plugin
from fastapi import APIRouter, HTTPException

from fukumail import db

feeds = load_plugin("feeds")
lib = feeds.feedlib

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Ada's notes</title><link>https://ada.example/</link>
<item><title>Engines</title><link>https://ada.example/engines</link><guid isPermaLink="false">e1</guid>
  <pubDate>Mon, 01 Dec 2025 10:00:00 GMT</pubDate>
  <description><![CDATA[<p>The <b>analytical</b> engine<script>alert(1)</script> <img src="/fig.png" onerror="x()"></p>]]></description></item>
<item><title>Notes</title><link>https://ada.example/notes</link><guid isPermaLink="false">e2</guid>
  <pubDate>Tue, 02 Dec 2025 10:00:00 GMT</pubDate><description>Plain text.

Second paragraph.</description>
  <enclosure url="https://ada.example/ep1.mp3" type="audio/mpeg" length="123"/></item>
</channel></rss>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Grace</title><link href="https://grace.example/"/>
<entry><title>Compilers</title><id>tag:grace,1</id><link href="https://grace.example/c"/>
<updated>2025-12-03T08:00:00Z</updated><author><name>Grace</name></author>
<content type="html">&lt;p&gt;A &lt;em&gt;compiler&lt;/em&gt;&lt;/p&gt;</content></entry></feed>"""

PAGE = """<!doctype html><html><head><title>Ada</title>
<link rel="alternate" type="application/rss+xml" href="/rss.xml" title="RSS">
<link rel="alternate" type="application/atom+xml" href="/atom.xml"></head><body>hi</body></html>"""


def res(body, ctype="application/rss+xml", url="https://ada.example/rss.xml"):
    return {"status": 200, "url": url, "etag": None, "modified": None, "type": ctype, "body": body.encode()}


def test_parse_rss():
    p = lib.parse(res(RSS))
    assert p["title"] == "Ada's notes" and p["site"] == "https://ada.example/"
    a, b = p["entries"]
    assert (a["guid"], a["title"], a["link"]) == ("e1", "Engines", "https://ada.example/engines")
    assert a["published"] == 1764583200
    assert "analytical" in a["summary"] and "<" not in a["summary"]
    assert "<p>Second paragraph.</p>" in b["html"]                      # plain text keeps its paragraphs
    assert b["enclosures"][0]["type"] == "audio/mpeg"


def test_only_web_links_are_kept():
    """A feed picks its own links: javascript: and data: ones would end up in a link or a player."""
    bad = """<?xml version="1.0"?><rss version="2.0"><channel><title>Bad</title><link>javascript:alert(1)</link>
    <item><title>One</title><link> JavaScript:alert(2)</link><guid>b1</guid>
      <enclosure url="data:audio/mpeg;base64,AAAA" type="audio/mpeg"/>
      <enclosure url="https://bad.example/ok.mp3" type="audio/mpeg"/></item></channel></rss>"""
    p = lib.parse(res(bad, url="https://bad.example/rss.xml"))
    assert p["site"] == ""
    [e] = p["entries"]
    assert e["link"] == "" and [x["url"] for x in e["enclosures"]] == ["https://bad.example/ok.mp3"]
    assert lib.web_url(" https://a.example/x ") == "https://a.example/x" and lib.web_url("ftp://a.example/") == ""


def test_stored_html_is_sanitised():
    from fukumail.mail import parse
    html = parse.sanitize_html(lib.parse(res(RSS))["entries"][0]["html"])
    assert "<script" not in html and "onerror" not in html and "<b>analytical</b>" in html


def test_parse_atom():
    p = lib.parse(res(ATOM, "application/atom+xml"))
    e = p["entries"][0]
    assert p["title"] == "Grace" and e["guid"] == "tag:grace,1" and e["author"] == "Grace"
    assert "<em>compiler</em>" in e["html"]


def test_not_a_feed():
    with pytest.raises(lib.FeedError):
        lib.parse(res("hello there", "text/plain"))


def test_find_feed_links_prefers_atom():
    assert lib.find_feed_links(PAGE, "https://ada.example/blog/") == ["https://ada.example/atom.xml", "https://ada.example/rss.xml"]


def test_feed_sent_as_html_is_still_a_feed():
    assert not lib.looks_like_html(res(RSS, "text/html; charset=utf-8"))
    assert lib.looks_like_html(res(PAGE, "text/html"))


def test_normalise_url():
    assert lib.normalise_url("ada.example/feed") == "https://ada.example/feed"
    assert lib.normalise_url("feed://ada.example/rss") == "https://ada.example/rss"
    assert lib.normalise_url("localhost:8080/rss") == "https://localhost:8080/rss"
    for bad in ("javascript:alert(1)", "file:///etc/passwd", "", "not a url", "data:text/xml,<rss/>"):
        with pytest.raises(lib.FeedError):
            lib.normalise_url(bad)


def test_opml_round_trip():
    text = lib.opml_export([{"url": "https://a.example/rss", "title": "A & B", "site": "", "folder": ""},
                            {"url": "https://g.example/atom", "title": "G", "site": "https://g.example", "folder": "Tech"}])
    got = lib.opml_import(text)
    assert got == [{"url": "https://a.example/rss", "title": "A & B", "folder": ""},
                   {"url": "https://g.example/atom", "title": "G", "folder": "Tech"}]


def test_opml_refuses_entities():
    with pytest.raises(lib.FeedError):
        lib.opml_import('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><opml><body/></opml>')


def test_private_addresses_refused():
    with pytest.raises(lib.FeedError, match="private network"):
        lib.fetch("http://127.0.0.1:9/feed")


def test_malformed_host_is_refused_not_a_500():
    with pytest.raises(lib.FeedError, match="Can't find"):
        lib.fetch("https://a..example/feed")


def test_gzip_bomb_stopped():
    bomb = gzip.compress(b"\0" * (lib.MAX_BYTES * 5))
    with pytest.raises(lib.FeedError, match="too large"):
        lib._inflate(bomb, 16 + zlib.MAX_WBITS)


# --- a small web server -------------------------------------------------------------

class Site(http.server.BaseHTTPRequestHandler):
    routes = {}
    hits = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        Site.hits.append((self.path, self.headers.get("If-None-Match")))
        route = Site.routes.get(self.path)
        if route is None:
            self.send_response(404)
            self.end_headers()
            return
        if route.get("redirect"):
            self.send_response(301)
            self.send_header("Location", route["redirect"])
            self.end_headers()
            return
        if route.get("etag") and self.headers.get("If-None-Match") == route["etag"]:
            self.send_response(304)
            self.end_headers()
            return
        body = route["body"].encode()
        if route.get("gzip"):
            body = gzip.compress(body)
        self.send_response(200)
        self.send_header("Content-Type", route.get("type", "application/rss+xml"))
        if route.get("gzip"):
            self.send_header("Content-Encoding", "gzip")
        if route.get("etag"):
            self.send_header("ETag", route["etag"])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()   # shutdown() waits one poll
    Site.hits = []
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    Site.routes = {"/": {"body": PAGE, "type": "text/html"}, "/rss.xml": {"body": RSS, "etag": '"v1"', "gzip": True},
                   "/atom.xml": {"body": ATOM, "type": "application/atom+xml"}, "/old": {"redirect": "/rss.xml"}}
    yield base
    srv.shutdown()


def test_fetch_gzip_etag_and_redirect(site):
    r = lib.fetch(site + "/old", allow_private=True)
    assert r["url"].endswith("/rss.xml") and r["etag"] == '"v1"' and b"Ada's notes" in r["body"]
    assert lib.fetch(site + "/rss.xml", etag='"v1"', allow_private=True)["status"] == 304


def test_discover_from_the_site(site):
    r, parsed = lib.discover(site + "/", allow_private=True)
    assert r["url"].endswith("/atom.xml") and parsed["title"] == "Grace"


# --- the plugin's routes ----------------------------------------------------------

class FakeApi:
    def __init__(self, settings):
        self.id, self.settings, self.enabled = "feeds", settings, True
        self.router, self.hooks, self.tools = APIRouter(), {}, {}

    def hook(self, name):
        def deco(fn):
            self.hooks[name] = fn
            return fn
        return deco

    def mcp_tool(self, name, description, schema=None, access="change"):
        def deco(fn):
            self.tools[name] = fn
            return fn
        return deco

    def route(self, method, path):
        return next(r.endpoint for r in self.router.routes if r.path == path and method in r.methods)


@pytest.fixture
def plug(tmp_path, monkeypatch, site):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    db.run("INSERT INTO users(email, created_at) VALUES('me@example.com', 0), ('you@example.com', 0)")
    # The pool's threads would keep a database connection from an earlier test: run its work here.
    monkeypatch.setattr(feeds, "pool", SimpleNamespace(map=map))
    api = FakeApi({"allow_private": True, "refresh_minutes": 30, "keep_days": 60, "images": True})
    inner = feeds.register(api)
    me = SimpleNamespace(id=1)
    yield SimpleNamespace(api=api, inner=inner, me=me, you=SimpleNamespace(id=2), site=site, call=api.route)
    db._local.conn.close()
    db._local.conn = None


def test_follow_read_star_and_counts(plug):
    data = plug.call("POST", "/feeds")(body={"url": plug.site + "/rss.xml", "folder": "Blogs"}, user=plug.me)
    f = next(x for x in data["feeds"] if x["id"] == data["id"])
    assert (f["title"], f["folder"], f["unread"]) == ("Ada's notes", "Blogs", 2)
    with pytest.raises(HTTPException) as e:                                  # following twice
        plug.call("POST", "/feeds")(body={"url": plug.site + "/old"}, user=plug.me)
    assert e.value.status_code == 409
    items = plug.call("GET", "/items")(feed=0, folder="", view="unread", q="", offset=0, limit=50, user=plug.me)["items"]
    assert [i["title"] for i in items] == ["Notes", "Engines"]               # newest first
    plug.call("POST", "/items/read")(body={"ids": [items[0]["id"]]}, user=plug.me)
    plug.call("POST", "/items/star")(body={"id": items[1]["id"], "starred": True}, user=plug.me)
    data = plug.call("GET", "/feeds")(user=plug.me)
    assert data["unread"] == 1 and data["starred"] == 1
    assert plug.call("GET", "/items")(feed=0, folder="", view="starred", q="", offset=0, limit=50, user=plug.me)["total"] == 1
    assert plug.call("GET", "/items")(feed=0, folder="", view="all", q="engine", offset=0, limit=50, user=plug.me)["total"] == 1
    res = plug.call("POST", "/items/read-all")(body={"folder": "Blogs"}, user=plug.me)
    assert res["changed"] == 1 and res["unread"] == 0


def test_body_is_sanitised_with_csp(plug):
    data = plug.call("POST", "/feeds")(body={"url": plug.site + "/rss.xml"}, user=plug.me)
    items = plug.call("GET", "/items")(feed=data["id"], folder="", view="all", q="", offset=0, limit=50, user=plug.me)["items"]
    engines = next(i for i in items if i["title"] == "Engines")
    notes = next(i for i in items if i["title"] == "Notes")
    r = plug.call("GET", "/item/{item_id}/body")(item_id=engines["id"], user=plug.me)
    html = r.body.decode()
    assert "<script" not in html and "onerror" not in html and "default-src 'none'" in r.headers["content-security-policy"]
    assert "sandbox allow-same-origin allow-popups" in r.headers["content-security-policy"]
    r = plug.call("GET", "/item/{item_id}/body")(item_id=notes["id"], user=plug.me)
    assert '<audio controls preload="none" src="https://ada.example/ep1.mp3"' in r.body.decode()


def test_other_people_cant_see_your_feeds(plug):
    data = plug.call("POST", "/feeds")(body={"url": plug.site + "/rss.xml"}, user=plug.me)
    item = plug.call("GET", "/items")(feed=0, folder="", view="all", q="", offset=0, limit=1, user=plug.me)["items"][0]
    assert plug.call("GET", "/feeds")(user=plug.you)["feeds"] == []
    with pytest.raises(HTTPException):
        plug.call("GET", "/item/{item_id}")(item_id=item["id"], user=plug.you)
    with pytest.raises(HTTPException):
        plug.call("DELETE", "/feeds/{feed_id}")(feed_id=data["id"], user=plug.you)
    assert plug.call("POST", "/items/read")(body={"ids": [item["id"]]}, user=plug.you)["changed"] == 0


def test_refresh_uses_etag_and_keeps_read_state(plug):
    data = plug.call("POST", "/feeds")(body={"url": plug.site + "/rss.xml"}, user=plug.me)
    ids = [i["id"] for i in plug.call("GET", "/items")(feed=0, folder="", view="all", q="", offset=0, limit=50, user=plug.me)["items"]]
    plug.call("POST", "/items/read")(body={"ids": ids}, user=plug.me)
    Site.hits = []
    res = plug.call("POST", "/refresh")(body={"feed": data["id"]}, user=plug.me)
    assert res["added"] == 0 and Site.hits[-1] == ("/rss.xml", '"v1"')       # conditional request, 304
    Site.routes["/rss.xml"] = {"body": RSS.replace(">e2</guid>", ">e3</guid>").replace("Notes", "News"), "etag": '"v2"'}
    res = plug.call("POST", "/refresh")(body={}, user=plug.me)
    assert res["added"] == 1 and res["unread"] == 1                         # e1 stays read; e3 is new


def test_failing_feed_backs_off(plug):
    data = plug.call("POST", "/feeds")(body={"url": plug.site + "/rss.xml"}, user=plug.me)
    Site.routes["/rss.xml"] = {"body": "", "redirect": "/missing"}
    with pytest.raises(HTTPException):
        plug.call("POST", "/refresh")(body={"feed": data["id"]}, user=plug.me)
    with pytest.raises(HTTPException):
        plug.call("POST", "/refresh")(body={"feed": data["id"]}, user=plug.me)
    row = db.one("SELECT * FROM plugin_feeds WHERE id=?", (data["id"],))
    assert row["failures"] == 2 and "404" in row["error"] and row["next_at"] - row["checked_at"] == 2 * 30 * 60


def test_opml_import_and_export(plug):
    opml = lib.opml_export([{"url": plug.site + "/atom.xml", "title": "Grace", "site": "", "folder": "Tech"},
                            {"url": "not a url", "title": "x", "site": "", "folder": ""}])
    res = plug.call("POST", "/opml")(body={"text": opml}, user=plug.me)
    assert (res["added"], res["skipped"]) == (1, 1) and res["feeds"][0]["folder"] == "Tech"
    out = plug.call("GET", "/opml")(user=plug.me).body.decode()
    assert "atom.xml" in out and 'text="Tech"' in out


def test_prune_keeps_starred_and_listed(plug):
    data = plug.call("POST", "/feeds")(body={"url": plug.site + "/rss.xml"}, user=plug.me)
    old = int(time.time()) - 400 * 86400
    db.run("UPDATE plugin_feed_items SET read=1, published=?", (old,))
    db.run("""INSERT INTO plugin_feed_items(feed_id, guid, title, published, seen_at, read) VALUES(?, 'gone', 'Gone', ?, 0, 1)""",
           (data["id"], old))
    db.run("""INSERT INTO plugin_feed_items(feed_id, guid, title, published, seen_at, read, starred) VALUES(?, 'kept', 'Kept', ?, 0, 1, 1)""",
           (data["id"], old))
    plug.inner.prune()
    left = {r["guid"] for r in db.q("SELECT guid FROM plugin_feed_items")}
    assert left == {"e1", "e2", "kept"}       # still in the feed, or starred; "gone" went


def test_attachment_details_from_a_feed_are_text(plug):
    data = plug.call("POST", "/feeds")(body={"url": plug.site + "/rss.xml"}, user=plug.me)
    item = plug.call("GET", "/items")(feed=data["id"], folder="", view="all", q="", offset=0, limit=1, user=plug.me)["items"][0]
    db.run("UPDATE plugin_feed_items SET enclosures=? WHERE id=?",
           ('[{"url": "https://x.example/a?b=1&c=\\"<i>", "type": "x</a><form action=//evil><input>"}]', item["id"]))
    page = plug.call("GET", "/item/{item_id}/body")(item_id=item["id"], user=plug.me).body.decode()
    assert "<form" not in page and "<i>" not in page and "x&lt;/a&gt;&lt;form" in page and "a?b=1&amp;c=&quot;" in page


def test_wrong_kinds_of_input_get_a_400(plug):
    for method, path, body in (("POST", "/items/read", {"ids": ["x"]}), ("POST", "/items/read", {"ids": 5}), ("POST", "/items/star", {"id": "x"}),
                               ("POST", "/items/star", {}), ("POST", "/refresh", {"feed": "x"}), ("POST", "/items/read-all", {"feed": [1]}),
                               ("POST", "/items/read", {"ids": [10**30]}), ("POST", "/opml", {"text": 5})):
        with pytest.raises(HTTPException) as err:
            plug.call(method, path)(body=body, user=plug.me)
        assert err.value.status_code in (400, 404), (path, body)


def test_opml_with_folders_in_folders():
    text = ('<opml><body><outline text="A"><outline xmlUrl="https://1.example/"/><outline text="B"><outline xmlUrl="https://2.example/"/></outline>'
            '<outline xmlUrl="https://3.example/"/></outline><outline xmlUrl="https://4.example/"/></body></opml>')
    assert [(f["url"][8], f["folder"]) for f in lib.opml_import(text)] == [("1", "A"), ("2", "B"), ("3", "A"), ("4", "")]
    deep = "<opml><body>" + '<outline text="x">' * 5000 + '<outline xmlUrl="https://1.example/"/>' + "</outline>" * 5000 + "</body></opml>"
    assert len(lib.opml_import(deep)) == 1
    with pytest.raises(lib.FeedError, match="DOCTYPE"):
        lib.opml_import("<!--" + " " * 5000 + "--><!DOCTYPE x><opml/>")
def follow(plug, path="/rss.xml", user=None, **body):
    return plug.call("POST", "/feeds")(body={"url": plug.site + path, **body}, user=user or plug.me)["id"]


def test_rename_move_and_unfollow(plug):
    fid = follow(plug)
    feed = plug.call("PUT", "/feeds/{feed_id}")(feed_id=fid, body={"name": " Ada ", "folder": " Blogs "}, user=plug.me)["feeds"][0]
    assert (feed["title"], feed["name"], feed["own_title"], feed["folder"]) == ("Ada", "Ada", "Ada's notes", "Blogs")
    feed = plug.call("PUT", "/feeds/{feed_id}")(feed_id=fid, body={"name": "Ada's notes"}, user=plug.me)["feeds"][0]
    assert (feed["name"], feed["folder"]) == ("", "Blogs")                # its own title again: no name kept
    assert plug.call("GET", "/feeds")(user=plug.me)["folders"] == ["Blogs"]
    assert plug.call("DELETE", "/feeds/{feed_id}")(feed_id=fid, user=plug.me)["feeds"] == []
    assert db.one("SELECT COUNT(*) n FROM plugin_feed_items")["n"] == 0


def test_what_cannot_be_followed(plug, monkeypatch):
    with pytest.raises(HTTPException) as e:
        follow(plug, "/missing")
    assert e.value.status_code == 400 and "404" in e.value.detail
    follow(plug)
    monkeypatch.setattr(feeds, "MAX_FEEDS", 1)
    with pytest.raises(HTTPException) as e:
        follow(plug, "/atom.xml")
    assert e.value.status_code == 400 and "up to 1 feeds" in e.value.detail


def put_item(fid, guid, **kw):
    cols = {"feed_id": fid, "guid": guid, "title": guid, "published": 0, "seen_at": 0, **kw}
    return db.run(f"INSERT INTO plugin_feed_items({', '.join(cols)}) VALUES({', '.join('?' * len(cols))})", tuple(cols.values())).lastrowid


def test_an_item_and_its_attachments(plug):
    fid = follow(plug)
    iid = put_item(fid, "x", summary="<b>a</b> & b", enclosures='[{"url": "javascript:alert(1)", "type": "audio/mpeg"},'
                   '{"url": "https://ada.example/a\\"b.pdf", "type": "application/pdf"}, {"url": "https://ada.example/c"}]')
    item = plug.call("GET", "/item/{item_id}")(item_id=iid, user=plug.me)
    assert (item["feed"], item["has_content"], item["read"], len(item["enclosures"])) == ("Ada's notes", False, False, 3)
    r = plug.call("GET", "/item/{item_id}/body")(item_id=iid, user=plug.me)
    body = r.body.decode()
    assert "<p>&lt;b&gt;a&lt;/b&gt; &amp; b</p>" in body and "javascript:" not in body
    assert '<a href="https://ada.example/a&quot;b.pdf">Attachment (application/pdf)</a>' in body
    assert '<a href="https://ada.example/c">Attachment (file)</a>' in body
    assert "img-src 'self' data: https: http:;" in r.headers["content-security-policy"]
    plug.api.settings["images"] = False
    csp = plug.call("GET", "/item/{item_id}/body")(item_id=iid, user=plug.me).headers["content-security-policy"]
    assert "img-src 'self' data: ;" in csp and "media-src 'none';" in csp


@pytest.mark.parametrize("text, reason", [("x" * 2_000_001, "too large"), ("<opml><body>", "")])
def test_opml_that_is_refused(plug, text, reason):
    with pytest.raises(HTTPException) as e:
        plug.call("POST", "/opml")(body={"text": text}, user=plug.me)
    assert e.value.status_code == 400 and reason in e.value.detail


def test_opml_skips_feeds_you_follow_and_past_the_limit(plug, monkeypatch):
    follow(plug)
    monkeypatch.setattr(feeds, "MAX_FEEDS", 2)
    opml = lib.opml_export([{"url": plug.site + u, "title": u, "site": "", "folder": ""} for u in ("/rss.xml", "/atom.xml", "/third.xml")])
    res = plug.call("POST", "/opml")(body={"text": opml}, user=plug.me)
    assert (res["added"], res["skipped"], len(res["feeds"])) == (1, 2, 2)


def test_agent_tools(plug):
    feed = plug.api.tools["subscribe_feed"](plug.me, {"url": plug.site + "/rss.xml", "folder": "Blogs"})
    assert (feed["title"], feed["folder"], feed["unread"]) == ("Ada's notes", "Blogs", 2)
    assert plug.api.tools["list_feeds"](plug.me, {}) == {"unread": 2, "feeds": [
        {"id": feed["id"], "title": "Ada's notes", "url": feed["url"], "folder": "Blogs", "unread": 2, "error": ""}]}
    items = plug.api.tools["list_feed_items"](plug.me, {"folder": "Blogs", "limit": 1})
    assert items["total"] == 2 and [i["title"] for i in items["items"]] == ["Notes"]
    assert plug.api.tools["mark_feed_items_read"](plug.me, {"ids": [items["items"][0]["id"]]}) == {"changed": 1}
    assert plug.api.tools["mark_feed_items_read"](plug.me, {"ids": []}) == {"changed": 0}
    assert plug.api.tools["list_feed_items"](plug.me, {})["total"] == 1


def test_refresh_all_carries_on_past_a_broken_feed(plug, monkeypatch, caplog):
    good, bad = follow(plug), follow(plug, "/atom.xml")
    real = lib.fetch

    def fetch(url, *a, **k):
        if url.endswith("/atom.xml"):
            raise RuntimeError("parser crashed")
        return real(url, *a, **k)
    monkeypatch.setattr(feeds.feedlib, "fetch", fetch)
    Site.routes["/rss.xml"] = {"body": RSS.replace(">e2</guid>", ">e3</guid>")}
    assert plug.call("POST", "/refresh")(body={}, user=plug.me)["added"] == 1
    assert f"Refreshing feed {bad} failed" in caplog.text and good != bad
    assert plug.inner.refresh_one(999) == 0                                   # gone meanwhile


def test_prune_keeps_the_newest_per_feed(plug, monkeypatch):
    fid = follow(plug)
    put_item(fid, "starred-old", published=1, starred=1)
    monkeypatch.setattr(feeds, "MAX_ITEMS_PER_FEED", 1)
    plug.inner.prune()
    assert {r["guid"] for r in db.q("SELECT guid FROM plugin_feed_items")} == {"e2", "starred-old"}


class Stop(BaseException):
    """Ends the background loop: it catches Exception, never this."""


def test_the_background_loop(plug, monkeypatch, caplog):
    fid = follow(plug)
    db.run("UPDATE plugin_feeds SET next_at=0, checked_at=0 WHERE id=?", (fid,))
    put_item(fid, "gone", read=1)                                             # read, old, no longer listed
    real_q = db.q

    def broken(*a, **k):
        raise RuntimeError("database is locked")
    api = FakeApi(plug.api.settings)
    rounds = [lambda: setattr(api, "enabled", False),
              lambda: setattr(api, "enabled", True),
              lambda: monkeypatch.setattr(db, "q", broken)]

    class Wake:
        def wait(self, timeout):
            if not rounds:
                monkeypatch.setattr(db, "q", real_q)
                raise Stop
            rounds.pop(0)()

        def clear(self):
            pass
    monkeypatch.setattr(feeds.threading, "Event", Wake)
    started = []
    monkeypatch.setattr(feeds.threading, "Thread", lambda target, **kw: SimpleNamespace(start=lambda: started.append(target)))
    feeds.register(api)
    api.hooks["startup"]()
    with pytest.raises(Stop):
        started[0]()
    row = db.one("SELECT checked_at, next_at FROM plugin_feeds WHERE id=?", (fid,))
    assert row["checked_at"] > 0 and row["next_at"] > row["checked_at"]      # checked once, when on
    assert "gone" not in {r["guid"] for r in db.q("SELECT guid FROM plugin_feed_items")}
    assert "Feed refresh round failed" in caplog.text
