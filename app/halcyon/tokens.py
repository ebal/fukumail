"""API token levels and lifetimes.

Every API token has a level, chosen when it is made:

- counts: only GET /api/unread (a dashboard widget: a leaked key shows only numbers)
- read:   only requests that read (GET, HEAD); agents see only the read tools
- change: read, plus tag, move, delete, folders, drafts, contacts and events
- send:   change, plus sending and scheduling, filters and the vacation reply

No token changes settings: those routes are browser-only (security.browser_user).
Tokens expire after at most MAX_DAYS and can be renewed from the browser.

This lives in the core on purpose: the check runs on every request, and a plugin that is
switched off or fails to load would leave tokens with full access.
"""
import time

from fastapi import HTTPException

from .config import config

LEVELS = ("counts", "read", "change", "send")
RANK = {name: n for n, name in enumerate(LEVELS)}
LABELS = {"counts": "Counts only", "read": "Read", "change": "Read and change", "send": "Send"}
DEFAULT_LEVEL = "change"
MAX_DAYS = 90
DAY = 86400
READ_METHODS = {"GET", "HEAD", "OPTIONS"}
COUNTS_PATHS = ("/api/unread",)


def check_level(level):
    if level not in LEVELS:
        raise HTTPException(400, "The level is counts, read, change or send")
    return level


def check_days(days):
    try:
        days = int(days)
    except (TypeError, ValueError):
        raise HTTPException(400, f"Say how many days the token lasts, 1 to {MAX_DAYS}") from None
    if not 1 <= days <= MAX_DAYS:
        raise HTTPException(400, f"A token lasts 1 to {MAX_DAYS} days")
    return days


def expires_in(days, now=None):
    return int(now or time.time()) + check_days(days) * DAY


def level_of(row):
    """A token's level from its row. A row written before levels existed (or by an older
    FukuMail) has only can_send, which then means send."""
    level = row["access"] if "access" in row.keys() and row["access"] in LEVELS else DEFAULT_LEVEL
    if row["can_send"] and RANK[level] < RANK["send"]:
        level = "send"
    return level


def allowed_most():
    """The highest level the administrator lets tokens use: None (tokens off), 'counts' or 'send'.
    api.tokens is off | counts | all; the older api.enabled: false still means off."""
    if not config.get("api.enabled", True):
        return None
    mode = str(config.get("api.tokens", "all") or "all").lower()
    return None if mode == "off" else "counts" if mode == "counts" else "send"


def effective(level):
    """The token's level, lowered to what the administrator allows (None: refused)."""
    most = allowed_most()
    if most is None:
        return None
    return level if RANK[level] <= RANK[most] else most


def may(user, level):
    """True when this user may do something that needs `level`. Browser sessions may do all."""
    if user is None or getattr(user, "via", "cookie") == "cookie":
        return True
    have = getattr(user, "access", None) or ("send" if getattr(user, "can_send", False) else DEFAULT_LEVEL)
    return RANK.get(have, -1) >= RANK[level]


def check_request(user, method, path):
    """Refuse a request the token's level doesn't cover. Browser sessions pass."""
    if getattr(user, "via", "cookie") == "cookie":
        return
    level = getattr(user, "access", DEFAULT_LEVEL)
    if level == "counts":
        if method.upper() in READ_METHODS and path in COUNTS_PATHS:
            return
        raise HTTPException(403, "This token reads unread counts only (GET /api/unread)")
    if level == "read" and method.upper() not in READ_METHODS:
        raise HTTPException(403, "This token may only read. Make a “Read and change” token in Settings → API & agents.")
