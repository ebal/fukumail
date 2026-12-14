"""FukuMail application entry point (uvicorn fukumail.main:app)."""
import functools
import hashlib
import html as htmllib
import logging
import os
import re

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, admin, api, db, legacy, mcp, service, themes
from .config import config
from .errors import BadInput
from .mail import sync
from .plugins import ASSET_TYPES, asset_version, plugins
from .security import GATE_PAGE, SAFE_METHODS, SESSION_COOKIE, _load_user, _session_user_id, app_secret, gate, set_cookie

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("fukumail")

STATIC = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")

# Files FukuMail creates (the database, its backups) are for its own user only.
os.umask(0o077)
app_secret()  # fail fast with a clear message
db.init()
db.start_maintenance()
config.reload()
if config.file_error:
    log.warning(config.file_error)
if config.get("mail.pop3.host"):
    log.warning("mail.pop3 is set, but FukuMail no longer supports POP3 (removed in 0.31): set mail.imap instead")

app = FastAPI(title="FukuMail API", version=__version__, docs_url=None, redoc_url=None,
              openapi_url="/api/openapi.json")

@app.exception_handler(BadInput)
async def bad_input(request: Request, exc: BadInput):
    """A request FukuMail refuses before it reaches a mail server: 400 with the reason."""
    return JSONResponse({"detail": str(exc)}, status_code=400)


APP_CSP = ("default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
           "script-src 'self'; frame-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; "
           "form-action 'self'; frame-ancestors 'self'")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    moved = legacy.move_cookies(request.scope)
    state = request.scope.setdefault("state", {})      # shared with the route: bearer_user notes its token here
    response = await call_next(request)
    # Changes made with an API token go into the activity log (MCP logs its own tool calls).
    token_user = state.get("token_user")
    if token_user and request.method not in SAFE_METHODS and request.url.path.startswith("/api/"):
        await run_in_threadpool(service.record_activity, token_user, "api", f"{request.method} {request.url.path}",
                                request.url.query, response.status_code < 400, str(response.status_code))
    for name, token in moved.items():
        if not any(h.startswith(name.encode() + b"=") for k, h in response.raw_headers if k == b"set-cookie"):
            set_cookie(response, request, name, token, config.get("app.session_days", 30) if name == SESSION_COOKIE else 1)
        response.delete_cookie(name.replace("fukumail", legacy.OLD), path="/")
    response.headers.setdefault("Content-Security-Policy", APP_CSP)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    path = request.url.path
    if path.startswith("/api/") and "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = "no-store" if request.method != "GET" else "private, no-cache"
    elif path.startswith("/static/") and "Cache-Control" not in response.headers:
        response.headers["Cache-Control"] = static_cache(request)
    return response


# --- static files: cached for a year when versioned, checked each time when not ----------
# Pages ask for /static/...?v=<build>, so changed files get new addresses and the browser
# never needs to ask again. Anything else is checked with the server each time (a cheap
# 304 thanks to the ETag), so an upgrade is never mixed with old files.
IMMUTABLE = "public, max-age=31536000, immutable"


def _build_id() -> str:
    """The release plus a hash of every file under static/: any change to the app's files
    (even without a new VERSION) gives new addresses and a new service worker."""
    h = hashlib.sha256()
    for root, dirs, files in os.walk(STATIC):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(root, name)
            h.update(os.path.relpath(path, STATIC).encode() + b"\0")
            with open(path, "rb") as fh:
                h.update(fh.read())
    return f"{__version__}-{h.hexdigest()[:10]}"


BUILD = _build_id()


def static_cache(request: Request) -> str:
    return IMMUTABLE if request.query_params.get("v") == BUILD else "no-cache"


# Compress text over 1 KB: the app's JavaScript and CSS, and mail lists, shrink to about a
# third. Server-sent events (/api/events) are left alone by Starlette, so live updates
# aren't held back.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)


app.include_router(api.router)
app.include_router(admin.router)
app.include_router(mcp.router)
plugins.discover()
plugins.load(app)
plugins.start()
sync.start()
log.info("FukuMail %s (static %s): %d plugins found, %d enabled", __version__, BUILD, len(plugins.manifests), len(plugins.enabled_ids()))

