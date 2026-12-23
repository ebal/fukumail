"""Keeping the header cache in step with the mail server, and telling browsers.

Three parts:

* `bus`: live events for signed-in browsers (`GET /api/events`, server-sent events).
  Threads publish, each open page has an asyncio queue.
* `Watcher`: one thread per IMAP account while its owner has FukuMail open. It waits on
  the inbox with IMAP IDLE over its own connection and syncs the moment mail arrives.
* `Scheduler`: one thread that syncs every folder of every IMAP account, often
  (`sync.active_seconds`) while someone is online and rarely (`sync.background_minutes`)
  otherwise. That keeps lists fast, "All folders" search complete and Mail Wrapped right.

Background work uses its own connection pool, so it never makes a person's click wait
for a sync. Plugins and agents see the result through the header cache, and browsers
through the `mail` event (`app.on('mail', ...)`).
"""
import asyncio
import logging
import threading
import time

from .. import db
from ..config import config
from . import accounts, cache, imap

log = logging.getLogger("fukumail.sync")

IDLE_SECONDS = 25 * 60          # RFC 2177: re-issue IDLE before 29 minutes
WATCHER_GRACE = 5 * 60          # keep watching this long after the last page closed
MAX_STREAMS_PER_USER = 12

bg_pool = imap.Pool()


def _bg_backend(acc):
    return imap.ImapBackend(acc, use_pool=bg_pool)


# --- live events ------------------------------------------------------------------

class _Subscription:
    def __init__(self, user_id, loop):
        self.user_id = user_id
        self.loop = loop
        self.queue = asyncio.Queue(maxsize=200)


class Bus:
    def __init__(self):
        self._lock = threading.Lock()
        self._subs = {}            # user_id -> {subscription: None}, oldest first (a dict keeps order)
        self._last_seen = {}       # user_id -> time the last page closed

    def subscribe(self, user_id):
        sub = _Subscription(user_id, asyncio.get_running_loop())
        with self._lock:
            subs = self._subs.setdefault(user_id, {})
            if len(subs) >= MAX_STREAMS_PER_USER:
                oldest = next(iter(subs))
                del subs[oldest]
                self._put(oldest, {"type": "bye"})
            subs[sub] = None
        manager.user_online(user_id)
        return sub

    def unsubscribe(self, sub):
        with self._lock:
            subs = self._subs.get(sub.user_id, {})
            subs.pop(sub, None)
            if not subs:
                self._subs.pop(sub.user_id, None)
                self._last_seen[sub.user_id] = time.time()

    def online(self, user_id):
        """Has the user a page open now, or closed the last one less than WATCHER_GRACE ago?"""
        with self._lock:
            if self._subs.get(user_id):
                return True
            return time.time() - self._last_seen.get(user_id, 0) < WATCHER_GRACE

    def online_users(self):
        with self._lock:
            now = time.time()
            return set(self._subs) | {u for u, t in self._last_seen.items() if now - t < WATCHER_GRACE}

    def publish(self, user_id, event):
        with self._lock:
            subs = list(self._subs.get(user_id, ()))
        for sub in subs:
            self._put(sub, event)

    @staticmethod
    def _put(sub, event):
        def put():
            if sub.queue.full():
                return  # a stuck page: it reloads everything when it reconnects anyway
            sub.queue.put_nowait(event)
        try:
            sub.loop.call_soon_threadsafe(put)
        except RuntimeError:
            pass  # loop closed


bus = Bus()


def sync_and_notify(acc, folder, be=None, **kw):
    """Sync one folder and tell the owner's open pages if anything changed."""
    be = be or _bg_backend(acc)
    res = be.sync_folder(folder, batch=int(config.get("sync.batch", 500) or 500), **kw)
    if res["new"] or res["gone"] or res["changed"]:
        bus.publish(acc.user_id, {"type": "mail", "account": acc.id, "folder": folder, **res})
    if res["new"]:
        _new_mail(acc, folder, res["new"])
    return res


def _new_mail(acc, folder, count):
    """Tell plugins (push notifications) about new messages. Never fails the sync."""
    try:
        from ..plugins import plugins
        plugins.call("new_mail", acc, folder, count)
    except Exception:
        log.exception("new_mail hook failed")


# --- IDLE watchers ----------------------------------------------------------------

