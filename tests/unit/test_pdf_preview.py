"""PDF preview: only real PDFs are served for the browser's viewer."""
from conftest import load_plugin

pdf = load_plugin("pdf-preview")


def test_is_pdf():
    assert pdf.is_pdf(b"%PDF-1.7\n...")
    assert pdf.is_pdf(b"\xef\xbb\xbf junk first %PDF-1.4")          # readers allow junk before it
    assert not pdf.is_pdf(b"<html><script>alert(1)</script>")
    assert not pdf.is_pdf(b"x" * 1024 + b"%PDF-1.4")                 # too far in
    assert not pdf.is_pdf(b"")


def test_safe_name():
    assert pdf.safe_name('a"b\r\nc/d.pdf') == "a_b__c_d.pdf"
    assert pdf.safe_name("") == "document.pdf"


def test_notice_is_locked_down():
    r = pdf.notice("<b>not a pdf</b>")
    assert r.media_type.startswith("text/html")
    assert "default-src 'none'" in r.headers["content-security-policy"]
    assert b"&lt;b&gt;" in r.body and b"<b>" not in r.body


def test_pdf_csp_lets_the_viewer_run():
    # no sandbox and no default-src: browsers block their PDF viewer under either
    assert "sandbox" not in pdf.PDF_CSP and "default-src" not in pdf.PDF_CSP
    assert "frame-ancestors 'self'" in pdf.PDF_CSP
