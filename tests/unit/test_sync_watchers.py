"""Live mail: the event bus for open pages, the IDLE watcher (with polling and retries when a
server lacks IDLE or drops the line), and the background rounds that sync every account."""
import asyncio
import time
import types

import pytest

from fukumail import db
from fukumail.mail import sync
from fukumail.plugins import plugins

ACC = types.SimpleNamespace(id=4, user_id=1, email="me@example.com", protocol="imap")


@pytest.fixture
def fresh(monkeypatch):
    """A new bus and manager: no threads, no state from other tests. Nothing really syncs."""
    bus, manager = sync.Bus(), sync.Manager()
    monkeypatch.setattr(sync, "bus", bus)
    monkeypatch.setattr(sync, "manager", manager)
    synced, fail = [], set()

    def sync_and_notify(acc, folder, be=None, **kw):
        synced.append((acc.id, folder))
        if (acc.id, folder) in fail:
            raise OSError("connection reset")
        return {"new": 0, "gone": 0, "changed": 0}
    monkeypatch.setattr(sync, "sync_and_notify", sync_and_notify)
    return types.SimpleNamespace(bus=bus, manager=manager, synced=synced, fail=fail)


# --- the bus -------------------------------------------------------------------------

def test_pages_hear_their_own_events_only(fresh, monkeypatch):
    monkeypatch.setattr(fresh.manager, "user_online", lambda uid: None)

    async def scenario():
        mine, theirs = fresh.bus.subscribe(1), fresh.bus.subscribe(2)
        fresh.bus.publish(1, {"type": "mail"})
        await asyncio.sleep(0)
        return mine.queue.qsize(), theirs.queue.qsize(), await mine.queue.get()
    assert asyncio.run(scenario()) == (1, 0, {"type": "mail"})


def test_a_stuck_page_misses_events_and_a_closed_one_is_skipped(fresh, monkeypatch):
    monkeypatch.setattr(fresh.manager, "user_online", lambda uid: None)

    async def scenario():
        sub = fresh.bus.subscribe(1)
        for _ in range(250):
            fresh.bus.publish(1, {"type": "mail"})
        await asyncio.sleep(0)
        return sub
    sub = asyncio.run(scenario())
    assert sub.queue.qsize() == 200                          # full: the rest are dropped
    fresh.bus.publish(1, {"type": "mail"})                   # its loop is closed now: nothing breaks


def test_online_until_the_grace_after_the_last_page(fresh, monkeypatch):
    monkeypatch.setattr(fresh.manager, "user_online", lambda uid: None)
    assert not fresh.bus.online(1) and fresh.bus.online_users() == set()

    async def scenario():
        sub = fresh.bus.subscribe(1)
        assert fresh.bus.online(1)
        fresh.bus.unsubscribe(sub)
    asyncio.run(scenario())
    assert fresh.bus.online(1) and fresh.bus.online_users() == {1}
    fresh.bus._last_seen[1] = time.time() - sync.WATCHER_GRACE - 1
    assert not fresh.bus.online(1) and fresh.bus.online_users() == set()


def test_sync_and_notify_tells_pages_and_plugins(monkeypatch):
    bus = sync.Bus()
    monkeypatch.setattr(sync, "bus", bus)
    published, hooks = [], []
    monkeypatch.setattr(bus, "publish", lambda uid, event: published.append((uid, event)))
    monkeypatch.setattr(plugins, "call", lambda name, *a: hooks.append((name, a[1:])))
    answers = iter([{"new": 0, "gone": 0, "changed": 0}, {"new": 2, "gone": 1, "changed": 0}])
    be = types.SimpleNamespace(sync_folder=lambda folder, batch, **kw: next(answers))
    sync.sync_and_notify(ACC, "INBOX", be)
    assert published == [] and hooks == []
    sync.sync_and_notify(ACC, "INBOX", be)
    assert published == [(1, {"type": "mail", "account": 4, "folder": "INBOX", "new": 2, "gone": 1, "changed": 0})]
    assert hooks == [("new_mail", ("INBOX", 2))]


def test_a_broken_new_mail_hook_never_fails_the_sync(monkeypatch, caplog):
    def broken(*a):
        raise RuntimeError("push service down")
    monkeypatch.setattr(plugins, "call", broken)
    sync._new_mail(ACC, "INBOX", 1)
    assert "new_mail hook failed" in caplog.text


# --- the IDLE watcher ----------------------------------------------------------------

