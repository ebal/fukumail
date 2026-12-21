"""Attachment preview: PDFs, images and text files open in a preview inside FukuMail.

- PDFs are shown by the browser's own viewer (/file). Browsers without one (Chrome on
  Android) get the pages as pictures, drawn on the server by poppler's pdftoppm (/pdf-page).
- Images are served only when their bytes really are PNG, JPEG, GIF or WebP (/image). SVG
  is never previewed: it can carry scripts.
- Text files come back as JSON (/text) and are shown escaped, never as HTML.
- Word, Excel and PowerPoint files (and OpenDocument) are read by office.py into plain
  data (/office): headings, paragraphs, tables, sheets, slides. No LibreOffice.

Every file is checked by its bytes, not by its name or the type the sender claimed, and
always served with nosniff.
"""
import html
import importlib.util
import logging
import os
import resource
import shutil
import subprocess
import sys
import threading
from collections import OrderedDict
from urllib.parse import quote

from fastapi import Depends, HTTPException, Response

from fukumail import service
from fukumail.security import current_user

log = logging.getLogger("fukumail.plugin.attachment-preview")

_spec = importlib.util.spec_from_file_location("fukumail_plugin_attachment_preview_office",
                                               os.path.join(os.path.dirname(os.path.abspath(__file__)), "office.py"))
office = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(office)

# PDF: allowed in a frame of FukuMail only. No `sandbox` (browsers refuse to show PDFs in
# sandboxed documents) and no default-src (the viewer would be blocked in some browsers).
PDF_CSP = "frame-ancestors 'self'"
PAGE_CSP = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'"
IMAGE_CSP = "default-src 'none'; sandbox"

IMAGE_MAGIC = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"), (b"GIF89a", "image/gif"))
TEXT_MAX = 512 * 1024          # characters of a text file shown; the rest is cut
MAX_PAGES = 200                # pages a server-drawn PDF shows
PAGE_CACHE = 48                # drawn pages kept in memory
RENDER_TIMEOUT = 30            # seconds for one page


def is_pdf(data):
    """A PDF starts with %PDF- (readers allow some junk before it, within 1024 bytes)."""
    return b"%PDF-" in bytes(data[:1024])


def image_type(data):
    """The real type of an image from its first bytes, or None."""
    head = bytes(data[:16])
    for magic, mime in IMAGE_MAGIC:
        if head.startswith(magic):
            return mime
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def decode_text(data):
    """Text of a file, or None when it looks binary. UTF-8 first, then Windows-1252."""
    raw = bytes(data)
    if b"\x00" in raw[:8192]:
        return None
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def safe_name(name):
    return "".join("_" if c in '\r\n"\\/' else c for c in (name or "document.pdf"))


