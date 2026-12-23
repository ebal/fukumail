"""The UI as a person sees it: the checks the HTTP end-to-end tests cannot make.

Runs against a FukuMail filled by tests/e2e/demo.py inside the compose stack, in a real
browser. Each check prints "ok <name>" or raises; the script exits 1 when any fails.
ONLY=<comma,separated,names> runs a subset, for debugging.
"""
import json
import os
import re
import sys

from playwright.sync_api import sync_playwright

BASE = os.environ.get("BASE", "http://fukumail:8780")
ONLY = [x for x in os.environ.get("ONLY", "").split(",") if x]
ME, PW = "me@example.com", "pw"
AXE_CDN = "https://cdnjs.cloudflare.com/ajax/libs/axe-core/4.10.2/axe.min.js"


def check_a11y(page):
    """axe-core finds no serious or critical violation on the list and on a mail open."""
    try:
        src = page.request.get(AXE_CDN, timeout=15000).text()
    except Exception:  # noqa: BLE001 - an offline runner says so and moves on
        print("     (accessibility check skipped: no network for axe-core)")
        return
    page.evaluate(src)
    # Steady-state styles: the fade-in animations make elements briefly translucent, and
    # axe would measure that opacity as a contrast failure that is not there at rest.
    page.add_style_tag(content="*, *::before, *::after { animation-duration: 0s !important; transition-duration: 0s !important; }")
    page.wait_for_timeout(300)
    run = """async () => {
        const r = await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}});
        return r.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')
                           .map((v) => v.id + ": " + v.help);
    }"""
    bad = page.evaluate(run)
    open_message(page, "This week: the 3-day sourdough")
    bad += page.evaluate(run)
    assert not bad, f"axe found serious or critical violations: {bad[:5]}"


def login(page):
    page.goto(BASE + "/")
    page.wait_for_selector("#email", timeout=20000)
    page.fill("#email", ME)
    page.fill("#password", PW)
    page.click("#submit")
    page.wait_for_selector("li.msg", timeout=20000)


def open_message(page, subject):
    page.get_by_text(subject, exact=False).first.click()
    page.wait_for_selector(".body-frame", timeout=15000)


def body_frame(page):
    """The sandboxed frame the mail HTML lives in."""
    return [f for f in page.frames if f is not page.main_frame][-1]


def check_inbox_lists(page):
    assert page.locator("li.msg").count() > 0, "no rows in the inbox"
    assert page.get_by_text("Canary: scripts stay scripts").first.is_visible(), "the canary row is missing"


def check_scripts_stay_inert(page):
    open_message(page, "Canary: scripts stay scripts")
    fr = body_frame(page)
    assert fr.evaluate("() => window.__canary") is None, "something in the mail ran"
    assert fr.locator("script").count() == 0, "a script tag survived sanitising"
    assert fr.get_by_text("Ordinary text.").first.is_visible(), "the mail body is not shown"


def check_rows_semantics(page):
    assert page.locator('#list [role="option"]').count() == 0, "rows are still listbox options"
    sel = page.locator('li.msg[aria-current="true"]')
    assert sel.count() == 1, "the open row is not announced with aria-current"


def check_focus_ring(page):
    page.keyboard.press("Tab")
    style = page.evaluate("() => getComputedStyle(document.activeElement).outlineStyle")
    assert style == "solid", f"no focus ring after Tab (outline {style})"


def check_dark_theme_darkens_mail(page):
    page.click("#settings-btn")
    page.wait_for_timeout(300)
    assert page.get_by_text("Dark mail", exact=False).first.is_visible(), "no dark-mail settings tab"
    page.locator('.theme-card[data-theme="tokyo-night"]').click()
    page.wait_for_timeout(600)
    page.click(".settings-body .close")
    page.wait_for_timeout(300)
    open_message(page, "This week: the 3-day sourdough")   # HTML mail: the frame to darken
    try:
        page.wait_for_selector(".body-frame.dark-mail-frame", timeout=10000)
    except Exception as exc:  # noqa: BLE001 - report it as the check's failure
        raise AssertionError("the message frame stayed light") from exc


