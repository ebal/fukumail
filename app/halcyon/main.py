"""Halcyon application entry point (uvicorn halcyon.main:app)."""
import logging
import os

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, admin, api, db, mcp, themes
from .config import config
from .mail import sync
from .plugins import ASSET_TYPES, plugins
from .security import SESSION_COOKIE, _session_user_id, app_secret

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("halcyon")

STATIC = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")

app_secret()  # fail fast with a clear message
db.init()
db.start_maintenance()
config.reload()
if config.file_error:
    log.warning(config.file_error)

app = FastAPI(title="Halcyon Webmail API", version=__version__, docs_url=None, redoc_url=None,
              openapi_url="/api/openapi.json")

APP_CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
           "script-src 'self'; frame-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; "
           "form-action 'self'; frame-ancestors 'self'")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("Content-Security-Policy", APP_CSP)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    if request.url.path.startswith("/api/") and "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = "no-store" if request.method != "GET" else "private, no-cache"
    return response


app.include_router(api.router)
app.include_router(admin.router)
app.include_router(mcp.router)
plugins.discover()
plugins.load(app)
plugins.start()
sync.start()
log.info("Halcyon %s: %d plugins found, %d enabled", __version__, len(plugins.manifests), len(plugins.enabled_ids()))

app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _page(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
        html = fh.read()
    html = html.replace("__VERSION__", __version__).replace("__APP_NAME__", config.get("app.name", "Halcyon"))
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/", include_in_schema=False)
def index(request: Request):
    if not _session_user_id(request.cookies.get(SESSION_COOKIE), "user"):
        return RedirectResponse("/login", status_code=303)
    return _page("index.html")


@app.get("/app", include_in_schema=False)
def app_shell():
    """The app shell without the sign-in redirect: what the service worker caches."""
    return _page("index.html")


@app.get("/login", include_in_schema=False)
def login_page():
    return _page("login.html")


@app.get("/admin", include_in_schema=False)
def admin_page():
    if not config.get("admin.enabled", True):
        return Response("Admin interface is disabled", status_code=404)
    return _page("admin.html")


@app.get("/api/docs", include_in_schema=False)
def api_docs():
    """API reference drawn from /api/openapi.json by our own script. FastAPI's Swagger UI
    loads code from a CDN and runs an inline script, which the CSP blocks (blank page)."""
    return _page("apidocs.html")


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    with open(os.path.join(STATIC, "js", "sw.js"), encoding="utf-8") as fh:
        js = fh.read().replace("__VERSION__", __version__)
    return Response(js, media_type="text/javascript", headers={"Cache-Control": "no-cache",
                                                                "Service-Worker-Allowed": "/"})


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    name = config.get("app.name", "Halcyon")
    return JSONResponse({
        "name": name, "short_name": name, "start_url": "/", "display": "standalone",
        "background_color": "#f7f5f2", "theme_color": "#b9a7f5",
        "icons": [{"src": "/static/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable"},
                  {"src": "/static/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"}],
    }, media_type="application/manifest+json")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(os.path.join(STATIC, "icon.svg"), media_type="image/svg+xml")


@app.get("/plugins/{pid}/{path:path}", include_in_schema=False)
def plugin_asset(pid: str, path: str):
    found = plugins.asset_path(pid, path)
    if not found or not plugins.is_enabled(pid):
        return Response(status_code=404)
    return FileResponse(found, media_type=ASSET_TYPES[os.path.splitext(found)[1]],
                        headers={"Cache-Control": "no-cache"})


@app.get("/themes/user/{fname}", include_in_schema=False)
def user_theme(fname: str):
    found = themes.user_theme_path(fname)
    if not found:
        return Response(status_code=404)
    return FileResponse(found, media_type="text/css", headers={"Cache-Control": "no-cache"})


@app.get("/healthz", include_in_schema=False)
def healthz():
    db.one("SELECT 1")
    return {"ok": True, "version": __version__}
