"""Push notifications: a notification on your phone or computer when new mail reaches the
Inbox, even with FukuMail closed.

Standard Web Push: the browser gives FukuMail an address at its push service (Google,
Mozilla, Apple, Microsoft). FukuMail encrypts each notification for that one browser
(RFC 8291, aes128gcm) and signs the request with its own VAPID key (RFC 8292), made on
first use and stored encrypted with APP_SECRET. The push service can't read the content.

Browsers allow this only on HTTPS (or localhost), with the service worker running.
"""
import base64
import hashlib
import hmac
import http.client
import json
import os
import struct
import threading
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Depends, HTTPException

from fukumail import db, net, security
from fukumail.plugins import plugins
from fukumail.security import browser_user, current_user

SCHEMA = """
CREATE TABLE IF NOT EXISTS plugin_push_subs (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    created INTEGER NOT NULL,
    last_ok INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS plugin_push_keys (
    name TEXT PRIMARY KEY,
    value BLOB NOT NULL
);
"""

RECENT = 6 * 3600          # only messages dated within this are announced (not a first sync of old mail)
MAX_FAILURES = 10          # a subscription that keeps failing is dropped


def b64u(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text):
    text = str(text or "")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _hkdf_extract(salt, ikm):
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def _hkdf_expand(prk, info, length):
    out, block, n = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([n]), hashlib.sha256).digest()
        out += block
        n += 1
    return out[:length]


def _raw_public(key):
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def encrypt(payload, p256dh, auth, salt=None, server_key=None):
    """Encrypt `payload` (bytes) for one browser: the aes128gcm body of RFC 8291."""
    ua_public = unb64u(p256dh)
    auth_secret = unb64u(auth)
    if len(ua_public) != 65 or len(auth_secret) < 16:
        raise ValueError("bad subscription keys")
    server_key = server_key or ec.generate_private_key(ec.SECP256R1())
    as_public = _raw_public(server_key)
    shared = server_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public))
    ikm = _hkdf_expand(_hkdf_extract(auth_secret, shared), b"WebPush: info\x00" + ua_public + as_public, 32)
    salt = salt or os.urandom(16)
    prk = _hkdf_extract(salt, ikm)
    cek = _hkdf_expand(prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf_expand(prk, b"Content-Encoding: nonce\x00", 12)
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)       # \x02: the last (only) record
    return salt + struct.pack(">IB", 4096, len(as_public)) + as_public + body


def vapid_header(key, endpoint, subject, now=None):
    """The Authorization header proving which server sends (RFC 8292)."""
    parts = urlsplit(endpoint)
    claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": int(now or time.time()) + 12 * 3600, "sub": subject}
    signing = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode()) + "." + \
        b64u(json.dumps(claims, separators=(",", ":")).encode())
    r, s = decode_dss_signature(key.sign(signing.encode("ascii"), ec.ECDSA(hashes.SHA256())))
    jwt = signing + "." + b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={jwt}, k={b64u(_raw_public(key))}"


def check_endpoint(endpoint):
    try:
        good = net.split(str(endpoint or ""))[0].scheme == "https" and len(endpoint) <= 1000
    except net.BlockedAddress:
        good = False
    if not good:
        raise HTTPException(400, "This isn't a push address FukuMail can use")
    return endpoint


def notification(rows, show_content=True):
    """What one push says, for the new messages `rows` (newest first)."""
    n = len(rows)
    if not show_content:
        return {"title": "New mail" if n == 1 else f"{n} new messages", "body": "", "tag": "fukumail-mail"}
    if n == 1:
        r = rows[0]
        return {"title": r["from_name"] or r["from_addr"] or "New mail", "body": r["subject"] or "(no subject)", "tag": "fukumail-mail",
                "account": r["account_id"], "folder": r["folder"], "uid": r["uid"]}
    lines = [f"{r['from_name'] or r['from_addr']}: {r['subject'] or '(no subject)'}" for r in rows[:4]]
    return {"title": f"{n} new messages", "body": "\n".join(lines) + ("\n…" if n > 4 else ""), "tag": "fukumail-mail"}


