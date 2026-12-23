"""Tracker blocker: tracking pixels out, tracking parameters off links.

Works on the sanitised HTML just before it is shown (the `transform_html` hook), so it
applies even when the person allowed remote images. A pixel is an <img> that is tiny or
hidden, or that comes from a known open-tracking service.
"""
import hashlib
import html as htmllib
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# domain (suffix match) -> who it belongs to
KNOWN = {
    "list-manage.com": "Mailchimp", "mailchimp.com": "Mailchimp", "mcusercontent.com": "Mailchimp",
    "sendgrid.net": "SendGrid", "sendgrid.com": "SendGrid",
    "hubspotemail.net": "HubSpot", "hubspot.com": "HubSpot", "hs-analytics.net": "HubSpot", "hubspotlinks.com": "HubSpot",
    "mandrillapp.com": "Mandrill", "mailgun.org": "Mailgun", "mailgun.net": "Mailgun",
    "sparkpostmail.com": "SparkPost", "spgo.io": "SparkPost", "mjt.lu": "Mailjet", "mailjet.com": "Mailjet",
    "rs6.net": "Constant Contact", "constantcontact.com": "Constant Contact",
    "cmail1.com": "Campaign Monitor", "cmail2.com": "Campaign Monitor", "createsend.com": "Campaign Monitor",
    "exct.net": "Salesforce Marketing Cloud", "exacttarget.com": "Salesforce Marketing Cloud",
    "mktoresp.com": "Marketo", "mkt.com": "Marketo", "marketo.com": "Marketo",
    "mailtrack.io": "Mailtrack", "yesware.com": "Yesware", "superhuman.com": "Superhuman",
    "mailfoogae.appspot.com": "Streak", "mixmax.com": "Mixmax", "mltrk.io": "Hunter", "gmass.co": "GMass",
    "sendibt2.com": "Brevo", "sendibt3.com": "Brevo", "sendibm1.com": "Brevo", "sendinblue.com": "Brevo", "brevo.com": "Brevo",
    "klaviyo.com": "Klaviyo", "klclick.com": "Klaviyo", "customer.io": "Customer.io", "intercom.io": "Intercom",
    "intercom-mail.com": "Intercom", "awstrack.me": "Amazon SES", "convertkit-mail.com": "ConvertKit",
    "convertkit-mail2.com": "ConvertKit", "pstmrk.it": "Postmark", "mailerlite.com": "MailerLite",
    "mlsend.com": "MailerLite", "getresponse.com": "GetResponse", "emltrk.com": "Litmus", "litmus.com": "Litmus",
    "bananatag.com": "Bananatag", "track.mailerlite.com": "MailerLite", "pardot.com": "Pardot",
    "eloqua.com": "Oracle Eloqua", "en25.com": "Oracle Eloqua", "responsys.net": "Oracle Responsys",
    "substack.com": "Substack", "beehiiv.com": "beehiiv", "mail.beehiiv.com": "beehiiv", "salesloft.com": "Salesloft",
    "outreach.io": "Outreach", "linkedin.com": "LinkedIn", "facebookmail.com": "Facebook",
}
PATH_HINTS = re.compile(r"(/open(\.php|\.aspx|\.gif)?\b|/track/open|/trk|/pixel|/beacon|/wf/open|/e/o/|/o/[A-Za-z0-9]|/oo/|/on\.jsp|"
                        r"open\.aspx|/tr/op|/imp\b|/t\.gif|/1x1|spacer\.gif|/q/[A-Za-z0-9_-]{20,})", re.I)
TRACK_PARAMS = re.compile(r"^(utm_[a-z]+|fbclid|gclid|dclid|msclkid|mc_cid|mc_eid|_hsenc|_hsmi|hsctatracking|mkt_tok|"
                          r"vero_id|vero_conv|oly_anon_id|oly_enc_id|rb_clickid|s_cid|ck_subscriber_id|yclid|igshid|_kx)$", re.I)
IMG = re.compile(r"<img\b[^>]*>", re.I)
ATTR = re.compile(r"""(?<![a-zA-Z-])([a-zA-Z-]+)\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""")
LINK = re.compile(r"<a\b[^>]*>", re.I)
HREF = re.compile(r"""(\bhref\s*=\s*)("[^"]*"|'[^']*')""", re.I)


def _whole_tags(html):
    """The HTML up to its last ">". Without one ahead, IMG and LINK would read to the end again
    for every "<img" in a hostile message, and FukuMail stands still while a pattern runs."""
    html = html or ""
    return html[:html.rfind(">") + 1]


