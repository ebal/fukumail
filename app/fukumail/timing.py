"""Server-Timing: where a request's time goes, for the browser's developer tools.

main.py starts a Timings for each /api/* and /mcp request and sends it back as a
Server-Timing header: the time spent in the database, on IMAP, on SMTP and in plugin hooks
(the slowest plugins each by name), and the whole request. Only names and durations, never
what a message says. Background work (sync, IDLE, scheduled sends) has no request, so it
isn't measured.

The parts can overlap: a plugin hook's time includes its own database and mail-server
time. A nested measurement of the same kind (STARTTLS inside opening an IMAP connection)
counts once.
"""
import contextvars
import re
import threading
import time
from contextlib import contextmanager

KINDS = ("db", "imap", "smtp", "plugins")
TOP_PLUGINS = 8          # the slowest plugins each get an entry of their own
UNITS = {"db": ("query", "queries"), "imap": ("command", "commands"), "smtp": ("connection", "connections"),
         "plugins": ("hook call", "hook calls")}

_current = contextvars.ContextVar("fukumail_timing", default=None)
_active = threading.local()      # kinds being measured in this thread, so nesting counts once
_NAME = re.compile(r"[^A-Za-z0-9_-]")


class Timings:
    """What one request spent, by kind and by plugin. Shared by the threads that serve it."""

    def __init__(self):
        self.started = time.perf_counter()
        self.spent = {k: 0.0 for k in KINDS}
        self.count = {k: 0 for k in KINDS}
        self.plugins = {}        # plugin id -> [seconds, {hook names}]
        self._lock = threading.Lock()

    def add(self, kind, seconds, plugin=None, hook=None):
        with self._lock:
            self.spent[kind] += seconds
            self.count[kind] += 1
            if plugin:
                entry = self.plugins.setdefault(plugin, [0.0, set()])
                entry[0] += seconds
                entry[1].add(hook or "")

    def header(self):
        """The Server-Timing header's value: durations in milliseconds."""
        parts = [f"total;dur={(time.perf_counter() - self.started) * 1000:.1f}"]
        with self._lock:
            for kind in KINDS:
                if self.count[kind]:
                    n = self.count[kind]
                    unit = UNITS[kind][0 if n == 1 else 1]
                    parts.append(f'{kind};dur={self.spent[kind] * 1000:.1f};desc="{n} {unit}"')
            slowest = sorted(self.plugins.items(), key=lambda kv: kv[1][0], reverse=True)[:TOP_PLUGINS]
            for pid, (seconds, hooks) in slowest:
                desc = ", ".join(sorted(_NAME.sub("", h) for h in hooks if h))
                parts.append(f'plugin-{_NAME.sub("_", pid)};dur={seconds * 1000:.1f};desc="{desc}"')
        return ", ".join(parts)


def timed(path):
    """True for the requests that get a Server-Timing header: the API and MCP."""
    return path.startswith("/api/") or path == "/mcp"


async def server_timing(request, call_next):
    """HTTP middleware (main.py adds it): measure an API request, then add the header."""
    if not timed(request.url.path):
        return await call_next(request)
    timings, token = start()
    try:
        response = await call_next(request)
    finally:
        stop(token)
    response.headers["Server-Timing"] = timings.header()
    return response


def start():
    """Begin measuring the current request. Returns the Timings and a token for stop()."""
    timings = Timings()
    return timings, _current.set(timings)


def stop(token):
    _current.reset(token)


@contextmanager
def measure(kind, plugin=None, hook=None):
    """Count the time inside the block as `kind` for the current request, if there is one.
    Plugin hooks give their plugin id and hook name; each is counted, even when nested."""
    timings = _current.get()
    if timings is None:          # not inside a request (background work): nothing to do
        yield
        return
    active = getattr(_active, "kinds", None)
    if active is None:
        active = _active.kinds = set()
    if plugin is None and kind in active:
        yield
        return
    nested = kind in active
    active.add(kind)
    began = time.perf_counter()
    try:
        yield
    finally:
        seconds = time.perf_counter() - began
        if not nested:
            active.discard(kind)
        # A nested plugin hook (a hook calling another plugin's hook) counts for its plugin,
        # but not twice in the plugins total.
        if nested:
            with timings._lock:
                entry = timings.plugins.setdefault(plugin, [0.0, set()])
                entry[0] += seconds
                entry[1].add(hook or "")
        else:
            timings.add(kind, seconds, plugin, hook)
