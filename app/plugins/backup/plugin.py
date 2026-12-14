"""Backup: a nightly copy of FukuMail's database in data/backups.

The copy is made with `VACUUM INTO`, which reads one consistent snapshot of the database.
In WAL mode a reader never blocks writers, so mail sync keeps running while it works.
Plugins then get the copy (`backup_copy` hook) to drop what can be rebuilt, such as the
local search index; the copy is compacted again, checked (`PRAGMA quick_check`),
optionally gzipped, and old copies are removed.

After a restore, the search index fills itself again from the mail server in the
background; until then, searches ask the mail server about the mail it hasn't read yet.

Restore: stop FukuMail, replace data/fukumail.db with the copy (gunzip it first) and delete
data/fukumail.db-wal and data/fukumail.db-shm. Stored mail passwords are encrypted with
APP_SECRET, so the copy is only useful with the same .env.
"""
import gzip
import os
import re
import shutil
import sqlite3
import threading
import time

from fastapi import Depends, HTTPException

from fukumail import db
from fukumail.plugins import plugins
from fukumail.security import current_admin

NAME_RE = re.compile(r"^fukumail-(\d{8}-\d{6})\.db(\.gz)?$")
CHECK_EVERY = 300          # seconds between "is it time yet?" checks


def backup_dir(setting=""):
    """Where backups go: the `folder` setting, or data/backups. A backup on the same disk as
    the database doesn't survive that disk, so the setting can name another one, mounted into
    the container (see docker-compose.yml)."""
    folder = (setting or "").strip()
    if not folder:
        return os.path.join(db.DATA_DIR, "backups")
    if not os.path.isabs(folder):
        raise RuntimeError(f"The backup folder must be a full path inside the container, like /backups, not {folder!r}")
    return folder


def check_folder(folder):
    """Refuse, with the fix, a folder FukuMail can't write: usually one that isn't mounted."""
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"Can't make the backup folder {folder}: {exc.strerror}. Mount a folder there in "
                           "docker-compose.yml, or clear the setting to use data/backups.") from exc
    if not os.access(folder, os.W_OK | os.X_OK):
        raise RuntimeError(f"FukuMail can't write to the backup folder {folder}: it runs as {os.getuid()}:{os.getgid()}, "
                           "so give that user the folder on the host.")


def list_backups(folder=None):
    """Backups, newest first: [{name, size, created}]."""
    folder = folder or backup_dir()
    if not os.path.isdir(folder):
        return []
    out = []
    for name in os.listdir(folder):
        m = NAME_RE.match(name)
        if m:
            st = os.stat(os.path.join(folder, name))
            out.append({"name": name, "size": st.st_size, "created": int(st.st_mtime), "stamp": m.group(1)})
    return sorted(out, key=lambda b: b["stamp"], reverse=True)


def make_backup(source=None, folder=None, compress=True, now=None, trim=None):
    """Copy the database into `folder`; returns the new backup's entry. `trim(connection)`
    may drop rebuildable data from the copy before it is compacted and saved."""
    source = source or db.DB_PATH
    folder = folder or backup_dir()
    check_folder(folder)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time()))
    final = os.path.join(folder, f"fukumail-{stamp}.db")
    part = final + ".part"
    for leftover in (part, part + ".gz"):
        if os.path.exists(leftover):
            os.remove(leftover)
    c = sqlite3.connect(source, timeout=30, isolation_level=None)
    try:
        c.execute("VACUUM INTO ?", (part,))
    finally:
        c.close()
    if trim:
        c = sqlite3.connect(part, isolation_level=None)
        try:
            c.execute("BEGIN")
            trim(c)
            c.execute("COMMIT")
            c.execute("VACUUM")
        finally:
            c.close()
    check = sqlite3.connect(part)
    try:
        ok = check.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        check.close()
    if ok != "ok":
        os.remove(part)
        raise RuntimeError(f"The copy failed its check: {ok}")
    if compress:
        with open(part, "rb") as src, gzip.open(part + ".gz", "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
        os.remove(part)
        final, part = final + ".gz", part + ".gz"
        read_back(part)
    os.replace(part, final)
    os.chmod(final, 0o600)
    return next(b for b in list_backups(folder) if b["name"] == os.path.basename(final))


def read_back(path):
    """Read a compressed copy to its end, which checks gzip's CRC: what went to the disk (a
    full or failing one, a network share) reads back as written."""
    try:
        with gzip.open(path, "rb") as fh:
            while fh.read(1024 * 1024):
                pass
    except (OSError, EOFError) as exc:
        os.remove(path)
        raise RuntimeError(f"The compressed copy doesn't read back: {exc}") from exc


def prune(keep, folder=None):
    """Remove all but the newest `keep` backups; returns the names removed."""
    folder = folder or backup_dir()
    removed = []
    for b in list_backups(folder)[max(1, int(keep)):]:
        os.remove(os.path.join(folder, b["name"]))
        removed.append(b["name"])
    return removed


def due(last, hour, now=None):
    """True when today's backup hour has passed and the newest backup is older than it."""
    now = now or time.time()
    t = time.localtime(now)
    today = time.mktime((t.tm_year, t.tm_mon, t.tm_mday, int(hour) % 24, 0, 0, 0, 0, -1))
    if now < today:
        today -= 86400
    return (last or 0) < today


def register(api):
    lock = threading.Lock()
    state = {"running": False, "last_error": None, "last_run": 0}

    def run():
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "A backup is already running")
        state["running"] = True
        try:
            start = time.time()
            folder = backup_dir(api.settings.get("folder"))
            made = make_backup(folder=folder, compress=bool(api.settings.get("compress", True)),
                               trim=lambda c: plugins.call("backup_copy", c))
            removed = prune(int(api.settings.get("keep") or 7), folder)
            api.log.info("Backup %s made in %.0fs (%.1f MB)%s", made["name"], time.time() - start, made["size"] / 1048576,
                         f", removed {len(removed)} old" if removed else "")
            state.update(last_error=None, last_run=int(time.time()))
            return made
        except Exception as exc:
            api.log.exception("Backup failed")
            state["last_error"] = str(exc)
            raise
        finally:
            state["running"] = False
            lock.release()

    def loop():
        time.sleep(60)
        while True:
            try:
                if api.enabled:
                    newest = list_backups(backup_dir(api.settings.get("folder")))
                    if due(newest[0]["created"] if newest else 0, api.settings.get("hour", 3)):
                        run()
            except Exception:
                pass     # logged in run(); try again at the next check
            time.sleep(CHECK_EVERY)

    @api.hook("startup")
    def start():
        threading.Thread(target=loop, name="backup", daemon=True).start()

    @api.router.get("/", dependencies=[Depends(current_admin)])      # → GET /api/plugins/backup/
    def overview():
        try:
            folder = backup_dir(api.settings.get("folder"))
        except RuntimeError as exc:
            return {"folder": api.settings.get("folder"), "backups": [], **state, "last_error": str(exc)}
        return {"folder": folder, "backups": list_backups(folder), **state}

    @api.router.post("/run", dependencies=[Depends(current_admin)])
    def run_now():
        try:
            return {"ok": True, "backup": run()}
        except HTTPException:
            raise
        except RuntimeError as exc:      # a folder that isn't mounted, a copy that failed its check: say which
            raise HTTPException(400, f"Backup failed: {exc}") from exc
        except Exception as exc:
            raise HTTPException(500, f"Backup failed: {exc}") from exc
