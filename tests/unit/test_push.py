"""Push notifications: RFC 8291 encryption (checked by decrypting as a browser would), VAPID
signatures, endpoint checks and the notification text."""
import base64
import json
import os
import struct

import pytest
from conftest import hook, load_plugin, registered
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException

from fukumail import db, net, security

push = load_plugin("push")


def browser_decrypt(body, ua_key, auth):
    """What the browser does with a push body (RFC 8291 section 3)."""
    salt, rs, idlen = body[:16], struct.unpack(">I", body[16:20])[0], body[20]
    as_public = body[21:21 + idlen]
    ciphertext = body[21 + idlen:]
    assert rs == 4096 and idlen == 65
    ua_public = push._raw_public(ua_key)
    shared = ua_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    ikm = push._hkdf_expand(push._hkdf_extract(auth, shared), b"WebPush: info\x00" + ua_public + as_public, 32)
    prk = push._hkdf_extract(salt, ikm)
    cek = push._hkdf_expand(prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = push._hkdf_expand(prk, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, ciphertext, None)
    assert plain.endswith(b"\x02")
    return plain[:-1]


def test_hkdf_matches_rfc5869_case_1():
    ikm, salt, info = bytes([0x0b] * 22), bytes(range(13)), bytes(range(0xf0, 0xfa))
    okm = push._hkdf_expand(push._hkdf_extract(salt, ikm), info, 42)
    assert okm.hex() == ("3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf"
                         "34007208d5b887185865")


def test_encrypt_round_trip():
    ua_key = ec.generate_private_key(ec.SECP256R1())
    auth = os.urandom(16)
    message = json.dumps({"title": "Anna", "body": "Καλημέρα"}).encode()
    body = push.encrypt(message, push.b64u(push._raw_public(ua_key)), push.b64u(auth))
    assert browser_decrypt(body, ua_key, auth) == message
    assert body != push.encrypt(message, push.b64u(push._raw_public(ua_key)), push.b64u(auth))   # fresh salt and key each time


def test_encrypt_refuses_bad_keys():
    with pytest.raises(ValueError):
        push.encrypt(b"x", push.b64u(b"short"), push.b64u(os.urandom(16)))


def test_vapid_header_verifies():
    key = ec.generate_private_key(ec.SECP256R1())
    header = push.vapid_header(key, "https://fcm.googleapis.com/fcm/send/abc", "mailto:admin@example.org", now=1_000_000)
    assert header.startswith("vapid t=")
    jwt, k = header[len("vapid t="):].split(", k=")
    assert push.unb64u(k) == push._raw_public(key)
    head, claims, sig = jwt.split(".")
    assert json.loads(push.unb64u(claims)) == {"aud": "https://fcm.googleapis.com", "exp": 1_000_000 + 43200, "sub": "mailto:admin@example.org"}
    raw = push.unb64u(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.public_key().verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))     # raises if wrong


def test_endpoint_checks():
    assert push.check_endpoint("https://updates.push.services.mozilla.com/wpush/v2/x")
    for bad in ("http://push.example.com/x", "javascript:alert(1)", "", "https://" + "a" * 1000):
        with pytest.raises(HTTPException):
            push.check_endpoint(bad)
    # Delivery goes through fukumail.net, which refuses these (and pins the address it checked).
    for private in ("127.0.0.1", "192.168.1.3", "169.254.169.254"):
        with pytest.raises(push.net.BlockedAddress):
            push.net.resolve(private, 443)


def test_notification_text():
    row = {"account_id": 1, "folder": "INBOX", "uid": 7, "subject": "Hello", "from_name": "Anna", "from_addr": "a@x.org"}
    one = push.notification([row])
    assert (one["title"], one["body"], one["uid"]) == ("Anna", "Hello", 7)
    many = push.notification([row] * 6)
    assert many["title"] == "6 new messages" and many["body"].count("Anna: Hello") == 4 and many["body"].endswith("…")
    hidden = push.notification([row], show_content=False)
    assert hidden == {"title": "New mail", "body": "", "tag": "fukumail-mail"}


