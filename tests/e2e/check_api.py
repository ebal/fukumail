"""End-to-end API checks against GreenMail. Run by scripts/test.sh (after seed.py)."""
import http.cookiejar
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://fukumail:8780"
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
fails = []


def annotate():
    """On GitHub: show each failure on the run's page, not only in its log."""
    if os.environ.get("GITHUB_ACTIONS"):
        for f in fails:
            print("::error title=End-to-end check failed::" + f[:500].replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A"), flush=True)


def crashed(kind, exc, tb):
    fails.append(f"the checks stopped at line {tb.tb_lineno}: {kind.__name__}: {exc}")
    annotate()
    sys.__excepthook__(kind, exc, tb)


sys.excepthook = crashed


def call(method, path, body=None, expect=200, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", "X-FukuMail": "1"})
    try:
        with opener.open(req, timeout=60) as r:
            status, text = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read()
    if status != expect:
        fails.append(f"{method} {path}: {status} {text[:200]!r}")
        print("FAIL", method, path, status, text[:300])
    if raw:
        return text.decode("utf-8", "replace")
    try:
        return json.loads(text)
    except ValueError:
        return text


def check(name, ok, detail=""):
    print(("ok  " if ok else "FAIL") + " " + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name + " " + str(detail))


call("POST", "/api/login", {"email": "me@example.com", "password": "pw"})
me = call("GET", "/api/me")
acc = me["accounts"][0]["id"]
check("plugins loaded", len(me["plugins"]) >= 13, [p["id"] for p in me["plugins"]])
check("themes include dracula + nord", {"dracula", "nord", "solarized-dark"} <= {t["id"] for t in me["themes"]})
check("themes sorted: light, dark first", [t["id"] for t in me["themes"][:2]] == ["light", "dark"], [t["id"] for t in me["themes"][:3]])

folders = call("GET", "/api/folders")["accounts"][0]["folders"]
inbox = call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=50")
check("inbox lists 10", inbox["total"] == 10, inbox["total"])
items = {i["subject"]: i for i in inbox["items"]}
check("thread keys", items["Lunch on Thursday?"]["thread"] == [i for i in inbox["items"] if i["subject"] == "Re: Lunch on Thursday?"][0]["thread"])

# --- Server-Timing: opening a message for the first time says where its time went
first = items["Lunch on Thursday?"]
with opener.open(urllib.request.Request(
        f"{BASE}/api/message?account={acc}&folder=INBOX&uid={first['uid']}", headers={"X-FukuMail": "1"}), timeout=60) as timed_resp:
    timing_header = timed_resp.headers.get("Server-Timing", "")
timing_names = set(re.findall(r'(?:^|, )([\w-]+);dur=', timing_header))
check("Server-Timing on an API response: total, db, imap and plugins",
      {"total", "db", "imap", "plugins"} <= timing_names, timing_header)
check("Server-Timing names a plugin hook", 'plugin-sender-trust;' in timing_header and "message_view" in timing_header,
      timing_header)
with opener.open(urllib.request.Request(f"{BASE}/healthz"), timeout=60) as health_resp:
    check("no Server-Timing outside the API", health_resp.headers.get("Server-Timing") is None)


def q(query, folder="INBOX"):
    from urllib.parse import quote
    return call("GET", f"/api/messages?account={acc}&folder={folder}&q={quote(query)}")


r = q("from:ada OR from:grace")
check("OR search", {i["subject"] for i in r["items"]} == {"Notes on the Analytical Engine", "Report attached"}, [i["subject"] for i in r["items"]])
r = q("from:alan -subject:Re")
check("negation", [i["subject"] for i in r["items"]] == ["Lunch on Thursday?"], [i["subject"] for i in r["items"]])
r = q("(from:linus | from:hedy) newer_than:1d")
check("group + newer_than", [i["subject"] for i in r["items"]] == ["Frequency hopping"], [i["subject"] for i in r["items"]])
r = q("has:attachment larger:100")
check("has + larger", [i["subject"] for i in r["items"]] == ["Report attached"], [i["subject"] for i in r["items"]])
r = q("καλημέρα")
check("greek word", r["total"] == 1, r["total"])

# --- conversations
alan = [i for i in inbox["items"] if i["from"]["email"] == "alan@example.net"]
t = call("GET", f"/api/plugins/conversations/thread?account={acc}&folder=INBOX&uid={alan[0]['uid']}")
check("conversation has 3", len(t["messages"]) == 3, len(t["messages"]))

# --- trackers, unsubscribe, headers
news = items["Autumn sale 🍂 — 30% off"]
m = call("GET", f"/api/message?account={acc}&folder=INBOX&uid={news['uid']}")
check("tracker count 2", m["plugins"]["tracker-blocker"]["count"] == 2, m["plugins"].get("tracker-blocker"))
check("unsubscribe offered", m["plugins"]["list-unsubscribe"]["one_click"] is True, m["plugins"].get("list-unsubscribe"))
check("headers present", any(k == "List-Unsubscribe-Post" for k, _ in m["plugins"]["headers-view"]["headers"]))
st = m["plugins"]["sender-trust"]
check("trust score low", st["auth_score"] is not None and st["auth_score"] < 35 and st["auth_level"] == "e", st)
body = call("GET", f"/api/message/body?account={acc}&folder=INBOX&uid={news['uid']}&images=1", raw=True)
check("pixel removed", "list-manage" not in body and "sendgrid" not in body)
check("utm removed", "utm_source" not in body and "id=7" in body, body[body.find("href"):body.find("href") + 80])
check("real image kept", "picsum.photos" in body)
with opener.open(urllib.request.Request(BASE + f"/api/message/body?account={acc}&folder=INBOX&uid={news['uid']}"), timeout=60) as r:
    csp = r.headers.get("Content-Security-Policy", "")
check("body keeps its sandbox outside the frame", "sandbox allow-same-origin allow-popups" in csp and "allow-scripts" not in csp, csp)
ada = call("GET", f"/api/message?account={acc}&folder=INBOX&uid={items['Notes on the Analytical Engine']['uid']}")
check("trust score 100", ada["plugins"]["sender-trust"]["auth_score"] == 100, ada["plugins"]["sender-trust"])
u = call("POST", "/api/plugins/list-unsubscribe/unsubscribe", {"account": acc, "folder": "INBOX", "uid": news["uid"]}, expect=400)
check("unsubscribe refuses non-public host", "public https" in str(u), u)

# --- folder actions: archive into a chosen folder, junk keywords, permanent delete
call("POST", "/api/folders", {"account": acc, "name": "Archive/2026"})
folders = call("GET", "/api/folders")["accounts"][0]["folders"]
arch = next(f["id"] for f in folders if f["path"] == "Archive/2026" or f["id"].endswith("2026"))
call("PUT", "/api/me/prefs", {"folder_actions": {str(acc): {"archive": arch, "delete": "permanent"}}})
res = call("POST", "/api/messages/archive", {"account": acc, "folder": "INBOX", "uids": [items["No Message-ID here"]["uid"]]})
check("archive to chosen folder", res.get("folder") == arch, res)
res = call("POST", "/api/messages/junk", {"account": acc, "folder": "INBOX", "uids": [news["uid"]]})
junk = res.get("folder")
check("junk moves", bool(junk), res)
jl = call("GET", f"/api/messages?account={acc}&folder={junk}")
check("junk keyword set", any("$Junk" in i["flags"] for i in jl["items"]), [i["flags"] for i in jl["items"]])
res = call("POST", "/api/messages/notjunk", {"account": acc, "folder": junk, "uids": [jl["items"][0]["uid"]]})
check("not junk back to inbox", res.get("folder") == "INBOX", res)
greek = items["Ελληνικά: καλημέρα"]
res = call("POST", "/api/messages/delete", {"account": acc, "folder": "INBOX", "uids": [greek["uid"]]})
check("permanent delete per setting", res.get("permanent") is True, res)
call("PUT", "/api/me/prefs", {"folder_actions": {str(acc): {"archive": arch}}})
res = call("POST", "/api/messages/delete", {"account": acc, "folder": "INBOX", "uids": [items["Frequency hopping"]["uid"]]})
check("delete to trash by default", res.get("permanent") is False and res.get("folder"), res)
trash = res.get("folder")
call("POST", "/api/folders/empty", {"account": acc, "folder": "INBOX"}, expect=400)
res = call("POST", "/api/folders/empty", {"account": acc, "folder": trash})
check("empty trash", res.get("deleted", 0) >= 1 and res.get("role") == "trash", res)
from urllib.parse import quote  # noqa: E402
r = call("GET", f"/api/messages?account={acc}&folder={quote(trash)}")
check("trash is empty after", r["total"] == 0, r["total"])

# --- identities
call("PUT", "/api/me/prefs", {"identities": [
    {"id": "a", "name": "Me", "email": "me@example.com", "default": True, "signature": "s1"},
    {"id": "b", "name": "Hello desk", "email": "hello@example.com", "reply_to": "desk@example.com", "signature": "s2"}],
    "signatures": [{"id": "s1", "name": "Personal", "text": "Me"}, {"id": "s2", "name": "Work", "text": "The desk"}]})
boundary = "X"
payload = {"account": acc, "identity": "b", "to": ["ada@example.org"], "subject": "From the alias", "text": "hi\n\n-- \nThe desk"}
form = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"message\"\r\n\r\n{json.dumps(payload)}\r\n--{boundary}--\r\n").encode()
req = urllib.request.Request(BASE + "/api/send", data=form, method="POST",
                             headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "X-FukuMail": "1"})
with opener.open(req, timeout=60) as r:
    sent = json.loads(r.read())
check("send as alias", sent.get("ok"), sent)
sentf = next(f["id"] for f in call("GET", "/api/folders")["accounts"][0]["folders"] if f["role"] == "sent")
sl = call("GET", f"/api/messages?account={acc}&folder={sentf}")
src = call("GET", f"/api/message/source?account={acc}&folder={sentf}&uid={sl['items'][0]['uid']}", raw=True)
check("From is alias", "From: Hello desk <hello@example.com>" in src and "Reply-To: desk@example.com" in src, src[:300])
call("PUT", "/api/me/prefs", {"identities": [{"id": "x", "email": "boss@evil.example"}]})
payload["identity"] = "x"
form = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"message\"\r\n\r\n{json.dumps(payload)}\r\n--{boundary}--\r\n").encode()
req = urllib.request.Request(BASE + "/api/send", data=form, method="POST",
                             headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "X-FukuMail": "1"})
try:
    opener.open(req, timeout=60)
    check("domain policy", True)  # allowed: no allowed_domains in test config