class Watcher(threading.Thread):
    def __init__(self, acc):
        super().__init__(name=f"idle-{acc.id}", daemon=True)
        self.acc = acc
        self.stopping = False
        self.idler = None
        self.state = {"mode": "starting", "since": int(time.time()), "error": None, "events": 0}

    def stop(self):
        self.stopping = True
        if self.idler:
            self.idler.stop()

    def run(self):
        backoff = 10
        while not self.stopping and bus.online(self.acc.user_id) and config.get("sync.push", True):
            try:
                self.acc = accounts.get(self.acc.user_id, self.acc.id)      # the password may have changed
                inbox = _bg_backend(self.acc).role_folder("inbox") or "INBOX"
                self.idler = imap.Idler(self.acc, inbox)
                self.idler.open()
                if not self.idler.supported:
                    self.state.update(mode="polling", error=None)
                    self._poll(inbox)
                    return
                self.state.update(mode="idle", error=None)
                self._sync(inbox)                         # catch up on what came before
                backoff = 10
                while not self.stopping and bus.online(self.acc.user_id):
                    if self.idler.wait(IDLE_SECONDS):
                        self.state["events"] += 1
                        self._sync(inbox)
                    else:
                        self.idler.conn.noop()       # keeps NATs and the server happy
            except Exception as exc:  # noqa: BLE001 - network, password: wait and retry
                self.state.update(mode="retrying", error=str(exc))
                log.info("IDLE for account %s stopped (%s); retrying in %ss", self.acc.id, exc, backoff)
                self._sleep(backoff)
                backoff = min(backoff * 2, 600)
            finally:
                if self.idler:
                    self.idler.close()
                    self.idler = None
        self.state["mode"] = "stopped"

    def _sync(self, inbox):
        """A failed sync is logged; it must not end the IDLE session. A stopped watcher
        writes nothing: its account may be gone and its id given to someone else."""
        if self.stopping:
            return
        try:
            sync_and_notify(self.acc, inbox)
        except Exception as exc:  # noqa: BLE001
            log.warning("Sync of %s/%s after IDLE failed: %s", self.acc.id, inbox, exc)
            self.state["error"] = f"sync: {exc}"

    def _poll(self, inbox):
        """Servers without IDLE: check the inbox every 30 s instead."""
        self.idler.close()
        while not self.stopping and bus.online(self.acc.user_id):
            self._sleep(30)
            self._sync(inbox)

    def _sleep(self, seconds):
        end = time.time() + seconds
        while time.time() < end and not self.stopping:
            time.sleep(1)


class Manager:
    def __init__(self):
        self._lock = threading.Lock()
        self.watchers = {}      # account_id -> Watcher
        self.wake = threading.Event()
        self.last_sync = {}     # account_id -> time of the last full round
        self.errors = {}        # account_id -> {"at", "error"}: the last failure, until a clean round
        self.state = {"running": False, "last_round": 0, "folders_synced": 0, "last_error": None}
        self._nudged = []       # (account, folder) to sync before anything else

    # watchers
    def user_online(self, user_id):
        if not config.get("sync.push", True):
            return
        for acc in accounts.for_user(user_id):
            if acc.protocol != "imap":
                continue
            with self._lock:
                w = self.watchers.get(acc.id)
                if w is None or not w.is_alive():
                    w = Watcher(acc)
                    self.watchers[acc.id] = w
                    w.start()
        self.wake.set()   # an active user gets a sync round now

    def forget(self, account_id):
        """An account was removed: stop its watcher and forget when it was synced."""
        with self._lock:
            w = self.watchers.pop(account_id, None)
            self._nudged = [(a, f) for a, f in self._nudged if a.id != account_id]
        self.last_sync.pop(account_id, None)
        self.errors.pop(account_id, None)
        if w:
            w.stop()

    def reconnect(self, user_id, account_id):
        """The account's password was entered again and works: use it from now on. The watcher
        and the background connection would otherwise go on with what they started with."""
        imap.refused_passwords.forget(account_id)
        self.forget(account_id)
        # In a thread: it waits for a sync that is using the connection.
        threading.Thread(target=bg_pool.drop, args=(account_id,), name="reconnect", daemon=True).start()
        if bus.online(user_id):
            self.user_online(user_id)

    def watcher_state(self, account_id):
        w = self.watchers.get(account_id)
        return dict(w.state) if w and w.is_alive() else {"mode": "off"}

    def nudge(self, acc, folder):
        """Sync this folder soon (someone opened it before it was fully cached)."""
        with self._lock:
            if (acc.id, folder) not in [(a.id, f) for a, f in self._nudged]:
                self._nudged.append((acc, folder))
        self.wake.set()

    # the background loop
    def loop(self):
        time.sleep(5)
        while True:
            try:
                self.round()
            except Exception as exc:  # noqa: BLE001 - keep the thread alive
                log.exception("Sync round failed")
                self.state["last_error"] = str(exc)
            self.wake.wait(30)
            self.wake.clear()

    def round(self):
        self._drain_nudges()
        active_every = max(30, int(config.get("sync.active_seconds", 120) or 120))
        idle_every = int(config.get("sync.background_minutes", 15) or 0) * 60
        online = bus.online_users()
        now = time.time()
        for row in db.q("SELECT id FROM users"):
            every = active_every if row["id"] in online else idle_every
            if not every:
                continue
            for acc in accounts.for_user(row["id"]):
                if acc.protocol != "imap" or now - self.last_sync.get(acc.id, 0) < every:
                    continue
                self.sync_account(acc)
                self.last_sync[acc.id] = time.time()
                self._drain_nudges()

    def _drain_nudges(self):
        while True:
            with self._lock:
                if not self._nudged:
                    return
                acc, folder = self._nudged.pop(0)
            try:
                sync_and_notify(acc, folder)
            except Exception as exc:  # noqa: BLE001
                log.info("Sync of %s failed: %s", folder, exc)

    def sync_account(self, acc):
        be = _bg_backend(acc)
        try:
            folders = be.folders()
        except Exception as exc:  # noqa: BLE001 - server down, bad password: next round
            log.info("Skipping sync of account %s: %s", acc.id, exc)
            self._failed(acc.id, str(exc))
            return
        self.state.update(running=True, last_error=None)
        self._drop_gone_folders(acc, be, folders)
        failed = False
        try:
            for f in folders:      # inbox first, then drafts, sent, archive... (folders() order)
                try:
                    sync_and_notify(acc, f["id"], be=be, pause=0.05, should_stop=lambda: bool(self._nudged))
                    self.state["folders_synced"] += 1
                except Exception as exc:  # noqa: BLE001 - one bad folder shouldn't stop the rest
                    log.info("Sync of %s/%s failed: %s", acc.id, f["id"], exc)
                    self.state["last_error"] = f"{f['path']}: {exc}"
                    self._failed(acc.id, f"{f['path']}: {exc}")
                    failed = True
                self._drain_nudges()
        finally:
            self.state.update(running=False, last_round=int(time.time()))
        if not failed:
            self.errors.pop(acc.id, None)      # a clean round: the last problem is over

    def _drop_gone_folders(self, acc, be, folders):
        """A folder deleted from another mail client: forget its cached messages (search
        would still find them) and its sync state. FukuMail's own Delete folder already does."""
        listed = {f["id"] for f in folders}
        known = [r["folder"] for r in db.q("SELECT folder FROM folder_state WHERE account_id=?", (acc.id,))]
        missing = [f for f in known if f not in listed]
        if not missing:
            return
        try:
            gone = be.gone(missing)
        except Exception as exc:  # noqa: BLE001 - server trouble: keep everything, ask next round
            log.info("Couldn't check missing folders of account %s: %s", acc.id, exc)
            return
        from ..service import raw_cache       # service imports this module
        for folder in gone:
            cache.drop_folder(acc.id, folder)
            raw_cache.drop_folder(acc.id, folder)
            log.info("Folder %s of account %s is gone from the server; forgot its cached messages", folder, acc.id)

    def _failed(self, account_id, error):
        """Remember an account's last sync failure for Admin (overview), not only in the log."""
        self.errors[account_id] = {"at": int(time.time()), "error": error[:300]}