def check_settings_nav_scrolls(page):
    page.set_viewport_size({"width": 1280, "height": 700})
    page.click("#settings-btn")
    page.wait_for_timeout(400)
    m = page.evaluate("""() => {
        const nav = document.querySelector('.settings-nav');
        return {scroll: nav.scrollHeight, client: nav.clientHeight};
    }""")
    assert m["scroll"] > m["client"], "the settings nav does not scroll"
    ok = page.evaluate("""() => {
        const nav = document.querySelector('.settings-nav');
        nav.scrollTop = nav.scrollHeight;
        const items = nav.querySelectorAll('.nav-item');
        const last = items[items.length - 1].getBoundingClientRect();
        const box = nav.getBoundingClientRect();
        return last.top >= box.top - 1 && last.bottom <= box.bottom + 1;
    }""")
    assert ok, "the last settings section is not reachable by scrolling"
    page.set_viewport_size({"width": 1440, "height": 900})
    page.click(".settings-body .close")
    page.wait_for_timeout(300)


def check_compose_send_sent(page):
    page.click("#compose-btn")
    page.wait_for_selector(".compose", timeout=8000)
    page.fill('.compose input[aria-label="To"]', "iris@greenhouse.example,")
    page.fill('.compose input[aria-label="Subject"]', "Browser test send")
    area = page.locator(".compose .ed-area, .compose textarea").first
    area.click()
    page.keyboard.type("Sent by the browser checks.")
    page.click('.compose [data-c="send"]')
    # The composer closing is the send working; then Sent gets the message and the list loads it.
    page.wait_for_selector(".compose", state="detached", timeout=20000)
    page.get_by_text("Sent", exact=True).first.click()
    page.wait_for_selector("text=Browser test send", timeout=20000)
    assert page.get_by_text("Browser test send").first.is_visible(), "the sent message is not in Sent"


def check_phone_nav_and_fab(page):
    assert page.locator("#drawer-btn").is_visible(), "no drawer button on a phone"
    assert page.locator("#fab-compose").is_visible(), "no compose button on a phone"
    page.click("#drawer-btn")
    page.wait_for_timeout(400)
    assert page.locator(".sidebar").is_visible(), "the drawer does not open"


def check_phone_reader_toolbar(page):
    """An open message shows Junk next to Archive and Delete, and every button fits the screen."""
    size = page.viewport_size
    page.locator("li.msg").first.click()
    page.wait_for_selector("#reader-bar [data-act=archive]", timeout=15000)
    page.wait_for_timeout(400)          # the message slides in
    junk = page.locator('#reader-bar [data-act="junk"]')
    fits = """() => [...document.querySelectorAll('#reader-bar button')].map((b) => b.getBoundingClientRect())
        .filter((r) => r.width).every((r) => r.left >= 0 && r.right <= innerWidth)"""
    assert junk.is_visible(), "no Junk button in the toolbar of a message"
    assert page.evaluate(fits), "the toolbar is wider than the phone"
    page.set_viewport_size({"width": 320, "height": 568})
    assert page.evaluate(fits), "the toolbar is wider than a 320px phone"
    assert not junk.is_visible(), "Junk does not leave the toolbar on a 320px phone"
    page.click('#reader-bar [data-act="more-actions"]')
    assert page.locator(".menu").get_by_text("Junk", exact=True).is_visible(), "Junk is not under More on a 320px phone"
    page.keyboard.press("Escape")
    page.set_viewport_size(size)
    page.click('#reader-bar [data-act="back"]')
    page.wait_for_timeout(400)