_IMPORT = re.compile(r"""(\b(?:from|import)\s*\(?\s*)(['"])(\./[\w-]+\.js)\2""")


JS_DIR = os.path.realpath(os.path.join(STATIC, "js"))


def _module_path(name: str):
    """The file of one of the app's modules, or None: a plain name, inside static/js."""
    if not re.fullmatch(r"[\w-]+\.js", name):
        return None
    path = os.path.realpath(os.path.join(JS_DIR, name))
    if not path.startswith(JS_DIR + os.sep) or not os.path.isfile(path):
        return None
    return path


@functools.lru_cache(maxsize=64)
def _module(name: str, versioned: bool):
    """A module of the app, and its ETag. Versioned, its imports of sibling modules get the
    same ?v=, so the whole module graph can be cached for a year like the page's own
    <script> (and isn't mixed with an older release's modules after an upgrade)."""
    with open(_module_path(name), encoding="utf-8") as fh:
        src = fh.read()
    if versioned:
        src = _IMPORT.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}?v={BUILD}{m.group(2)}", src)
    body = src.encode()
    return body, '"' + hashlib.sha256(body).hexdigest()[:20] + '"'


@app.get("/static/js/{name}", include_in_schema=False)
def static_module(name: str, request: Request):
    # Registered before the /static mount, so it answers for the app's modules.
    if not _module_path(name):
        return Response(status_code=404)
    body, etag = _module(name, request.query_params.get("v") == BUILD)
    headers = {"Cache-Control": static_cache(request), "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="text/javascript; charset=utf-8", headers=headers)


app.mount("/static", StaticFiles(directory=STATIC), name="static")


def _page(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as fh:
        html = fh.read()
    # The name is set by the administrator: escaped, as it also goes into attributes.
    name = htmllib.escape(str(config.get("app.name", "FukuMail")))
    html = html.replace("__VERSION__", BUILD).replace("__APP_NAME__", name)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/", include_in_schema=False)
def index(request: Request):
    uid = _session_user_id(request.cookies.get(SESSION_COOKIE), "user")
    if not uid:
        return RedirectResponse("/login", status_code=303)
    if gate(_load_user(uid, "cookie")):
        return RedirectResponse(GATE_PAGE, status_code=303)
    return _page("index.html")


@app.get(GATE_PAGE, include_in_schema=False)
def step_page(request: Request):
    """A plugin's step to finish before FukuMail opens (setting up two-step sign-in)."""
    uid = _session_user_id(request.cookies.get(SESSION_COOKIE), "user")
    if not uid:
        return RedirectResponse("/login", status_code=303)
    g = gate(_load_user(uid, "cookie"))
    script, style = plugins.gate_script(g[0]) if g else (None, None)
    if not script:
        return RedirectResponse("/", status_code=303)
    page = _page("step.html")
    body = page.body.decode().replace("__GATE_SCRIPT__", htmllib.escape(script)).replace("__GATE_MESSAGE__", htmllib.escape(g[1]))
    body = body.replace("__GATE_STYLE__", f'<link rel="stylesheet" href="{htmllib.escape(style)}">' if style else "")
    return HTMLResponse(body, headers={"Cache-Control": "no-store"})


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
        js = fh.read().replace("__VERSION__", BUILD)
    return Response(js, media_type="text/javascript", headers={"Cache-Control": "no-cache",
                                                                "Service-Worker-Allowed": "/"})


@app.get("/manifest.webmanifest", include_in_schema=False)
def manifest():
    name = config.get("app.name", "FukuMail")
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
def plugin_asset(pid: str, path: str, request: Request):
    found = plugins.asset_path(pid, path)
    if not found or not plugins.is_enabled(pid):
        return Response(status_code=404)
    # Addressed with its current version (as /api/me gives it), it can be kept for a year.
    fresh = request.query_params.get("v") == asset_version(found)
    return FileResponse(found, media_type=ASSET_TYPES[os.path.splitext(found)[1]],
                        headers={"Cache-Control": IMMUTABLE if fresh else "no-cache"})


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