class Idler:
    """imap.Idler as a script: `waits` are the answers to wait() (True: new mail)."""
    made = []

    def __init__(self, acc, folder, supported=True, waits=(), fail=None):
        self.folder, self.supported, self.waits, self.fail = folder, supported, list(waits), fail
        self.log = []
        self.conn = types.SimpleNamespace(noop=lambda: self.log.append("noop"))
        Idler.made.append(self)

    def open(self):
        self.log.append("open")
        if self.fail:
            raise self.fail

    def wait(self, seconds):
        self.log.append("wait")
        return self.waits.pop(0)

    def stop(self):
        self.log.append("stop")

    def close(self):
        self.log.append("close")


def watch(fresh, monkeypatch, online, **idler):
    """A watcher whose user stays online for `online` checks, on a scripted IDLE line."""
    Idler.made = []
    checks = iter([True] * online)
    monkeypatch.setattr(fresh.bus, "online", lambda uid: next(checks, False))
    monkeypatch.setattr(sync.imap, "Idler", lambda acc, folder: Idler(acc, folder, **idler))
    monkeypatch.setattr(sync, "_bg_backend", lambda acc: types.SimpleNamespace(role_folder=lambda role: "Inbox"))
    monkeypatch.setattr(sync.accounts, "get", lambda user_id, account_id: ACC)     # read again on each try
    w = sync.Watcher(ACC)
    slept = []
    monkeypatch.setattr(w, "_sleep", lambda s: slept.append(s))
    w.run()
    return w, slept


def test_idle_syncs_on_news_and_keeps_the_line_alive(fresh, monkeypatch):
    w, _ = watch(fresh, monkeypatch, online=3, waits=[True, False])
    (idler,) = Idler.made
    assert idler.folder == "Inbox" and idler.log == ["open", "wait", "wait", "noop", "close"]
    assert fresh.synced == [(4, "Inbox"), (4, "Inbox")]              # catching up, then the news
    assert (w.state["mode"], w.state["events"], w.idler) == ("stopped", 1, None)


def test_without_idle_it_polls(fresh, monkeypatch):
    w, slept = watch(fresh, monkeypatch, online=3, supported=False)
    assert Idler.made[0].log == ["open", "close", "close"] and slept == [30, 30]
    assert fresh.synced == [(4, "Inbox"), (4, "Inbox")] and w.state["mode"] == "polling"     # the thread ends here


def test_a_dropped_line_is_retried_later_each_time(fresh, monkeypatch):
    w, slept = watch(fresh, monkeypatch, online=3, fail=ConnectionResetError("reset"))
    assert slept == [10, 20, 40] and w.state["error"] == "reset" and len(Idler.made) == 3


def test_a_failed_sync_is_kept_but_the_line_stays(fresh, monkeypatch):
    fresh.fail.add((4, "Inbox"))
    w, _ = watch(fresh, monkeypatch, online=2, waits=[False])
    assert w.state["error"] == "sync: connection reset" and Idler.made[0].log[-2:] == ["noop", "close"]


def test_a_stopped_watcher_writes_nothing(fresh, monkeypatch):
    w = sync.Watcher(ACC)
    w.idler = Idler(ACC, "INBOX")
    w.stop()
    w._sync("INBOX")
    assert w.idler.log == ["stop"] and fresh.synced == []
    w._sleep(60)                                                     # returns at once
    w.stopping = False
    naps = []
    clock = iter([0, 0, 1, 2, 3])
    monkeypatch.setattr(sync.time, "time", lambda: next(clock))
    monkeypatch.setattr(sync.time, "sleep", lambda s: naps.append(s))
    w._sleep(2)
    assert naps == [1, 1]


# --- the manager ---------------------------------------------------------------------

