"""Attachment previews through their routes. A file is what its bytes say, not what the sender
claims: an HTML page called report.pdf is not shown as a PDF, an SVG is never an image here,
and every preview is under a CSP of its own. Files over the size limit and kinds the admin
switched off aren't drawn, and a drawn PDF page is kept for the person who asked only.
(Recognising the bytes and running poppler are in test_attachment_preview.py.)"""
from types import SimpleNamespace

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail import plugins, service

pdf = load_plugin("attachment-preview")
ADA, GRACE = SimpleNamespace(id=1), SimpleNamespace(id=2)
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF"


@pytest.fixture
def preview(monkeypatch):
    """(route by path, settings, files by (user id, part), calls to poppler)."""
    settings, files, drawn = {}, {}, []
    manager = plugins.PluginManager()
    monkeypatch.setattr(manager, "settings", lambda pid: settings)
    api = plugins.PluginAPI(manager, {"id": "attachment-preview"})
    pdf.register(api)
    routes = {r.path: r.endpoint for r in api.router.routes}

    def attachment(user, account, folder, uid, part):
        if (user.id, part) not in files:
            raise HTTPException(404, "Attachment not found")
        name, data = files[(user.id, part)]
        return {"filename": name, "content_type": "application/octet-stream", "data": data}
    monkeypatch.setattr(service, "attachment", attachment)
    monkeypatch.setattr(pdf, "can_render", lambda: True)
    monkeypatch.setattr(pdf, "pdf_pages", lambda data: 3)
    monkeypatch.setattr(pdf, "render_page", lambda data, page, width: drawn.append((data, page, width)) or b"\x89PNG page")
    return routes, settings, files, drawn


def call(routes, path, user=ADA, part=1, **kw):
    return routes[path](account=1, folder="INBOX", uid=7, part=part, user=user, **kw)


def test_a_pdf_is_shown_by_its_bytes_not_its_name(preview):
    routes, _, files, _ = preview
    files[(1, 1)] = ('report.pdf"\r\n', PDF)
    r = call(routes, "/file")
    assert r.media_type == "application/pdf" and r.body == PDF
    assert r.headers["content-security-policy"] == pdf.PDF_CSP and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-disposition"] == "inline; filename*=UTF-8''report.pdf___"
    files[(1, 2)] = ("report.pdf", b"<html><script>alert(1)</script>")
    r = call(routes, "/file", part=2)
    assert r.media_type.startswith("text/html") and b"<script>" not in r.body and "default-src 'none'" in r.headers["content-security-policy"]


def test_an_image_is_one_of_the_safe_kinds_by_its_bytes(preview):
    routes, _, files, _ = preview
    files[(1, 1)] = ("photo.svg", PNG)
    r = call(routes, "/image")
    assert r.media_type == "image/png" and r.headers["content-security-policy"] == pdf.IMAGE_CSP
    files[(1, 2)] = ("logo.png", b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>')
    with pytest.raises(HTTPException) as e:
        call(routes, "/image", part=2)
    assert e.value.status_code == 415


def test_files_over_the_limit_are_not_previewed(preview):
    routes, settings, files, _ = preview
    settings["max_mb"] = 0.001                                    # about 1 KB
    files[(1, 1)] = ("big.png", PNG + b"\0" * 2000)
    files[(1, 2)] = ("big.pdf", PDF + b"\0" * 2000)
    for path in ("/image", "/text", "/office", "/pdf-info"):
        with pytest.raises(HTTPException) as e:
            call(routes, path)
        assert e.value.status_code == 413, path
    assert b"too large" in call(routes, "/file", part=2).body


def test_text_is_cut_at_its_limit_and_binary_is_not_text(preview, monkeypatch):
    routes, _, files, _ = preview
    monkeypatch.setattr(pdf, "TEXT_MAX", 5)
    files[(1, 1)] = ("notes.txt", "héllo wörld".encode())
    assert call(routes, "/text") == {"name": "notes.txt", "text": "héllo", "truncated": True}
    files[(1, 2)] = ("x.txt", PNG)
    with pytest.raises(HTTPException) as e:
        call(routes, "/text", part=2)
    assert e.value.status_code == 415


def test_office_previews_follow_their_switch_and_refuse_damaged_files(preview):
    routes, settings, files, _ = preview
    files[(1, 1)] = ("plan.docx", b"PK\x03\x04 not really a zip")
    with pytest.raises(HTTPException) as e:
        call(routes, "/office")
    assert e.value.status_code == 415
    settings["office"] = False
    with pytest.raises(HTTPException) as e:
        call(routes, "/office")
    assert e.value.status_code == 404


def test_pdf_pages_are_clamped_and_kept_for_the_person_who_asked(preview):
    routes, _, files, drawn = preview
    files[(1, 1)] = ("a.pdf", PDF)
    files[(2, 1)] = ("b.pdf", PDF + b"grace")
    assert call(routes, "/pdf-info") == {"render": True, "pages": 3, "shown": 3}
    r = call(routes, "/pdf-page", page=10_000, width=5)
    assert r.media_type == "image/png" and drawn == [(PDF, pdf.MAX_PAGES, 320)]
    call(routes, "/pdf-page", page=10_000, width=5)               # the same page again: from memory
    assert len(drawn) == 1
    call(routes, "/pdf-page", user=GRACE, page=10_000, width=5)   # same address, someone else: her own file
    assert drawn[-1] == (PDF + b"grace", pdf.MAX_PAGES, 320)


def test_drawing_pdfs_can_be_switched_off(preview):
    routes, settings, files, _ = preview
    files[(1, 1)] = ("a.pdf", PDF)
    settings["render_pdf"] = False
    assert call(routes, "/pdf-info") == {"render": False, "pages": 0}
    with pytest.raises(HTTPException) as e:
        call(routes, "/pdf-page")
    assert e.value.status_code == 404
