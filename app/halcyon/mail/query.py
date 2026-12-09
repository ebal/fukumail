"""The search language shared by the UI, the REST API and the MCP tools.

Gmail-style expressions:

    from:alice  to:bob  cc:carol  subject:invoice  body:"exact words"  free words
    is:unread  is:read  is:flagged  is:unflagged  is:answered  is:unanswered
    has:attachment  tag:work (label:work)  in:archive (only when searching all folders)
    before:2026-01-31  after:2025-12-01  on:2026-02-14
    older_than:30d  newer_than:2w        (d, w, m, y)
    larger:1M  smaller:200K

    a b          both          a OR b / a | b     either
    -a / NOT a   not           ( … )              grouping

parse() turns a query into a small tree. Three compilers read it:
  imap_criteria()   IMAP SEARCH keys for the mail server
  sql_where()       SQL over the local header cache (POP3, "all folders", and to catch
                    matches a server misses)
  local_only()      terms the server can't evaluate (tags, folders)
"""
import datetime as dt
import re
import time
from dataclasses import dataclass, field

from ..errors import BadInput

# A search is typed by a person or written by an agent: these are far past either, and
# keep a hostile query from exhausting Python's recursion limit or SQLite's variables.
MAX_QUERY_CHARS = 2000
MAX_TERMS = 200
MAX_DEPTH = 30

KEYS = {"from", "to", "cc", "bcc", "subject", "body", "text", "is", "has", "before", "after", "on",
        "older_than", "newer_than", "larger", "smaller", "tag", "label", "in"}
SERVER_KEYS = {"from", "to", "cc", "bcc", "subject", "body", "text", "word", "is", "has", "before",
               "after", "on", "older_than", "newer_than", "larger", "smaller"}
IS_FLAGS = {"unread": "UNSEEN", "unseen": "UNSEEN", "read": "SEEN", "seen": "SEEN",
            "flagged": "FLAGGED", "starred": "FLAGGED", "unflagged": "UNFLAGGED", "unstarred": "UNFLAGGED",
            "answered": "ANSWERED", "replied": "ANSWERED", "unanswered": "UNANSWERED"}


@dataclass
class Term:
    key: str            # one of KEYS, or "word"
    value: object


@dataclass
class Node:
    op: str             # "and" | "or" | "not"
    children: list = field(default_factory=list)


# --- parsing --------------------------------------------------------------------

_TOKEN = re.compile(r'\s*(?:(\()|(\))|(-?[\w.]+:"[^"]*")|(-?"[^"]*")|(\|)|([^\s()|]+))')


def _tokens(query):
    pos, out = 0, []
    query = query or ""
    while pos < len(query):
        m = _TOKEN.match(query, pos)
        if not m or m.end() == pos:
            break
        pos = m.end()
        lp, rp, kq, phrase, bar, word = m.groups()
        if lp:
            out.append("(")
        elif rp:
            out.append(")")
        elif bar:
            out.append("OR")
        else:
            out.append(kq or phrase or word)
    return out


def parse(query: str):
    """Parse a query into a tree (None when empty). Anything odd is a word; only a query
    past the size limits raises BadInput."""
    if len(query or "") > MAX_QUERY_CHARS:
        raise BadInput(f"That search is too long (at most {MAX_QUERY_CHARS} characters)")
    toks = _tokens(query)
    if sum(t not in ("(", ")", "OR", "AND", "NOT", "-") for t in toks) > MAX_TERMS:
        raise BadInput(f"That search has too many terms (at most {MAX_TERMS})")
    pos = 0
    depth = 0

    def peek():
        return toks[pos] if pos < len(toks) else None

    def take():
        nonlocal pos
        pos += 1
        return toks[pos - 1]

    def parse_or():
        items = [parse_and()]
        while peek() == "OR":
            take()
            items.append(parse_and())
        items = [i for i in items if i is not None]
        if not items:
            return None
        return items[0] if len(items) == 1 else Node("or", items)

    def parse_and():
        items = []
        while peek() not in (None, ")", "OR"):
            n = parse_unary()
            if n is not None:
                items.append(n)
        if not items:
            return None
        return items[0] if len(items) == 1 else Node("and", items)

    def deeper():
        nonlocal depth
        depth += 1
        if depth > MAX_DEPTH:
            raise BadInput(f"That search is nested too deeply (at most {MAX_DEPTH} levels)")

    def parse_unary():
        nonlocal depth
        tok = peek()
        if tok in (None, ")", "OR"):
            return None
        if tok in ("NOT", "-"):
            take()
            deeper()
            inner = parse_unary()
            depth -= 1
            return Node("not", [inner]) if inner is not None else None
        if tok == "(":
            take()
            deeper()
            inner = parse_or()
            depth -= 1
            if peek() == ")":
                take()
            return inner
        tok = take()
        if tok == "AND":
            return None
        neg = tok.startswith("-") and len(tok) > 1
        if neg:
            tok = tok[1:]
        t = _term(tok)
        if t is None:
            return None
        return Node("not", [t]) if neg else t

    tree = parse_or()
    while pos < len(toks):          # stray ")": keep going
        take()
        more = parse_or()
        if more is not None:
            tree = more if tree is None else Node("and", [tree, more])
    return tree


