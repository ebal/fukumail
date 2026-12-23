"""Phishing warnings: look-alike domains, spoofed display names, free-mail Reply-To and
links whose text names a different site than they open.

Everything here is a heuristic run on the message alone (no network). It complements
sender-trust, which checks SPF, DKIM and DMARC.
"""
import ipaddress
import re
import threading
import time
from html.parser import HTMLParser
from urllib.parse import urlsplit

from fukumail import db
from fukumail.mail import accounts
from fukumail.plugins import plugins

# Often imitated. Matching works on the name before the TLD, so paypal.com also covers paypal.de.
BRANDS = """paypal.com apple.com icloud.com microsoft.com office.com outlook.com live.com google.com gmail.com
amazon.com netflix.com facebook.com instagram.com whatsapp.com linkedin.com twitter.com dropbox.com docusign.net
docusign.com adobe.com dhl.com ups.com fedex.com usps.com royalmail.com ebay.com booking.com airbnb.com spotify.com
steampowered.com binance.com coinbase.com revolut.com wise.com stripe.com chase.com wellsfargo.com bankofamerica.com
citibank.com hsbc.com barclays.co.uk santander.com ing.com americanexpress.com mastercard.com visa.com github.com
gitlab.com slack.com zoom.us yahoo.com proton.me protonmail.com""".split()

FREE_MAIL = set("""gmail.com googlemail.com outlook.com hotmail.com live.com msn.com yahoo.com ymail.com aol.com
icloud.com me.com mac.com gmx.com gmx.net gmx.de web.de mail.com mail.ru yandex.ru yandex.com proton.me
protonmail.com zoho.com tutanota.com""".split())

# Click trackers of mailing services: their links never show the tracker's own name.
TRACKERS = set("""list-manage.com mailchimp.com mcusercontent.com sendgrid.net mandrillapp.com mailgun.org
sparkpostmail.com exacttarget.com rs6.net createsend.com cmail19.com cmail20.com klclick.com klclick1.com
hubspotlinks.com hs-sites.com mjt.lu sendibt3.com sendinblue.com brevo.com amazonses.com awstrack.me
substack.com convertkit-mail.com ck.page mailerlite.com mlsend.com campaign-archive.com t.co lnkd.in
safelinks.protection.outlook.com urldefense.com urldefense.proofpoint.com""".split())

# Link text counts as a domain only with a scheme, "www." or one of these endings
# ("Node.js" or "e.g." are not sites).
COMMON_TLDS = set("""com net org info biz io co app dev me us uk de fr gr cy eu it es nl be ch at se no dk fi pl pt ie
ca au nz jp cn ru br in mx za tv xyz online site shop store tech cloud email bank pay finance support
security login""".split())

# Words added to a known name to make a convincing fake: paypal-secure, login-mybank.
BAIT = "secure|security|login|verify|support|account|service|update|online|help|billing|mail|team|alert|app|id"

SENDERS_TTL = 6 * 3600     # how often the "often get mail from" domains are counted again

SECOND_LEVEL = {"co", "com", "net", "org", "gov", "ac", "edu", "ltd", "plc", "or", "ne", "go"}

CONFUSABLE = str.maketrans({
    "0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b", "9": "g", "|": "l", "!": "i", "-": "", "_": "",
    # Cyrillic and Greek letters that look Latin
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ԁ": "d", "ѕ": "s",
    "һ": "h", "к": "k", "м": "m", "т": "t", "в": "b", "н": "h", "ɡ": "g", "ⅼ": "l",
    "α": "a", "ο": "o", "ν": "v", "ρ": "p", "τ": "t", "ι": "i", "κ": "k", "χ": "x", "υ": "u", "ε": "e",
})
DOMAIN_RE = re.compile(r"(?<![\w@.-])((?:[a-z0-9¡-￿](?:[a-z0-9¡-￿-]{0,61}[a-z0-9¡-￿])?\.)+[a-z]{2,24})(?![\w-])", re.I)


def to_unicode(host):
    """xn-- labels decoded, so look-alike letters can be compared."""
    out = []
    for label in (host or "").lower().strip(".").split("."):
        if label.startswith("xn--"):
            try:
                label = label.encode("ascii").decode("idna")
            except UnicodeError:
                pass
        out.append(label)
    return ".".join(out)


def registered(host):
    """The registrable part of a host name: mail.paypal.com → paypal.com, a.b.co.uk → b.co.uk."""
    labels = to_unicode(host).split(".")
    if len(labels) < 2:
        return ".".join(labels)
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def name_of(domain):
    """The part of a registered domain before its suffix: paypal.co.uk → paypal."""
    return domain.split(".")[0]


def skeleton(label):
    s = label.lower().translate(CONFUSABLE)
    for a, b in (("rn", "m"), ("vv", "w"), ("cl", "d"), ("ii", "u")):
        s = s.replace(a, b)
    return s