def test_b64u_round_trip():
    for n in range(0, 40):
        data = os.urandom(n)
        assert push.unb64u(push.b64u(data)) == data
        assert "=" not in push.b64u(data) and "+" not in push.b64u(data)
    assert base64.urlsafe_b64decode(push.b64u(b"hi") + "==") == b"hi"


class Device:
    """A browser with its push keys, and the push service it hands FukuMail."""

    def __init__(self, endpoint):
        self.key, self.auth, self.endpoint = ec.generate_private_key(ec.SECP256R1()), os.urandom(16), endpoint

    def subscription(self, **extra):
        return {"endpoint": self.endpoint, "keys": {"p256dh": push.b64u(push._raw_public(self.key)), "auth": push.b64u(self.auth)}, **extra}

    def read(self, body):
        return json.loads(browser_decrypt(body, self.key, self.auth))


ME, YOU = type("U", (), {"id": 1})(), type("U", (), {"id": 2})()


@pytest.fixture
def plugin(empty_db, monkeypatch):
    monkeypatch.setenv("APP_SECRET", "p" * 40)
    monkeypatch.setattr(security, "_fernet", None)
    for uid in (1, 2):
        db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (?, ?, '', '{}')", (uid, f"u{uid}@example.com"))
    settings = {"contact": "mailto:admin@example.org"}
    m, api = registered("push", push, settings)
    sent, answers = [], {}

    def request(method, url, body=None, headers=None):
        sent.append({"url": url, "body": body, "headers": headers})
        answer = answers.get(url, 201)
        if isinstance(answer, BaseException):
            raise answer
        return answer
    monkeypatch.setattr(net, "request", request)
    route = {r.path: r.endpoint for r in api.router.routes}
    return type("P", (), {"m": m, "settings": settings, "route": route, "sent": sent, "answers": answers})


def subs():
    return {r["endpoint"]: dict(r) for r in db.q("SELECT * FROM plugin_push_subs")}


def test_the_server_key_is_made_once_and_stored_encrypted(plugin):
    first = plugin.route["/key"](user=ME)["public_key"]
    assert plugin.route["/key"](user=YOU)["public_key"] == first
    (row,) = db.q("SELECT value FROM plugin_push_keys")
    assert b"PRIVATE KEY" not in row["value"] and "PRIVATE KEY" in security.decrypt(row["value"])


@pytest.mark.parametrize("body", [
    {"endpoint": "http://push.example/x", "keys": {}},
    {"endpoint": "https://push.example/x"},
    {"endpoint": "https://push.example/x", "keys": {"p256dh": "AAAA", "auth": "x" * 22}},
    {"endpoint": "https://push.example/x", "keys": {"p256dh": "!!", "auth": "!!"}},
])
def test_bad_subscriptions(plugin, body):
    with pytest.raises(HTTPException) as e:
        plugin.route["/subscribe"](body=body, user=ME)
    assert e.value.status_code == 400 and subs() == {}


def test_subscribe_list_and_unsubscribe(plugin):
    phone, laptop = Device("https://push.example/" + "p" * 80), Device("https://push.example/laptop")
    plugin.route["/subscribe"](body=phone.subscription(), user=ME)
    plugin.route["/subscribe"](body=laptop.subscription(label="Laptop"), user=ME)
    listed = plugin.route["/subscriptions"](user=ME)["subscriptions"]
    assert [(s["label"], len(s["endpoint"])) for s in listed] == [("This device", 60), ("Laptop", 27)]
    assert plugin.route["/subscriptions"](user=YOU) == {"subscriptions": []}
    db.run("UPDATE plugin_push_subs SET failures=3")
    plugin.route["/subscribe"](body=laptop.subscription(label="Shared laptop"), user=YOU)      # the same browser, signed in as you
    assert (subs()[laptop.endpoint]["user_id"], subs()[laptop.endpoint]["failures"]) == (2, 0)
    plugin.route["/unsubscribe"](body={"id": listed[0]["id"]}, user=YOU)                       # not yours: stays
    plugin.route["/unsubscribe"](body={"endpoint": laptop.endpoint}, user=ME)
    assert set(subs()) == {phone.endpoint, laptop.endpoint}
    plugin.route["/unsubscribe"](body={"id": listed[0]["id"]}, user=ME)
    plugin.route["/unsubscribe"](body={"endpoint": laptop.endpoint}, user=YOU)
    assert subs() == {}


