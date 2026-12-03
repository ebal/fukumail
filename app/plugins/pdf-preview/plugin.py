"""PDF preview: serves a PDF attachment so the browser's own viewer can show it in a frame.

Only files whose bytes really are a PDF are served this way (the header `%PDF-` within
the first 1024 bytes), always as application/pdf with nosniff, so nothing else in a mail
can be made to render as a page. The browser's viewer runs PDFs in its own isolated
process and origin, away from Halcyon's pages.
"""
import html
import re
from urllib.parse import quote

from fastapi import Depends, Response

from halcyon import service
from halcyon.security import current_user

# Allowed in a frame of Halcyon itself only. No `sandbox` (browsers refuse to show PDFs in
# sandboxed documents) and no default-src (the viewer would be blocked in some browsers).
PDF_CSP = "frame-ancestors 'self'"
PAGE_CSP = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'"


def is_pdf(data):
    """A PDF starts with %PDF- (readers allow some junk before it, within 1024 bytes)."""
    return b"%PDF-" in bytes(data[:1024])


def safe_name(name):
    return re.sub(r'[\r\n"\\/]', "_", name or "document.pdf")


def notice(text):
    """A small page shown inside the preview frame instead of the PDF."""
    body = f"""<!doctype html><meta charset="utf-8"><title>PDF preview</title>
<body style="font:15px system-ui,sans-serif;color:#555;display:grid;place-items:center;height:90vh;margin:0;text-align:center">
<p>{html.escape(text)}</p></body>"""
    return Response(body, status_code=200, media_type="text/html; charset=utf-8",
                    headers={"Content-Security-Policy": PAGE_CSP, "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


def register(api):
    @api.router.get("/file")                          # → GET /api/plugins/pdf-preview/file
    def pdf_file(account: int, folder: str, uid: int, part: int, user=Depends(current_user)):
        found = service.attachment(user, account, folder, uid, part)
        data = found["data"]
        limit = float(api.settings.get("max_mb") or 40) * 1024 * 1024
        if len(data) > limit:
            return notice("This PDF is too large to preview here. Download it to read it.")
        if not is_pdf(data):
            return notice("This file isn't a PDF that can be shown here. Download it to open it.")
        name = safe_name(found["filename"])
        return Response(data, media_type="application/pdf", headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(name)}",
            "Content-Security-Policy": PDF_CSP,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "SAMEORIGIN",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "private, max-age=3600",
        })