except urllib.error.HTTPError as e:
    check("domain policy", e.code == 403, e.code)

# --- passwords and sending servers
def send_one(subject, **extra):
    body = {"account": acc, "to": ["ada@example.org"], "subject": subject, "text": "x", **extra}
    data = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"message\"\r\n\r\n{json.dumps(body)}\r\n--{boundary}--\r\n").encode()
    rq = urllib.request.Request(BASE + "/api/send", data=data, method="POST",
                                headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "X-FukuMail": "1"})
    try:
        with opener.open(rq, timeout=60) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return {"status": e.code, "detail": e.read()[:200]}


call("PUT", "/api/me/prefs", {"identities": []})
# A preference of the wrong shape is refused (400), not saved to break sending later (500).
call("PUT", "/api/me/prefs", {"identities": ["x"]}, expect=400)
call("PUT", "/api/me/prefs", {"folder_actions": [1]}, expect=400)
q = call("GET", f"/api/accounts/{acc}/quota")
check("mailbox quota answers, known or not", q.get("account") == acc and isinstance(q.get("known"), bool)
      and (not q["known"] or 0 <= q["percent"] <= 100), q)
call("POST", "/api/login", {"email": "me@example.com", "password": "pw", "smtp_password": "sendpw"})
s = call("GET", f"/api/accounts/{acc}/sending")
check("sign-in with a separate sending password", s["own"]["same_password"] is False and s["default"] == 0, s["own"])
call("POST", "/api/login", {"email": "me@example.com", "password": "pw"})
s = call("GET", f"/api/accounts/{acc}/sending")
check("signing in again keeps the sending password", s["own"]["same_password"] is False, s["own"])
s = call("PUT", f"/api/accounts/{acc}/smtp/0", {"username": "", "same_password": True})
check("back to the same password", s["own"]["same_password"] is True, s["own"])
s = call("POST", f"/api/accounts/{acc}/smtp", {"label": "Relay", "host": "greenmail", "port": 3025, "security": "none",
                                               "username": "relay@example.com", "password": "relaypw", "default": True})
check("sending server added as default", [x["label"] for x in s["servers"]] == ["Relay"] and s["default"] == s["servers"][0]["id"], s)
check("no password in the settings", "relaypw" not in json.dumps(s))
relay = s["servers"][0]["id"]
check("me lists the sending servers", [x["label"] for x in call("GET", "/api/me")["accounts"][0]["smtp_servers"]][1:] == ["Relay"])
r = send_one("Through the relay")
check("send through the default relay", r.get("ok"), r)
r = send_one("Through my own server", smtp=0)
check("send through a chosen server", r.get("ok"), r)
call("POST", f"/api/accounts/{acc}/smtp", {"host": "bad host", "port": 25}, expect=400)
s = call("DELETE", f"/api/accounts/{acc}/smtp/{relay}")
check("removing the default goes back to the own server", s["default"] == 0 and s["servers"] == [], s)
same = {"label": "Same", "host": "greenmail", "port": 3025, "security": "none", "same_password": True}
call("POST", f"/api/accounts/{acc}/smtp", same, expect=400)
call("POST", f"/api/accounts/{acc}/smtp", {**same, "current_password": "wrong"}, expect=400)
s = call("POST", f"/api/accounts/{acc}/smtp", {**same, "current_password": "pw"})
check("sharing the mail password needs it", [x["label"] for x in s["servers"]] == ["Same"], s)
s = call("DELETE", f"/api/accounts/{acc}/smtp/{s['servers'][0]['id']}")
call("PUT", f"/api/accounts/{acc}/password", {"password": "pw"})

# --- local index + stats
call("POST", "/api/plugins/local-index/run", {})
for _ in range(30):
    s = call("GET", "/api/plugins/local-index/status")
    if not s["running"] and s["indexed"] >= 5:
        break
    time.sleep(2)
check("indexed", s["indexed"] >= 5, s)
r = call("GET", "/api/messages?folder=__all__&q=zanzibarian")
check("body search everywhere (index)", r["total"] >= 1, r["total"])
r = call("GET", "/api/messages?folder=__all__&q=quarterly")
check("attachment name search", r["total"] >= 1, r["total"])

# --- attachment preview: PDFs for the browser's viewer (or drawn pages), pictures, text
def fetch(path):
    req = urllib.request.Request(BASE + path, headers={"X-FukuMail": "1"})
    try:
        with opener.open(req, timeout=60) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


hit = r["items"][0]
pm = call("GET", f"/api/message?account={hit['account']}&folder={urllib.parse.quote(hit['folder'])}&uid={hit['uid']}")
pdf = next(a for a in pm["attachments"] if a["filename"] == "quarterly-report.pdf")
where = f"account={hit['account']}&folder={urllib.parse.quote(hit['folder'])}&uid={hit['uid']}"
st, hd, body = fetch(f"/api/plugins/attachment-preview/file?{where}&part={pdf['part']}")
check("pdf preview serves the PDF", st == 200 and hd.get("Content-Type") == "application/pdf" and body.startswith(b"%PDF-"), (st, hd.get("Content-Type")))
check("pdf preview inline, nosniff, framed by FukuMail only",
      hd.get("Content-Disposition", "").startswith("inline;") and hd.get("X-Content-Type-Options") == "nosniff"
      and hd.get("Content-Security-Policy") == "frame-ancestors 'self'" and hd.get("X-Frame-Options") == "SAMEORIGIN", hd)
st, hd, body = fetch(f"/api/plugins/attachment-preview/file?{where}&part=0")
check("pdf preview refuses what isn't a PDF", st in (200, 404) and b"%PDF-" not in body
      and not hd.get("Content-Type", "").startswith("application/pdf"), (st, hd.get("Content-Type"), body[:80]))
check("pdf preview notice is locked down", st != 200 or "default-src 'none'" in hd.get("Content-Security-Policy", ""), hd)
anon = urllib.request.Request(BASE + f"/api/plugins/attachment-preview/file?{where}&part={pdf['part']}", headers={"X-FukuMail": "1"})
try:
    with urllib.request.urlopen(anon, timeout=30) as resp:
        anon_status = resp.status
except urllib.error.HTTPError as e:
    anon_status = e.code
check("pdf preview needs a login", anon_status == 401, anon_status)
png = next(a for a in pm["attachments"] if a["filename"] == "chart.png")
txt = next(a for a in pm["attachments"] if a["filename"] == "notes.txt")
st, hd, body = fetch(f"/api/plugins/attachment-preview/image?{where}&part={png['part']}")
check("picture preview serves the image", st == 200 and hd.get("Content-Type") == "image/png" and body.startswith(b"\x89PNG")
      and "sandbox" in hd.get("Content-Security-Policy", "") and hd.get("X-Content-Type-Options") == "nosniff", (st, hd.get("Content-Type")))
st, hd, body = fetch(f"/api/plugins/attachment-preview/image?{where}&part={pdf['part']}")
check("picture preview refuses a PDF", st == 415, st)
t = call("GET", f"/api/plugins/attachment-preview/text?{where}&part={txt['part']}")
check("text preview returns the text, not HTML", t.get("text", "").startswith("Totals") and "<b>not bold</b>" in t["text"] and t["truncated"] is False, t)
info = call("GET", f"/api/plugins/attachment-preview/pdf-info?{where}&part={pdf['part']}")
check("pdf pages can be drawn", info.get("render") is True and info.get("pages") == 2, info)
st, hd, body = fetch(f"/api/plugins/attachment-preview/pdf-page?{where}&part={pdf['part']}&page=2&width=400")
check("pdf page drawn as PNG", st == 200 and hd.get("Content-Type") == "image/png" and body.startswith(b"\x89PNG"), (st, hd.get("Content-Type")))
w = call("GET", "/api/plugins/mail-wrapped/stats?period=12m&tz=-120")
check("wrapped stats", w["received"] >= 5 and len(w["months"]) == 12 and w["top_senders"], {k: w[k] for k in ("received", "sent", "senders")})
check("wrapped months end now", w["months"][-1]["month"] == time.strftime("%Y-%m"), w["months"][-1])
r = call("GET", "/api/messages?folder=__unified:sent")
check("unified sent", r["total"] >= 1, r)

# --- MCP
tok = call("POST", "/api/tokens", {"name": "t"})["token"]


def mcp(method, params=None):
    req = urllib.request.Request(BASE + "/mcp", data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}).encode(),
                                 method="POST", headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}",
                                                         "Accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def bearer(method, path, token, body=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


# A token sends only when it was created to: the REST API, not just MCP, refuses it.
boundary = "----tok"
form = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"message\"\r\n\r\n"
        + json.dumps({"account": acc, "to": ["me@example.com"], "subject": "From a token", "text": "x"})
        + f"\r\n--{boundary}--\r\n").encode()
req = urllib.request.Request(BASE + "/api/send", data=form, method="POST", headers={
    "Content-Type": f"multipart/form-data; boundary={boundary}", "Authorization": f"Bearer {tok}"})
try:
    urllib.request.urlopen(req, timeout=60)
    status = 200
except urllib.error.HTTPError as e:
    status = e.code
check("a token that may not send can't use /api/send", status == 403, status)
check("a token that may not send can't change filters", bearer("PUT", "/api/plugins/sieve/state", tok, {"rules": [], "vacation": {}}) == 403)
check("a token that may not send sees no sending tools", "set_vacation_reply" not in {t["name"] for t in mcp("tools/list")["result"]["tools"]})
sender = call("POST", "/api/tokens", {"name": "s", "can_send": True})["token"]
listed = {t["name"]: t["can_send"] for t in call("GET", "/api/tokens")["tokens"]}
check("tokens show whether they may send", listed == {"t": False, "s": True}, listed)
tok, plain = sender, tok
check("a token made to send sees the vacation tool", "set_vacation_reply" in {t["name"] for t in mcp("tools/list")["result"]["tools"]})
tok = plain

# The activity log: what token "t" did above, refusals included, seen only from the browser.
mcp("tools/call", {"name": "list_folders", "arguments": {}})
act = call("GET", "/api/tokens/activity")["items"]
seen = {(a["token_name"], a["action"], a["ok"]) for a in act}
check("activity: an MCP tool call is logged", ("t", "list_folders", True) in seen, act[:5])
check("activity: a refused send is logged", ("t", "POST /api/send", False) in seen, act[:5])
check("activity: a refused filter change is logged", ("t", "PUT /api/plugins/sieve/state", False) in seen, act[:5])
check("activity: no message text is kept", all('"body"' not in a["target"] and '"text"' not in a["target"] for a in act), act[:5])
check("activity: tokens can't read it", bearer("GET", "/api/tokens/activity", tok) == 403)

