"""The upgrade check, in two halves (scripts/test.sh upgrade).

`before` runs against the last release: it signs in, tags a message and makes an API token,
and writes what it needs to find them again into /state/state.json. `after` runs against this
tree, started on the same data: the session, the tag, the token and the stored mail password
(listing folders signs in to the mail server with it) must all still work.

It uses only API calls that every release since 0.35 has, so it keeps working as the API grows.
"""
import json
import sys
import urllib.error
import urllib.request

BASE = "http://fukumail:8780"
STATE = "/state/state.json"
fails = []


def call(method, path, body=None, cookie=None, token=None):
    headers = {"Content-Type": "application/json", "X-FukuMail": "1"}
    if cookie:
        headers["Cookie"] = cookie
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None,
                                 method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}"), r.headers
    except urllib.error.HTTPError as e:
        return e.code, {"detail": e.read()[:200].decode("utf-8", "replace")}, e.headers


def check(name, ok, detail=""):
    print(("ok  " if ok else "FAIL") + " " + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def before():
    status, me, headers = call("POST", "/api/login", {"email": "me@example.com", "password": "pw"})
    check("before: signed in to the last release", status == 200, me)
    cookie = "; ".join(c.split(";", 1)[0] for c in headers.get_all("Set-Cookie") or [])
    _, folders, _ = call("GET", "/api/folders", cookie=cookie)
    acc = folders["accounts"][0]["id"]
    _, listed, _ = call("GET", f"/api/messages?account={acc}&folder=INBOX&limit=5", cookie=cookie)
    uid = listed["items"][0]["uid"]
    status, tagged, _ = call("POST", "/api/messages/tags", {"account": acc, "folder": "INBOX", "uids": [uid], "add": ["Kept"]},
                             cookie=cookie)
    check("before: a message tagged", status == 200, tagged)
    status, made, _ = call("POST", "/api/tokens", {"name": "upgrade", "access": "read", "days": 30}, cookie=cookie)
    check("before: an API token made", status == 200 and made.get("token"), made)
    with open(STATE, "w") as fh:
        json.dump({"cookie": cookie, "token": made.get("token"), "account": acc, "uid": uid}, fh)


def after():
    with open(STATE) as fh:
        st = json.load(fh)
    status, me, _ = call("GET", "/api/me", cookie=st["cookie"])
    check("after: the session from the last release still signs in", status == 200 and me.get("user", {}).get("email") == "me@example.com", status)
    status, folders, _ = call("GET", "/api/folders", cookie=st["cookie"])
    check("after: the stored mail password still opens the mailbox",
          status == 200 and not folders["accounts"][0].get("error") and folders["accounts"][0]["folders"], folders)
    _, listed, _ = call("GET", f"/api/messages?account={st['account']}&folder=INBOX&limit=50", cookie=st["cookie"])
    item = next((i for i in listed.get("items", []) if i["uid"] == st["uid"]), {})
    _, tags, _ = call("GET", "/api/tags", cookie=st["cookie"])
    kept = next((t["id"] for t in tags.get("tags", []) if t["name"] == "Kept"), None)
    check("after: the tag is still on the message", kept is not None and kept in item.get("tags", []), (kept, item.get("tags")))
    status, _, _ = call("GET", "/api/folders", token=st["token"])
    check("after: the API token from the last release still works", status == 200, status)


{"before": before, "after": after}[sys.argv[1]]()
print("\n" + ("ALL GOOD" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
