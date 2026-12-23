"""RSS and Atom feeds: subscribe, read, star, and keep up to date in the background.

Feeds and their items live in this plugin's own tables, per person. A background thread
fetches every feed when it's due (conditional requests, so unchanged feeds cost a 304),
backs off from feeds that keep failing, and prunes old read items. Item HTML is
sanitised when stored and shown in the same sandboxed frame as mail.

Fetching and parsing are in feedlib.py.
"""
import html
import importlib.util
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi import Body, Depends, HTTPException, Response

from fukumail import db
from fukumail.mail import parse as mailparse
from fukumail.security import current_user

_spec = importlib.util.spec_from_file_location("fukumail_feeds_lib", os.path.join(os.path.dirname(__file__), "feedlib.py"))
feedlib = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(feedlib)
FeedError = feedlib.FeedError

log = logging.getLogger("fukumail.plugin.feeds")
pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="feeds")
MAX_ITEMS_PER_FEED = 1000
MAX_FEEDS = 500

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_feeds (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    site TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',      -- the feed's own title
    name TEXT NOT NULL DEFAULT '',       -- the person's name for it ('' = title)
    folder TEXT NOT NULL DEFAULT '',
    etag TEXT,
    modified TEXT,
    checked_at INTEGER NOT NULL DEFAULT 0,  -- last check (a 304 counts)
    parsed_at INTEGER NOT NULL DEFAULT 0,   -- last time the feed was downloaded and read
    next_at INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    failures INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER,
    UNIQUE(user_id, url)
);
CREATE TABLE IF NOT EXISTS plugin_feed_items (
    id INTEGER PRIMARY KEY,
    feed_id INTEGER NOT NULL REFERENCES plugin_feeds(id) ON DELETE CASCADE,
    guid TEXT NOT NULL,
    link TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',    -- sanitised HTML
    enclosures TEXT NOT NULL DEFAULT '[]',
    published INTEGER NOT NULL,
    seen_at INTEGER NOT NULL,            -- last fetch that still listed it
    read INTEGER NOT NULL DEFAULT 0,
    starred INTEGER NOT NULL DEFAULT 0,
    UNIQUE(feed_id, guid)
);
CREATE INDEX IF NOT EXISTS plugin_feed_items_feed ON plugin_feed_items(feed_id, published DESC);
CREATE INDEX IF NOT EXISTS plugin_feed_items_read ON plugin_feed_items(feed_id, read);
CREATE INDEX IF NOT EXISTS plugin_feeds_due ON plugin_feeds(next_at);
"""

ITEM_COLS = "i.id, i.feed_id, i.link, i.title, i.author, i.summary, i.published, i.read, i.starred, i.enclosures"


def register(api):
    db.conn().executescript(SCHEMA)
    busy, busy_lock = set(), threading.Lock()
    wake = threading.Event()

    def setting(key, default):
        return api.settings.get(key, default)

    def interval():
        return max(5, int(setting("refresh_minutes", 30) or 30)) * 60

    def opts():
        return {"allow_private": bool(setting("allow_private", False)), "verify": bool(setting("tls_verify", True))}

    # --- storing ------------------------------------------------------------------

    def ingest(feed_id, parsed, now):
        rows = []
        for e in parsed["entries"]:
            content = mailparse.sanitize_html(e["html"]) if e["html"] else ""
            rows.append((feed_id, e["guid"], e["link"], e["title"], e["author"], e["summary"], content,
                         json.dumps(e["enclosures"]), e["published"], now))
        before = db.one("SELECT COUNT(*) AS n FROM plugin_feed_items WHERE feed_id=?", (feed_id,))["n"]
        db.many("""INSERT INTO plugin_feed_items(feed_id, guid, link, title, author, summary, content, enclosures, published, seen_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(feed_id, guid) DO UPDATE SET link=excluded.link, title=excluded.title,
                       author=excluded.author, summary=excluded.summary, content=excluded.content,
                       enclosures=excluded.enclosures, seen_at=excluded.seen_at""", rows)
        after = db.one("SELECT COUNT(*) AS n FROM plugin_feed_items WHERE feed_id=?", (feed_id,))["n"]
        return after - before

    def refresh_one(feed_id):
        """Fetch one feed now. Returns the number of new items (or raises FeedError)."""
        with busy_lock:
            if feed_id in busy:
                return 0
            busy.add(feed_id)
        try:
            row = db.one("SELECT * FROM plugin_feeds WHERE id=?", (feed_id,))
            if not row:
                return 0
            now = int(time.time())
            try:
                res = feedlib.fetch(row["url"], row["etag"], row["modified"], **opts())
                added = 0
                if res["status"] != 304:
                    parsed = feedlib.parse(res)
                    added = ingest(feed_id, parsed, now)
                    db.run("UPDATE plugin_feeds SET title=?, site=?, etag=?, modified=?, parsed_at=? WHERE id=?",
                           (parsed["title"] or row["title"], parsed["site"] or row["site"], res["etag"], res["modified"], now, feed_id))
                db.run("UPDATE plugin_feeds SET checked_at=?, next_at=?, error='', failures=0 WHERE id=?",
                       (now, now + interval(), feed_id))
                return added
            except FeedError as exc:
                failures = row["failures"] + 1
                # back off from a feed that keeps failing: 1, 2, 4 … up to 24 times the interval
                db.run("UPDATE plugin_feeds SET checked_at=?, next_at=?, error=?, failures=? WHERE id=?",
                       (now, now + interval() * min(2 ** (failures - 1), 24), str(exc)[:300], failures, feed_id))
                log.info("Feed %s failed (%d in a row): %s", row["url"], failures, exc)
                raise
        finally:
            with busy_lock:
                busy.discard(feed_id)

    def refresh_quietly(feed_id):
        try:
            return refresh_one(feed_id)
        except FeedError:
            return 0
        except Exception:
            log.exception("Refreshing feed %s failed", feed_id)
            return 0

    def prune():
        """Old read items the feed no longer lists go; starred ones stay. Each feed keeps at most
        MAX_ITEMS_PER_FEED items."""
        cutoff = int(time.time()) - max(1, int(setting("keep_days", 60) or 60)) * 86400
        db.run("""DELETE FROM plugin_feed_items WHERE read=1 AND starred=0 AND published < ?
                  AND seen_at < (SELECT parsed_at FROM plugin_feeds f WHERE f.id=feed_id)""", (cutoff,))
        for r in db.q("SELECT feed_id FROM plugin_feed_items GROUP BY feed_id HAVING COUNT(*) > ?", (MAX_ITEMS_PER_FEED,)):
            db.run("""DELETE FROM plugin_feed_items WHERE feed_id=? AND starred=0 AND id NOT IN (
                        SELECT id FROM plugin_feed_items WHERE feed_id=? ORDER BY published DESC LIMIT ?)""",
                   (r["feed_id"], r["feed_id"], MAX_ITEMS_PER_FEED))

    def loop():
        last_prune = 0
        while True:
            wake.wait(60)
            wake.clear()
            if not api.enabled:
                continue
            try:
                due = [r["id"] for r in db.q("SELECT id FROM plugin_feeds WHERE next_at <= ? ORDER BY next_at LIMIT 300",
                                             (int(time.time()),))]
                if due:
                    list(pool.map(refresh_quietly, due))
                if time.time() - last_prune > 3600:
                    prune()
                    last_prune = time.time()
            except Exception:
                log.exception("Feed refresh round failed")

    @api.hook("startup")
    def start():
        threading.Thread(target=loop, name="feeds", daemon=True).start()

    # --- reading ------------------------------------------------------------------

    def own_feed(user, feed_id):
        row = db.one("SELECT * FROM plugin_feeds WHERE id=? AND user_id=?", (feed_id, user.id))
        if not row:
            raise HTTPException(404, "Feed not found")
        return row

    def feed_list(user):
        rows = db.q("""SELECT f.*, COUNT(i.id) AS total, COALESCE(SUM(i.read=0), 0) AS unread,
                              COALESCE(SUM(i.starred), 0) AS starred
                       FROM plugin_feeds f LEFT JOIN plugin_feed_items i ON i.feed_id=f.id
                       WHERE f.user_id=? GROUP BY f.id""", (user.id,))
        feeds = [{"id": r["id"], "url": r["url"], "site": r["site"], "title": r["name"] or r["title"] or r["url"],
                  "own_title": r["title"], "name": r["name"], "folder": r["folder"], "total": r["total"],
                  "unread": r["unread"], "starred": r["starred"], "error": r["error"], "failures": r["failures"],
                  "checked_at": r["checked_at"]} for r in rows]
        feeds.sort(key=lambda f: (f["folder"].lower(), f["title"].lower()))
        return {"feeds": feeds, "unread": sum(f["unread"] for f in feeds), "starred": sum(f["starred"] for f in feeds),
                "folders": sorted({f["folder"] for f in feeds if f["folder"]}, key=str.lower),
                "refresh_minutes": interval() // 60}

    def number(value, name):
        try:
            n = int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise HTTPException(400, f"{name} should be a number") from exc
        if not 0 <= n < 2**63:
            raise HTTPException(400, f"{name} should be a number")
        return n

    def scope(user, feed=None, folder=None, view="unread", q=""):
        where, params = ["f.user_id=?"], [user.id]
        if feed:
            where.append("f.id=?")
            params.append(number(feed, "feed"))
        elif folder is not None and folder != "":
            where.append("f.folder=?")
            params.append(folder)
        if view == "unread":
            where.append("i.read=0")
        elif view == "starred":
            where.append("i.starred=1")
        for word in (q or "").split()[:6]:
            where.append("(i.title LIKE ? OR i.summary LIKE ? OR i.author LIKE ?)")
            params += [f"%{word}%"] * 3
        return " AND ".join(where), params

    def item_out(r, feeds_by_id=None):
        out = {k: r[k] for k in ("id", "feed_id", "link", "title", "author", "summary", "published")}
        out["read"], out["starred"] = bool(r["read"]), bool(r["starred"])
        out["enclosures"] = json.loads(r["enclosures"] or "[]")
        if feeds_by_id is not None:
            out["feed"] = feeds_by_id.get(r["feed_id"], "")
        return out

    def list_items(user, feed=None, folder=None, view="unread", q="", offset=0, limit=50):
        where, params = scope(user, feed, folder, view, q)
        total = db.one(f"SELECT COUNT(*) AS n FROM plugin_feed_items i JOIN plugin_feeds f ON f.id=i.feed_id WHERE {where}",
                       params)["n"]
        rows = db.q(f"""SELECT {ITEM_COLS} FROM plugin_feed_items i JOIN plugin_feeds f ON f.id=i.feed_id
                        WHERE {where} ORDER BY i.published DESC, i.id DESC LIMIT ? OFFSET ?""",
                    (*params, max(1, min(int(limit), 200)), max(0, int(offset))))
        names = {r["id"]: (r["name"] or r["title"] or r["url"]) for r in db.q("SELECT id, name, title, url FROM plugin_feeds WHERE user_id=?", (user.id,))}
        return {"total": total, "items": [item_out(r, names) for r in rows]}

    def own_item(user, item_id):
        row = db.one(f"""SELECT {ITEM_COLS}, i.content, f.name, f.title AS feed_title, f.url AS feed_url, f.site
                         FROM plugin_feed_items i JOIN plugin_feeds f ON f.id=i.feed_id WHERE i.id=? AND f.user_id=?""",
                     (item_id, user.id))
        if not row:
            raise HTTPException(404, "Item not found")
        return row

    def set_read(user, ids, read=True):
        if not isinstance(ids, list):
            raise HTTPException(400, "ids is a list of item numbers")
        ids = [number(i, "ids") for i in ids[:1000]]
        if not ids:
            return 0
        marks = ",".join("?" * len(ids))
        cur = db.run(f"""UPDATE plugin_feed_items SET read=? WHERE id IN ({marks})
                         AND feed_id IN (SELECT id FROM plugin_feeds WHERE user_id=?)""", (int(bool(read)), *ids, user.id))
        return cur.rowcount

    def subscribe(user, url, folder=""):
        if db.one("SELECT COUNT(*) AS n FROM plugin_feeds WHERE user_id=?", (user.id,))["n"] >= MAX_FEEDS:
            raise HTTPException(400, f"You can follow up to {MAX_FEEDS} feeds")
        try:
            url = feedlib.normalise_url(url)
            res, parsed = feedlib.discover(url, **opts())
        except FeedError as exc:
            raise HTTPException(400, str(exc)) from exc
        final = res["url"]
        found = db.one("SELECT id FROM plugin_feeds WHERE user_id=? AND url IN (?, ?)", (user.id, final, url))
        if found:
            raise HTTPException(409, "You already follow this feed")
        now = int(time.time())
        cur = db.run("""INSERT INTO plugin_feeds(user_id, url, site, title, folder, etag, modified, checked_at, parsed_at, next_at, created_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                     (user.id, final, parsed["site"], parsed["title"], (folder or "").strip()[:80], res["etag"], res["modified"],
                      now, now, now + interval(), now))
        feed_id = cur.lastrowid
        ingest(feed_id, parsed, now)
        return feed_id

    # --- routes -------------------------------------------------------------------

    @api.router.get("/feeds")
    def get_feeds(user=Depends(current_user)):
        return feed_list(user)

    @api.router.post("/feeds")
    def add_feed(body: dict = Body(...), user=Depends(current_user)):
        """{url, folder?}: a feed address, or a web page that links to its feed."""
        feed_id = subscribe(user, body.get("url") or "", body.get("folder") or "")
        return {**feed_list(user), "id": feed_id}

    @api.router.put("/feeds/{feed_id}")
    def edit_feed(feed_id: int, body: dict = Body(...), user=Depends(current_user)):
        """{name?, folder?}: rename it ('' = the feed's own title) or move it to a folder."""
        row = own_feed(user, feed_id)
        name = (body.get("name", row["name"]) or "").strip()[:200]
        if name == row["title"]:
            name = ""
        folder = (body.get("folder", row["folder"]) or "").strip()[:80]
        db.run("UPDATE plugin_feeds SET name=?, folder=? WHERE id=?", (name, folder, feed_id))
        return feed_list(user)

    @api.router.delete("/feeds/{feed_id}")
    def delete_feed(feed_id: int, user=Depends(current_user)):
        own_feed(user, feed_id)
        db.run("DELETE FROM plugin_feed_items WHERE feed_id=?", (feed_id,))
        db.run("DELETE FROM plugin_feeds WHERE id=?", (feed_id,))
        return feed_list(user)

    @api.router.post("/refresh")
    def refresh(body: dict = Body(default={}), user=Depends(current_user)):
        """{feed?}: fetch one feed, or all of yours, now."""
        if body.get("feed"):
            feed_id = number(body["feed"], "feed")
            own_feed(user, feed_id)
            try:
                added = refresh_one(feed_id)
            except FeedError as exc:
                raise HTTPException(502, str(exc)) from exc
        else:
            ids = [r["id"] for r in db.q("SELECT id FROM plugin_feeds WHERE user_id=?", (user.id,))]
            added = sum(pool.map(refresh_quietly, ids))
        return {**feed_list(user), "added": added}

    @api.router.get("/items")
    def get_items(feed: int = 0, folder: str = "", view: str = "unread", q: str = "", offset: int = 0, limit: int = 50,
                  user=Depends(current_user)):
        """view: unread | all | starred. feed or folder narrows it; q matches title, summary or author."""
        return list_items(user, feed or None, folder or None, view, q, offset, limit)

    @api.router.get("/item/{item_id}")
    def get_item(item_id: int, user=Depends(current_user)):
        r = own_item(user, item_id)
        return {**item_out(r), "feed": r["name"] or r["feed_title"] or r["feed_url"], "site": r["site"],
                "has_content": bool(r["content"])}

    @api.router.get("/item/{item_id}/body")
    def item_body(item_id: int, user=Depends(current_user)):
        """The item's sanitised HTML, for a sandboxed frame. Images load unless the
        administrator turned that off; scripts never run."""
        r = own_item(user, item_id)
        body = r["content"] or f"<p>{html.escape(r['summary'])}</p>"
        for enc in json.loads(r["enclosures"] or "[]"):
            url = html.escape(enc.get("url") or "")
            if not url.startswith(("https://", "http://")):
                continue
            kind = (enc.get("type") or "").split("/")[0]
            if kind in ("audio", "video"):
                body += f'<p><{kind} controls preload="none" src="{url}" style="width:100%"></{kind}></p>'
            else:
                body += f'<p><a href="{url}">Attachment ({html.escape(str(enc.get("type") or "file"))})</a></p>'
        remote = "https: http:" if setting("images", True) else ""
        csp = (f"default-src 'none'; img-src 'self' data: {remote}; style-src 'unsafe-inline'; "
               f"media-src {remote or chr(39) + 'none' + chr(39)}; base-uri 'none'; form-action 'none'; frame-ancestors 'self'; "
               f"{mailparse.FRAME_SANDBOX}")
        return Response(mailparse.EMAIL_FRAME.format(body=body), media_type="text/html",
                        headers={"Content-Security-Policy": csp, "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "no-referrer", "Cache-Control": "private, max-age=300"})

    @api.router.post("/items/read")
    def mark_read(body: dict = Body(...), user=Depends(current_user)):
        """{ids, read?}: mark items read (or unread with read: false)."""
        return {"changed": set_read(user, body.get("ids") or [], body.get("read", True))}

    @api.router.post("/items/read-all")
    def mark_all_read(body: dict = Body(default={}), user=Depends(current_user)):
        """{feed?, folder?}: mark everything unread there (or everywhere) as read."""
        where, params = scope(user, body.get("feed"), body.get("folder"), "unread")
        cur = db.run(f"""UPDATE plugin_feed_items SET read=1 WHERE id IN (
                           SELECT i.id FROM plugin_feed_items i JOIN plugin_feeds f ON f.id=i.feed_id WHERE {where})""", params)
        return {"changed": cur.rowcount, **feed_list(user)}

    @api.router.post("/items/star")
    def star(body: dict = Body(...), user=Depends(current_user)):
        """{id, starred}: starred items are kept however old they get."""
        item_id = number(body.get("id"), "id")
        own_item(user, item_id)
        db.run("UPDATE plugin_feed_items SET starred=? WHERE id=?", (int(bool(body.get("starred", True))), item_id))
        return {"ok": True}

    @api.router.get("/opml")
    def export_opml(user=Depends(current_user)):
        feeds = [{"url": f["url"], "title": f["title"], "site": f["site"], "folder": f["folder"]} for f in feed_list(user)["feeds"]]
        return Response(feedlib.opml_export(feeds), media_type="text/x-opml",
                        headers={"Content-Disposition": 'attachment; filename="fukumail-feeds.opml"'})

    @api.router.post("/opml")
    def import_opml(body: dict = Body(...), user=Depends(current_user)):
        """{text}: an OPML file's contents. Feeds are added at once and fetched in the
        background within a minute."""
        text = body.get("text") or ""
        if not isinstance(text, str):
            raise HTTPException(400, "text is the contents of an OPML file")
        if len(text) > 2_000_000:
            raise HTTPException(400, "That file is too large")
        try:
            entries = feedlib.opml_import(text)
        except FeedError as exc:
            raise HTTPException(400, str(exc)) from exc
        have = {r["url"] for r in db.q("SELECT url FROM plugin_feeds WHERE user_id=?", (user.id,))}
        count = db.one("SELECT COUNT(*) AS n FROM plugin_feeds WHERE user_id=?", (user.id,))["n"]
        added = skipped = 0
        now = int(time.time())
        for e in entries:
            try:
                url = feedlib.normalise_url(e["url"])
            except FeedError:
                skipped += 1
                continue
            if url in have or count + added >= MAX_FEEDS:
                skipped += 1
                continue
            db.run("""INSERT OR IGNORE INTO plugin_feeds(user_id, url, title, folder, next_at, created_at)
                      VALUES(?,?,?,?,0,?)""", (user.id, url, e["title"][:200], e["folder"][:80], now))
            have.add(url)
            added += 1
        wake.set()
        return {**feed_list(user), "added": added, "skipped": skipped}

    # --- MCP --------------------------------------------------------------------------

    @api.mcp_tool("list_feeds", "List the RSS/Atom feeds you follow, with unread counts and folders.",
                  {"type": "object", "properties": {}}, access="read")
    def t_list_feeds(user, args):
        data = feed_list(user)
        return {"unread": data["unread"], "feeds": [{k: f[k] for k in ("id", "title", "url", "folder", "unread", "error")}
                                                    for f in data["feeds"]]}

    @api.mcp_tool("list_feed_items", "List feed items, newest first: unread by default, or all / starred, "
                                     "optionally for one feed or folder, or matching words.",
                  {"type": "object", "properties": {
                      "feed": {"type": "integer", "description": "Feed id from list_feeds"},
                      "folder": {"type": "string"},
                      "view": {"type": "string", "enum": ["unread", "all", "starred"]},
                      "q": {"type": "string", "description": "Words to look for in titles and summaries"},
                      "limit": {"type": "integer", "minimum": 1, "maximum": 100}}}, access="read")
    def t_list_items(user, args):
        return list_items(user, args.get("feed"), args.get("folder"), args.get("view") or "unread", args.get("q") or "",
                          0, args.get("limit") or 20)

    @api.mcp_tool("subscribe_feed", "Follow an RSS/Atom feed. The address may be the feed itself or a web page that links to it.",
                  {"type": "object", "properties": {"url": {"type": "string"}, "folder": {"type": "string"}},
                   "required": ["url"]})
    def t_subscribe(user, args):
        feed_id = subscribe(user, args.get("url") or "", args.get("folder") or "")
        return next(f for f in feed_list(user)["feeds"] if f["id"] == feed_id)

    @api.mcp_tool("mark_feed_items_read", "Mark feed items read (or unread with read: false).",
                  {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": "integer"}},
                                                    "read": {"type": "boolean"}}, "required": ["ids"]})
    def t_mark(user, args):
        return {"changed": set_read(user, args.get("ids") or [], args.get("read", True))}

    # Not used by the plugin loader; lets tests reach the background pieces.
    from types import SimpleNamespace
    return SimpleNamespace(prune=prune, refresh_one=refresh_one, loop=loop)
