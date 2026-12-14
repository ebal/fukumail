"""Push notifications: RFC 8291 encryption (checked by decrypting as a browser would), VAPID
signatures, endpoint checks and the notification text."""
import base64
import json
import os
import struct

import pytest
from conftest import load_plugin
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException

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
