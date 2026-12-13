"""Phishing warnings: look-alike domains, spoofed names, free-mail Reply-To, deceptive links."""
import types

from conftest import load_plugin

ph = load_plugin("phishing-check")
KNOWN = {ph.registered(d) for d in ph.BRANDS} | {"mybank.gr", "example-shop.com"}


def kinds(parsed):
    return [w["kind"] for w in ph.check(parsed, KNOWN)]


def msg(email, name="", html="", reply_to=None):
    return {"from": {"name": name, "email": email}, "html": html, "reply_to": reply_to or []}


def test_registered_domain():
    assert ph.registered("mail.paypal.com") == "paypal.com"
    assert ph.registered("a.b.barclays.co.uk") == "barclays.co.uk"
    assert ph.registered("PayPal.COM.") == "paypal.com"
    assert ph.registered("xn--pypal-4ve.com") == "pаypal.com"          # Cyrillic а, decoded


def test_lookalike_domains():
    assert ph.lookalike("paypa1.com", KNOWN) == "paypal.com"            # digit for letter
    assert ph.lookalike("rnicrosoft.com", KNOWN) == "microsoft.com"     # rn for m
    assert ph.lookalike("xn--pypal-4ve.com", KNOWN) == "paypal.com"     # Cyrillic а
    assert ph.lookalike("amazom.com", KNOWN) == "amazon.com"            # one letter off
    assert ph.lookalike("paypal-secure.com", KNOWN) == "paypal.com"
    assert ph.lookalike("secure-mybank.gr", KNOWN) == "mybank.gr"
    assert ph.lookalike("mail.paypal.com", KNOWN) is None               # the real thing
    assert ph.lookalike("paypal.de", KNOWN) is None                     # same name, another country
    assert ph.lookalike("github.io", KNOWN) is None
    assert ph.lookalike("news1-mailer.com", {"news2-mailer.com"}) is None   # siblings with digits
    assert ph.lookalike("wine.com", KNOWN) is None
    assert ph.lookalike("gitlab.com", {"github.com"}) is None


def test_sender_checks():
    assert kinds(msg("service@paypa1.com", "PayPal")) == ["lookalike"]
    assert kinds(msg("x@evil.example", "service@paypal.com")) == ["display-name"]
    assert kinds(msg("x@evil.example", "PayPal.com")) == ["display-name"]
    assert kinds(msg("billing@example-shop.com", "Shop", reply_to=[{"email": "shop.billing@gmail.com"}])) == ["reply-to"]
    assert kinds(msg("me@gmail.com", "Me", reply_to=[{"email": "other@outlook.com"}])) == []   # both free mail
    assert kinds(msg("news@paypal.com", "PayPal <news@paypal.com>")) == []
    assert kinds(msg("friend@example.org", "Anna")) == []


def test_link_checks():
    html = """<p><a href="https://evil.example/login">https://www.paypal.com/signin</a>
      <a href="https://paypal.com.account-check.net/x">Sign in</a>
      <a href="http://203.0.113.9/a">here</a>
      <a href="https://amaz0n.com/track">Track</a>
      <a href="https://shop.com/a">shop.com</a>
      <a href="https://click.list-manage.com/?u=1">www.example.org</a>
      <a href="https://docs.python.org/3/">Node.js</a>
      <a href="mailto:a@b.c">a@b.c</a></p>"""
    found = ph.check_links(html, "sender.example", KNOWN)
    by = {w["kind"]: w for w in found}
    assert set(by) == {"mismatch", "hidden-link", "ip-link", "lookalike-link"}
    assert by["mismatch"]["level"] == "danger" and by["mismatch"]["shown"] == "paypal.com"
    assert by["hidden-link"]["like"] == "paypal.com"
    assert by["lookalike-link"]["like"] == "amazon.com"


def test_link_text_from_the_senders_own_domain_is_fine():
    html = '<a href="https://links.shopmail.net/t/1">www.example-shop.com/sale</a>'
    assert ph.check_links(html, "example-shop.com", KNOWN) == []


def test_summary():
    assert ph.summary([]) is None
    s = ph.summary([{"kind": "x", "level": "warn", "text": "a"}] * 8 + [{"kind": "y", "level": "danger", "text": "b"}])
    assert s["level"] == "danger" and len(s["warnings"]) == 6 and s["more"] == 3


def test_message_view_never_waits_for_the_sender_count(monkeypatch):
    import threading
    import time

    hooks = {}
    api = types.SimpleNamespace(settings={"learn_senders": True, "known_domains": []}, log=types.SimpleNamespace(exception=print),
                                hook=lambda name: (lambda fn: hooks.setdefault(name, fn)), export=lambda **fns: None)
    release = threading.Event()

    def slow_q(sql, params=()):
        release.wait(5)
        return [{"d": "mail.mybank.example"}]
    monkeypatch.setattr(ph.db, "q", slow_q)
    monkeypatch.setattr(ph.accounts, "for_user", lambda uid: [types.SimpleNamespace(id=1, email="me@home.example")])
    ph.register(api)
    ctx = types.SimpleNamespace(user=types.SimpleNamespace(id=1))
    fake = {"from": {"name": "Bank", "email": "alert@mybamk.example"}, "html": "", "reply_to": []}
    started = time.time()
    assert hooks["message_view"](ctx, fake, {}) is None          # nothing learned yet: no warning, and no wait
    assert time.time() - started < 1
    release.set()
    for _ in range(50):
        if hooks["message_view"](ctx, fake, {}):
            break
        time.sleep(0.05)
    out = hooks["message_view"](ctx, fake, {})
    assert out and out["warnings"][0]["like"] == "mybank.example"


def test_links_to_sites_your_junk_links_to(monkeypatch):
    hooks, api = {}, None
    api = types.SimpleNamespace(settings={"learn_senders": False, "known_domains": []}, log=types.SimpleNamespace(exception=print),
                                hook=lambda name: (lambda fn: hooks.setdefault(name, fn)), export=lambda **fns: None)
    asked = []

    def spam_links(user_id, account, folder, domains):
        asked.append((account, folder, sorted(domains)))
        return [("prize-now.top", 7)] if "prize-now.top" in domains else []

    monkeypatch.setattr(ph.plugins, "exported", lambda pid: {"spam_links": spam_links} if pid == "junk-stats" else {})
    ph.register(api)
    ctx = types.SimpleNamespace(user=types.SimpleNamespace(id=1))
    parsed = {"from": {"email": "a@shop.example"}, "html": '<a href="https://win.prize-now.top/x">Win</a>'}
    out = hooks["message_view"](ctx, parsed, {"account": 1, "folder": "INBOX"})
    assert out["warnings"][-1]["kind"] == "junk-link" and "7 messages in your Junk" in out["warnings"][-1]["text"]
    assert asked[-1] == (1, "INBOX", ["prize-now.top"])
    assert hooks["message_view"](ctx, {"from": {"email": "a@shop.example"}, "html": "<p>Hi</p>"}, {"account": 1, "folder": "INBOX"}) is None
