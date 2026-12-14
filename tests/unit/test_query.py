"""The search expression language (app/fukumail/mail/query.py)."""
import datetime as dt
import sqlite3

import pytest

from fukumail.mail import query as q


def keys(tree):
    return [(t.key, t.value) for t in q.terms(tree)]


@pytest.mark.parametrize("text", ["", "   ", None])
def test_empty(text):
    assert q.parse(text) is None
    assert q.imap_criteria(q.parse(text)) == ["ALL"]


@pytest.mark.parametrize("text", ["-", "NOT", "(", ")", "((", "OR", "from:", "a OR", "|", '"', "-(", "larger:abc", "before:notadate"])
def test_never_raises(text):
    q.parse(text)  # odd input becomes words, never an exception


def test_terms_and_or():
    tree = q.parse("from:ada OR from:grace")
    assert isinstance(tree, q.Node) and tree.op == "or"
    assert keys(tree) == [("from", "ada"), ("from", "grace")]
    assert q.parse("from:ada | from:grace").op == "or"


def test_negation_and_groups():
    tree = q.parse("(from:linus OR from:hedy) -subject:Re")
    assert tree.op == "and"
    assert tree.children[0].op == "or"
    assert tree.children[1].op == "not"
    assert q.positive_words(q.parse("cats -dogs")) == ["cats"]


def test_quoted_values():
    assert keys(q.parse('subject:"lunch on thursday"')) == [("subject", "lunch on thursday")]
    assert keys(q.parse('"exact phrase"')) == [("word", "exact phrase")]


def test_imap_prefix_form():
    crit = " ".join(q.imap_criteria(q.parse("from:ada OR from:grace")))
    assert crit.startswith("OR ")
    assert 'FROM "ada"' in crit and 'FROM "grace"' in crit
    crit = " ".join(q.imap_criteria(q.parse("-from:ada is:unread")))
    assert 'NOT (FROM "ada")' in crit and "UNSEEN" in crit


def test_imap_groups_multi_key_operands():
    crit = " ".join(q.imap_criteria(q.parse("(from:a subject:b) OR from:c")))
    assert "(" in crit and ")" in crit  # OR takes exactly two keys: AND parts are parenthesised


def test_split_and_keeps_local_terms_out_of_imap():
    server, local = q.split_and(q.parse("from:ada tag:work"))
    assert keys(server) == [("from", "ada")]
    assert [keys(p) for p in local] == [[("tag", "work")]]


def test_relative_dates_and_sizes():
    tree = q.parse("newer_than:2d larger:1M")
    (k1, v1), (k2, v2) = keys(tree)
    assert k1 == "newer_than" and isinstance(v1, dt.date)
    assert (dt.date.today() - v1).days in (2, 3)
    assert k2 == "larger" and v2 == 1024 * 1024


def _db():
    db = sqlite3.connect(":memory:")
    db.execute("""CREATE TABLE messages (id INTEGER PRIMARY KEY, account_id INT, folder TEXT, uid INT, msgid TEXT,
        subject TEXT, from_name TEXT, from_addr TEXT, to_addrs TEXT, cc_addrs TEXT, date INT, size INT, flags TEXT,
        has_attachments INT, snippet TEXT, thread TEXT)""")
    db.execute("CREATE VIRTUAL TABLE messages_fts USING fts5(subject, from_name, from_addr, snippet, content='messages', content_rowid='id')")
    now = int(dt.datetime.now().timestamp())
    rows = [
        (1, "INBOX", 1, "<1@x>", "Notes", "Ada", "ada@example.org", "[]", "[]", now - 600, 900, "\\Seen", 0, "engine notes"),
        (1, "INBOX", 2, "<2@x>", "Report", "Grace", "grace@navy.example", "[]", "[]", now - 86400 * 40, 5_000_000, "", 1, "attached"),
        (1, "INBOX", 3, "<3@x>", "Re: Lunch", "Alan", "alan@example.net", "[]", "[]", now - 86400, 400, "\\Flagged", 0, "12:30"),
    ]
    for r in rows:
        cur = db.execute("""INSERT INTO messages (account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, cc_addrs,
            date, size, flags, has_attachments, snippet, thread) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?, '')""", r)
        db.execute("INSERT INTO messages_fts(rowid, subject, from_name, from_addr, snippet) VALUES (?,?,?,?,?)",
                   (cur.lastrowid, r[4], r[5], r[6], r[13]))
    return db


@pytest.mark.parametrize("text,expected", [
    ("from:ada OR from:grace", {"Notes", "Report"}),
    ("-from:ada", {"Report", "Re: Lunch"}),
    ("is:unread", {"Report", "Re: Lunch"}),
    ("is:flagged", {"Re: Lunch"}),
    ("has:attachment", {"Report"}),
    ("larger:1M", {"Report"}),
    ("older_than:30d", {"Report"}),
    ("newer_than:7d -subject:Re", {"Notes"}),
    ("engine", {"Notes"}),
    ("(from:alan | from:grace) smaller:1M", {"Re: Lunch"}),
])
def test_sql_matches(text, expected):
    db = _db()
    sql, params = q.sql_where(q.parse(text))
    got = {r[0] for r in db.execute(f"SELECT subject FROM messages m WHERE {sql}", params)}
    assert got == expected


@pytest.mark.parametrize("text, why", [
    ("(" * 100 + "a" + ")" * 100, "nested too deeply"),
    ("NOT " * 100 + "a", "nested too deeply"),
    ("|".join(f"w{i}" for i in range(q.MAX_TERMS + 1)), "too many terms"),
    ("x" * (q.MAX_QUERY_CHARS + 1), "too long"),
])
def test_oversized_searches_are_refused_clearly(text, why):
    """Before: RecursionError, or SQLite's variable limit; both became a 500."""
    with pytest.raises(q.BadInput, match=why):
        q.parse(text)


def test_largest_allowed_search_still_compiles():
    deep = "(" * (q.MAX_DEPTH - 1) + "a" + ")" * (q.MAX_DEPTH - 1)
    wide = "|".join(f"w{i}" for i in range(q.MAX_TERMS))
    for text in (deep, wide):
        tree = q.parse(text)
        assert q.imap_criteria(tree)
        where, params = q.sql_where(tree)
        assert len(params) < 32766          # SQLite's default limit on query variables
