"""Two-step sign-in: a code from an authenticator app (TOTP, RFC 6238) after the password.

Turning it on is two steps, so a mistyped secret can't lock anyone out: `setup` makes a
secret and shows it, `enable` keeps it once a code from the app matches. Then the person
gets ten recovery codes, shown once and stored only as hashes. Turning it off needs a code.

The secret is encrypted like the stored mail passwords; recovery codes are kept as HMACs
keyed by APP_SECRET, so a copy of the database alone can't recover them. Each code works
once (checks are serialised). Wrong codes count towards the sign-in rate limit, per address
and per person.

Only a browser session can change any of this, and turning it on or off also needs the mail
password (except right after signing in, when it was just typed): a stolen session can't take
the account over or lock its owner out.

With `require: required` (the default), everyone sets it up before FukuMail opens: the
access_check hook holds a browser session to this plugin's routes and the /step page, where
gate.js shows the QR code (on a computer) or the key to copy (on a phone), checks a code and
shows the recovery codes. It can't be turned off then; an admin can reset it (Admin → Users).
"""
import base64
import hashlib
import hmac
import secrets
import threading
import time

from fastapi import Body, Depends, HTTPException, Request

from fukumail import db, service
from fukumail.config import config
from fukumail.mail import accounts
from fukumail.security import (SESSION_COOKIE, RateLimiter, app_secret, current_user, decrypt, encrypt, token_hash,
                              totp_match, totp_secret, totp_uri)

RECOVERY_CODES = 10
FRESH = 600                 # seconds after signing in when the password needn't be typed again
PENDING = 900               # seconds a key shown for setup stays the same across reloads
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"          # no 0/o, 1/l/i
codes_limiter = RateLimiter(max_failures=5, window=900, name="totp")   # kept across restarts


_check_lock = threading.Lock()


def _hash(code):
    key = hashlib.sha256(b"fukumail-totp-recovery:" + app_secret().encode()).digest()
    return hmac.new(key, "".join(ch for ch in str(code).lower() if ch.isalnum()).encode(), hashlib.sha256).hexdigest()


