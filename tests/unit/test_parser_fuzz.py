"""Parsers that take what strangers write keep their promises on any input, not only on the
cases someone thought of: a search never raises (but BadInput for the limits) and both its
IMAP criteria and its SQL work; a message always parses, however broken; folder names and
UID sets come back as they went in. The inputs are random but seeded, so a run is the same
every time; a failure prints the input, to add to the cases of the module it belongs to."""
import os
import random
import string

import pytest

os.environ.setdefault("APP_SECRET", "x" * 40)

from fukumail import db  # noqa: E402
from fukumail.errors import BadInput  # noqa: E402
from fukumail.mail import imap, parse  # noqa: E402
from fukumail.mail import query as q  # noqa: E402

RUNS = 300


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    yield
    db._local.conn.close()
    db._local.conn = None


# --- search ----------------------------------------------------------------------------

VALUES = ["ada", "Ada Lovelace", "ü", "日本", "a.b@c.org", "2024-02-30", "2024-01-02", "7d", "12m", "10k", "5M",
          "abc", "-1", "unread", "starred", "attachment", "%", "_", "'", "\\", "*", '""', "a b", ""]
WORDS = ["OR", "AND", "NOT", "|", "-", "(", ")", '"', "(", ")", "-(", "x OR", "or"]


def _search(rng):
    parts = []
    for _ in range(rng.randint(1, 12)):
        roll = rng.random()
        if roll < 0.45:
            key = rng.choice(sorted(q.KEYS) + ["word", "nope", "FROM"])
            value = rng.choice(VALUES)
            parts.append(f'{"-" if rng.random() < 0.2 else ""}{key}:{f"{chr(34)}{value}{chr(34)}" if " " in value else value}')
        elif roll < 0.75:
            parts.append(rng.choice(WORDS))
        else:
            parts.append("".join(rng.choice(string.printable + "äé漢🙂") for _ in range(rng.randint(1, 8))))
    return rng.choice([" ", "  ", "\t"]).join(parts)


def test_any_search_parses_and_runs(fresh):
    rng = random.Random(20261221)
    for _ in range(RUNS):
        text = _search(rng)
        try:
            tree = q.parse(text)
        except BadInput:
            continue
        criteria = q.imap_criteria(tree)
        assert criteria and all(isinstance(c, str) for c in criteria), text
        where, params = q.sql_where(tree, user_id=1)
        db.q(f"SELECT m.uid FROM messages m WHERE {where}", params)       # valid SQL, values as parameters
        assert isinstance(q.describe(tree), str), text


def test_the_limits_are_refused_not_crashed_on():
    for text in ("a " * (q.MAX_TERMS + 1), "x" * (q.MAX_QUERY_CHARS + 1), "(" * (q.MAX_DEPTH + 1) + "a"):
        with pytest.raises(BadInput):
            q.parse(text)


# --- messages --------------------------------------------------------------------------

HEADERS = [b"Subject: =?utf-8?q?caf=C3=A9?=", b"Subject: =?x-unknown?b?////?=", b"Subject: =?utf-8?b?not base64?=",
           b"From: \"Ada\" <ada@example.org>", b"From: <<<>>>", b"To: undisclosed-recipients:;", b"Date: yesterday",
           b"Date: Mon, 32 Foo 2024 25:61:61 +9999", b"Message-ID: <a@b>", b"References: <a@b> <c@d", b"X-Long: " + b"a" * 2000,
           b"Content-Disposition: attachment; filename*=utf-8''%E2%82%AC.pdf", b"Content-Disposition: inline; filename=\"x",
           b"Content-ID: <logo@x>", b"Subject: \xff\xfe bytes", b"Subject: nul\x00here"]
TYPES = [b"text/plain", b"text/plain; charset=utf-8", b"text/plain; charset=x-bogus", b"text/html; charset=latin-1",
         b"image/png", b"application/octet-stream", b"message/rfc822", b"text/calendar; method=REQUEST", b"", b"/"]