def check_draft_keeps_files_and_bcc(page):
    """A draft opened from Drafts, changed and saved again still has its files and Bcc."""
    req, hdr = page.request, {"X-FukuMail": "1"}
    acc = req.get(BASE + "/api/me").json()["accounts"][0]["id"]
    pdf = b"%PDF-1.4 draft check"
    mail = {"account": acc, "to": ["ada@example.org"], "bcc": ["boss@example.org"], "subject": "Draft with a file", "text": "see file"}

    def save(message, **files):
        res = req.post(BASE + "/api/drafts", headers=hdr, multipart={"message": json.dumps(message), **files})
        assert res.ok, res.text()
        return res.json()

    def stored(folder, subject):
        items = req.get(f"{BASE}/api/messages?account={acc}&folder={folder}").json()["items"]
        found = [i for i in items if i["subject"] == subject]
        assert len(found) == 1, f"{len(found)} drafts called {subject}"
        ref = f"account={acc}&folder={folder}&uid={found[0]['uid']}"
        msg = req.get(f"{BASE}/api/message?{ref}").json()
        assert [a["filename"] for a in msg["attachments"]] == ["contract.pdf"], f"{subject}: the attachment is gone"
        assert req.get(f"{BASE}/api/attachment?{ref}&part={msg['attachments'][0]['part']}").body() == pdf, f"{subject}: the attachment changed"
        return msg

    first = save(mail, attachments={"name": "contract.pdf", "mimeType": "application/pdf", "buffer": pdf})
    folder = first["folder"]
    page.locator(".nav-item", has_text="Drafts").first.click()
    page.get_by_text("Draft with a file").first.click()
    page.wait_for_selector(".compose-files .chip", timeout=15000)
    page.fill('.compose input[aria-label="Subject"]', "Draft changed")
    with page.expect_response(lambda r: "/api/drafts" in r.url):
        page.click('.compose [data-c="save"]')
    msg = stored(folder, "Draft changed")
    assert [p["email"] for p in msg["bcc"]] == ["boss@example.org"], "the Bcc is gone"
    # A forward saved as a draft takes the original's files along.
    save({"account": acc, "to": [], "subject": "Forward kept", "text": "x",
          "forward_of": {"account": acc, "folder": folder, "uid": msg["uid"]}})
    stored(folder, "Forward kept")
    page.once("dialog", lambda d: d.accept())
    page.click('.compose [data-c="discard"]')
    page.wait_for_selector(".compose", state="detached", timeout=15000)


def sent_count(page, subject):
    """How many messages with this subject are in Sent."""
    acc = page.request.get(BASE + "/api/folders").json()["accounts"][0]
    sent = next(f["id"] for f in acc["folders"] if f["role"] == "sent")
    items = page.request.get(f"{BASE}/api/messages?account={acc['id']}&folder={sent}").json()["items"]
    return sum(i["subject"] == subject for i in items)


def write_message(page, subject):
    page.keyboard.press("c")
    page.wait_for_selector(".compose")
    page.locator(".compose input").first.fill("ada@example.org")
    page.keyboard.press("Enter")
    page.fill('.compose input[aria-label="Subject"]', subject)


def check_compose_leaves_the_cursor(page):
    """Someone quick is in the subject before the new window picks a field: they stay there."""
    page.evaluate("""() => new MutationObserver((_, seen) => {
        const subject = document.querySelector('.compose input[aria-label="Subject"]');
        if (subject) { seen.disconnect(); subject.focus(); }
    }).observe(document.body, {childList: true})""")
    page.keyboard.press("c")
    page.wait_for_selector(".compose")
    page.wait_for_timeout(300)
    page.keyboard.type("Quick")
    assert page.input_value('.compose input[aria-label="Subject"]') == "Quick", "the cursor was moved out of the subject"
    page.once("dialog", lambda d: d.accept())
    page.click('.compose [data-c="discard"]')
    page.wait_for_selector(".compose", state="detached", timeout=15000)


def check_send_later_waits(page):
    """Send later schedules the message, also with Undo send on (the default)."""
    write_message(page, "Not before tomorrow")
    page.click("[data-later]")
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith(("/undo-send/hold", "/later/send"))) as req:
        page.locator(".menu").get_by_text("Tomorrow morning").click()
    assert req.value.url.endswith("/later/send"), "the message was held to be sent now, not scheduled"
    page.wait_for_selector(".compose", state="detached", timeout=15000)
    sends = page.request.get(BASE + "/api/plugins/later/items").json()["sends"]
    assert "Not before tomorrow" in [s["subject"] for s in sends], "the message isn't scheduled"
    assert sent_count(page, "Not before tomorrow") == 0, "the message was sent right away"