def new_recovery_codes():
    """Ten codes like 'k7rq-m2xp', and their hashes for storing."""
    codes = ["-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(2)) for _ in range(RECOVERY_CODES)]
    return codes, [_hash(c) for c in codes]


def _seal(secret):
    return base64.b64encode(encrypt(secret)).decode()


def _open(sealed):
    return decrypt(base64.b64decode(sealed))


def check_code(store, code):
    """True when `code` is the app's current code (used once) or an unused recovery code
    (used up); the store is updated. False otherwise."""
    with _check_lock:
        return _check_code(store, code)


def mail_password_ok(user, password):
    """The password of the account the person signs in with, checked like a sign-in would."""
    acc = next((a for a in accounts.for_user(user.id) if a.email.lower() == user.email.lower()), None)
    if acc is None or not password:
        return False
    try:
        return hmac.compare_digest(acc.password.encode(), str(password).encode())
    except Exception:  # noqa: BLE001 - unreadable (APP_SECRET changed)
        return False


def fresh_session(request):
    """True right after signing in: the password was just typed on this browser."""
    token = request.cookies.get(SESSION_COOKIE)
    row = db.one("SELECT created_at FROM sessions WHERE token_hash=? AND kind='user'", (token_hash(token),)) if token else None
    return bool(row) and time.time() - row["created_at"] < FRESH


def qr_svg(uri):
    """The otpauth link as a QR code: a data: URL of an SVG, black on white with its quiet zone,
    whatever the theme (scanners read dark on light)."""
    import segno
    return segno.make(uri, error="m").svg_data_uri(scale=5, border=4, dark="#000000", light="#ffffff")


def _check_code(store, code):
    state = store.get("state") or {}
    if not state.get("secret"):
        return False
    step = totp_match(_open(state["secret"]), code, state.get("last_step", -1))
    if step is not None:
        state["last_step"] = step
        store.set("state", state)
        return True
    h = _hash(code)
    if code and h in state.get("recovery", []):
        state["recovery"] = [x for x in state["recovery"] if x != h]
        store.set("state", state)
        return True
    return False


def register(api):
    store = api.storage

    def browser_only(user):
        if user.via != "cookie":
            raise HTTPException(403, "Change two-step sign-in from the web app")

    def limited(user):
        codes_limiter.check(f"totp:{user.id}")

    def required():
        return api.settings.get("require", "required") == "required"

    def password(user, body, request=None):
        if request is not None and fresh_session(request):
            return                              # just signed in with it
        if not mail_password_ok(user, body.get("password")):
            codes_limiter.fail(f"totp:{user.id}")
            raise HTTPException(400, "That isn't your mail password")

    def wrong(user, message="That code isn't right. Use the newest one from your app, or a recovery code."):
        codes_limiter.fail(f"totp:{user.id}")
        raise HTTPException(400, message)

    @api.hook("login_check")
    def login_check(user_id, code):
        s = store(user_id)
        if not (s.get("state") or {}).get("secret"):
            return None                         # not turned on for this person
        if not code:
            return "Enter the 6-digit code from your authenticator app, or a recovery code."
        codes_limiter.check(f"totp:{user_id}")
        if check_code(s, code):
            codes_limiter.ok(f"totp:{user_id}")
            return None
        codes_limiter.fail(f"totp:{user_id}")
        return "That code isn't right. Use the newest one from your app, or a recovery code."

    @api.hook("access_check")
    def access_check(user):
        """Required and not set up yet: FukuMail waits on the /step page."""
        if required() and not (store(user.id).get("state") or {}).get("secret"):
            return "Set up two-step sign-in to continue."
        return None

    @api.hook("admin_user_actions")
    def admin_user_actions(user_id):
        s = store(user_id)
        if not ((s.get("state") or {}).get("secret") or s.get("pending")):
            return []
        return [{"id": "reset", "label": "Reset two-step sign-in",
                 "confirm": "Reset two-step sign-in for this person? Their devices are signed out"
                            + (", and they set it up again at their next sign-in." if required() else ".")}]

    @api.hook("admin_user_action")
    def admin_user_action(user_id, action):
        """For a lost phone without recovery codes, or a setup someone else made first."""
        if action != "reset":
            return None
        s = store(user_id)
        s.delete("state")
        s.delete("pending")
        s.delete("pending_at")
        codes_limiter.ok(f"totp:{user_id}")
        ended = service.end_sessions(user_id)
        api.log.info("Two-step sign-in reset by the admin for user %s", user_id)
        return {"ok": True, "message": f"Two-step sign-in was reset. {ended} {'device was' if ended == 1 else 'devices were'} signed out."}

    def status(user, request=None):
        state = store(user.id).get("state") or {}
        return {"enabled": bool(state.get("secret")), "recovery_left": len(state.get("recovery", [])),
                "required": required(), "password_needed": not (request is not None and fresh_session(request))}

    r = api.router

    @r.get("/status")
    def r_status(request: Request, user=Depends(current_user)):
        return status(user, request)

    @r.post("/setup")
    def r_setup(user=Depends(current_user)):
        """A new secret to add to the app. Nothing changes until `enable` gets a matching code."""
        browser_only(user)
        if status(user)["enabled"]:
            raise HTTPException(409, "Two-step sign-in is already on")
        s = store(user.id)
        # A reload keeps the key the app may have scanned already (for a quarter of an hour).
        if s.get("pending") and time.time() - (s.get("pending_at") or 0) < PENDING:
            secret = _open(s.get("pending"))
        else:
            secret = totp_secret()
            s.set("pending", _seal(secret))
            s.set("pending_at", int(time.time()))
        # The app lists it under this install's name, so several FukuMails are told apart.
        uri = totp_uri(secret, user.email, str(config.get("app.name") or "FukuMail"))
        return {"secret": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "uri": uri, "qr": qr_svg(uri)}

    @r.post("/enable")
    def r_enable(request: Request, body: dict = Body(...), user=Depends(current_user)):
        browser_only(user)
        limited(user)
        password(user, body, request)
        s = store(user.id)
        pending = s.get("pending")
        if not pending:
            raise HTTPException(400, "Start again: press Turn on")
        secret = _open(pending)
        step = totp_match(secret, body.get("code"))
        if step is None:
            wrong(user, "That code doesn't match. Check that the app shows FukuMail, and use its newest code.")
        codes, hashes = new_recovery_codes()
        s.set("state", {"secret": _seal(secret), "last_step": step, "recovery": hashes})
        s.delete("pending")
        s.delete("pending_at")
        codes_limiter.ok(f"totp:{user.id}")
        # Anyone already signed in elsewhere got in without the code: they're signed out.
        ended = service.end_sessions(user.id, keep_token=request.cookies.get(SESSION_COOKIE))
        # API tokens don't sign in, so they keep working: say so, in case one isn't yours.
        tokens = db.one("SELECT COUNT(*) n FROM api_tokens WHERE user_id=?", (user.id,))["n"]
        return {"ok": True, "recovery_codes": codes, "sessions_ended": ended, "api_tokens": tokens}

    @r.post("/disable")
    def r_disable(request: Request, body: dict = Body(...), user=Depends(current_user)):
        browser_only(user)
        if required():
            raise HTTPException(400, "Your administrator requires two-step sign-in, so it can't be turned off. "
                                     "Ask them to reset it if you lost your phone.")
        limited(user)
        password(user, body, request)
        s = store(user.id)
        if not check_code(s, body.get("code")):
            wrong(user)
        s.delete("state")
        s.delete("pending")
        codes_limiter.ok(f"totp:{user.id}")
        return {"ok": True}

    @r.post("/recovery-codes")
    def r_recovery(body: dict = Body(...), user=Depends(current_user)):
        """New recovery codes (the old ones stop working); needs a current code."""
        browser_only(user)
        limited(user)
        s = store(user.id)
        if not check_code(s, body.get("code")):
            wrong(user)
        codes, hashes = new_recovery_codes()
        state = s.get("state")
        state["recovery"] = hashes
        s.set("state", state)
        codes_limiter.ok(f"totp:{user.id}")
        return {"recovery_codes": codes}