def _term(tok):
    key, sep, val = tok.partition(":")
    lk = key.lower()
    if sep and lk in KEYS:
        val = val.strip('"')
        if not val:
            return None
        if lk == "label":
            lk = "tag"
        if lk == "text":
            lk = "word"
        if lk in ("is", "has"):
            return Term(lk, val.lower())
        if lk in ("before", "after", "on"):
            d = _date(val)
            return Term(lk, d) if d else Term("word", val)
        if lk in ("older_than", "newer_than"):
            d = _relative(val)
            return Term(lk, d) if d else Term("word", val)
        if lk in ("larger", "smaller"):
            n = _size(val)
            return Term(lk, n) if n is not None else Term("word", val)
        return Term(lk, val)
    return Term("word", tok.strip('"'))


def _date(val):
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m", "%Y"):
        try:
            return dt.datetime.strptime(val, fmt).date()
        except ValueError:
            pass
    return None


def _relative(val):
    m = re.fullmatch(r"(\d+)([dwmy])", val.lower())
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    days = n * {"d": 1, "w": 7, "m": 30, "y": 365}[unit]
    return dt.date.today() - dt.timedelta(days=days)


def _size(val):
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([kmg]?)b?", val.lower())
    if not m:
        return None
    return int(float(m.group(1)) * {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}[m.group(2)])


# --- inspection -----------------------------------------------------------------

def terms(tree):
    if tree is None:
        return []
    if isinstance(tree, Term):
        return [tree]
    return [t for c in tree.children for t in terms(c)]


def is_empty(tree):
    return tree is None


def server_ok(tree):
    """True when the mail server can evaluate the whole expression."""
    return all(t.key in SERVER_KEYS for t in terms(tree))


def split_and(tree):
    """For an AND at the top: (part the server can do, list of local-only parts)."""
    if tree is None:
        return None, []
    parts = tree.children if isinstance(tree, Node) and tree.op == "and" else [tree]
    server = [p for p in parts if server_ok(p)]
    local = [p for p in parts if not server_ok(p)]
    if not server:
        return None, local
    return (server[0] if len(server) == 1 else Node("and", server)), local


def positive_words(tree):
    """Free words that aren't negated (for highlighting and full-text ranking)."""
    out = []

    def walk(n, neg):
        if isinstance(n, Term):
            if n.key in ("word", "body") and not neg:
                out.append(n.value)
        elif n is not None:
            for c in n.children:
                walk(c, neg ^ (n.op == "not"))
    walk(tree, False)
    return out


# --- IMAP -----------------------------------------------------------------------