ENCODINGS = [b"7bit", b"8bit", b"base64", b"quoted-printable", b"x-uuencode", b"bogus"]
BODIES = [b"hello", b"<p>hi <b>there</b></p>", b"=E2=82=AC soft=\r\nbreak=", b"aGVsbG8=", b"!!!not base64!!!",
          b"\xff\xfe\x00\x01", b"", b"--b0\r\n", b"BEGIN:VCALENDAR\r\nEND:VCALENDAR"]


def _part(rng, depth):
    if depth < 4 and rng.random() < 0.35:
        boundary = f"b{depth}".encode()
        subs = b"".join(b"--" + boundary + b"\r\n" + _part(rng, depth + 1) + b"\r\n" for _ in range(rng.randint(0, 3)))
        end = b"--" + boundary + b"--\r\n" if rng.random() < 0.8 else b""           # sometimes never closed
        kind = rng.choice([b"mixed", b"alternative", b"related"])
        return b"Content-Type: multipart/" + kind + b'; boundary="' + boundary + b'"\r\n\r\n' + subs + end
    head = [b"Content-Type: " + rng.choice(TYPES), b"Content-Transfer-Encoding: " + rng.choice(ENCODINGS)]
    head += rng.sample(HEADERS, rng.randint(0, 3))
    return b"\r\n".join(head) + b"\r\n\r\n" + rng.choice(BODIES)


def _message(rng):
    raw = b"\r\n".join(rng.sample(HEADERS, rng.randint(0, 6))) + b"\r\nMIME-Version: 1.0\r\n" + _part(rng, 0)
    roll = rng.random()
    if roll < 0.2:
        raw = raw[:rng.randint(0, len(raw))]                                          # cut short
    elif roll < 0.4:
        at = rng.randint(0, len(raw))
        raw = raw[:at] + bytes(rng.randint(0, 255) for _ in range(rng.randint(1, 20))) + raw[at:]
    return raw


def test_any_message_parses():
    rng = random.Random(1221)
    for _ in range(RUNS):
        raw = _message(rng)
        p = parse.parse_message(raw)
        assert isinstance(p["text"], str) or p["text"] is None, raw
        assert isinstance(p["html"], str) or p["html"] is None, raw
        for a in p["attachments"]:                                  # each one listed can be downloaded
            assert isinstance(a["filename"], str) and a["filename"], raw
            assert len(parse.get_part(raw, a["part"])["data"]) == a["size"], raw
        parse.sanitize_html(p["html"] or "")
        parse.snippet(p["text"] or "")


# --- folder names and UID sets -----------------------------------------------------------

def test_folder_names_survive_the_imap_encoding():
    rng = random.Random(7)
    alphabet = string.printable[:95] + "&&äöüßéÆ日本語Ωж🙂📁"
    for _ in range(RUNS):
        name = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 24)))
        encoded = imap.utf7_encode(name)
        assert all(0x20 <= ord(c) <= 0x7E for c in encoded), name
        assert imap.utf7_decode(encoded) == name, name


def test_any_folder_name_from_a_server_decodes():
    rng = random.Random(8)
    for _ in range(RUNS):
        imap.utf7_decode("".join(rng.choice("&-,+/AZaz09 ") for _ in range(rng.randint(0, 16))))


def test_uid_sets_name_exactly_the_uids_asked_for():
    rng = random.Random(9)
    for _ in range(RUNS):
        uids = [rng.randint(1, 3000) for _ in range(rng.randint(1, 60))]
        named = set()
        for part in imap._uidset(uids).split(","):
            lo, _, hi = part.partition(":")
            named.update(range(int(lo), int(hi or lo) + 1))
        assert named == set(uids), uids
        chunks = list(imap._uid_chunks(uids, size=7))
        assert [u for c in chunks for u in c] == sorted(set(uids)) and all(len(c) <= 7 for c in chunks), uids