def _links(html):
    """The href match of every link."""
    for tag in LINK.findall(_whole_tags(html)):
        m = HREF.search(tag)
        if m:
            yield m


def _attrs(tag):
    return {k.lower(): htmllib.unescape(v.strip("\"'")) for k, v in ATTR.findall(tag)}


def _host(url):
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _owner(host, extra):
    for dom in extra:
        if host == dom or host.endswith("." + dom):
            return dom
    for dom, name in KNOWN.items():
        if host == dom or host.endswith("." + dom):
            return name
    return None


def _tiny(a):
    def px(v):
        m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:px)?", (v or "").strip())
        return float(m.group(1)) if m else None
    w, h = px(a.get("width")), px(a.get("height"))
    style = (a.get("style") or "").replace(" ", "").lower()
    if (w is not None and w <= 3) or (h is not None and h <= 3):
        return True
    if re.search(r"(width|height|max-width|max-height):[0-3](\.\d+)?px", style):
        return True
    return bool(re.search(r"display:none|visibility:hidden|opacity:0(\.0+)?(;|$)", style))


def find_trackers(html, extra=()):
    """[(img tag, who)] for every tracker image in the HTML."""
    found = []
    for tag in IMG.findall(_whole_tags(html)):
        a = _attrs(tag)
        src = a.get("src") or ""
        if not src.lower().startswith(("http:", "https:", "//")):
            continue
        host = _host(src if not src.startswith("//") else "https:" + src)
        owner = _owner(host, extra)
        if _tiny(a):
            found.append((tag, owner or host or "unknown"))
        elif owner and PATH_HINTS.search(src):
            found.append((tag, owner))
        elif PATH_HINTS.search(src) and re.search(r"[?&/][A-Za-z0-9_-]{24,}", src):
            found.append((tag, host or "unknown"))
    return found


def clean_url(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if not parts.query:
        return url
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not TRACK_PARAMS.match(k)]
    return urlunsplit(parts._replace(query=urlencode(kept)))


def report(html, extra=()):
    """What a message's HTML tracks: {"pixels": [{"host", "company"}], "links": n}, where
    `company` is a known tracking service (or None) and `links` counts links carrying
    tracking parameters (utm_*, fbclid, ...). Used by tracker-stats."""
    pixels = []
    for tag, _who in find_trackers(html, extra):
        src = _attrs(tag).get("src") or ""
        host = _host(src if not src.startswith("//") else "https:" + src) or "unknown"
        pixels.append({"host": host, "company": _owner(host, extra)})
    links = 0
    for m in _links(html):
        url = htmllib.unescape(m.group(2)[1:-1])
        if clean_url(url) != url:
            links += 1
    return {"pixels": pixels, "links": links}


def rules_id(extra=()):
    """A short fingerprint of the rules: it changes when FukuMail learns new trackers or the
    admin adds domains, so tracker-stats can offer to check old mail again."""
    text = json.dumps([sorted(KNOWN.items()), PATH_HINTS.pattern, TRACK_PARAMS.pattern, sorted(extra)])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def register(api):
    def extra():
        return [d.lower().lstrip("@.") for d in api.settings.get("extra_domains") or []]

    # tracker-stats counts trackers with the same rules this plugin blocks them by.
    api.export(report=lambda html: report(html, extra()), rules=lambda: rules_id(extra()))

    @api.hook("transform_html")
    def transform(body, ctx, parsed, msg):
        pixels = {tag for tag, _ in find_trackers(body, extra())}
        if pixels:
            whole = _whole_tags(body)
            body = IMG.sub(lambda m: "" if m.group() in pixels else m.group(), whole) + body[len(whole):]
        if api.settings.get("clean_links", True):
            def fix(m):
                q = m.group(2)[0]
                url = htmllib.unescape(m.group(2)[1:-1])
                return m.group(1) + q + htmllib.escape(clean_url(url), quote=True) + q
            whole = _whole_tags(body)
            body = LINK.sub(lambda m: HREF.sub(fix, m.group(), count=1), whole) + body[len(whole):]
        return body

    @api.hook("message_view")
    def view(ctx, parsed, msg):
        found = find_trackers(parsed.get("html") or "", extra())
        if not found:
            return {"count": 0, "who": []}
        return {"count": len(found), "who": sorted({who for _, who in found})}
