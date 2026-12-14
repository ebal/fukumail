"""The certificate-vs-address hint on connect errors (imap.cert_name_hint)."""
import ssl

from fukumail.mail import imap


def test_ip_with_a_name_certificate_gets_the_hint():
    exc = ssl.SSLCertVerificationError(
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
        "Hostname mismatch, certificate is not valid for '203.0.113.7'")
    hint = imap.cert_name_hint("203.0.113.7", exc)
    assert "name, not for an address" in hint
    assert "203.0.113.7" in hint


def test_a_name_gets_no_hint():
    assert imap.cert_name_hint("mail.example.com", ssl.SSLCertVerificationError("hostname mismatch")) == ""


def test_anything_else_gets_no_hint():
    assert imap.cert_name_hint("203.0.113.7", ssl.SSLError("handshake failure")) == ""
    assert imap.cert_name_hint("203.0.113.7", OSError("connection refused")) == ""
    assert imap.cert_name_hint("203.0.113.7", None) == ""
    assert imap.cert_name_hint("", ssl.SSLCertVerificationError("hostname mismatch")) == ""
