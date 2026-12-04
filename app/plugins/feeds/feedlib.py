"""Fetching and reading RSS/Atom feeds, safely.

- fetch(): HTTP(S) GET pinned to an address checked beforehand (no private networks unless
  allowed, at every redirect), a size cap, gzip, and conditional requests (ETag and
  Last-Modified), so an unchanged feed costs a 304.
- discover(): a site's address works too: its <link rel="alternate"> feed is used.
- parse(): RSS 0.9x/1.0/2.0 and Atom via feedparser, entries reduced to plain fields with
  sanitised HTML.
- OPML import and export.
"""
import calendar
import hashlib
import html
import http.client
import ipaddress
import re
import socket
import ssl
import time
import zlib
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

import feedparser

MAX_BYTES = 8 * 1024 * 1024
TIMEOUT = 20
REDIRECTS = 5
USER_AGENT = "Halcyon-Feeds/1.0 (+https://github.com/ebal/fukumail)"
FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/rdf+xml", "application/feed+json",
              "application/xml", "text/xml")


class FeedError(Exception):
    pass


def _blocked(ip):
    ip = ipaddress.ip_address(ip)
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified


class _Pinned(http.client.HTTPConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class _PinnedTLS(http.client.HTTPSConnection):
    def __init__(self, host, port, ip, timeout, context):
        super().__init__(host, port, timeout=timeout, context=context)
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def normalise_url(url):
    url = (url or "").strip()
    bad = FeedError("Enter a web address, e.g. https://example.com/feed")
    if not url or re.search(r"[\s<>\"'{}|\\^`]", url):
        raise bad
    scheme = re.match(r"^([a-z][a-z0-9+.-]*):(?!\d)", url, re.I)     # "host:8080" isn't a scheme
    if scheme and scheme.group(1).lower() not in ("http", "https", "feed"):
        raise bad
    if url.startswith("feed://"):
        url = "https://" + url[7:]
    elif url.startswith("feed:"):
        url = url[5:]
    if url and "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise bad
    return url


def _address(host, port, allow_private):
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise FeedError(f"Can't find {host}") from exc
    for info in infos:
        if not allow_private and _blocked(info[4][0]):
            raise FeedError(f"{host} is on a private network, which isn't allowed for feeds")
    return infos[0][4][0]


def fetch(url, etag=None, modified=None, allow_private=False, verify=True):
    """GET url. Returns {"status", "url" (after redirects), "etag", "modified", "type", "body"}.
    status 304 means unchanged (body b"")."""
    for _ in range(REDIRECTS + 1):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise FeedError(f"Unsupported address: {url}")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        ip = _address(parts.hostname, port, allow_private)
        if parts.scheme == "https":
            ctx = ssl.create_default_context()
            if not verify:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            conn = _PinnedTLS(parts.hostname, port, ip, TIMEOUT, ctx)
        else:
            conn = _Pinned(parts.hostname, port, ip, TIMEOUT)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate",
                   "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.9, text/html;q=0.5, */*;q=0.1"}
        if etag:
            headers["If-None-Match"] = etag
        if modified:
            headers["If-Modified-Since"] = modified
        try:
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            if resp.status in (301, 302, 303, 307, 308) and resp.getheader("Location"):
                url = urljoin(url, resp.getheader("Location"))
                conn.close()
                continue
            if resp.status == 304:
                conn.close()
                return {"status": 304, "url": url, "etag": etag, "modified": modified, "type": "", "body": b""}
            if resp.status >= 400:
                conn.close()
                raise FeedError(f"The site answered {resp.status} {resp.reason}")
            body = resp.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise FeedError("The feed is larger than 8 MB")
            enc = (resp.getheader("Content-Encoding") or "").lower()
            if enc in ("gzip", "x-gzip"):
                body = _inflate(body, 16 + zlib.MAX_WBITS)
            elif enc == "deflate":
                body = _inflate(body, zlib.MAX_WBITS if body[:1] == b"x" else -zlib.MAX_WBITS)
            return {"status": resp.status, "url": url, "etag": resp.getheader("ETag"),
                    "modified": resp.getheader("Last-Modified"), "type": (resp.getheader("Content-Type") or "").lower(),
                    "body": body}
        except (OSError, http.client.HTTPException) as exc:
            raise FeedError(f"Couldn't reach {parts.hostname}: {exc}") from exc
        finally:
            conn.close()
    raise FeedError("Too many redirects")


def _inflate(data, wbits):
    """Decompress, stopping at 4 × MAX_BYTES so a small compressed bomb can't fill memory."""
    d = zlib.decompressobj(wbits)
    try:
        out = d.decompress(data, MAX_BYTES * 4)
    except zlib.error as exc:
        raise FeedError(f"The feed's compression is broken ({exc})") from exc
    if d.unconsumed_tail:
        raise FeedError("The feed is too large")
    return out


class _LinkFinder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag != "link":
            return
        a = {k.lower(): (v or "") for k, v in attrs}
        if "alternate" in a.get("rel", "").lower().split() and a.get("type", "").lower() in FEED_TYPES and a.get("href"):
            self.links.append((a["type"].lower(), a["href"], a.get("title", "")))


