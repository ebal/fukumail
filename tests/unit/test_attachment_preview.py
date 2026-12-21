"""Attachment preview: files are recognised by their bytes; PDFs are drawn by poppler."""
import pytest
from conftest import load_plugin

pdf = load_plugin("attachment-preview")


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


PNG = (b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)


def test_image_type_by_bytes():
    assert pdf.image_type(PNG) == "image/png"
    assert pdf.image_type(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert pdf.image_type(b"GIF89a....") == "image/gif"
    assert pdf.image_type(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert pdf.image_type(b"<svg xmlns='http://www.w3.org/2000/svg'><script/></svg>") is None
    assert pdf.image_type(b"<html>") is None


def test_decode_text():
    assert pdf.decode_text("Καλημέρα".encode()) == "Καλημέρα"
    assert pdf.decode_text("caf\u00e9".encode("cp1252")) == "caf\u00e9"
    assert pdf.decode_text(b"\xef\xbb\xbfwith BOM") == "with BOM"
    assert pdf.decode_text(b"PK\x03\x04\x00\x00binary") is None


def _pdf(pages):
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 28 Tf 72 700 Td ({text}) Tj ET"
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objs)} 0 R /Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def test_poppler_counts_and_draws_pages():
    if not pdf.can_render():
        import pytest
        pytest.skip("poppler-utils not installed")
    data = _pdf(["one", "two", "three"])
    assert pdf.pdf_pages(data) == 3
    png = pdf.render_page(data, 2, 400)
    assert png and png.startswith(b"\x89PNG")
    width = int.from_bytes(png[16:20], "big")
    assert width == 400


def test_a_tool_that_cannot_start_gives_no_preview(monkeypatch):
    def refuse():
        raise ValueError("limit refused")
    monkeypatch.setattr(pdf, "_limits", refuse)
    assert pdf._run(["true"], b"") is None                           # limits not set: None, not a 500
    assert pdf._run(["/nonexistent/pdfinfo", "-"], b"") is None      # program missing


@pytest.mark.parametrize("refused", [False, True])
def test_memory_is_capped_where_the_system_allows(monkeypatch, refused):
    tried = []

    def setrlimit(which, limits):
        tried.append(which)
        if which == pdf.resource.RLIMIT_AS and refused:
            raise ValueError("not on this system")              # macOS
    monkeypatch.setattr(pdf.resource, "setrlimit", setrlimit)
    pdf._limits()                                               # refused: no error, CPU time still capped
    assert tried == [pdf.resource.RLIMIT_CPU, pdf.resource.RLIMIT_AS]


def test_poppler_refuses_garbage():
    if not pdf.can_render():
        import pytest
        pytest.skip("poppler-utils not installed")
    assert pdf.pdf_pages(b"%PDF-1.4 not really a pdf") is None
    assert pdf.render_page(b"%PDF-1.4 nope", 1, 400) is None