def _q(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _imap_date(d):
    return d.strftime("%d-%b-%Y")


def _imap_term(t):
    k, v = t.key, t.value
    if k == "word":
        return ["TEXT", _q(v)]
    if k in ("from", "to", "cc", "bcc", "subject", "body"):
        return [k.upper(), _q(v)]
    if k == "is":
        flag = IS_FLAGS.get(v)
        return [flag] if flag else ["ALL"]
    if k == "has":
        if v.startswith("attach"):
            return ["HEADER", "Content-Type", _q("multipart/mixed")]
        return ["ALL"]
    if k == "before":
        return ["BEFORE", _imap_date(v)]
    if k in ("after", "newer_than"):
        return ["SINCE", _imap_date(v)]
    if k == "older_than":
        return ["BEFORE", _imap_date(v)]
    if k == "on":
        return ["ON", _imap_date(v)]
    if k == "larger":
        return ["LARGER", str(v)]
    if k == "smaller":
        return ["SMALLER", str(v)]
    return ["ALL"]


def _imap(n):
    if isinstance(n, Term):
        return _imap_term(n)
    if n.op == "not":
        return ["NOT"] + _group(_imap(n.children[0]))
    if n.op == "and":
        out = []
        for c in n.children:
            out += _imap(c)
        return out
    # IMAP OR takes exactly two keys: OR a (OR b c)
    parts = [_group(_imap(c)) for c in n.children]
    out = parts[-1]
    for p in reversed(parts[:-1]):
        out = ["OR"] + p + out
    return out


def _group(keys):
    """OR and NOT take one search key; a parenthesised list counts as one."""
    return keys if len(keys) == 1 else ["(" + " ".join(keys) + ")"]


def imap_criteria(tree):
    """IMAP SEARCH arguments for the parts the server understands."""
    if tree is None:
        return ["ALL"]
    return _imap(tree) or ["ALL"]


# --- SQL over the header cache --------------------------------------------------

_DAY = 86400


def _ts(d):
    return int(time.mktime(d.timetuple()))


def sql_where(tree, alias="m", user_id=None, fulltext=None, everywhere=False):
    """(sql, params) for the header cache. fulltext(fts_query) may return extra
    (sql, params) selecting matching rowids, e.g. from a body index plugin."""
    if tree is None:
        return "1", []

    def term(t):
        k, v, a = t.key, t.value, alias
        if k in ("word", "body"):
            like = f"%{v}%"
            parts = [f"{a}.subject LIKE ?", f"{a}.from_name LIKE ?", f"{a}.from_addr LIKE ?",
                     f"{a}.snippet LIKE ?", f"{a}.to_addrs LIKE ?"]
            params = [like] * 5
            if k == "body":
                parts, params = [f"{a}.snippet LIKE ?"], [like]
            fq = fts_query(v)
            if fq:
                parts.append(f"{a}.rowid IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?)")
                params.append(fq)
                if fulltext:
                    for extra in fulltext(fq) or []:
                        parts.append(f"{a}.rowid IN ({extra[0]})")
                        params += list(extra[1])
            return "(" + " OR ".join(parts) + ")", params
        if k == "from":
            return f"({a}.from_name LIKE ? OR {a}.from_addr LIKE ?)", [f"%{v}%"] * 2
        if k in ("to", "cc", "bcc"):
            return f"{a}.to_addrs LIKE ?", [f"%{v}%"]
        if k == "subject":
            return f"{a}.subject LIKE ?", [f"%{v}%"]
        if k == "is":
            flag = {"UNSEEN": ("NOT LIKE", "\\Seen"), "SEEN": ("LIKE", "\\Seen"),
                    "FLAGGED": ("LIKE", "\\Flagged"), "UNFLAGGED": ("NOT LIKE", "\\Flagged"),
                    "ANSWERED": ("LIKE", "\\Answered"), "UNANSWERED": ("NOT LIKE", "\\Answered")}.get(IS_FLAGS.get(v))
            if not flag:
                return "1", []
            return f"{a}.flags {flag[0]} ?", [f"%{flag[1]}%"]
        if k == "has":
            return (f"{a}.has_attachments=1", []) if v.startswith("attach") else ("1", [])
        if k in ("before", "older_than"):
            return f"{a}.date < ?", [_ts(v)]
        if k in ("after", "newer_than"):
            return f"{a}.date >= ?", [_ts(v)]
        if k == "on":
            return f"({a}.date >= ? AND {a}.date < ?)", [_ts(v), _ts(v) + _DAY]
        if k == "larger":
            return f"{a}.size > ?", [v]
        if k == "smaller":
            return f"{a}.size < ?", [v]
        if k == "tag":
            return (f"""{a}.msgid IN (SELECT mt.msgid FROM message_tags mt JOIN tags t ON t.id=mt.tag_id
                        WHERE t.user_id=? AND lower(t.name)=?)""", [user_id, v.lower()])
        if k == "in":
            if not everywhere:
                return "1", []
            return f"lower({a}.folder) LIKE ?", [f"%{v.lower()}%"]
        return "1", []

    def walk(n):
        if isinstance(n, Term):
            return term(n)
        if n.op == "not":
            s, p = walk(n.children[0])
            return f"NOT ({s})", p
        parts = [walk(c) for c in n.children]
        joiner = " AND " if n.op == "and" else " OR "
        return "(" + joiner.join(s for s, _ in parts) + ")", [x for _, p in parts for x in p]

    return walk(tree)


def fts_query(text):
    """Turn free text into a safe FTS5 prefix query."""
    found = re.findall(r"\w+", text or "", re.UNICODE)
    return " ".join(f'"{t}"*' for t in found)


def describe(tree):
    """A readable form of the parsed query (used by the search builder and agents)."""
    if tree is None:
        return ""
    if isinstance(tree, Term):
        v = tree.value.isoformat() if isinstance(tree.value, dt.date) else tree.value
        return f"{tree.key}:{v}" if tree.key != "word" else f'"{v}"'
    if tree.op == "not":
        return "NOT " + describe(tree.children[0])
    inner = f" {tree.op.upper()} ".join(describe(c) for c in tree.children)
    return f"({inner})"