manager = Manager()


def start():
    threading.Thread(target=manager.loop, name="sync", daemon=True).start()


def status(user):
    """Per folder: how much is cached and when it was last synced; per account: IDLE state."""
    out = []
    for acc in accounts.for_user(user.id):
        rows = db.q("""SELECT s.folder, s.complete, s.synced_at, s.exists_count,
                              (SELECT COUNT(*) FROM messages m WHERE m.account_id=s.account_id AND m.folder=s.folder) AS cached
                       FROM folder_state s WHERE s.account_id=? ORDER BY s.folder""", (acc.id,))
        out.append({"account": acc.id, "email": acc.email, "protocol": acc.protocol,
                    "push": manager.watcher_state(acc.id),
                    "folders": [{"folder": r["folder"], "complete": bool(r["complete"]), "synced_at": r["synced_at"],
                                 "server": r["exists_count"], "cached": r["cached"]} for r in rows]})
    return {"accounts": out, "background": dict(manager.state)}


OVERVIEW_ACCOUNTS = 50      # Admin lists this many accounts, those with a problem first


def overview():
    """For Admin → Welcome: how the background sync is set up and doing, and per mail account
    when it was last synced, how many folders are fully cached, push (IDLE) and the last
    error. Accounts with a problem come first; at most OVERVIEW_ACCOUNTS are listed."""
    rows = db.q("""SELECT a.id, a.email, COUNT(s.folder) AS folders, COALESCE(SUM(s.complete), 0) AS complete,
                          MAX(s.synced_at) AS synced_at
                   FROM accounts a LEFT JOIN folder_state s ON s.account_id = a.id
                   WHERE a.protocol = 'imap' GROUP BY a.id""")
    out = []
    for r in rows:
        push = manager.watcher_state(r["id"])
        err = manager.errors.get(r["id"])
        out.append({"email": r["email"], "folders": r["folders"], "complete": r["complete"],
                    "synced_at": r["synced_at"] or None, "round_at": int(manager.last_sync.get(r["id"], 0)) or None,
                    "push": push.get("mode", "off"), "push_error": push.get("error"),
                    "error": err["error"] if err else None, "error_at": err["at"] if err else None})
    out.sort(key=lambda a: (not (a["error"] or a["push"] == "retrying"), a["email"].lower()))
    state = dict(manager.state)
    return {
        "running": bool(state.get("running")),
        "last_round": state.get("last_round") or None,
        "active_seconds": max(30, int(config.get("sync.active_seconds", 120) or 120)),
        "background_minutes": int(config.get("sync.background_minutes", 15) or 0),
        "push": bool(config.get("sync.push", True)),
        "accounts": out[:OVERVIEW_ACCOUNTS],
        "more": max(0, len(out) - OVERVIEW_ACCOUNTS),
    }