def notice(text):
    """A small page shown inside the preview frame instead of the PDF."""
    body = f"""<!doctype html><meta charset="utf-8"><title>Preview</title>
<body style="font:15px system-ui,sans-serif;color:#555;display:grid;place-items:center;height:90vh;margin:0;text-align:center">
<p>{html.escape(text)}</p></body>"""
    return Response(body, status_code=200, media_type="text/html; charset=utf-8",
                    headers={"Content-Security-Policy": PAGE_CSP, "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


def can_render():
    return bool(shutil.which("pdftoppm") and shutil.which("pdfinfo"))


def _limits():
    # Runs in the child before pdftoppm/pdfinfo: cap CPU time and memory. macOS can't cap
    # the address space (setrlimit refuses), so there only CPU time and the timeout apply.
    # The image is Linux, where both caps always hold.
    resource.setrlimit(resource.RLIMIT_CPU, (RENDER_TIMEOUT, RENDER_TIMEOUT))
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (384 * 1024 * 1024, 384 * 1024 * 1024))


def _run(cmd, data):
    try:
        out = subprocess.run(cmd, input=bytes(data), capture_output=True, timeout=RENDER_TIMEOUT,
                             preexec_fn=_limits, check=False)
    except subprocess.TimeoutExpired:
        log.info("%s took too long", cmd[0])
        return None
    except (subprocess.SubprocessError, OSError) as e:
        # The limits could not be set, or the program could not start: no preview, not a 500.
        log.warning("%s could not run: %s", cmd[0], e)
        return None
    if out.returncode != 0:
        log.info("%s failed: %s", cmd[0], out.stderr[:200].decode("utf-8", "replace"))
        return None
    return out.stdout


def pdf_pages(data):
    """Number of pages, or None if the PDF can't be read."""
    out = _run(["pdfinfo", "-"], data)
    if out is None:
        return None
    for line in out.decode("utf-8", "replace").splitlines():
        if line.startswith("Pages:"):
            try:
                return int(line.split(":", 1)[1])
            except ValueError:
                return None
    return None


def render_page(data, page, width):
    """One page as a PNG `width` pixels wide, or None."""
    return _run(["pdftoppm", "-png", "-singlefile", "-f", str(page), "-l", str(page),
                 "-scale-to-x", str(width), "-scale-to-y", "-1", "-"], data)


def register(api):
    cache, cache_lock = OrderedDict(), threading.Lock()

    def limit_mb():
        return float(api.settings.get("max_mb") or 40) * 1024 * 1024

    def load(user, account, folder, uid, part):
        found = service.attachment(user, account, folder, uid, part)
        if len(found["data"]) > limit_mb():
            raise HTTPException(413, "This file is too large to preview here. Download it to open it.")
        return found

    @api.router.get("/file")                          # → GET /api/plugins/attachment-preview/file
    def pdf_file(account: int, folder: str, uid: int, part: int, user=Depends(current_user)):
        found = service.attachment(user, account, folder, uid, part)
        data = found["data"]
        if len(data) > limit_mb():
            return notice("This PDF is too large to preview here. Download it to read it.")
        if not is_pdf(data):
            return notice("This file isn't a PDF that can be shown here. Download it to open it.")
        return Response(data, media_type="application/pdf", headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(safe_name(found['filename']))}",
            "Content-Security-Policy": PDF_CSP,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "SAMEORIGIN",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "private, max-age=3600",
        })

    @api.router.get("/image")
    def image(account: int, folder: str, uid: int, part: int, user=Depends(current_user)):
        found = load(user, account, folder, uid, part)
        mime = image_type(found["data"])
        if not mime:
            raise HTTPException(415, "This file isn't an image that can be shown here.")
        return Response(found["data"], media_type=mime, headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(safe_name(found['filename']))}",
            "Content-Security-Policy": IMAGE_CSP, "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600"})

    @api.router.get("/text")
    def text(account: int, folder: str, uid: int, part: int, user=Depends(current_user)):
        found = load(user, account, folder, uid, part)
        body = decode_text(found["data"])
        if body is None:
            raise HTTPException(415, "This file isn't text that can be shown here.")
        return {"name": found["filename"], "text": body[:TEXT_MAX], "truncated": len(body) > TEXT_MAX}

    @api.router.get("/office")
    def office_file(account: int, folder: str, uid: int, part: int, user=Depends(current_user)):
        if not api.settings.get("office", True):
            raise HTTPException(404, "Office previews are off.")
        found = load(user, account, folder, uid, part)
        try:
            return {"name": found["filename"], **office.preview(found["data"])}
        except office.OfficeError as exc:
            raise HTTPException(415, str(exc)) from exc

    @api.router.get("/pdf-info")
    def pdf_info(account: int, folder: str, uid: int, part: int, user=Depends(current_user)):
        if not (api.settings.get("render_pdf", True) and can_render()):
            return {"render": False, "pages": 0}
        found = load(user, account, folder, uid, part)
        if not is_pdf(found["data"]):
            raise HTTPException(415, "This file isn't a PDF.")
        pages = pdf_pages(found["data"])
        if not pages:
            raise HTTPException(422, "This PDF can't be read.")
        return {"render": True, "pages": pages, "shown": min(pages, MAX_PAGES)}

    @api.router.get("/pdf-page")
    def pdf_page(account: int, folder: str, uid: int, part: int, page: int = 1, width: int = 900,
                 user=Depends(current_user)):
        if not (api.settings.get("render_pdf", True) and can_render()):
            raise HTTPException(404, "Drawing PDF pages is off.")
        width = max(320, min(int(width), 1800))
        page = max(1, min(int(page), MAX_PAGES))
        key = (user.id, account, folder, uid, part, page, width)
        with cache_lock:
            png = cache.get(key)
            if png is not None:
                cache.move_to_end(key)
        if png is None:
            found = load(user, account, folder, uid, part)
            if not is_pdf(found["data"]):
                raise HTTPException(415, "This file isn't a PDF.")
            png = render_page(found["data"], page, width)
            if not png:
                raise HTTPException(422, "This page can't be drawn.")
            with cache_lock:
                cache[key] = png
                while len(cache) > PAGE_CACHE:
                    cache.popitem(last=False)
        return Response(png, media_type="image/png", headers={
            "Content-Security-Policy": IMAGE_CSP, "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=3600"})