@pytest.fixture
def users(empty_db, fresh, monkeypatch):
    for uid in (1, 2):
        db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (?, ?, '', '{}')", (uid, f"u{uid}@example.com"))
    for aid, uid, protocol in ((4, 1, "imap"), (5, 1, "pop3"), (6, 2, "imap")):
        db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
                  VALUES (?, ?, ?, 'u', ?, '{}', '{}', x'00')""", (aid, uid, f"a{aid}@example.com", protocol))
    started = []

    class Thread:
        def __init__(self, acc):
            self.acc, self.alive, self.stopped = acc, True, False
            self.state = {"mode": "idle"}

        def start(self):
            started.append(self.acc.id)

        def is_alive(self):
            return self.alive

        def stop(self):
            self.stopped = True
    monkeypatch.setattr(sync, "Watcher", Thread)
    fresh.started = started
    return fresh


def test_a_page_opening_starts_one_watcher_per_imap_account(users, monkeypatch):
    m = users.manager
    m.user_online(1)
    m.user_online(1)
    assert users.started == [4] and m.wake.is_set() and m.watcher_state(4) == {"mode": "idle"}
    m.watchers[4].alive = False
    m.user_online(1)                                                 # a watcher that ended is replaced
    assert users.started == [4, 4] and m.watcher_state(5) == {"mode": "off"}
    monkeypatch.setattr(sync.config, "get", lambda key, default=None: False if key == "sync.push" else default)
    m.user_online(2)
    assert users.started == [4, 4]


def test_forget_an_account(users):
    m = users.manager
    m.user_online(1)
    w = m.watchers[4]
    m.nudge(ACC, "INBOX")
    m.nudge(ACC, "INBOX")
    m.nudge(types.SimpleNamespace(id=6), "INBOX")
    assert len(m._nudged) == 2
    m.last_sync[4], m.errors[4] = 1, {"error": "x"}
    m.forget(4)
    assert w.stopped and 4 not in m.watchers and [a.id for a, _ in m._nudged] == [6] and 4 not in m.last_sync and 4 not in m.errors
    m.forget(99)


def test_a_round_syncs_who_is_due(users, monkeypatch):
    m = users.manager
    synced_accounts = []
    monkeypatch.setattr(m, "sync_account", lambda acc: synced_accounts.append(acc.id))
    monkeypatch.setattr(users.bus, "online_users", lambda: {1})
    m.nudge(ACC, "Drafts")
    users.fail.add((4, "Drafts"))
    m.round()
    assert users.synced == [(4, "Drafts")] and synced_accounts == [4, 6]    # the nudge first; pop3 never
    m.round()
    assert synced_accounts == [4, 6]                                         # synced a moment ago
    m.last_sync.clear()
    monkeypatch.setattr(sync.config, "get", lambda key, default=None: 0 if key == "sync.background_minutes" else default)
    m.round()
    assert synced_accounts == [4, 6, 4]                                      # no background sync: only who is online


def test_one_folder_failing_doesnt_stop_the_rest(users, monkeypatch):
    be = types.SimpleNamespace(folders=lambda: [{"id": "INBOX", "path": "INBOX"}, {"id": "Bad", "path": "Bad"}, {"id": "Sent", "path": "Sent"}])
    monkeypatch.setattr(sync, "_bg_backend", lambda acc: be)
    users.fail.add((4, "Bad"))
    users.manager.sync_account(ACC)
    assert users.synced == [(4, "INBOX"), (4, "Bad"), (4, "Sent")] and users.manager.errors[4]["error"] == "Bad: connection reset"


class Stop(BaseException):
    pass


def test_the_loop_survives_a_failed_round(users, monkeypatch, caplog):
    m = users.manager
    rounds = []

    def round_():
        rounds.append(1)
        raise RuntimeError("database is locked")
    monkeypatch.setattr(m, "round", round_)
    monkeypatch.setattr(sync.time, "sleep", lambda s: None)

    def wait(timeout):
        if len(rounds) == 2:
            raise Stop
    monkeypatch.setattr(m.wake, "wait", wait)
    with pytest.raises(Stop):
        m.loop()
    assert m.state["last_error"] == "database is locked" and "Sync round failed" in caplog.text
    started = []
    monkeypatch.setattr(sync.threading, "Thread", lambda target, **kw: types.SimpleNamespace(start=lambda: started.append(target)))
    sync.start()
    assert started == [users.manager.loop]


def test_status_per_folder(users):
    db.run("INSERT INTO folder_state(account_id, folder, uidvalidity, synced_at, complete, exists_count) VALUES (4, 'INBOX', 1, 50, 1, 3)")
    db.run("""INSERT INTO messages(account_id, folder, uid, msgid, subject, from_name, from_addr, to_addrs, date, flags, thread)
              VALUES (4, 'INBOX', 1, '<m@x>', '', '', '', '[]', 0, '', '')""")
    out = sync.status(types.SimpleNamespace(id=1))
    assert [a["account"] for a in out["accounts"]] == [4, 5]
    assert out["accounts"][0]["folders"] == [{"folder": "INBOX", "complete": True, "synced_at": 50, "server": 3, "cached": 1}]
    assert out["accounts"][0]["push"] == {"mode": "off"} and out["background"]["running"] is False