def register(api):
    db.conn().executescript(SCHEMA)
    key_lock = threading.Lock()

    def server_key():
        with key_lock:
            row = db.one("SELECT value FROM plugin_push_keys WHERE name='vapid'")
            if row:
                return serialization.load_pem_private_key(security.decrypt(row["value"]).encode(), None)
            key = ec.generate_private_key(ec.SECP256R1())
            pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
            db.run("INSERT OR IGNORE INTO plugin_push_keys(name, value) VALUES ('vapid', ?)", (security.encrypt(pem),))
            api.log.info("Made a new push (VAPID) key")
            return key

    def subject():
        s = str(api.settings.get("contact") or "").strip()
        return s if s.startswith(("mailto:", "https://")) else "mailto:postmaster@localhost"

    def deliver(sub, message):
        """Send one push. Returns the HTTP status (0 on network trouble)."""
        endpoint = sub["endpoint"]
        host = urlsplit(endpoint).hostname
        body = encrypt(json.dumps(message).encode(), sub["p256dh"], sub["auth"])
        headers = {"Authorization": vapid_header(server_key(), endpoint, subject()), "TTL": "86400", "Urgency": "normal",
                   "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "Topic": message.get("tag", "mail")[:32]}
        try:
            # Connects to the address that was checked, so DNS can't point it at the LAN.
            status = net.request("POST", endpoint, body=body, headers=headers)
        except net.BlockedAddress as exc:
            api.log.warning("Push address %s isn't usable: %s; not sending", host, exc)
            return 0
        except (OSError, http.client.HTTPException) as exc:
            api.log.info("Push to %s failed: %s", host, exc)
            status = 0
        if status in (200, 201, 202):
            db.run("UPDATE plugin_push_subs SET last_ok=?, failures=0 WHERE id=?", (int(time.time()), sub["id"]))
        elif status in (404, 410):          # the browser unsubscribed or the address expired
            db.run("DELETE FROM plugin_push_subs WHERE id=?", (sub["id"],))
        else:
            db.run("UPDATE plugin_push_subs SET failures=failures+1 WHERE id=?", (sub["id"],))
            db.run("DELETE FROM plugin_push_subs WHERE id=? AND failures>=?", (sub["id"], MAX_FAILURES))
            api.log.info("Push to %s answered %s", host, status)
        return status

    def send_all(user_id, message):
        return [(s["label"], deliver(s, message)) for s in db.q("SELECT * FROM plugin_push_subs WHERE user_id=?", (user_id,))]

    @api.hook("new_mail")
    def new_mail(acc, folder, count):
        if folder.upper() != "INBOX" or not db.one("SELECT 1 FROM plugin_push_subs WHERE user_id=?", (acc.user_id,)):
            return
        rows = db.q("""SELECT account_id, folder, uid, subject, from_name, from_addr, flags, date,
                              COALESCE(NULLIF(thread, ''), msgid) thread FROM messages
                       WHERE account_id=? AND folder=? ORDER BY uid DESC LIMIT ?""", (acc.id, folder, min(int(count), 20)))
        cutoff = time.time() - RECENT
        fresh = [r for r in rows if "\\Seen" not in (r["flags"] or "") and (r["date"] or 0) >= cutoff]
        muted = plugins.exported("mute").get("muted_threads")      # muted conversations stay quiet
        if muted and fresh:
            quiet = muted(acc.user_id, [r["thread"] for r in fresh])
            fresh = [r for r in fresh if r["thread"] not in quiet]
        only = plugins.exported("vip").get("push_filter")         # "only VIPs" leaves the rest quiet
        if only and fresh:
            fresh = only(acc.user_id, fresh)
        if fresh:
            message = notification(fresh, bool(api.settings.get("show_content", True)))
            threading.Thread(target=send_all, args=(acc.user_id, message), name="push", daemon=True).start()

    @api.router.get("/key")                        # → GET /api/plugins/push/key
    def key(user=Depends(current_user)):
        return {"public_key": b64u(_raw_public(server_key()))}

    @api.router.get("/subscriptions")
    def subscriptions(user=Depends(current_user)):
        return {"subscriptions": [dict(r) for r in db.q(
            "SELECT id, label, created, last_ok, substr(endpoint, 1, 60) endpoint FROM plugin_push_subs WHERE user_id=? ORDER BY created", (user.id,))]}

    @api.router.post("/subscribe")
    def subscribe(body: dict, user=Depends(browser_user)):
        endpoint = check_endpoint(body.get("endpoint"))
        keys = body.get("keys") or {}
        try:
            if len(unb64u(keys.get("p256dh"))) != 65 or len(unb64u(keys.get("auth"))) < 16:
                raise ValueError
        except ValueError as exc:
            raise HTTPException(400, "This browser's push keys look wrong") from exc
        label = str(body.get("label") or "This device")[:80]
        db.run("""INSERT INTO plugin_push_subs(user_id, endpoint, p256dh, auth, label, created) VALUES (?,?,?,?,?,?)
                  ON CONFLICT(endpoint) DO UPDATE SET user_id=excluded.user_id, p256dh=excluded.p256dh, auth=excluded.auth,
                  label=excluded.label, failures=0""",
               (user.id, endpoint, keys["p256dh"], keys["auth"], label, int(time.time())))
        return {"ok": True}

    @api.router.post("/unsubscribe")
    def unsubscribe(body: dict, user=Depends(browser_user)):
        if body.get("id"):
            db.run("DELETE FROM plugin_push_subs WHERE id=? AND user_id=?", (int(body["id"]), user.id))
        else:
            db.run("DELETE FROM plugin_push_subs WHERE endpoint=? AND user_id=?", (str(body.get("endpoint") or ""), user.id))
        return {"ok": True}

    @api.router.post("/test")
    def test(user=Depends(browser_user)):
        results = send_all(user.id, {"title": "FukuMail", "body": "Notifications work on this device.", "tag": "fukumail-test"})
        if not results:
            raise HTTPException(400, "No device is set up yet")
        return {"results": [{"label": label, "ok": status in (200, 201, 202), "status": status} for label, status in results]}