def find_feed_links(page, base):
    """Feed addresses a web page announces, Atom and RSS first."""
    finder = _LinkFinder()
    try:
        finder.feed(page[:500_000])
    except Exception:
        return []
    order = {"application/atom+xml": 0, "application/rss+xml": 1}
    return [urljoin(base, href) for _, href, _ in sorted(finder.links, key=lambda x: order.get(x[0], 2))]


def looks_like_html(res):
    """A web page rather than a feed (some servers send feeds as text/html)."""
    head = res["body"][:2000].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if head.startswith((b"<?xml", b"<rss", b"<feed", b"<rdf")) or b"<rss" in head or b"<feed" in head:
        return False
    return "html" in res["type"] or head.startswith((b"<!doctype html", b"<html"))


def discover(url, allow_private=False, verify=True):
    """The feed at url, or the feed the page at url points to. Returns (fetch result, parsed)."""
    res = fetch(normalise_url(url), allow_private=allow_private, verify=verify)
    if looks_like_html(res):
        links = find_feed_links(res["body"].decode("utf-8", "replace"), res["url"])
        if not links:
            raise FeedError("That page doesn't link to a feed. Try the feed's own address (often /feed or /rss.xml)")
        res = fetch(links[0], allow_private=allow_private, verify=verify)
    parsed = parse(res)
    if not parsed["entries"] and not parsed["title"]:
        raise FeedError("That address isn't an RSS or Atom feed")
    return res, parsed


_TAG_RE = re.compile(r"<[^>]+>")


def text_of(fragment, limit=None):
    text = html.unescape(_TAG_RE.sub(" ", fragment or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] if limit else text


def _when(entry):
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        t = entry.get(key)
        if t:
            try:
                return calendar.timegm(t)
            except (TypeError, ValueError, OverflowError):
                pass
    return None


def parse(res):
    """Feed title, site link and entries [{guid, link, title, author, html, summary, published}]."""
    d = feedparser.parse(res["body"], response_headers={"content-type": res["type"] or "application/xml",
                                                        "content-location": res["url"]})
    if d.bozo and not d.entries and not d.feed.get("title"):
        raise FeedError("That address isn't an RSS or Atom feed")
    entries = []
    now = int(time.time())
    for e in d.entries:
        content = ""
        if e.get("content"):
            best = next((c for c in e.content if "html" in (c.get("type") or "")), e.content[0])
            content = best.get("value") or ""
        summary_html = e.get("summary") or ""
        body = content or summary_html
        if body and "<" not in body:                       # plain text: keep its paragraphs
            body = "".join(f"<p>{html.escape(p)}</p>" for p in body.split("\n\n") if p.strip())
        link = e.get("link") or ""
        title = text_of(e.get("title") or "") or text_of(summary_html, 80) or "(untitled)"
        guid = e.get("id") or link or hashlib.sha1(f"{title}|{e.get('published', '')}".encode()).hexdigest()
        enclosures = [{"url": x.get("href"), "type": x.get("type") or "", "length": x.get("length")}
                      for x in e.get("enclosures") or [] if x.get("href")]
        entries.append({
            "guid": guid[:500], "link": link[:2000], "title": title[:500], "author": text_of(e.get("author") or "")[:200],
            "html": body, "summary": text_of(summary_html or content, 300), "published": _when(e) or now,
            "enclosures": enclosures[:5],
        })
    feed = d.feed
    return {"title": text_of(feed.get("title") or "")[:200], "site": feed.get("link") or "",
            "entries": entries}


# --- OPML -------------------------------------------------------------------------

def opml_export(feeds, title="Halcyon feeds"):
    """feeds: [{url, title, site, folder}] → OPML 2.0 text, grouped by folder."""
    esc = lambda s: html.escape(s or "", quote=True)  # noqa: E731

    def outline(f):
        return (f'<outline type="rss" text="{esc(f["title"])}" title="{esc(f["title"])}" '
                f'xmlUrl="{esc(f["url"])}" htmlUrl="{esc(f.get("site"))}"/>')

    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<opml version="2.0">',
             f"<head><title>{esc(title)}</title></head>", "<body>"]
    folders = {}
    for f in feeds:
        folders.setdefault(f.get("folder") or "", []).append(f)
    for f in folders.pop("", []):
        lines.append("  " + outline(f))
    for name in sorted(folders, key=str.lower):
        lines.append(f'  <outline text="{esc(name)}" title="{esc(name)}">')
        lines += ["    " + outline(f) for f in folders[name]]
        lines.append("  </outline>")
    lines += ["</body>", "</opml>", ""]
    return "\n".join(lines)


def opml_import(text):
    """[{url, title, folder}] from OPML. Nested outlines become the folder name."""
    if re.search(r"<!(DOCTYPE|ENTITY)", text[:4000], re.I):
        raise FeedError("OPML files with DOCTYPE or ENTITY declarations aren't accepted")
    try:
        root = ElementTree.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    except ElementTree.ParseError as exc:
        raise FeedError(f"That isn't an OPML file ({exc})") from exc
    body = root.find("body")
    out = []

    def walk(node, folder):
        for o in node.findall("outline"):
            url = o.get("xmlUrl") or o.get("xmlurl")
            name = o.get("title") or o.get("text") or ""
            if url:
                out.append({"url": url.strip(), "title": name.strip(), "folder": folder})
            else:
                walk(o, (name or folder).strip())

    if body is not None:
        walk(body, "")
    return out
