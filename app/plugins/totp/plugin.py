"""Two-step sign-in: a code from an authenticator app (TOTP, RFC 6238) after the password.

Turning it on is two steps, so a mistyped secret can't lock anyone out: `setup` makes a
secret and shows it, `enable` keeps it once a code from the app matches. Then the person
gets ten recovery codes, shown once and stored only as hashes. Turning it off needs a code.

The secret is encrypted like the stored mail passwords. Each code works once. Wrong codes
count towards the sign-in rate limit, per address and per person.

Only a browser session can change any of this: an API token can't turn it off.
"""
import base64
import hashlib
import secrets

from fastapi import Body, Depends, HTTPException, Request

from halcyon import service
from halcyon.security import (SESSION_COOKIE, RateLimiter, current_user, decrypt, encrypt, totp_match, totp_secret,
                              totp_uri)

RECOVERY_CODES = 10
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"          # no 0/o, 1/l/i
codes_limiter = RateLimiter(max_failures=5, window=900)


def _hash(code):
    return hashlib.sha256("".join(ch for ch in str(code).lower() if ch.isalnum()).encode()).hexdigest()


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

    def status(user):
        state = store(user.id).get("state") or {}
        return {"enabled": bool(state.get("secret")), "recovery_left": len(state.get("recovery", []))}

    r = api.router

    @r.get("/status")
    def r_status(user=Depends(current_user)):
        return status(user)

    @r.post("/setup")
    def r_setup(user=Depends(current_user)):
        """A new secret to add to the app. Nothing changes until `enable` gets a matching code."""
        browser_only(user)
        if status(user)["enabled"]:
            raise HTTPException(409, "Two-step sign-in is already on")
        secret = totp_secret()
        store(user.id).set("pending", _seal(secret))
        return {"secret": " ".join(secret[i:i + 4] for i in range(0, len(secret), 4)), "uri": totp_uri(secret, user.email)}

    @r.post("/enable")
    def r_enable(request: Request, body: dict = Body(...), user=Depends(current_user)):
        browser_only(user)
        limited(user)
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
        codes_limiter.ok(f"totp:{user.id}")
        # Anyone already signed in elsewhere got in without the code: they're signed out.
        ended = service.end_sessions(user.id, keep_token=request.cookies.get(SESSION_COOKIE))
        return {"ok": True, "recovery_codes": codes, "sessions_ended": ended}

    @r.post("/disable")
    def r_disable(body: dict = Body(...), user=Depends(current_user)):
        browser_only(user)
        limited(user)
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