def distance(a, b, limit=2):
    """Edit distance with swaps of neighbours (optimal string alignment), stopping above `limit`."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2, prev = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
        if min(cur) > limit:
            return limit + 1
    return prev[-1]


def lookalike(domain, known):
    """The known domain that `domain` imitates, or None. `known` is a set of registered domains."""
    reg = registered(domain)
    if not reg or reg in known:
        return None
    mine = name_of(reg)
    sk = skeleton(mine)
    non_ascii = any(ord(c) > 127 for c in reg)
    for k in sorted(known):
        theirs = name_of(k)
        if mine == theirs:
            continue                      # paypal.de vs paypal.com: same name, different country
        if len(theirs) < 4:
            continue
        if sk == skeleton(theirs) or (non_ascii and skeleton(mine) == theirs):
            return k
        if len(theirs) >= 6 and mine.isalpha() and theirs.isalpha() and distance(mine, theirs, 1) == 1:
            return k
        if len(theirs) >= 5 and (re.fullmatch(rf"{re.escape(theirs)}[-.]?({BAIT})s?", mine)
                                 or re.fullmatch(rf"(my|{BAIT})[-.]?{re.escape(theirs)}", mine)):
            return k
    return None


def hidden_inside(host, known):
    """paypal.com.secure-check.net: a known domain written at the start of a different one."""
    full = to_unicode(host)
    reg = registered(full)
    if reg in known:
        return None
    for k in known:
        if full.startswith(k + ".") or ("." + k + ".") in "." + full[: -len(reg)]:
            return k
    return None


class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self._href, self._text = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href, self._text = dict(attrs).get("href"), []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._text).split())))
            self._href = None


def links(html, limit=400):
    p = _Links()
    try:
        p.feed(html or "")
        p.close()
    except Exception:
        pass
    return p.links[:limit]


def shown_domain(text):
    """The domain a link's text shows ("www.paypal.com/login", "https://paypal.com"), or None."""
    t = (text or "").strip().lower()
    if not t or " " in t.strip() or len(t) > 200:
        return None
    had_scheme = bool(re.match(r"^https?://", t))
    t = re.sub(r"^[a-z][a-z0-9+.-]*://", "", t)
    m = DOMAIN_RE.match(t)
    if not m or m.end() not in (len(t),) and t[m.end()] not in "/:?#":
        return None
    host = m.group(1)
    if "." not in host or host.rsplit(".", 1)[-1].isdigit():
        return None
    if not (had_scheme or host.startswith("www.") or host.rsplit(".", 1)[-1] in COMMON_TLDS):
        return None
    return host


def check_links(html, sender_domain, known):
    out, seen = [], set()
    for href, text in links(html):
        try:
            parts = urlsplit((href or "").strip())
        except ValueError:                # "http://[": opens nothing, and must not end the check
            continue
        if parts.scheme not in ("http", "https") or not parts.hostname:
            continue
        host = parts.hostname.lower()
        reg = registered(host)
        key = (reg, text[:60])
        if key in seen:
            continue
        seen.add(key)
        try:
            ipaddress.ip_address(host)
            out.append({"kind": "ip-link", "level": "warn", "text": f"A link opens a bare internet address ({host}) instead of a site name."})
            continue
        except ValueError:
            pass
        shown = shown_domain(text)
        if shown:
            shown_reg = registered(shown)
            if shown_reg != reg and reg not in TRACKERS and shown_reg != sender_domain and not reg.endswith("." + shown_reg):
                level = "danger" if (shown_reg in known or lookalike(reg, known)) else "warn"
                out.append({"kind": "mismatch", "level": level, "shown": shown_reg, "real": reg,
                            "text": f"A link says {shown_reg} but opens {reg}."})
                continue
        twin = lookalike(reg, known)
        if twin:
            out.append({"kind": "lookalike-link", "level": "danger", "real": reg, "like": twin,
                        "text": f"A link opens {reg}, which looks like {twin} but isn't."})
            continue
        inside = hidden_inside(host, known)
        if inside:
            out.append({"kind": "hidden-link", "level": "danger", "real": reg, "like": inside,
                        "text": f"A link opens {host}: it starts with {inside}, but the site is {reg}."})
    return out