def test_a_test_push_each_device_can_read(plugin):
    with pytest.raises(HTTPException) as e:
        plugin.route["/test"](user=ME)
    assert e.value.status_code == 400
    phone = Device("https://push.example/phone")
    plugin.route["/subscribe"](body=phone.subscription(label="Phone"), user=ME)
    assert plugin.route["/test"](user=ME) == {"results": [{"label": "Phone", "ok": True, "status": 201}]}
    (sent,) = plugin.sent
    assert phone.read(sent["body"]) == {"title": "FukuMail", "body": "Notifications work on this device.", "tag": "fukumail-test"}
    auth = sent["headers"]["Authorization"]
    assert auth.endswith("k=" + plugin.route["/key"](user=ME)["public_key"]) and sent["headers"]["Topic"] == "fukumail-test"
    claims = json.loads(push.unb64u(auth.split("t=")[1].split(",")[0].split(".")[1]))
    assert (claims["aud"], claims["sub"]) == ("https://push.example", "mailto:admin@example.org")
    assert subs()[phone.endpoint]["last_ok"] > 0


def test_a_contact_that_is_not_an_address(plugin):
    plugin.settings["contact"] = "admin@example.org"
    plugin.route["/subscribe"](body=Device("https://push.example/1").subscription(), user=ME)
    plugin.route["/test"](user=ME)
    jwt = plugin.sent[0]["headers"]["Authorization"].split("t=")[1].split(",")[0]
    assert json.loads(push.unb64u(jwt.split(".")[1]))["sub"] == "mailto:postmaster@localhost"


def test_what_each_answer_does_to_a_device(plugin, monkeypatch):
    devices = {name: Device(f"https://push.example/{name}") for name in ("gone", "busy", "offline", "blocked", "tired")}
    for d in devices.values():
        plugin.route["/subscribe"](body=d.subscription(label=d.endpoint.rsplit("/", 1)[1]), user=ME)
    db.run("UPDATE plugin_push_subs SET failures=? WHERE endpoint=?", (push.MAX_FAILURES - 1, devices["tired"].endpoint))
    plugin.answers.update({devices["gone"].endpoint: 410, devices["busy"].endpoint: 503, devices["tired"].endpoint: 500,
                           devices["offline"].endpoint: ConnectionResetError("reset"),
                           devices["blocked"].endpoint: net.BlockedAddress("push.example is on a private network")})
    results = {r["label"]: r["status"] for r in plugin.route["/test"](user=ME)["results"]}
    assert results == {"gone": 410, "busy": 503, "offline": 0, "blocked": 0, "tired": 500}
    left = {e.rsplit("/", 1)[1]: s["failures"] for e, s in subs().items()}
    assert left == {"busy": 1, "offline": 1, "blocked": 0}                    # gone and tired are dropped


def test_new_mail_outside_the_inbox_or_without_devices_is_quiet(plugin, monkeypatch):
    started = []
    monkeypatch.setattr(push.threading, "Thread", lambda target, args, **kw: type("T", (), {"start": lambda self: started.append(args)})())
    new_mail = hook(plugin.m, "new_mail")
    acc = type("A", (), {"id": 5, "user_id": 1})()
    new_mail(acc, "INBOX", 1)
    plugin.route["/subscribe"](body=Device("https://push.example/1").subscription(), user=ME)
    new_mail(acc, "Sent", 1)
    assert started == []