def check_lost_answer_sends_once(page):
    """The server gets the message but the connection breaks before the answer: the outbox
    sends it again, and only one goes out. With and without Undo send."""
    def lost(route):
        route.fetch()
        route.abort("connectionreset")

    for subject, undo in (("Sent once", 0), ("Held and sent once", 5)):
        res = page.request.put(BASE + "/api/me/prefs", headers={"X-FukuMail": "1"},
                               data={"plugin_prefs": {"undo-send": {"seconds": undo}}})
        assert res.ok, res.text()
        page.reload()
        page.wait_for_selector("li.msg", timeout=20000)
        page.route("**/api/plugins/undo-send/hold", lost, times=1)
        page.route("**/api/send", (lambda r: r.abort("connectionreset")) if undo else lost, times=1)
        write_message(page, subject)
        page.click('.compose [data-c="send"]')
        page.get_by_text("It will be sent when you reconnect").wait_for(timeout=20000)
        with page.expect_response(lambda r: r.url.endswith("/api/send"), timeout=40000) as again:
            page.evaluate("window.dispatchEvent(new Event('online'))")
        assert again.value.ok and again.value.json()["ok"], again.value.text()
        page.wait_for_timeout(1500)
        n = sent_count(page, subject)
        assert n == 1, f"{subject}: sent {n} times"


def check_reply_quotes_names(page):
    """A comma or an address in the sender's name adds no recipient: not in Reply all, and
    not when the draft it became is opened and saved again."""
    names = {"evil@attacker.example, Bob": "bob@example.org", "Doe, John": "john@example.org"}

    def renamed(route):
        res = route.fetch()
        (bob, bob_at), (john, john_at) = names.items()
        me = {"name": "<x@y.example>, Me", "email": ME}
        route.fulfill(response=res, json={**res.json(), "from": {"name": bob, "email": bob_at}, "reply_to": [],
                                          "to": [me, {"name": john, "email": john_at}], "cc": []})

    def save(subject):
        page.fill('.compose input[aria-label="Subject"]', subject)      # only a changed draft is saved
        with page.expect_response(lambda r: "/api/drafts" in r.url) as res:
            page.click('.compose [data-c="save"]')
        assert res.value.ok, res.value.text()
        d = res.value.json()
        msg = page.request.get(f"{BASE}/api/message?account={acc}&folder={d['folder']}&uid={d['uid']}").json()
        got = {p["name"]: p["email"] for p in msg["to"] + msg["cc"]}
        assert got == names and len(msg["to"] + msg["cc"]) == 2, f"recipients: {msg['to']} {msg['cc']}"

    acc = page.request.get(BASE + "/api/me").json()["accounts"][0]["id"]
    page.goto(BASE + "/app")
    page.wait_for_selector("li.msg", timeout=20000)
    page.route(re.compile(r"/api/message\?"), renamed)
    page.locator("li.msg").first.click()
    page.wait_for_selector("#reader-bar [data-act=archive]", timeout=15000)
    page.get_by_text("evil@attacker.example, Bob").first.wait_for(timeout=15000)
    page.keyboard.press("a")
    page.wait_for_selector(".compose")
    page.unroute_all()
    save("Reply with odd names")
    page.click('.compose [data-c="close"]')
    page.wait_for_selector(".compose", state="detached", timeout=15000)
    page.locator(".nav-item", has_text="Drafts").first.click()
    page.get_by_text("Reply with odd names").first.click()
    page.wait_for_selector(".compose .recip", timeout=15000)
    save("Reply with odd names, again")
    page.once("dialog", lambda d: d.accept())
    page.click('.compose [data-c="discard"]')
    page.wait_for_selector(".compose", state="detached", timeout=15000)


def rows(page):
    """The subjects in the list, top to bottom."""
    return page.eval_on_selector_all("#list li.msg .subject", "els => els.map((e) => e.textContent.trim())")


def go(page, role):
    page.keyboard.press("g")
    page.keyboard.press({"inbox": "i", "sent": "s"}[role])
    page.wait_for_timeout(1500)


def undo(page, nth):
    page.locator(".toast button", has_text="Undo").nth(nth).click()
    page.wait_for_timeout(600)