def check(parsed, known):
    """All warnings for one parsed message: [{kind, level ('warn'|'danger'), text}]."""
    out = []
    frm = parsed.get("from") or {}
    email = (frm.get("email") or "").lower()
    domain = email.rsplit("@", 1)[-1] if "@" in email else ""
    reg = registered(domain) if domain else ""
    if reg:
        twin = lookalike(reg, known)
        if twin:
            out.append({"kind": "lookalike", "level": "danger", "real": reg, "like": twin,
                        "text": f"The sender's domain {reg} looks like {twin}, but it isn't."})
        if any(ord(c) > 127 for c in to_unicode(domain)) and not twin:
            out.append({"kind": "unicode", "level": "warn", "real": to_unicode(domain),
                        "text": f"The sender's domain {to_unicode(domain)} uses letters from other alphabets."})
    name = (frm.get("name") or "")[:1000]       # the pattern below is slow on very long text
    for m in re.finditer(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)", name):
        if reg and registered(m.group(1)) != reg:
            out.append({"kind": "display-name", "level": "danger", "shown": m.group(0), "real": email,
                        "text": f"The sender's name shows {m.group(0)}, but the mail came from {email}."})
            break
    else:
        shown = shown_domain(name.split()[-1]) if name and not re.search(r"\s", name.strip()) else None
        if shown and reg and registered(shown) != reg and (registered(shown) in known):
            out.append({"kind": "display-name", "level": "danger", "shown": shown, "real": email,
                        "text": f"The sender's name shows {shown}, but the mail came from {email}."})
    for r in parsed.get("reply_to") or []:
        rdom = registered((r.get("email") or "").rsplit("@", 1)[-1])
        if rdom and reg and rdom != reg and rdom in FREE_MAIL and reg not in FREE_MAIL:
            out.append({"kind": "reply-to", "level": "warn", "real": r.get("email"),
                        "text": f"Replies would go to {r.get('email')}, a free mail address, not to {reg}."})
            break
    out += check_links(parsed.get("html") or "", reg, known)
    return out


def summary(warnings):
    if not warnings:
        return None
    level = "danger" if any(w["level"] == "danger" for w in warnings) else "warn"
    return {"level": level, "warnings": warnings[:6], "more": max(0, len(warnings) - 6)}


def register(api):
    cache, lock, running = {}, threading.Lock(), set()
    # For other plugins (junk-stats): the links of an HTML body, and a host's registrable domain.
    api.export(links=links, registered=registered, free_mail=lambda: FREE_MAIL,
               common=lambda: {registered(d) for d in BRANDS} | FREE_MAIL | TRACKERS)

    def frequent(user_id):
        """Domains this person often gets mail from (5+ messages). Counting them reads the whole
        message cache (a minute on a large one on slow disks), so it runs in a background
        thread every few hours; until it has, only the built-in and admin domains count."""
        with lock:
            hit = cache.get(user_id)
            stale = not hit or hit[0] < time.time()
            if stale and user_id not in running:
                running.add(user_id)
                threading.Thread(target=count_senders, args=(user_id,), name="phishing-senders", daemon=True).start()
        return hit[1] if hit else set()

    def count_senders(user_id):
        found = set()
        try:
            ids = [a.id for a in accounts.for_user(user_id)]
            if ids:
                rows = db.q(f"""SELECT lower(substr(from_addr, instr(from_addr, '@') + 1)) d, COUNT(*) n FROM messages
                                WHERE account_id IN ({','.join('?' * len(ids))}) AND instr(from_addr, '@') > 0
                                GROUP BY d HAVING n >= 5 ORDER BY n DESC LIMIT 400""", ids)
                found = {registered(r["d"]) for r in rows}
                found |= {registered(a.email.rsplit("@", 1)[-1]) for a in accounts.for_user(user_id) if "@" in (a.email or "")}
        except Exception:
            api.log.exception("Counting frequent senders failed")
        with lock:
            cache[user_id] = (time.time() + SENDERS_TTL, found)
            running.discard(user_id)

    def known_for(user_id):
        known = {registered(d) for d in BRANDS}
        known |= {registered(str(d).strip().lower()) for d in api.settings.get("known_domains") or [] if str(d).strip()}
        if api.settings.get("learn_senders", True):
            known |= frequent(user_id)
        known.discard("")
        return known

    def junk_links(user_id, msg, parsed, known):
        """Links to sites that the spam in your Junk links to (the Junk report's records)."""
        fn = plugins.exported("junk-stats").get("spam_links")
        html = parsed.get("html") or ""
        if not fn or not html:
            return []
        domains = set()
        for href, _text in links(html):
            try:
                host = urlsplit(href.strip()).hostname
            except ValueError:
                host = None
            if host and "." in host:
                domains.add(registered(host))
        try:
            hits = [(d, n) for d, n in fn(user_id, msg.get("account"), msg.get("folder"), domains - set(known))]
        except Exception:  # noqa: BLE001 - the Junk report is optional
            api.log.exception("Phishing check: junk links not checked")
            return []
        return [{"kind": "junk-link", "level": "warn", "real": d,
                 "text": f"A link goes to {d}. Links in {n} messages in your Junk went there."} for d, n in hits[:2]]

    @api.hook("message_view")
    def view(ctx, parsed, msg):
        known = known_for(ctx.user.id)
        return summary(check(parsed, known) + junk_links(ctx.user.id, msg, parsed, known))
