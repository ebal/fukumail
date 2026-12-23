"""MIME parsing, HTML sanitising and HTML <-> text conversion."""
import html as htmllib
import re
from email import policy
from email.header import decode_header, make_header
from email.parser import BytesHeaderParser, BytesParser
from email.utils import getaddresses, parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

import nh3

# --- headers --------------------------------------------------------------------

_SURROGATES = re.compile("[\ud800-\udfff]")


def clean_text(text: str) -> str:
    """Text without lone surrogates. Some charsets (UTF-7) can produce them, and neither
    SQLite nor JSON can store one: a single message with one would stop its whole folder."""
    return _SURROGATES.sub("\ufffd", text)


def _clean_all(value):
    """clean_text for every text inside lists, tuples and dicts."""
    if isinstance(value, str):
        return clean_text(value)
    if isinstance(value, dict):
        return {k: _clean_all(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_clean_all(v) for v in value)
    return value


def decode_hdr(value) -> str:
    if value is None:
        return ""
    value = str(value)
    try:
        return clean_text(str(make_header(decode_header(value))))
    except Exception:
        return clean_text(value)


_Q_WORD = re.compile(r"=\?([^?\s]+)\?q\?([^?]*)\?=", re.I)
_SPECIALS = re.compile(r"[^A-Za-z0-9=_!*+/-]")


def _address_text(value) -> str:
    """An address header on one line, ready to split. Encoded names stay encoded until the
    addresses are apart: a comma or an address inside a name (=?utf-8?q?M=C3=BCller=2C_Hans?=)
    must not become an address of its own. Characters some programs leave bare inside an
    encoded name are encoded here, for the same reason."""
    text = str(value).replace("\r", "").replace("\n", "")

    def escape(m):
        data = _SPECIALS.sub(lambda c: "".join(f"={b:02X}" for b in c.group().encode("utf-8", "replace")), m.group(2))
        return f"=?{m.group(1)}?q?{data}?="
    return _Q_WORD.sub(escape, text)


def addresses(value):
    if not value:
        return []
    out = []
    for name, addr in getaddresses([_address_text(value)]):
        if addr:
            out.append({"name": decode_hdr(name).strip(), "email": clean_text(addr).strip()})
    return out


def first_address(value):
    found = addresses(value)
    if found:
        return found[0]
    name, addr = parseaddr(_address_text(value or ""))
    return {"name": decode_hdr(name), "email": clean_text(addr)}


def parse_date(value) -> int:
    if not value:
        return 0
    try:
        return int(parsedate_to_datetime(str(value)).timestamp())
    except Exception:
        return 0


def summary_from_headers(raw_headers: bytes) -> dict:
    """Summary fields for the message list, from just the header block."""
    msg = BytesHeaderParser(policy=policy.compat32).parsebytes(raw_headers)
    frm = first_address(msg.get("From"))
    # str(): a header with raw non-ASCII bytes comes back as a Header object, not text.
    ctype = str(msg.get("Content-Type") or "").lower()
    return {
        "msgid": clean_text(str(msg.get("Message-ID") or "")).strip(),
        "subject": decode_hdr(msg.get("Subject")).strip(),
        "from_name": frm["name"],
        "from_addr": frm["email"],
        "to": addresses(msg.get("To")) + addresses(msg.get("Cc")),
        "date": parse_date(msg.get("Date")),
        "has_attachments": "multipart/mixed" in ctype,
        "thread": clean_text(thread_key(msg.get("Message-ID"), msg.get("In-Reply-To"), msg.get("References"))),
    }


def unreadable_summary() -> dict:
    """Stands in for headers that can't be read, so the message is still listed (and can be
    deleted) and the rest of its folder keeps working."""
    return {"msgid": "", "subject": "(This message's headers can't be read)", "from_name": "", "from_addr": "",
            "to": [], "date": 0, "has_attachments": False, "thread": ""}


_MSGID = re.compile(r"<[^<>\s]+>")


def thread_key(msgid, in_reply_to=None, references=None):
    """The conversation a message belongs to: the first Message-ID in References (the
    thread root), else In-Reply-To, else its own id."""
    for value in (references, in_reply_to, msgid):
        found = _MSGID.findall(str(value or ""))
        if found:
            return found[0]
    return ""


# --- body -----------------------------------------------------------------------

def _content(part) -> str:
    try:
        return part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        charset = part.get_content_charset() or "utf-8"
        try:
            return payload.decode(charset, errors="replace")
        except LookupError:
            return payload.decode("utf-8", errors="replace")


def leaf_parts(msg):
    """Leaf MIME parts in a stable order. A forwarded message (message/rfc822)
    counts as one leaf, so it shows up as an attachment."""
    out = []

    def walk(part, top=False):
        ctype = part.get_content_type()
        if ctype == "message/rfc822" and not top:
            out.append(part)
        elif part.is_multipart():
            for sub in part.get_payload():
                walk(sub)
        else:
            out.append(part)

    walk(msg, top=True)
    return out


def part_bytes(part) -> bytes:
    if part.get_content_type() == "message/rfc822":
        inner = part.get_payload()
        if isinstance(inner, list) and inner:
            return inner[0].as_bytes()
    return part.get_payload(decode=True) or b""


TOO_DEEP = "This message's parts are nested too deeply to show here. Use Show original to read it."


MAX_DEPTH = 100     # parts inside parts; real mail stays under 10


class _MailPolicy(policy.EmailPolicy):
    """policy.default, but headers come as plain text, still encoded (see decode_hdr and
    addresses), as they do for the message list. Python's structured parser fails on some
    hostile headers and needs half a minute, holding every other thread, for a 40 KB one.
    Only short Content-* headers go through it, for the names of attachments."""

    def header_fetch_parse(self, name, value):
        if name.lower().startswith("content-") and len(value) <= 1000:
            try:
                return super().header_fetch_parse(name, value)
            except Exception:  # noqa: BLE001 - it raises many kinds of errors: plain text will do
                pass
        text = "".join(str(value).splitlines())
        return clean_text(text.encode("utf-8", "surrogateescape").decode("utf-8", "replace") if not text.isascii() else text)


_POLICY = _MailPolicy()


def _parse_full(raw: bytes):
    """The whole message, or None when its parts nest deeper than MAX_DEPTH. No real mail
    nests like that; a hostile one can, and Python's email parser and everything that walks
    a message recurse once per level. The parser gives up somewhere under a thousand levels,
    depending on how deep the caller already is, so the limit is ours and far below that:
    whatever gets a message from here can walk it safely."""
    try:
        msg = BytesParser(policy=_POLICY).parsebytes(raw)
    except RecursionError:
        return None
    return None if _depth(msg) > MAX_DEPTH else msg


def _depth(msg) -> int:
    """How deep the parts nest, counted without recursion (stops once past MAX_DEPTH)."""
    deepest, stack = 0, [(msg, 0)]
    while stack and deepest <= MAX_DEPTH:
        part, level = stack.pop()
        deepest = max(deepest, level)
        payload = part.get_payload() if part.is_multipart() else None
        if isinstance(payload, list):
            stack.extend((sub, level + 1) for sub in payload)
    return deepest


def parse_message(raw: bytes) -> dict:
    msg = _parse_full(raw)
    too_deep = msg is None
    if too_deep:            # the headers still parse: show who sent it and a notice
        msg = BytesParser(policy=_POLICY).parsebytes(raw, headersonly=True)
    text = TOO_DEEP if too_deep else None
    html = None
    attachments = []
    for idx, part in enumerate([] if too_deep else leaf_parts(msg)):
        ctype = part.get_content_type()
        disp = part.get_content_disposition()
        try:
            fname = part.get_filename()
        except Exception:
            fname = None
        if ctype == "text/plain" and disp != "attachment" and not fname and text is None:
            text = _content(part)
            continue
        if ctype == "text/html" and disp != "attachment" and not fname and html is None:
            html = _content(part)
            continue
        cid = (part.get("Content-ID") or "").strip().strip("<>")
        data = part_bytes(part)
        attachments.append({
            "part": idx,
            "filename": decode_hdr(fname) if fname else _default_name(ctype, idx),
            "content_type": ctype,
            "size": len(data),
            "cid": cid,
            "inline": bool(cid) and disp != "attachment",
        })

    text = clean_text(text) if text else text
    html = clean_text(html) if html else html
    if text:
        text = text.replace("\r\n", "\n")
    derived = False
    if text is None and html is not None:
        text = html_to_text(html)
        derived = True

    frm = first_address(msg.get("From"))
    dkim = []
    for sig in msg.get_all("DKIM-Signature") or []:
        tags = dict(re.findall(r"\b([a-z]+)=([^;\s]+)", str(sig)))
        if tags.get("d"):
            dkim.append({"d": tags.get("d", "").lower(), "s": tags.get("s", "")})

    return _clean_all({
        "msgid": (msg.get("Message-ID") or "").strip(),
        "subject": decode_hdr(msg.get("Subject")).strip(),
        "from": frm,
        "to": addresses(msg.get("To")),
        "cc": addresses(msg.get("Cc")),
        "bcc": addresses(msg.get("Bcc")),       # on drafts and your own sent mail
        "reply_to": addresses(msg.get("Reply-To")),
        "date": parse_date(msg.get("Date")),
        "in_reply_to": (msg.get("In-Reply-To") or "").strip(),
        "references": " ".join(str(msg.get("References") or "").split()),
        "list_unsubscribe": decode_hdr(msg.get("List-Unsubscribe")),
        "list_id": decode_hdr(msg.get("List-Id")),
        "auth_results": [str(v) for v in (msg.get_all("Authentication-Results") or [])],
        "received_spf": [str(v) for v in (msg.get_all("Received-SPF") or [])],
        "dkim_signatures": dkim,
        "text": text or "",
        "text_derived": derived,
        "html": html,
        "attachments": attachments,
        # every header, decoded, for plugins (not sent to the browser by default)
        "headers": [(k, decode_hdr(v)) for k, v in list(msg.items())[:300]],
    })


def _default_name(ctype, idx):
    ext = {"message/rfc822": "eml", "text/calendar": "ics", "image/png": "png", "image/jpeg": "jpg",
           "application/pdf": "pdf"}.get(ctype, "bin")
    return f"part-{idx}.{ext}"


def get_part(raw: bytes, index: int):
    msg = _parse_full(raw)
    parts = leaf_parts(msg) if msg is not None else []
    if index < 0 or index >= len(parts):
        return None
    part = parts[index]
    try:
        fname = part.get_filename()
    except Exception:
        fname = None
    ctype = part.get_content_type()
    return {
        "filename": decode_hdr(fname) if fname else _default_name(ctype, index),
        "content_type": ctype,
        "data": part_bytes(part),
    }


def snippet(text: str, length=180) -> str:
    lines = [ln for ln in (text or "").splitlines() if not ln.lstrip().startswith(">")]
    flat = re.sub(r"\s+", " ", " ".join(lines)).strip()
    return flat[:length]


# --- HTML sanitising ------------------------------------------------------------

_TAGS = set(nh3.ALLOWED_TAGS) | {
    "style", "font", "center", "table", "thead", "tbody", "tfoot", "tr", "td", "th", "caption",
    "col", "colgroup", "img", "span", "div", "u", "s", "strike", "hr", "br", "small", "big", "sup",
    "sub", "section", "header", "footer", "article", "main", "figure", "figcaption", "picture",
    "source", "blockquote", "pre", "code", "address",
}
_TAGS -= {"script", "iframe", "object", "embed", "form", "input", "button", "textarea", "select"}

_GENERIC = {"style", "class", "id", "align", "valign", "width", "height", "bgcolor", "color", "dir",
            "lang", "title", "border", "cellpadding", "cellspacing", "role", "face", "size"}
_ATTRS = {
    "*": _GENERIC,
    "a": {"href", "name"},
    "img": {"src", "alt", "srcset"},
    "td": {"colspan", "rowspan", "background", "nowrap"},
    "th": {"colspan", "rowspan", "background", "nowrap"},
    "table": {"background", "summary"},
    "col": {"span"},
    "colgroup": {"span"},
    "source": {"srcset", "media", "type"},
    "ol": {"start", "type"},
    "blockquote": {"cite", "type"},
}
_CLEAN_CONTENT = {"script", "noscript", "title", "head", "template", "svg", "math"}

# Patterns that run on mail must take time in proportion to its size: Python holds every
# other thread while a pattern runs, so a slow one stops FukuMail for everyone. Two runs of
# spaces side by side (\s*["']?\s*) are already too slow.
_REMOTE_RE = re.compile(
    r"""(?:\b(?:src|srcset|background)\s*=\s*(?:["']\s*)?(?:https?:)?//)|(?:url\(\s*(?:["']\s*)?(?:https?:)?//)""",
    re.I,
)


def has_remote_content(html: str) -> bool:
    return bool(html) and bool(_REMOTE_RE.search(html))


def sanitize_html(html: str, cid_url=None) -> str:
    clean = nh3.clean(
        html or "",
        tags=_TAGS,
        clean_content_tags=_CLEAN_CONTENT,
        attributes=_ATTRS,
        url_schemes={"http", "https", "mailto", "cid", "data", "tel"},
        link_rel="noopener noreferrer nofollow",
        strip_comments=True,
    )
    if cid_url:
        # Only inside tags (src, background, style="url(cid:...)"): the cleaned text has
        # every "<" escaped, so a tag match never reaches into text, and words like
        # "cid:abc" that someone wrote stay as they are.
        def in_tag(tag):
            return _CID.sub(lambda m: cid_url(htmllib.unescape(m.group(1))), tag.group(0))
        clean = _TAG.sub(in_tag, clean)
    return clean


_TAG = re.compile(r"<[^>]*>")
_CID = re.compile(r"""cid:([^"'\s)>]+)""")


# HTML people write in the composer (and quoted mail in it): structure and simple formatting
# only. No styles, classes, images or colours, so it reads well in any client and theme, and
# quoting a message in a reply can't restyle FukuMail or load anything.
_COMPOSE_TAGS = {"a", "b", "strong", "i", "em", "u", "s", "strike", "del", "br", "div", "p", "span",
                 "ul", "ol", "li", "blockquote", "pre", "code", "hr", "sub", "sup",
                 "h1", "h2", "h3", "h4", "h5", "h6",
                 "table", "thead", "tbody", "tfoot", "tr", "td", "th"}
_COMPOSE_ATTRS = {"a": {"href"}, "ol": {"start"}, "td": {"colspan", "rowspan"}, "th": {"colspan", "rowspan"}}
_QUOTE_STYLE = "margin:0 0 0 .8ex;border-left:2px solid #ccc;padding-left:1ex"


def sanitize_compose(html: str) -> str:
    """Composer HTML: the allowed tags above, links only to http, https and mailto."""
    return nh3.clean(
        html or "",
        tags=_COMPOSE_TAGS,
        clean_content_tags=_CLEAN_CONTENT | {"style"},
        attributes=_COMPOSE_ATTRS,
        url_schemes={"http", "https", "mailto"},
        link_rel=None,
        strip_comments=True,
    ).strip()


def outgoing_html(html: str) -> str:
    """The HTML part of a message being sent: cleaned, quotes marked the way mail clients
    show them (the only style in it), in a minimal document."""
    body = sanitize_compose(html).replace("<blockquote>", f'<blockquote style="{_QUOTE_STYLE}">')
    return f'<!DOCTYPE html>\n<html><head><meta charset="utf-8"></head><body>\n{body}\n</body></html>\n'


# The CSP sandbox for documents shown in the reader's frame (mail and feed bodies). The frame
# carries the same sandbox attribute; stating it in the CSP too keeps it when the address is
# opened on its own, outside the frame. Same origin stays, so the app and plugins can read the
# frame's document; without allow-scripts that gives the mail nothing to run.
FRAME_SANDBOX = "sandbox allow-same-origin allow-popups allow-popups-to-escape-sandbox"


EMAIL_FRAME = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<base target="_blank">
<style>
html,body{{margin:0;padding:0;background:#fff;}}
body{{padding:20px 24px;font:15px/1.6 ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
color:#2b2b33;word-wrap:break-word;overflow-wrap:anywhere;}}
img{{max-width:100%;height:auto;}}
table{{max-width:100%;}}
pre{{white-space:pre-wrap;}}
blockquote{{margin:0 0 0 .4em;padding-left:1em;border-left:3px solid #e4e0f2;color:#5c5a6b;}}
a{{color:#5b4bb7;}}
</style></head><body>{body}</body></html>"""


# --- HTML -> text ---------------------------------------------------------------

class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "section", "article", "header", "footer", "table", "tr", "ul", "ol",
             "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "pre", "hr", "center", "address"}
    SKIP = {"style", "script", "head", "title", "noscript", "template", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.skip = 0
        self.href = None
        self.link_text = []
        self.pre = 0
        self.quote = 0

    def _nl(self, n=1):
        joined = "".join(self.out[-3:])
        have = len(joined) - len(joined.rstrip("\n"))
        if self.out and have < n:
            self.out.append("\n" * (n - have))

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
            return
        a = dict(attrs)
        if tag == "br":
            self.out.append("\n")
        elif tag == "li":
            self._nl()
            self.out.append("• ")
        elif tag in ("td", "th"):
            self.out.append("  ")
        elif tag in self.BLOCK:
            self._nl(2 if tag in ("p", "h1", "h2", "h3", "table", "blockquote") else 1)
            if tag == "hr":
                self.out.append("—" * 20 + "\n")
        if tag == "pre":
            self.pre += 1
        if tag == "blockquote":
            self.quote += 1
        if tag == "a":
            self.href = a.get("href")
            self.link_text = []
        if tag == "img" and a.get("alt"):
            self.out.append(f"[{a['alt']}]")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if tag == "a" and self.href:
            label = "".join(self.link_text).strip()
            href = self.href
            if href.startswith(("http", "mailto:")) and href.replace("mailto:", "") != label:
                self.out.append(f" <{href}>")
            self.href = None
        if tag == "pre":
            self.pre = max(0, self.pre - 1)
        if tag == "blockquote":
            self.quote = max(0, self.quote - 1)
        if tag in self.BLOCK or tag == "li":
            self._nl(2 if tag in ("p", "h1", "h2", "h3", "table", "blockquote") else 1)

    def handle_data(self, data):
        if self.skip:
            return
        if not self.pre:
            data = re.sub(r"\s+", " ", data)
        if self.quote:
            data = data.replace("\n", "\n> ")
            if not self.out or self.out[-1].endswith("\n"):
                data = "> " + data.lstrip()
        if self.href is not None:
            self.link_text.append(data)
        self.out.append(data)


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:
        return re.sub(r"<[^<>]+>", " ", html or "")
    text = "".join(parser.out)
    text = "\n".join(line.strip(" \t") for line in text.split("\n"))     # not a pattern: see _REMOTE_RE
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _auth_parts(header):
    """[(text, [comments])] of the ";"-separated parts of an Authentication-Results header.
    Quoted text and comments are taken out of the text: they repeat what the sender wrote."""
    parts, text, notes, note, depth, quoted, i = [], [], [], [], 0, False, 0
    while i < len(header):
        ch = header[i]
        if ch == "\\" and (quoted or depth):
            i += 2
            continue
        if quoted:
            quoted = ch != '"'
        elif depth:
            depth += (ch == "(") - (ch == ")")
            if depth:
                note.append(ch)
            else:
                notes.append("".join(note))
                note = []
        elif ch == '"':
            quoted = True
            text.append(" ")
        elif ch == "(":
            depth = 1
            text.append(" ")
        elif ch == ";":
            parts.append(("".join(text), notes))
            text, notes = [], []
        else:
            text.append(ch)
        i += 1
    return [*parts, ("".join(text), notes)]


AUTH_RESULT = re.compile(r"\s*(spf|dkim|dmarc)\s*(?:/\s*\d+\s*)?=\s*([a-z]+)(?![a-z0-9_-])", re.I)


def read_auth_results(header):
    """{spf, dkim, dmarc, dmarc_policy} from one Authentication-Results header (RFC 8601).
    A result counts only where the server writes it, at the start of a part: addresses the
    sender chose are in there too, and may say "dkim=pass"."""
    found, policy = {}, None
    for text, notes in _auth_parts(str(header or "")):
        m = AUTH_RESULT.match(text)
        if not m:
            continue
        method, result = m.group(1).lower(), m.group(2).lower()
        found.setdefault(method, []).append((result, text.lower()))
        if method == "dmarc" and policy is None:
            p = re.search(r"\bp=(\w+)", " ".join(notes), re.I)
            policy = p.group(1).lower() if p else None
    out = {}
    for method, results in found.items():
        only = [r for r, _ in results]
        if method == "dkim":            # one per signature: one good one is enough
            out[method] = "pass" if "pass" in only else only[0]
        elif method == "spf":           # the envelope sender's, not the greeting's
            out[method] = next((r for r, text in results if "smtp.mailfrom" in text), only[0])
        else:                           # there is only one DMARC result: if two disagree, not a pass
            out[method] = next((r for r in only if r != "pass"), "pass")
    if policy:
        out["dmarc_policy"] = policy
    return out