def check_move_shortcut(page):
    """v opens the folder list for the open message."""
    go(page, "inbox")
    page.locator("li.msg").first.click()
    page.wait_for_selector("#reader-bar [data-act=archive]", timeout=15000)
    page.keyboard.press("v")
    page.wait_for_selector(".menu .menu-input", timeout=3000)
    page.keyboard.press("Escape")


def check_undo_puts_back_only_its_own(page):
    """Undo brings back its own messages, in their own folder, and leaves the rest alone."""
    go(page, "sent")
    sent = rows(page)
    go(page, "inbox")
    before = rows(page)
    assert len(before) > 3 and sent, "the demo mail is missing"

    def archive(n):
        page.locator("li.msg").nth(n).click()
        page.wait_for_timeout(300)
        page.keyboard.press("e")
        page.wait_for_timeout(200)

    archive(1)
    archive(1)
    assert rows(page) == before[:1] + before[3:], "archived messages stay in the list"
    undo(page, 0)
    assert rows(page) == before[:2] + before[3:], f"undoing one of two: {rows(page)[:4]}"
    undo(page, 0)
    assert rows(page) == before, f"undoing both: {rows(page)[:4]}"

    archive(2)
    archive(1)
    undo(page, 0)
    undo(page, 0)
    assert rows(page) == before, f"undoing both, the lower one first: {rows(page)[:4]}"

    archive(1)
    go(page, "sent")
    undo(page, 0)
    assert rows(page) == sent, f"an Inbox message is in Sent: {rows(page)[:3]}"
    go(page, "inbox")
    assert rows(page) == before, "the message is not back in the Inbox"


def recipients(page):
    return page.evaluate("[...document.querySelectorAll('.compose .recips')[0].querySelectorAll('.recip')].map((r) => "
                         "(r.classList.contains('invalid') ? '! ' : '') + r.firstChild.textContent + ' | ' + r.title)")


def check_names_with_commas(page):
    """Pasted or typed, "Doe, John <j@x.org>" is one person, and a list is still a list."""
    john, jane, ada = "Doe, John | j@x.org", "Roe, Jane | r@x.org", "ada@x.org | ada@x.org"
    pasted = {
        "Doe, John <j@x.org>": [john],
        '"Doe, John" <j@x.org>': [john],
        "Doe, John <j@x.org>, Roe, Jane <r@x.org>": [john, jane],
        "Doe, John <j@x.org>; Roe, Jane <r@x.org>;": [john, jane],
        '"Doe, John" <j@x.org>\nada@x.org\r\n"Roe, Jane" <r@x.org>\n': [john, ada, jane],
        "ada@x.org, Doe, John <j@x.org>,b@x.org": [ada, john, "b@x.org | b@x.org"],
        "Doe, John, Jr. <j@x.org>": ["Doe, John, Jr. | j@x.org"],
        '"ada@x.org, Bob" <b@x.org>': ["ada@x.org, Bob | b@x.org"],
        '"Doe; \\"JD\\", John" <j@x.org>, ada@x.org': ['Doe; "JD", John | j@x.org', ada],
        "<j@x.org>, <ada@x.org>": ["j@x.org | j@x.org", ada],
        "nobody, ada@x.org": ["! nobody | nobody", ada],
        'O"Neil, ada@x.org': ['! O"Neil | O"Neil', ada],
    }
    fab = page.locator("#fab-compose")
    if fab.is_visible():
        fab.click()
    else:
        page.keyboard.press("c")
    page.wait_for_selector(".compose")
    page.wait_for_timeout(200)
    to = page.locator(".compose .recips input").first
    subject = page.locator('.compose input[aria-label="Subject"]')

    def clear():
        while page.locator(".compose .recip [data-rm]").count():
            page.locator(".compose .recip [data-rm]").first.click()
        to.fill("")

    for text, want in pasted.items():
        to.focus()
        to.evaluate("""(el, text) => {
            const data = new DataTransfer();
            data.setData('text', text);
            el.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
        }""", text)
        assert recipients(page) == want, f"pasted {text!r}: {recipients(page)}"
        assert to.input_value() == "", f"pasted {text!r}: {to.input_value()!r} is left in the field"
        clear()
    typed = {
        "Doe, John <j@x.org>,": [john],
        '"Doe, John" <j@x.org>,': [john],
        "ada@x.org,b@x.org,": [ada, "b@x.org | b@x.org"],
        '"ada@x.org, Bob" <b@x.org>;': ["ada@x.org, Bob | b@x.org"],
    }
    for text, want in typed.items():
        to.focus()
        page.keyboard.type(text)
        assert recipients(page) == want, f"typed {text!r}: {recipients(page)}"
        clear()
    to.focus()
    page.keyboard.type("Doe, John")                      # no address: said to be wrong, never sent to
    subject.focus()
    page.wait_for_timeout(400)
    assert [r[0] for r in recipients(page)] == ["!", "!"], recipients(page)
    box = page.evaluate("""() => {
        const r = document.querySelector('.compose .recips').getBoundingClientRect();
        return [r.left, r.right, innerWidth];
    }""")
    assert box[0] >= 0 and box[1] <= box[2], f"the To field is wider than the screen: {box}"
    page.once("dialog", lambda d: d.accept())
    page.click('.compose [data-c="discard"]')
    page.wait_for_selector(".compose", state="detached", timeout=15000)