# --- token levels and /api/unread
def bearer_json(path, token):
    req = urllib.request.Request(BASE + path, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


counts = call("POST", "/api/tokens", {"name": "widget", "access": "counts", "days": 7})["token"]
reader = call("POST", "/api/tokens", {"name": "reader", "access": "read", "days": 30})["token"]
u = bearer_json("/api/unread?folder=INBOX&folder=Sent", counts)
check("a Counts only token reads unread counts", set(u.get("folders", {})) == {"INBOX", "Sent"}
      and u["total"] == sum(u["folders"].values()) and u["account"] == acc, u)
check("the counts match the browser's", call("GET", "/api/unread?folder=INBOX")["folders"]["INBOX"] == u["folders"]["INBOX"])
check("a Counts only token reaches nothing else", bearer("GET", "/api/folders", counts) == 403
      and bearer("GET", "/api/messages?account=1&folder=INBOX", counts) == 403)
check("a Counts only token can't use agents", bearer("POST", "/mcp", counts, {"jsonrpc": "2.0", "id": 1, "method": "ping"}) == 403)
check("an unknown folder is refused", bearer("GET", "/api/unread?folder=Nope", counts) == 400)
check("a Read token reads", bearer("GET", "/api/folders", reader) == 200)
check("a Read token can't change mail", bearer("POST", "/api/tags", reader, {"name": "x"}) == 403)
check("no token changes settings", bearer("PUT", "/api/me/prefs", sender, {"theme": "dark"}) == 403)
check("no token makes or revokes tokens", bearer("POST", "/api/tokens", sender, {"name": "x"}) == 403
      and bearer("DELETE", "/api/tokens/1", sender) == 403)
levels = {t["name"]: (t["access"], t["expires_at"] is not None) for t in call("GET", "/api/tokens")["tokens"]}
check("tokens show their level and end", levels == {"t": ("change", True), "s": ("send", True), "widget": ("counts", True),
                                                    "reader": ("read", True)}, levels)
sess = call("GET", "/api/me/sessions")["sessions"]
check("sessions list this device", [s["current"] for s in sess].count(True) == 1 and all("token_hash" not in s for s in sess), sess)
check("tokens can't list sessions", bearer("GET", "/api/me/sessions", tok) == 403)

docs = call("GET", "/api/docs", raw=True)
check("api reference page served without a CDN", "/static/js/apidocs.js" in docs and "cdn." not in docs, docs[:200])
spec = call("GET", "/api/openapi.json")
check("openapi lists the routes", "/api/messages" in spec.get("paths", {}) and "/api/plugins/dav/events" in spec.get("paths", {}))

# --- feeds
F = "/api/plugins/feeds"
call("POST", f"{F}/feeds", {"url": "http://127.0.0.1:8780/"}, expect=400)          # not a feed
r = call("POST", f"{F}/feeds", {"url": "http://feeds:8000/", "folder": "Blogs"})   # the site: its feed is found
feed = next((f for f in r.get("feeds", []) if f["id"] == r.get("id")), {})
check("follow a site by its address", feed.get("title") == "Test blog" and feed.get("unread") == 2 and feed.get("folder") == "Blogs", r)
items = call("GET", f"{F}/items?view=unread")["items"]
check("feed items newest first", [i["title"] for i in items] == ["Second post", "Hello feeds"], items)
hello = next(i for i in items if i["title"] == "Hello feeds")
body = call("GET", f"{F}/item/{hello['id']}/body", raw=True)
check("feed item body sanitised", "<b>post</b>" in body and "<script" not in body, body[-300:])
call("POST", f"{F}/items/read", {"ids": [hello["id"]]})
call("POST", f"{F}/items/star", {"id": hello["id"], "starred": True})
r = call("GET", f"{F}/feeds")
check("feed counts", r["unread"] == 1 and r["starred"] == 1, r)
call("POST", f"{F}/feeds", {"url": "http://feeds:8000/rss.xml"}, expect=409)
r = call("POST", f"{F}/refresh", {})
check("feeds refresh", r.get("added") == 0 and not r["feeds"][0]["error"], r)
opml = call("GET", f"{F}/opml", raw=True)
check("OPML export", "http://feeds:8000/rss.xml" in opml and 'text="Blogs"' in opml, opml[:300])
names = {t["name"] for t in mcp("tools/list")["result"]["tools"]}
check("feeds MCP tools", {"list_feeds", "list_feed_items", "subscribe_feed", "mark_feed_items_read"} <= names, names)
r = mcp("tools/call", {"name": "list_feed_items", "arguments": {"view": "starred"}})
check("MCP list_feed_items", "Hello feeds" in json.dumps(r), r)
r = call("POST", f"{F}/items/read-all", {})
check("mark all feed items read", r["unread"] == 0, r)

names = {t["name"] for t in mcp("tools/list")["result"]["tools"]}
# set_vacation_reply is only for tokens that may send (checked above).
want = {"junk_messages", "list_identities", "get_conversation", "mail_stats", "check_sender_domain",
        "get_mail_filters", "list_calendars", "list_events", "create_event", "search_contacts"}
check("mcp tools", want <= names, sorted(names))
res = mcp("tools/call", {"name": "search_messages", "arguments": {"query": "from:alan OR from:ada"}})
check("mcp OR search", "isError" not in res["result"] or not res["result"]["isError"], res)

# --- folders: create (nested), rename, delete
call("POST", "/api/folders", {"account": acc, "name": "Projects"})
res = call("POST", "/api/folders", {"account": acc, "name": "2026", "parent": "Projects"})
child = res.get("folder", "")
check("create subfolder", child.startswith("Projects") and child.endswith("2026"), res)
call("POST", "/api/folders", {"account": acc, "name": "Projects"}, expect=400)            # exists
call("POST", "/api/folders/rename", {"account": acc, "folder": "INBOX", "name": "X"}, expect=400)
res = call("POST", "/api/folders/rename", {"account": acc, "folder": "Projects", "name": "Work"})
check("rename folder", res.get("folder") == "Work", res)
ids = {f["id"] for f in call("GET", "/api/folders")["accounts"][0]["folders"]}
check("subfolder followed the rename", any(i.startswith("Work") and i.endswith("2026") for i in ids) and "Projects" not in ids, sorted(ids))
uid = call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=1")["items"][0]["uid"]
call("POST", "/api/messages/move", {"account": acc, "folder": "INBOX", "uids": [uid], "dest": "Work"})
call("POST", "/api/folders/delete", {"account": acc, "folder": "Work"}, expect=400)       # has a subfolder
call("POST", "/api/folders/delete", {"account": acc, "folder": child.replace("Projects", "Work", 1)})
res = call("POST", "/api/folders/delete", {"account": acc, "folder": "Work"})
check("delete folder moves mail to trash", res.get("moved") == 1 and res.get("trash"), res)
ids = {f["id"] for f in call("GET", "/api/folders")["accounts"][0]["folders"]}
check("folder gone", "Work" not in ids, sorted(ids))

# --- filters & vacation reply (ManageSieve on the Dovecot container)
st = call("GET", "/api/plugins/sieve/state")
check("sieve available", st.get("available") is True, st)
check("sieve extensions", {"fileinto", "vacation", "imap4flags"} <= set(st.get("extensions", [])), st.get("extensions"))


def other_filters():
    """Install and activate a script named "other", as another webmail would."""
    import base64
    import socket
    import ssl
    sock = socket.create_connection(("dovecot", 34190), timeout=10)
    f = sock.makefile("rb")

    def until_ok():
        while not f.readline().startswith(b"OK"):
            pass
    until_ok()
    sock.sendall(b"STARTTLS\r\n")
    until_ok()
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE   # GreenMail's self-signed test certificate
    sock = ctx.wrap_socket(sock)
    f = sock.makefile("rb")
    until_ok()
    token = base64.b64encode(b"\0me@example.com\0pw").decode()
    script = b'require "fileinto";\r\nif header :contains "subject" "invoice" { fileinto "Bills"; }\r\n'
    for cmd in (f'AUTHENTICATE "PLAIN" "{token}"\r\n'.encode(),
                b'PUTSCRIPT "other" {' + str(len(script)).encode() + b"+}\r\n" + script + b"\r\n",
                b'SETACTIVE "other"\r\n'):
        sock.sendall(cmd)
        until_ok()
    sock.close()


other_filters()
st = call("GET", "/api/plugins/sieve/state")
check("sees the other active filters", st.get("foreign_active") == "other" and st.get("can_include"), st)
model = {"rules": [{"id": "a", "name": "Newsletters", "conditions": [{"field": "list_id", "op": "contains", "value": "news.example.org"}],
                    "actions": [{"type": "move", "folder": "Newsletters"}, {"type": "mark_read"}]},
                   {"id": "b", "name": "Big", "match": "any", "conditions": [{"field": "size", "op": "over", "value": "5M"}],
                    "actions": [{"type": "flag"}], "stop": False}],
         "vacation": {"enabled": True, "subject": "Away", "body": "Back on Monday.", "start": "2026-12-20", "end": "2027-01-04"}}
st = call("PUT", "/api/plugins/sieve/state", model)
check("filters saved and active", st.get("active") is True and len(st["model"]["rules"]) == 2, st)
check("other filters kept (included)", st.get("included") == "other", st.get("included"))
st = call("GET", "/api/plugins/sieve/state")
check("filters read back", st["model"]["rules"][0]["name"] == "Newsletters" and st["model"]["vacation"]["subject"] == "Away", st["model"])
call("PUT", "/api/plugins/sieve/state", {"rules": [{"name": "x", "conditions": [], "actions": []}]}, expect=400)
pv = call("POST", "/api/plugins/sieve/preview", model)
check("sieve preview", 'fileinto "Newsletters"' in pv.get("script", "") and "vacation" in pv.get("script", ""), pv)

# --- calendars & contacts against Radicale ---------------------------------------------
D = "/api/plugins/dav"
# A wrong calendar password is a 400: the browser takes any 401 as "signed out of FukuMail".
bad = call("POST", f"{D}/accounts", {"url": "http://radicale:5232/", "username": "me", "password": "wrong"}, expect=400)
check("wrong dav password says so", "calendar server didn't accept" in str(bad), bad)
call("GET", "/api/me")                                       # still signed in
dav = call("POST", f"{D}/accounts", {"url": "http://radicale:5232/", "username": "me", "password": "pw", "label": "Radicale"})
check("dav account added", dav.get("label") == "Radicale" and dav.get("homes", {}).get("calendar"), dav)
check("dav password never sent back", "secret" not in dav and "password" not in json.dumps(dav))
aid = dav["id"]
for kind, name in (("calendar", "Home"), ("calendar", "Work"), ("addressbook", "Friends")):
    dav = call("POST", f"{D}/collections", {"account": aid, "kind": kind, "name": name})
cols = {c["name"]: c for c in dav["collections"]}
check("several calendars and an address book", {"Home", "Work", "Friends"} <= set(cols), sorted(cols))
check("each calendar its own colour", cols["Home"]["colour"] != cols["Work"]["colour"], cols)
home, work, friends = cols["Home"]["href"], cols["Work"]["href"], cols["Friends"]["href"]

ev = call("PUT", f"{D}/event", {"account": aid, "calendar": home, "fields": {
    "title": "Dentist", "start": "2027-01-12T09:30", "end": "2027-01-12T10:15", "tz": "Europe/Athens", "location": "Kifisias 1"}})
call("PUT", f"{D}/event", {"account": aid, "calendar": work, "fields": {
    "title": "Standup", "start": "2027-01-04T09:00", "end": "2027-01-04T09:15", "tz": "Europe/Athens", "repeat": "WEEKLY"}})
call("PUT", f"{D}/event", {"account": aid, "calendar": home, "fields": {
    "title": "Holiday", "start": "2027-01-20", "end": "2027-01-22", "all_day": True}})
JAN = "start=2027-01-01T00:00:00Z&end=2027-02-01T00:00:00Z"
evs = call("GET", f"{D}/events?{JAN}")["events"]
titles = [e["title"] for e in evs]
check("events from both calendars", titles.count("Standup") == 4 and "Dentist" in titles and "Holiday" in titles, titles)
check("all-day event", next(e for e in evs if e["title"] == "Holiday")["all_day"])
call("PUT", f"{D}/collections", {"account": aid, "href": work, "enabled": False})
check("hidden calendar left out", "Standup" not in [e["title"] for e in call("GET", f"{D}/events?{JAN}")["events"]])
call("PUT", f"{D}/collections", {"account": aid, "href": work, "enabled": True})

full = call("GET", f"{D}/event?account={aid}&href={ev['href']}")
check("event read back", full.get("title") == "Dentist" and full.get("tz") == "Europe/Athens", full)
moved = call("PUT", f"{D}/event", {"account": aid, "calendar": work, "href": ev["href"], "etag": full["etag"], "from_account": aid,
                                   "fields": {"title": "Dentist (moved)", "start": "2027-01-13T11:00", "end": "2027-01-13T11:45",
                                              "tz": "Europe/Athens", "location": "Kifisias 1"}})
evs = call("GET", f"{D}/events?{JAN}")["events"]
dent = [e for e in evs if e["title"].startswith("Dentist")]
check("event moved to the other calendar", len(dent) == 1 and dent[0]["calendar"] == work and dent[0]["start"].startswith("2027-01-13T11:00"), dent)
call("PUT", f"{D}/event", {"account": aid, "calendar": work, "href": moved["href"], "etag": '"stale"', "fields": {"title": "x"}}, expect=409)
stand = [e for e in evs if e["title"] == "Standup"]
call("POST", f"{D}/event/delete", {"account": aid, "href": stand[1]["href"], "occurrence_start": stand[1]["start"]})
left = [e["start"][:10] for e in call("GET", f"{D}/events?{JAN}")["events"] if e["title"] == "Standup"]
check("one occurrence removed", left == ["2027-01-04", "2027-01-18", "2027-01-25"], left)

c = call("PUT", f"{D}/contact", {"account": aid, "book": friends, "fields": {
    "fn": "Zelda Contact", "emails": [{"value": "zelda@friends.example", "type": "home"}], "phones": [{"value": "+30 210 1234567", "type": "cell"}],
    "org": "Hyrule, Inc", "note": "Met at FOSDEM"}})
check("contact saved", c.get("fn") == "Zelda Contact" and c.get("org") == "Hyrule, Inc", c)
found = call("GET", f"{D}/contacts?q=hyrule")["contacts"]
check("contact search", [x["fn"] for x in found] == ["Zelda Contact"], found)
sug = call("GET", "/api/contacts/suggest?q=zel")["contacts"]
check("address book in suggestions", sug and sug[0]["email"] == "zelda@friends.example", sug)
call("PUT", f"{D}/contact", {"account": aid, "book": friends, "href": c["href"], "etag": c["etag"],
                             "fields": {**c, "fn": "Zelda Renamed"}})
check("contact edited", [x["fn"] for x in call("GET", f"{D}/contacts?q=zelda")["contacts"]] == ["Zelda Renamed"])


def raw_dav(method, href, body=None):
    """Change a card directly on Radicale, as another app (Mac Contacts) would."""
    import base64
    req = urllib.request.Request("http://radicale:5232" + urllib.parse.quote(href), data=body.encode() if body else None, method=method,
                                 headers={"Authorization": "Basic " + base64.b64encode(b"me:pw").decode(), "Content-Type": "text/vcard"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode()



z = next(x for x in call("GET", f"{D}/contacts?q=zelda")["contacts"])
raw_dav("PUT", z["href"], raw_dav("GET", z["href"]).replace("END:VCARD", "X-ABLABEL:from the Mac\r\nEND:VCARD"))
call("PUT", f"{D}/contact", {"account": aid, "book": friends, "href": z["href"], "etag": z["etag"], "fields": {**z, "title": "Princess"}})
card = raw_dav("GET", z["href"])
check("edit kept after an unrelated change elsewhere", "TITLE:Princess" in card and "X-ABLABEL:from the Mac" in card, card)
z = next(x for x in call("GET", f"{D}/contacts?q=zelda")["contacts"])
check("saved contact has its new etag at once", z.get("title") == "Princess", z)
raw_dav("PUT", z["href"], raw_dav("GET", z["href"]).replace("TITLE:Princess", "TITLE:Queen"))
call("PUT", f"{D}/contact", {"account": aid, "book": friends, "href": z["href"], "etag": z["etag"], "fields": {**z, "note": "x"}}, expect=409)
check("real conflict not overwritten", "TITLE:Queen" in raw_dav("GET", z["href"]))

import email.message  # noqa: E402
import smtplib  # noqa: E402

inv = email.message.EmailMessage()
inv["From"], inv["To"], inv["Subject"] = "Boss <boss@example.org>", "me@example.com", "Invitation: Planning"
inv.set_content("You're invited.")
inv.add_attachment(("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:plan-1@example.org\r\n"
                    "DTSTAMP:20270101T000000Z\r\nDTSTART:20270115T140000Z\r\nDTEND:20270115T150000Z\r\nSUMMARY:Planning\r\n"
                    "ORGANIZER:mailto:boss@example.org\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n").encode(),
                   maintype="text", subtype="calendar", filename="invite.ics", params={"method": "REQUEST"})
with smtplib.SMTP("greenmail", 3025) as s:
    s.send_message(inv)
hit = None
for _ in range(20):
    hit = next((i for i in call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=20")["items"] if i["subject"] == "Invitation: Planning"), None)
    if hit:
        break
    time.sleep(1)
msg = call("GET", f"/api/message?account={acc}&folder=INBOX&uid={hit['uid']}") if hit else {}
invite = msg.get("plugins", {}).get("dav", {}).get("invite") or {}
check("invitation recognised", invite.get("title") == "Planning" and invite.get("method") == "REQUEST", msg.get("plugins"))
if invite:
    call("POST", f"{D}/invitation", {"mail_account": acc, "folder": "INBOX", "uid": hit["uid"], "part": invite["part"],
                                     "account": aid, "calendar": home})
check("invitation added to the calendar", "Planning" in [e["title"] for e in call("GET", f"{D}/events?{JAN}")["events"]])
res = mcp("tools/call", {"name": "create_event", "arguments": {"title": "From an agent", "start": "2027-01-28T12:00",
                                                               "end": "2027-01-28T13:00", "tz": "UTC", "calendar": work}})
check("mcp create_event", "error" not in res and "From an agent" in [e["title"] for e in call("GET", f"{D}/events?{JAN}")["events"]], res)

# --- tasks (VTODO) on Radicale: the board, mail to card, a phone editing the same task
dav = call("POST", f"{D}/collections", {"account": aid, "kind": "tasks", "name": "Todo"})
todo = next(c for c in dav["collections"] if c["name"] == "Todo")
check("task list made", todo["kind"] == "tasks" and todo["tasks"], todo)
board = call("GET", f"{D}/tasks?fresh=1")
check("the board lists task lists only", [x["name"] for x in board["lists"]] == ["Todo"] and board["tasks"] == [], board)
t = call("PUT", f"{D}/task", {"account": aid, "list": todo["href"], "fields": {"title": "Book flights", "due": "2027-02-01", "priority": 1}})
check("task added", t.get("status") == "NEEDS-ACTION" and t.get("due") == "2027-02-01", t)
cur = next(x for x in call("GET", f"{D}/tasks")["tasks"] if x["title"] == "Book flights")
moved = call("PUT", f"{D}/task", {"account": aid, "list": todo["href"], "href": cur["href"], "etag": cur["etag"],
                                  "fields": {"status": "IN-PROCESS"}})
check("card moved to In progress", moved.get("status") == "IN-PROCESS", moved)
phone = raw_dav("GET", cur["href"])
raw_dav("PUT", cur["href"], phone.replace("STATUS:IN-PROCESS", "STATUS:COMPLETED").replace("END:VTODO", "X-TASKS-ORG:1\r\nEND:VTODO"))
call("PUT", f"{D}/task", {"account": aid, "list": todo["href"], "href": cur["href"], "etag": cur["etag"],
                          "fields": {"status": "CANCELLED"}}, expect=409)
now = next(x for x in call("GET", f"{D}/tasks?fresh=1")["tasks"] if x["title"] == "Book flights")
check("a change from a phone wins over a stale card", now["status"] == "COMPLETED", now)
call("PUT", f"{D}/task", {"account": aid, "list": todo["href"], "href": now["href"], "etag": now["etag"], "fields": {"title": "Book the flights"}})
check("other apps' fields kept", "X-TASKS-ORG:1" in raw_dav("GET", now["href"]))
call("PUT", f"{D}/task", {"account": aid, "list": todo["href"], "href": stand[0]["href"], "fields": {"status": "COMPLETED"}}, expect=400)
call("PUT", f"{D}/task", {"account": aid, "list": todo["href"], "href": "https://evil.example/x.ics", "fields": {"title": "x"}}, expect=400)
card = call("POST", f"{D}/task/from-mail", {"mail_account": acc, "folder": "INBOX", "uid": hit["uid"]})
check("mail to card", card.get("title") == "Invitation: Planning" and "boss@example.org" in card.get("notes", "") and card.get("message_id"), card)
back = call("GET", f"{D}/task/mail?message_id={urllib.parse.quote(card['message_id'])}")
check("card opens its email", back == {"account": acc, "folder": "INBOX", "uid": hit["uid"]}, back)
res = mcp("tools/call", {"name": "create_task", "arguments": {"title": "Agent idea"}})
agent = next((x for x in call("GET", f"{D}/tasks?fresh=1")["tasks"] if x["title"] == "Agent idea"), {})
check("mcp create_task labels it for review", agent.get("labels") == ["agent"], res)
call("POST", f"{D}/task/delete", {"account": aid, "list": todo["href"], "href": agent["href"], "etag": agent["etag"]})
check("task deleted", "Agent idea" not in [x["title"] for x in call("GET", f"{D}/tasks?fresh=1")["tasks"]])

# --- live updates: a new mail reaches an open event stream through IDLE (or polling)
import queue  # noqa: E402
import smtplib  # noqa: E402
import threading  # noqa: E402

events = queue.Queue()


def listen():
    req = urllib.request.Request(BASE + "/api/events")
    try:
        with opener.open(req, timeout=120) as r:
            name = None
            for raw in r:
                line = raw.decode().strip()
                if line.startswith("event:"):
                    name = line[6:].strip()
                elif line.startswith("data:"):
                    events.put((name, json.loads(line[5:])))
    except Exception as exc:  # noqa: BLE001
        events.put(("error", str(exc)))


threading.Thread(target=listen, daemon=True).start()
first = events.get(timeout=20)
check("event stream says hello", first[0] == "hello", first)
time.sleep(3)   # let the IDLE watcher start
smtp = smtplib.SMTP("greenmail", 3025)
smtp.sendmail("ada@example.org", ["me@example.com"],
              b"From: ada@example.org\r\nTo: me@example.com\r\nSubject: Live one\r\n\r\nHello live\r\n")
smtp.quit()
started, got = time.time(), None
while time.time() - started < 50:
    try:
        name, data = events.get(timeout=5)
    except queue.Empty:
        continue
    if name == "mail" and data.get("folder") == "INBOX" and data.get("new"):
        got = data
        break
check("new mail pushed to the browser", got is not None, got)
print(f"     (pushed after {time.time() - started:.1f}s)")
st = call("GET", "/api/sync/status")
push = st["accounts"][0]["push"]["mode"]
check("watcher running", push in ("idle", "polling"), st["accounts"][0]["push"])
inbox_state = next((f for f in st["accounts"][0]["folders"] if f["folder"] == "INBOX"), {})
check("inbox fully cached", inbox_state.get("complete") and inbox_state.get("cached") == inbox_state.get("server"), inbox_state)
r = call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=5")
check("inbox list from cache has the live mail", r["items"] and r["items"][0]["subject"] == "Live one", [i["subject"] for i in r["items"]])
print(f"     (IDLE mode: {push})")

# --- office previews
rp = next(i for i in call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=50")["items"] if i["subject"] == "Report attached")
rpm = call("GET", f"/api/message?account={acc}&folder=INBOX&uid={rp['uid']}")
rwhere = urllib.parse.urlencode({"account": acc, "folder": "INBOX", "uid": rp["uid"]})
docx = next(a for a in rpm["attachments"] if a["filename"] == "minutes.docx")
xlsx = next(a for a in rpm["attachments"] if a["filename"] == "budget.xlsx")
d = call("GET", f"/api/plugins/attachment-preview/office?{rwhere}&part={docx['part']}")
check("word preview", d.get("kind") == "document" and d["blocks"][0]["runs"][0]["text"] == "Meeting minutes"
      and d["blocks"][-1] == {"t": "table", "rows": [["Who", "What"], ["Ada", "Tests"]]}, d)
x = call("GET", f"/api/plugins/attachment-preview/office?{rwhere}&part={xlsx['part']}")
check("excel preview", [sh["name"] for sh in x.get("sheets", [])] == ["Budget", "Notes"]
      and x["sheets"][0]["rows"] == [["Item", "Cost"], ["Laptop", "1200"], ["Desk", "350.5"]], x)
call("GET", f"/api/plugins/attachment-preview/office?{rwhere}&part={pdf['part']}", expect=415)

# --- phishing warnings
smtp = smtplib.SMTP("greenmail", 3025)
smtp.sendmail("service@paypa1.example", ["me@example.com"], "\r\n".join([
    "From: PayPal Service <service@paypa1.example>", "To: me@example.com", "Subject: Your account is limited",
    "Message-ID: <phish-1@paypa1.example>", "MIME-Version: 1.0", "Content-Type: text/html; charset=utf-8", "",
    '<p>Please <a href="https://login.evil.example/x">https://www.paypal.com/signin</a> to restore access.</p>', ""]).encode())
smtp.quit()
ph = None
for _ in range(20):
    ph = next((i for i in call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=50")["items"] if i["subject"] == "Your account is limited"), None)
    if ph:
        break
    time.sleep(1.5)
phm = call("GET", f"/api/message?account={acc}&folder=INBOX&uid={ph['uid']}")
warn = phm["plugins"].get("phishing-check") or {}
check("phishing: look-alike sender and deceptive link", warn.get("level") == "danger"
      and {"lookalike", "mismatch"} <= {w["kind"] for w in warn.get("warnings", [])}, warn)
check("phishing: quiet on normal mail", rpm["plugins"].get("phishing-check") is None, rpm["plugins"].get("phishing-check"))


# --- send later
def compose_form(body):
    return (f"--{boundary}\r\nContent-Disposition: form-data; name=\"message\"\r\n\r\n{json.dumps(body)}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"attachments\"; filename=\"later.txt\"\r\n"
            f"Content-Type: text/plain\r\n\r\nsent later\r\n--{boundary}--\r\n").encode()


def post_form(path, body):
    rq = urllib.request.Request(BASE + path, data=compose_form(body), method="POST",
                                headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "X-FukuMail": "1"})
    try:
        with opener.open(rq, timeout=60) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return {"status": e.code, "detail": e.read()[:200]}


r = post_form("/api/plugins/later/send", {"account": acc, "to": ["ada@example.org"], "subject": "Sent later", "text": "x", "send_at": int(time.time()) + 2})
check("send later: scheduled", r.get("ok") and r.get("id"), r)
r2 = post_form("/api/plugins/later/send", {"account": acc, "to": ["ada@example.org"], "subject": "Changed my mind", "text": "x",
                                          "send_at": int(time.time()) + 86400})
r3 = post_form("/api/plugins/later/send", {"account": acc, "to": ["ada@example.org"], "subject": "x", "text": "x", "send_at": int(time.time()) - 3600})
check("send later: refuses a past time", r3.get("status") == 400, r3)
its = call("GET", "/api/plugins/later/items")
check("send later: listed", {x["subject"] for x in its["sends"]} == {"Sent later", "Changed my mind"}, its)
ed = call("POST", f"/api/plugins/later/send/{r2['id']}/edit")
drafts_f = next(f["id"] for f in call("GET", "/api/folders")["accounts"][0]["folders"] if f["role"] == "drafts")
dl = call("GET", f"/api/messages?account={acc}&folder={drafts_f}")
check("send later: edit moves it back to Drafts", ed.get("ok") and any(i["subject"] == "Changed my mind" for i in dl["items"]), dl["total"])
started = time.time()
while time.time() - started < 75 and call("GET", "/api/plugins/later/items")["sends"]:
    time.sleep(3)
left = call("GET", "/api/plugins/later/items")["sends"]
check("send later: sent at its time", not left, left)
print(f"     (sent after {time.time() - started:.0f}s)")
sl = [i for i in call("GET", f"/api/messages?account={acc}&folder={sentf}&limit=50")["items"] if i["subject"] == "Sent later"]
check("send later: copy in Sent with its attachment", len(sl) == 1 and sl[0].get("has_attachments"), sl)

# --- undo send
u1 = post_form("/api/plugins/undo-send/hold", {"account": acc, "to": ["ada@example.org"], "subject": "Undo me", "text": "x", "undo_seconds": 5})
check("undo send: held for the chosen time", u1.get("ok") and u1.get("seconds") == 5 and u1["send_at"] >= time.time() + 3, u1)
check("undo send: taken back while waiting", call("POST", f"/api/plugins/undo-send/{u1['id']}/undo").get("ok"))
u2 = post_form("/api/plugins/undo-send/hold", {"account": acc, "to": ["ada@example.org"], "subject": "Held then sent", "text": "x",
                                               "undo_seconds": 7})       # 7 isn't a choice: the admin default (10)
check("undo send: an odd delay falls back to the default", u2.get("seconds") == 10, u2)
started = time.time()
while time.time() - started < 30 and call("GET", f"/api/plugins/undo-send/{u2['id']}")["status"] in ("waiting", "sending"):
    time.sleep(1)
st = call("GET", f"/api/plugins/undo-send/{u2['id']}")
check("undo send: sent when its time came", st["status"] == "sent" and time.time() - started >= 8, (st, round(time.time() - started)))
r = call("POST", f"/api/plugins/undo-send/{u2['id']}/undo", expect=409)
check("undo send: too late to undo once sent", "Too late" in r.get("detail", ""), r)
sent_subjects = [i["subject"] for i in call("GET", f"/api/messages?account={acc}&folder={sentf}&limit=50")["items"]]
check("undo send: only the one that wasn't undone went out", "Held then sent" in sent_subjects and "Undo me" not in sent_subjects,
      sent_subjects[:5])

# --- snooze
inbox_items =call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=50")["items"]
gr = next(i for i in inbox_items if i["subject"] == "Report attached")
call("POST", "/api/messages/flags", {"account": acc, "folder": "INBOX", "uids": [gr["uid"]], "add": ["\\Seen"]})
z = call("POST", "/api/plugins/later/snooze", {"account": acc, "folder": "INBOX", "uid": gr["uid"], "until": int(time.time()) + 3600})
check("snooze: snoozed", z.get("ok"), z)
fl = call("GET", "/api/folders")["accounts"][0]["folders"]
snz = next((f["id"] for f in fl if f["id"].split(f.get("delim") or "/")[-1] == "Snoozed"), None)
check("snooze: Snoozed folder made", snz is not None, [f["id"] for f in fl])
now_inbox = {i["subject"] for i in call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=50")["items"]}
check("snooze: gone from the Inbox", gr["subject"] not in now_inbox)
nz = call("POST", "/api/plugins/later/snooze", {"account": acc, "folder": "INBOX", "uid": 999999, "until": int(time.time()) + 3600}, expect=400)
w = call("POST", f"/api/plugins/later/snooze/{z['id']}/wake")
back = next((i for i in call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=50")["items"] if i["subject"] == gr["subject"]), None)
check("snooze: back in the Inbox, unread", w.get("found") and back and not back.get("seen"), (w, back and back.get("seen")))
check("snooze: nothing left", not call("GET", "/api/plugins/later/items")["snoozes"])

# --- push notifications
k = call("GET", "/api/plugins/push/key")
check("push: a VAPID public key", len(k.get("public_key", "")) == 87, k)
call("POST", "/api/plugins/push/subscribe", {"endpoint": "http://push.example.com/x", "keys": {"p256dh": "x", "auth": "y"}}, expect=400)
call("POST", "/api/plugins/push/subscribe", {"endpoint": "https://push.example.com/x", "keys": {"p256dh": "x", "auth": "y"}}, expect=400)
call("POST", "/api/plugins/push/test", expect=400)

# A 3 MB attachment is spooled to a temporary file on the way in: under the read-only root
# of docker-compose.yml that has to land in the /tmp tmpfs.
big = os.urandom(3 * 1024 * 1024)
body = {"account": acc, "to": ["ada@example.org"], "subject": "Big attachment", "text": "x"}
data = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"message\"\r\n\r\n{json.dumps(body)}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"attachments\"; filename=\"big.bin\"\r\n"
        "Content-Type: application/octet-stream\r\n\r\n").encode() + big + f"\r\n--{boundary}--\r\n".encode()
rq = urllib.request.Request(BASE + "/api/send", data=data, method="POST",
                            headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "X-FukuMail": "1"})
with opener.open(rq, timeout=120) as resp:
    check("a 3 MB attachment goes out (spooled to /tmp under a read-only root)", json.loads(resp.read()).get("ok"))

# --- backup (admin only)
call("GET", "/api/plugins/backup/", expect=401)
admin_pw = next((ln.split("=", 1)[1].strip() for ln in open("/e2e/test.env") if ln.startswith("ADMIN_PASSWORD=")), "")
call("POST", "/api/admin/login", {"password": admin_pw})
call("PUT", "/api/admin/config", {"api": {"tokens": "counts"}})
check("the admin's Counts only limit lowers every token", bearer("GET", "/api/folders", reader) == 403
      and bearer("GET", "/api/unread", reader) == 200)
refused = call("POST", "/api/tokens", {"name": "x", "access": "read"}, expect=400)
check("people may then make only Counts only tokens", refused.get("detail", "").startswith("Your administrator allows only"), refused)
call("DELETE", "/api/admin/config/overrides?section=api")
check("lifting it gives tokens their level back", bearer("GET", "/api/folders", reader) == 200)
b = call("POST", "/api/plugins/backup/run")
check("backup: made and checked", b.get("ok") and b["backup"]["name"].endswith(".db.gz") and b["backup"]["size"] > 1000, b)
lb = call("GET", "/api/plugins/backup/")
# The nightly one may be there too: the plugin makes it a minute after start-up when it's past its hour.
check("backup: listed, newest first", lb["backups"] and lb["backups"][0]["name"] == b["backup"]["name"], lb)
call("PUT", "/api/admin/plugins/backup", {"settings": {"folder": "/tmp/elsewhere"}})
b2 = call("POST", "/api/plugins/backup/run")
lb = call("GET", "/api/plugins/backup/")
check("backup: into a folder of the admin's choice", lb["folder"] == "/tmp/elsewhere" and lb["backups"][0]["name"] == b2["backup"]["name"], lb)
call("PUT", "/api/admin/plugins/backup", {"settings": {"folder": "/not-mounted"}})
bad = call("POST", "/api/plugins/backup/run", expect=400)
check("backup: a folder that isn't mounted is refused with the fix", "Mount a folder there" in str(bad), bad)
call("PUT", "/api/admin/plugins/backup", {"settings": {"folder": ""}})

# --- new version check (off by default; admin only)
off = call("GET", "/api/admin/overview")
check("update check: off by default, so no notice", not any(n["plugin"] == "update-check" for n in off.get("notices", [])), off.get("notices"))
call("POST", "/api/plugins/update-check/check", expect=404)    # the core refuses a plugin that is off
call("PUT", "/api/admin/plugins/update-check", {"enabled": True, "settings": {
    "source": "http://feeds:8000/tags.json", "allow_private": False, "show_to_users": True}})
r = call("POST", "/api/plugins/update-check/check")
check("update check: a private tags address is refused unless allowed", r.get("error") and "private" in r["error"], r)
call("PUT", "/api/admin/plugins/update-check", {"settings": {"allow_private": True}})
r = call("POST", "/api/plugins/update-check/check")
check("update check: the newest release tag, pre-releases skipped", r.get("latest") == "99.0.0" and not r.get("error"), r)
ov = call("GET", "/api/admin/overview")
check("update check: Admin → Welcome says a new version is out",
      any(n["title"] == "FukuMail 99.0.0 is out" and "git pull" in n["text"] for n in ov["notices"]), ov["notices"])
check("update check: Admin → Welcome has Check now",
      any(n.get("action") == {"label": "Check now", "post": "/api/plugins/update-check/check"} for n in ov["notices"]), ov["notices"])
me = call("GET", "/api/me")
check("update check: people are told too when the admin allows it",
      any(n["title"] == "FukuMail 99.0.0 is out" for n in me.get("notices", [])), me.get("notices"))
check("update check: ...without a button", not any("action" in n for n in me.get("notices", [])), me.get("notices"))
call("PUT", "/api/admin/plugins/update-check", {"enabled": False})
check("update check: off again, nobody is told", not call("GET", "/api/me").get("notices"))

# --- Admin → Welcome: mail sync, per account ------------------------------------
sync_ov = ov["sync"]
mine = next((a for a in sync_ov["accounts"] if a["email"] == "me@example.com"), None)
check("admin sync: the test account is listed", mine is not None, sync_ov)
check("admin sync: its folders are cached and it was synced",
      bool(mine) and mine["folders"] >= 1 and mine["synced_at"] and not mine["error"], mine)
check("admin sync: how often, and the write-ahead log's size",
      sync_ov["active_seconds"] >= 30 and isinstance(ov["wal_bytes"], int) and ov["wal_warn_bytes"] > 0,
      {k: sync_ov[k] for k in ("active_seconds", "background_minutes", "push")})

# --- a folder deleted from another mail client is forgotten by the next sync round ---
import imaplib  # noqa: E402


def folder_cached(name):
    return next((f for f in call("GET", "/api/sync/status")["accounts"][0]["folders"] if f["folder"] == name), None)


GONE = "Gone elsewhere"
gone_q = urllib.parse.quote(GONE)
im = imaplib.IMAP4("greenmail", 3143)
im.login("me@example.com", "pw")
im.create(f'"{GONE}"')
im.append(f'"{GONE}"', None, None,
          b"From: Ada <ada@example.org>\r\nTo: me@example.com\r\nSubject: Quixotic plans\r\n\r\nOld project notes\r\n")
call("GET", f"/api/messages?account={acc}&folder={gone_q}")      # opening it asks the sync to cache it
end = time.time() + 40
while time.time() < end and not (folder_cached(GONE) or {}).get("cached"):
    time.sleep(2)
check("deleted elsewhere: the folder was cached first", (folder_cached(GONE) or {}).get("cached") == 1, folder_cached(GONE))
found = call("GET", "/api/messages?folder=__all__&q=quixotic")
check("deleted elsewhere: search finds its mail while it exists", found["total"] == 1, found["total"])
im.delete(f'"{GONE}"')
im.logout()
call("PUT", "/api/admin/config", {"sync": {"active_seconds": 30}})   # a round every 30 s, not every 2 minutes
threading.Thread(target=listen, daemon=True).start()                 # a page open, so the account counts as active
end = time.time() + 90
while time.time() < end and folder_cached(GONE):
    time.sleep(3)
check("deleted elsewhere: the next round forgets the folder", folder_cached(GONE) is None, folder_cached(GONE))
found = call("GET", "/api/messages?folder=__all__&q=quixotic")
check("deleted elsewhere: search no longer finds its mail", found["total"] == 0, [i["subject"] for i in found["items"]])
check("deleted elsewhere: other folders are kept", (folder_cached("INBOX") or {}).get("cached", 0) >= 1, folder_cached("INBOX"))
call("DELETE", "/api/admin/config/overrides?section=sync")

# --- loading fast: caching, versioned modules, compression --------------------------
release = call("GET", "/api/public-config")["version"]
# Static addresses carry the build: the release plus a hash of the app's files.
ver = re.search(r'/static/css/base\.css\?v=([\w.-]+)"', opener.open(BASE + "/login", timeout=30).read().decode()).group(1)
check("static: the build is the release plus a hash of the files", re.fullmatch(re.escape(release) + r"-[0-9a-f]{10}", ver), ver)


def fetch(path, headers=None):
    req = urllib.request.Request(BASE + path, headers=headers or {})
    try:
        with opener.open(req, timeout=30) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


st, h, body = fetch(f"/static/js/app.js?v={ver}")
check("static: a versioned file is cached for a year", st == 200 and "immutable" in h.get("Cache-Control", ""), h.get("Cache-Control"))
check("static: its imports carry the same version", f"from './api.js?v={ver}'" in body.decode() and "from './api.js'" not in body.decode())
st, h, _ = fetch("/static/js/app.js")
etag = h.get("ETag")
check("static: an unversioned file is checked each time", st == 200 and h.get("Cache-Control") == "no-cache" and etag, (h.get("Cache-Control"), etag))
st, _, _ = fetch("/static/js/app.js", {"If-None-Match": etag})
check("static: unchanged, it answers 304", st == 304, st)
st, h, _ = fetch(f"/static/css/app.css?v={ver}")
check("static: versioned CSS is cached for a year", "immutable" in h.get("Cache-Control", ""), h.get("Cache-Control"))
script = next(p["script"] for p in call("GET", "/api/me")["plugins"] if p.get("script"))
st, h, _ = fetch(script)
check("plugins: a file at its current version is cached for a year", "?v=" in script and st == 200 and "immutable" in h.get("Cache-Control", ""),
      (script, h.get("Cache-Control")))
st, h, _ = fetch(script.split("?")[0])
check("plugins: without a version it is checked each time", st == 200 and h.get("Cache-Control") == "no-cache", h.get("Cache-Control"))
st, h, _ = fetch("/static/js/../../fukumail/main.py")
check("static: no way out of the static folder", st == 404, st)
st, h, zipped = fetch(f"/static/js/app.js?v={ver}", {"Accept-Encoding": "gzip"})
check("gzip: JavaScript is compressed", h.get("Content-Encoding") == "gzip" and len(zipped) < len(body) / 2,
      (h.get("Content-Encoding"), len(zipped), len(body)))
st, h, _ = fetch("/api/messages?folder=INBOX", {"Accept-Encoding": "gzip"})
check("gzip: mail lists are compressed", h.get("Content-Encoding") == "gzip", h.get("Content-Encoding"))
with opener.open(urllib.request.Request(BASE + "/api/events", headers={"Accept-Encoding": "gzip"}), timeout=20) as r:
    first_line = r.readline().decode(errors="replace")
    check("gzip: live events stay uncompressed and arrive at once",
          r.headers.get("Content-Encoding") is None and first_line.startswith(("retry:", "event:", "data:", ":")),
          (r.headers.get("Content-Encoding"), first_line[:40]))

# --- screener: first-time senders wait under New senders --------------------------
SC = "/api/plugins/screener"


def deliver(sender, subject):
    with smtplib.SMTP("greenmail", 3025) as s:
        s.sendmail(sender, ["me@example.com"], f"From: {sender}\r\nTo: me@example.com\r\nSubject: {subject}\r\n\r\nHi\r\n".encode())


def until(fn, secs=40):
    end = time.time() + secs
    while time.time() < end:
        call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=5")      # a page sync, as a browser would
        got = fn()
        if got:
            return got
        time.sleep(2)
    return fn()


def inbox_has(subject):
    return any(i["subject"] == subject for i in call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=30")["items"])


def waiting_for(email):
    return next((s for s in call("GET", f"{SC}/state")["waiting"] if s["email"] == email), None)


check("screener: off until turned on", call("GET", f"{SC}/state").get("on") is False)
check("screener: turns on", call("PUT", f"{SC}/me", {"on": True}).get("on") is True)
deliver("stranger@unknown.example", "Screen me")
held = until(lambda: waiting_for("stranger@unknown.example"))
check("screener: a first-time sender waits", held and held["messages"][0]["subject"] == "Screen me", held)
check("screener: ...and is not in the Inbox", not inbox_has("Screen me"))
if held:
    m = held["messages"][0]
    c = call("GET", f"{SC}/check?account={m['account']}&folder={quote(m['folder'])}&uid={m['uid']}")
    check("screener: sender checks for the decision", "auth_level" in c and "phishing" in c, c)
deliver("ada@example.org", "From a known sender")
check("screener: a known sender goes to the Inbox", until(lambda: inbox_has("From a known sender")))
r = call("POST", f"{SC}/decide", {"email": "stranger@unknown.example", "decision": "in"})
check("screener: let in moves their mail to the Inbox", r.get("moved") == 1 and inbox_has("Screen me"), r)
deliver("stranger@unknown.example", "Second one")
check("screener: once let in, they stay in the Inbox", until(lambda: inbox_has("Second one")))
deliver("pest@unknown.example", "Buy now")
check("screener: another stranger waits", until(lambda: waiting_for("pest@unknown.example")))
r = call("POST", f"{SC}/decide", {"email": "pest@unknown.example", "decision": "out"})
rules = [x["name"] for x in call("GET", "/api/plugins/sieve/state")["model"]["rules"]]
check("screener: screen out adds a server filter", r.get("filter") is True and "Screened out: pest@unknown.example" in rules, (r, rules))
check("screener: ...and nobody waits", not waiting_for("pest@unknown.example"))
r = call("POST", f"{SC}/forget", {"email": "pest@unknown.example", "undo": True})
rules = [x["name"] for x in call("GET", "/api/plugins/sieve/state")["model"]["rules"]]
check("screener: undo removes the filter and brings the mail back", r.get("back") == 1 and not any(n.startswith("Screened out") for n in rules)
      and waiting_for("pest@unknown.example"), (r, rules))
check("screener: refuses a bad address", call("POST", f"{SC}/decide", {"email": "nope", "decision": "in"}, expect=400) is not None)
check("screener: refuses an unknown decision", call("POST", f"{SC}/decide", {"email": "a@b.org", "decision": "maybe"}, expect=400) is not None)
tools = [t["name"] for t in mcp("tools/list")["result"]["tools"]]
check("screener: MCP tools", {"list_new_senders", "screen_sender"} <= set(tools))
call("POST", f"{SC}/forget", {"email": "stranger@unknown.example"})
check("screener: turns off", call("PUT", f"{SC}/me", {"on": False}).get("on") is False)

# --- mute a conversation: it leaves the Inbox, and new replies skip it --------------
MU = "/api/plugins/mute"


def deliver_thread(subject, msgid, reply_to=None):
    refs = f"In-Reply-To: {reply_to}\r\nReferences: {reply_to}\r\n" if reply_to else ""
    with smtplib.SMTP("greenmail", 3025) as s:
        s.sendmail("ann@friends.example", ["me@example.com"],
                   f"From: ann@friends.example\r\nTo: me@example.com\r\nSubject: {subject}\r\nMessage-ID: {msgid}\r\n{refs}\r\nHi\r\n".encode())


def inbox_item(subject):
    return next((i for i in call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=30")["items"] if i["subject"] == subject), None)


deliver_thread("Party plans", "<party-1@friends.example>")
first = until(lambda: inbox_item("Party plans"))
check("mute: the conversation arrives", first, first)
view = call("GET", f"/api/message?account={acc}&folder=INBOX&uid={first['uid']}") if first else {}
check("mute: the reader knows it isn't muted", view.get("plugins", {}).get("mute") == {"thread": "<party-1@friends.example>", "muted": False},
      view.get("plugins", {}).get("mute"))
r = call("POST", f"{MU}/mute", {"account": acc, "folder": "INBOX", "uid": first["uid"]}) if first else {}
check("mute: muting archives it", r.get("archived") == 1 and not inbox_item("Party plans"), r)
check("mute: listed in Settings", [m["subject"] for m in call("GET", f"{MU}/muted")["muted"]] == ["Party plans"])
deliver_thread("Re: Party plans", "<party-2@friends.example>", "<party-1@friends.example>")
deliver("ann@friends.example", "Not muted")
check("mute: other mail still comes to the Inbox", until(lambda: inbox_has("Not muted")))
time.sleep(3)
check("mute: a new reply skips the Inbox", not until(lambda: inbox_item("Re: Party plans"), secs=6))
chosen = call("GET", "/api/me")["prefs"]["folder_actions"][str(acc)]["archive"]      # the person's archive folder
in_archive = [i for i in call("GET", f"/api/messages?account={acc}&folder={quote(chosen)}&limit=50")["items"] if "Party plans" in i["subject"]]
check("mute: ...it waits in Archive, unread", len(in_archive) == 2 and any(i["subject"] == "Re: Party plans" and not i.get("seen") for i in in_archive),
      in_archive)
r = call("POST", f"{MU}/unmute", {"thread": "<party-1@friends.example>", "undo": True})
check("mute: Undo brings back what muting archived", r.get("back") == 1 and until(lambda: inbox_item("Party plans")), r)
call("POST", f"{MU}/unmute", {"thread": "<party-1@friends.example>"}, expect=404)
call("POST", f"{MU}/mute", {"account": acc, "folder": "INBOX"}, expect=400)
check("mute: MCP tool", "mute_conversation" in tools)

# --- pin to top: a pinned message is listed first until it is unpinned ------------------
PN = "/api/plugins/pin"
party = until(lambda: inbox_item("Party plans"))
call("POST", f"{PN}/pin", {"account": acc, "folder": "INBOX", "uid": party["uid"]})
view = call("GET", f"/api/message?account={acc}&folder=INBOX&uid={party['uid']}")
check("pin: the reader knows it is pinned", view.get("plugins", {}).get("pin") == {"pinned": True}, view.get("plugins", {}).get("pin"))
pinned = call("GET", f"{PN}/pinned?account={acc}&folder=INBOX")["items"]
check("pin: listed for its folder", [i["subject"] for i in pinned] == ["Party plans"], pinned)
check("pin: not in another folder", call("GET", f"{PN}/pinned?account={acc}&folder={quote(chosen)}")["items"] == [])
call("POST", f"{PN}/pin", {"account": acc, "folder": "INBOX", "uid": party["uid"], "pinned": False})
check("pin: unpinned", call("GET", f"{PN}/pinned?account={acc}&folder=INBOX")["items"] == [])
call("POST", f"{PN}/pin", {"account": acc, "folder": "INBOX"}, expect=400)
call("POST", f"{PN}/pin", {"account": acc, "folder": "INBOX", "uid": 999999}, expect=404)
check("pin: MCP tools", {"pin_message", "list_pinned"} <= set(tools))

# --- VIP senders: a short list per person -------------------------------------------------
VP = "/api/plugins/vip"
check("vip: none at first", call("GET", f"{VP}/")["vips"] == [])
view = call("GET", f"/api/message?account={acc}&folder=INBOX&uid={party['uid']}")
check("vip: the reader knows the sender isn't one", view.get("plugins", {}).get("vip") == {"email": "ann@friends.example", "vip": False},
      view.get("plugins", {}).get("vip"))
r = call("POST", f"{VP}/set", {"email": "Ann@Friends.example", "name": "Ann"})
check("vip: added, lower-case", r == {"ok": True, "email": "ann@friends.example", "vip": True}, r)
view = call("GET", f"/api/message?account={acc}&folder=INBOX&uid={party['uid']}")
check("vip: the reader says so", view.get("plugins", {}).get("vip", {}).get("vip") is True)
found = call("GET", f"/api/messages?folder=__unified__&q={quote('from:ann@friends.example')}&limit=50")["items"]
check("vip: the VIP view finds their mail", any(i["subject"] == "Party plans" for i in found), [i["subject"] for i in found])
check("vip: only VIPs notify", call("POST", f"{VP}/settings", {"push_only": True}).get("push_only") is True
      and call("GET", f"{VP}/")["push_only"] is True)
call("POST", f"{VP}/settings", {"push_only": False})
call("POST", f"{VP}/set", {"email": "not an address"}, expect=400)
call("POST", f"{VP}/set", {"email": "ann@friends.example", "vip": False})
call("POST", f"{VP}/set", {"email": "ann@friends.example", "vip": False}, expect=404)
check("vip: removed", call("GET", f"{VP}/")["vips"] == [])
check("vip: MCP tools", {"list_vips", "set_vip"} <= set(tools))

# --- tracker stats: scan the Inbox, count pixels and tagged links ------------------
TS = "/api/plugins/tracker-stats"
with smtplib.SMTP("greenmail", 3025) as s:
    s.sendmail("news@shop.example", ["me@example.com"], (
        "From: Shop <news@shop.example>\r\nTo: me@example.com\r\nSubject: Tracked offer\r\nMessage-ID: <tracked-1@shop.example>\r\n"
        "MIME-Version: 1.0\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
        '<p>Hi <a href="https://shop.example/?utm_source=mail&id=1">deal</a></p>'
        '<img src="https://open.list-manage.com/track/open.php?u=1" width="1" height="1">\r\n').encode())
st = call("GET", f"{TS}/state")
check("tracker stats: waits for a scan", st.get("blocker") is True and st.get("started") is False, st)
check("tracker stats: scan starts", call("POST", f"{TS}/scan").get("started") is True)
end = time.time() + 90
while time.time() < end:
    call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=5")
    s_ = call("GET", f"{TS}/stats?period=all")
    if not s_["scanning"] and s_["progress"]["total"] and any(c["name"] == "Mailchimp" for c in s_["companies"]):
        break
    time.sleep(3)
check("tracker stats: the whole Inbox is checked", s_["progress"]["done"] == s_["progress"]["total"] > 0, s_["progress"])
check("tracker stats: pixel, company, server and sender found",
      s_["pixels"] >= 1 and any(c["name"] == "Mailchimp" for c in s_["companies"])
      and any(h["host"] == "open.list-manage.com" for h in s_["hosts"]) and any(x["email"] == "news@shop.example" for x in s_["senders"]), s_)
check("tracker stats: tagged links counted", s_["links"] >= 1, s_["links"])
check("tracker stats: opening it didn't mark it read",
      any(i["subject"] == "Tracked offer" and not i.get("seen") for i in call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=50")["items"]))
check("tracker stats: refuses an unknown period", call("GET", f"{TS}/stats?period=forever", expect=400) is not None)
lt = call("GET", f"{TS}/latest?email=news@shop.example")
check("tracker stats: finds a sender's latest message", lt.get("folder") == "INBOX" and lt.get("uid"), lt)
check("tracker stats: all folders but Sent, Drafts and Trash", call("PUT", f"{TS}/scope", {"scope": "all"}).get("scope") == "all")
check("tracker stats: refuses an unknown scope", call("PUT", f"{TS}/scope", {"scope": "everything"}, expect=400) is not None)
check("tracker stats: a year as the period", call("GET", f"{TS}/stats?period={time.localtime().tm_year}").get("checked", 0) >= 1)
tools = [t["name"] for t in mcp("tools/list")["result"]["tools"]]
check("tracker stats: MCP tool", "tracker_stats" in tools, tools)
call("PUT", f"{TS}/scope", {"scope": "inbox"})
check("tracker stats: rules are current", call("GET", f"{TS}/state").get("new_rules") is False)
again = call("POST", f"{TS}/again")
check("tracker stats: check again starts over", again["progress"]["done"] < again["progress"]["total"], again["progress"])
end = time.time() + 90
while time.time() < end:
    s_ = call("GET", f"{TS}/stats?period=all")
    if not s_["scanning"]:
        break
    time.sleep(3)
check("tracker stats: checked again, same findings", not s_["scanning"] and any(c["name"] == "Mailchimp" for c in s_["companies"]), s_)

# --- junk report: scan Junk, read links, senders and servers, share without anything personal ---
import email.utils  # noqa: E402

JS = "/api/plugins/junk-stats"
check("junk report: waits for a scan", call("GET", f"{JS}/stats").get("started") is False)
im = imaplib.IMAP4("greenmail", 3143)
im.login("me@example.com", "pw")
im.append(junk, None, None, (
    "Received: from vps.cheaphost.example (vps.cheaphost.example [45.83.12.7]) by mx.example.com\r\n"
    "Authentication-Results: mx.example.com; spf=fail; dkim=none; dmarc=fail (p=reject)\r\n"
    "From: Bank <alert@bank-secure.example>\r\nTo: me@example.com\r\nSubject: Verify now\r\nMessage-ID: <spam-1@bank-secure.example>\r\n"
    f"Date: {email.utils.formatdate()}\r\nMIME-Version: 1.0\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
    '<a href="https://login.bank-secure.example/v">Verify</a> <a href="mailto:x@example.com">mail</a>\r\n').encode())
im.append(junk, None, None, (                     # from someone you know, and genuine: "maybe not spam"
    "Authentication-Results: mx.example.com; spf=pass; dkim=pass; dmarc=pass\r\n"
    "From: Ann <ann@friends.example>\r\nTo: me@example.com\r\nSubject: Win a prize\r\nMessage-ID: <prize-1@friends.example>\r\n"
    f"Date: {email.utils.formatdate()}\r\nContent-Type: text/plain\r\n\r\nClick here\r\n").encode())
im.logout()
check("junk report: scan starts", call("POST", f"{JS}/scan").get("started") is True)
end = time.time() + 90
while time.time() < end:
    j_ = call("GET", f"{JS}/stats?period=7d")
    if not j_["scanning"] and j_["junk"]:
        break
    time.sleep(3)
check("junk report: the spam is counted", j_["junk"] >= 1 and j_["spoofed"] >= 1, j_)
check("junk report: link domain, sender domain and server",
      any(d["domain"] == "bank-secure.example" for d in j_["link_domains"])
      and any(d["domain"] == "bank-secure.example" and d["failed"] for d in j_["sender_domains"])
      and any(x["server"] == "cheaphost.example" for x in j_["relays"]), j_)
maybe_ = [x["email"] for x in j_.get("maybe_not_spam", [])]
check("junk report: maybe not spam lists a sender you know", "ann@friends.example" in maybe_, maybe_)
call("POST", f"{JS}/hide", {"email": "ann@friends.example", "name": "Ann"})
j2 = call("GET", f"{JS}/stats?period=7d")
check("junk report: It's junk hides them for good",
      "ann@friends.example" not in [x["email"] for x in j2["maybe_not_spam"]]
      and [x["email"] for x in j2["maybe_hidden"]] == ["ann@friends.example"], j2.get("maybe_hidden"))
check("junk report: ...and the mail stays in Junk",
      any(i["subject"] == "Win a prize" for i in call("GET", f"/api/messages?account={acc}&folder={quote(junk)}&limit=50")["items"]))
call("POST", f"{JS}/hide", {"email": "ann@friends.example", "hide": False})
check("junk report: Show again brings them back", "ann@friends.example" in [x["email"] for x in call("GET", f"{JS}/stats?period=7d")["maybe_not_spam"]])
call("POST", f"{JS}/hide", {"email": "ann@friends.example", "hide": False}, expect=404)
call("POST", f"{JS}/hide", {"email": "nobody"}, expect=400)
check("junk report: refuses an unknown period", call("GET", f"{JS}/stats?period=forever", expect=400) is not None)
md = call("GET", f"{JS}/share?period=7d&format=md", raw=True)
check("junk report: shared text has the spam, defanged, and nothing of mine",
      "bank-secure[.]example" in md and "me@example.com" not in md and "Verify now" not in md, md[:300])
check("junk report: blocklist", "bank-secure.example" in call("GET", f"{JS}/share?period=7d&format=txt", raw=True))
check("junk report: refuses an unknown format", call("GET", f"{JS}/share?format=exe", expect=400) is not None)
link = call("POST", f"{JS}/shared", {"period": "7d"})
check("junk report: public link made", bool(link.get("token")) and len(link.get("links", [])) == 1, link)
with urllib.request.urlopen(BASE + f"{JS}/public/{link['token']}", timeout=30) as r:      # no cookies: anyone
    page_, csp = r.read().decode(), r.headers.get("Content-Security-Policy", "")
check("junk report: anyone with the link sees it, locked down",
      "bank-secure[.]example" in page_ and "me@example.com" not in page_ and "default-src 'none'" in csp, csp)
call("DELETE", f"{JS}/shared/{link['token']}")
try:
    urllib.request.urlopen(BASE + f"{JS}/public/{link['token']}", timeout=30)
    gone_ = 200
except urllib.error.HTTPError as e:
    gone_ = e.code
check("junk report: a revoked link is gone", gone_ == 404, gone_)
check("junk report: no filter for a domain spammers only pretend to be",
      "pretend" in str(call("POST", f"{JS}/rule", {"domain": "bank-secure.example"}, expect=400)))
check("junk report: my address gets spam", any(a["address"] == "me@example.com" for a in j_["addresses"]), j_.get("addresses"))
check("junk report: MCP tool", "junk_stats" in [t["name"] for t in mcp("tools/list")["result"]["tools"]])

# --- a hostile message nested 3000 parts deep: it opens, with a notice (it was a 500) --
deep = ""
for i in range(3000):
    deep += f'Content-Type: multipart/mixed; boundary="n{i}"\r\n\r\n--n{i}\r\n'
deep += "Content-Type: text/plain\r\n\r\nhi\r\n" + "".join(f"--n{i}--\r\n" for i in reversed(range(3000)))
with smtplib.SMTP("greenmail", 3025) as s:
    s.sendmail("mallory@example.org", ["me@example.com"],
               ("From: mallory@example.org\r\nTo: me@example.com\r\nSubject: Nested deep\r\nMIME-Version: 1.0\r\n" + deep).encode())
hit = None
for _ in range(20):
    hit = next((i for i in call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=20")["items"] if i["subject"] == "Nested deep"), None)
    if hit:
        break
    time.sleep(1)
msg = call("GET", f"/api/message?account={acc}&folder=INBOX&uid={hit['uid']}") if hit else {}
check("a message nested thousands of parts deep opens with a notice", "nested too deeply" in str(msg.get("text")), str(msg)[:300])

# --- signing out (last: it ends the session) -------------------------------------
call("GET", "/api/me")
with opener.open(urllib.request.Request(BASE + "/api/logout", data=b"", method="POST", headers={"X-FukuMail": "1"}), timeout=30) as r:
    check("sign out: tells the browser to drop cached files", r.headers.get("Clear-Site-Data") == '"cache"', r.headers.get("Clear-Site-Data"))
gone = call("GET", "/api/me", expect=401)
check("sign out: the session is gone", isinstance(gone, dict) and gone.get("detail") == "Not signed in", gone)

print("\n" + ("ALL GOOD" if not fails else f"{len(fails)} FAILED"))
annotate()
sys.exit(1 if fails else 0)
