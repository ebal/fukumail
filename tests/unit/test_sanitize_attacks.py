"""Mail HTML is untrusted: whatever a sender writes, parse.sanitize_html leaves nothing that
runs, submits, redirects or escapes the reader's frame, and the composer's sanitize_compose
keeps even less. One case per way in, so an nh3 upgrade or a wider allowlist that lets one
through fails here. The cid: rewrite runs after the sanitiser, so its own cases go through
the real service.message_body_html."""
import os
import re
from types import SimpleNamespace

import pytest

os.environ.setdefault("APP_SECRET", "x" * 40)

from fukumail import db, service  # noqa: E402
from fukumail.mail import parse  # noqa: E402

# Anything here in the output means a way in survived.
LIVE = re.compile(r"<\s*/?\s*(script|svg|math|iframe|frame|object|embed|form|input|button|textarea|select|base|meta|link|template)\b"
                  r"|\son[a-z]+\s*=|javascript:|vbscript:", re.I)

ATTACKS = [
    ("script", "<script>alert(1)</script>ok"),
    ("script, upper case", "<SCRIPT>alert(1)</SCRIPT><IMG SRC=x ONERROR=alert(1)>ok"),
    ("event handler", "<img src=x onerror=alert(1)><p onclick=alert(1)>ok</p>"),
    ("javascript: link", '<a href="javascript:alert(1)">ok</a>'),
    ("javascript: hidden by a tab entity", '<a href="jav&#x09;ascript:alert(1)">ok</a>'),
    ("vbscript: link", '<a href="vbscript:msgbox(1)">ok</a>'),
    ("svg runs script", '<svg onload="alert(1)"><circle/></svg>ok'),
    ("mathml link", '<math><mi xlink:href="javascript:alert(1)">x</mi></math>ok'),
    ("frame", '<iframe src="https://evil.example"></iframe>ok'),
    ("plugin content", '<object data="x.swf"></object><embed src="x.swf">ok'),
    ("form posts a password", '<form action="https://evil.example"><input name="p"><button>Go</button></form>ok'),
    ("base moves every link", '<base href="https://evil.example/">ok'),
    ("meta refresh redirects", '<meta http-equiv="refresh" content="0;url=https://evil.example">ok'),
    ("remote stylesheet", '<link rel="stylesheet" href="https://evil.example/x.css">ok'),
    ("template hides markup", "<template><img src=x onerror=alert(1)></template>ok"),
    ("comment hides markup", "<!--<img src=x onerror=alert(1)>-->ok"),
    ("noscript parsing trick", '<noscript><p title="</noscript><img src=x onerror=alert(1)>">ok'),
]


@pytest.mark.parametrize("html", [a for _, a in ATTACKS], ids=[n for n, _ in ATTACKS])
@pytest.mark.parametrize("clean", [parse.sanitize_html, parse.sanitize_compose], ids=["mail", "compose"])
def test_nothing_live_survives(clean, html):
    out = clean(html)
    assert not LIVE.search(out), out


def test_links_open_safely_and_cannot_target_the_app():
    out = parse.sanitize_html('<a href="https://ok.example/a" target="_top">read</a>')
    assert out == '<a href="https://ok.example/a" rel="noopener noreferrer nofollow">read</a>'


def test_unknown_attributes_are_dropped():
    assert parse.sanitize_html('<p data-x="1" formaction="https://evil.example">ok</p>') == "<p>ok</p>"


def test_inline_images_stay_in_mail_and_go_from_compose():
    img = '<img src="data:image/png;base64,iVBORw0KGgo=" alt="logo">'
    assert parse.sanitize_html(img) == img
    assert parse.sanitize_compose(img) == ""


def test_compose_keeps_structure_without_style():
    out = parse.sanitize_compose('<p style="color:red" class="x">hi</p><style>p{}</style><a href="tel:1">call</a>')
    assert out == "<p>hi</p><a>call</a>"


# --- cid: rewritten after sanitising --------------------------------------------------

ACC = SimpleNamespace(id=1, email="me@example.com", display_name="Me")


def _related(html, *cids):
    parts = b"".join(b'--b\r\nContent-Type: image/png\r\nContent-ID: <' + cid.encode() + b'>\r\n'
                     b"Content-Disposition: inline\r\n\r\nPNG\r\n" for cid in cids)
    return (b'From: m@example.com\r\nSubject: x\r\nMIME-Version: 1.0\r\nContent-Type: multipart/related; boundary="b"\r\n\r\n'
            b"--b\r\nContent-Type: text/html\r\n\r\n" + html.encode() + b"\r\n" + parts + b"--b--\r\n")


@pytest.fixture
def reader(tmp_path, monkeypatch):
    """message_body_html for one message, with the database in tmp_path."""
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    db.init()
    monkeypatch.setattr(service, "_backend", lambda user, account_id: (ACC, None))

    def body(raw):
        monkeypatch.setattr(service, "_raw", lambda acc, be, folder, uid: (raw, ()))
        html, _ = service.message_body_html(SimpleNamespace(id=1, prefs={}), 1, "INBOX", 7)
        return html.split("<body>", 1)[1].rsplit("</body>", 1)[0].strip()       # the mail, not the frame around it
    yield body
    db._local.conn.close()
    db._local.conn = None


def test_cid_points_at_the_inline_part(reader):
    html = reader(_related('<img src="cid:logo@x">', "logo@x"))
    assert html == '<img src="/api/attachment?account=1&folder=INBOX&uid=7&part=1&inline=1">'


@pytest.mark.parametrize("ref, content_ids", [
    ("cid:missing@x", ()),                                     # no such part
    ("cid:a&quot;onerror=alert(1)//", ()),                     # the quote comes back when unescaped
    ("cid:a&quot;onerror=alert", ('a"onerror=alert',)),        # ... and a part answers to it
])
def test_cid_cannot_break_out_of_its_attribute(reader, ref, content_ids):
    html = reader(_related(f'<img src="{ref}"><td style="background:url({ref})">t</td>', *content_ids))
    assert not LIVE.search(html) and "onerror" not in html, html