CHECKS = [
    ("accessibility: no serious axe violations", check_a11y),
    ("inbox lists the demo mail", check_inbox_lists),
    ("mail scripts stay inert", check_scripts_stay_inert),
    ("rows carry list semantics, not options", check_rows_semantics),
    ("a keyboard focus ring is visible", check_focus_ring),
    ("a dark theme darkens the mail", check_dark_theme_darkens_mail),
    ("the settings nav scrolls on its own", check_settings_nav_scrolls),
    ("compose, send, and find it in Sent", check_compose_send_sent),
    ("a new message leaves the cursor where it is", check_compose_leaves_the_cursor),
    ("send later waits for its time", check_send_later_waits),
    ("a lost answer does not send twice", check_lost_answer_sends_once),
    ("a reopened draft keeps its files and Bcc", check_draft_keeps_files_and_bcc),
    ("a reply goes to nobody named in a name", check_reply_quotes_names),
    ("a name with a comma is one recipient", check_names_with_commas),
    ("v opens the folder list", check_move_shortcut),
    ("undo puts back only its own messages", check_undo_puts_back_only_its_own),
]

PHONE_CHECKS = [
    ("phone: a name with a comma is one recipient", check_names_with_commas),
    ("phone: Junk in the message toolbar", check_phone_reader_toolbar),
    ("phone: the drawer and the compose button", check_phone_nav_and_fab),
]


def close_settings(page):
    """Leave the settings dialog closed after every check, so one failure cannot cascade."""
    btn = page.locator(".settings-body .close")
    if btn.count():
        btn.first.click()
        page.wait_for_timeout(200)


def main():
    unknown = set(ONLY) - {name for name, _ in CHECKS + PHONE_CHECKS}
    if unknown:
        print("No check is called:", ", ".join(sorted(unknown)))
        return 2
    failures = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        page = ctx.new_page()
        login(page)
        for name, fn in CHECKS:
            if ONLY and name not in ONLY:
                continue
            try:
                fn(page)
                print("ok  ", name)
            except Exception as exc:  # noqa: BLE001 - a failing check is a result, not a crash
                failures.append(name)
                print("FAIL", name, "->", str(exc).splitlines()[0][:160])
            finally:
                try:
                    close_settings(page)
                except Exception:  # noqa: BLE001 - cleanup must not mask the failure
                    pass
        ctx.close()

        mctx = browser.new_context(**p.devices["iPhone 14"])
        mpage = mctx.new_page()
        login(mpage)
        for name, fn in PHONE_CHECKS:
            if ONLY and name not in ONLY:
                continue
            try:
                fn(mpage)
                print("ok  ", name)
            except Exception as exc:  # noqa: BLE001
                failures.append(name)
                print("FAIL", name, "->", str(exc).splitlines()[0][:160])
        mctx.close()
        browser.close()
    if failures:
        print("FAILED:", ", ".join(failures))
        return 1
    print("ALL GOOD")
    return 0


if __name__ == "__main__":
    sys.exit(main())
