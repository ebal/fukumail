"""Upgrades from FukuMail's old name (legacy.py): files, keys, cookies, ids and Sieve."""
import os
import sqlite3

import pytest

os.environ.setdefault("APP_SECRET", "unit-test-secret-" + "z" * 40)

from conftest import load_plugin                          # noqa: E402
from fukumail import db, legacy                           # noqa: E402
from fukumail.config import DEFAULTS, config, deep_merge  # noqa: E402

OLD = legacy.OLD
SECRET = "old-version-secret-" + "x" * 32
# "hunter2" encrypted by the version before the rename, with SECRET: its current key, then
# the SHA-256 key that came before it.
OLD_TOKENS = [
    b"gAAAAABrH93n5WMapWnO5uurSl4Fp6qZgPXNK-j0a9-oDIUhxkXRQDItIqhfwTiztRCoUq_bu32Otheet9_9K2GUD55ew0ldvQ==",
    b"gAAAAABrH93nvTXt3fnNQZMcCouDn2EeNn6vL5u5pQ9Qvca3XiHJozLb5QiCcbLbU2ryWyQknan4bK86qs3sZWPemRFaCHjeIg==",
]


@pytest.mark.parametrize("which", [0, 1])
def test_old_keys_read_what_the_old_version_stored(which):
    assert legacy.fernets(SECRET)[which].decrypt(OLD_TOKENS[which]) == b"hunter2"


def test_old_environment_names_still_work(monkeypatch):
    monkeypatch.setenv(f"{OLD.upper()}_DATA", "/old")
    monkeypatch.delenv("FUKUMAIL_DATA", raising=False)
    monkeypatch.setenv(f"{OLD.upper()}_CONFIG", "/old.yaml")
    monkeypatch.setenv("FUKUMAIL_CONFIG", "/new.yaml")
    legacy.environment()
    assert os.environ["FUKUMAIL_DATA"] == "/old"
    assert os.environ["FUKUMAIL_CONFIG"] == "/new.yaml"      # the new name wins


def test_files_move_once_and_never_overwrite(tmp_path):
    for suffix in ("", "-wal", "-shm"):
        (tmp_path / f"{OLD}.db{suffix}").write_text("old" + suffix)
    (tmp_path / "backups").mkdir()
    (tmp_path / "backups" / f"{OLD}-20261201-030000.db.gz").write_text("b1")
    (tmp_path / "backups" / f"{OLD}-notes.txt").write_text("not a backup")
    new = str(tmp_path / "fukumail.db")
    legacy.move_files(str(tmp_path), new)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["backups", "fukumail.db", "fukumail.db-shm", "fukumail.db-wal"]
    assert (tmp_path / "fukumail.db-wal").read_text() == "old-wal"
    assert sorted(p.name for p in (tmp_path / "backups").iterdir()) == ["fukumail-20261201-030000.db.gz", f"{OLD}-notes.txt"]
    (tmp_path / f"{OLD}.db").write_text("stray")
    legacy.move_files(str(tmp_path), new)
    assert (tmp_path / "fukumail.db").read_text() == "old"      # the new one is never replaced


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "fukumail.db"))
    monkeypatch.setattr(db._local, "conn", None, raising=False)
    monkeypatch.setattr(config, "data", deep_merge(DEFAULTS, {}))
    yield tmp_path
    if getattr(db._local, "conn", None):
        db._local.conn.close()
        db._local.conn = None


def test_an_old_install_upgrades(data):
    """An old data folder: the database moves, and made-up ids move to the new name in
    core and plugin tables, while real Message-IDs stay as they were."""
    db.init()
    made_up, real = f"<1.INBOX.7@{OLD}.local>", "<abc@example.com>"
    db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES(1, 1, 'me@example.com', 'me', 'imap', '{}', '{}', x'00')""")
    for uid, msgid in ((7, made_up), (8, real)):
        db.run("INSERT INTO messages(account_id, folder, uid, msgid, thread) VALUES(1, 'INBOX', ?, ?, ?)", (uid, msgid, msgid))
    db.run("INSERT INTO tags(id, user_id, name) VALUES(1, 1, 'work')")
    db.run("INSERT INTO message_tags(user_id, tag_id, msgid) VALUES(1, 1, ?)", (made_up,))
    db.run("CREATE TABLE plugin_x(msgid TEXT)")
    db.run("INSERT INTO plugin_x VALUES(?)", (made_up,))
    db.run(f"PRAGMA user_version = {db.MIGRATIONS.index(legacy.msgid_sql)}")    # as the version before the rename
    db._local.conn.close()
    db._local.conn = None
    os.rename(data / "fukumail.db", data / f"{OLD}.db")

    db.init()
    new = made_up.replace(f"@{OLD}.local>", "@fukumail.local>")
    assert not (data / f"{OLD}.db").exists()
    assert [r["msgid"] for r in db.q("SELECT msgid FROM messages ORDER BY uid")] == [new, real]
    assert [r["thread"] for r in db.q("SELECT thread FROM messages ORDER BY uid")] == [new, real]
    assert db.one("SELECT msgid FROM message_tags")["msgid"] == new
    assert db.one("SELECT msgid FROM plugin_x")["msgid"] == new


def test_msgid_sql_on_an_empty_database():
    assert legacy.msgid_sql(sqlite3.connect(":memory:")) == "SELECT 1"


def scope(cookie):
    return {"headers": [(b"host", b"x"), (b"cookie", cookie.encode())]}


def test_old_cookies_move_to_the_new_names():
    s = scope(f"theme=dark; {OLD}_session=tok1; {OLD}_admin=tok2")
    assert legacy.move_cookies(s) == {"fukumail_session": "tok1", "fukumail_admin": "tok2"}
    cookie = dict(s["headers"])[b"cookie"].decode()
    assert "fukumail_session=tok1" in cookie and "fukumail_admin=tok2" in cookie and "theme=dark" in cookie
    assert OLD not in cookie


def test_a_new_cookie_wins_and_plain_requests_are_left_alone():
    s = scope(f"{OLD}_session=old; fukumail_session=new")
    assert legacy.move_cookies(s) == {}
    assert legacy.move_cookies({"headers": [(b"host", b"x")]}) == {}


class FakeSieve:
    def __init__(self, fail=False):
        self.fail, self.renamed = fail, []

    def rename(self, old, new):
        if self.fail:
            raise RuntimeError("RENAMESCRIPT not supported")
        self.renamed.append((old, new))


def test_sieve_script_is_renamed_on_the_server():
    ms, scripts = FakeSieve(), [{"name": OLD, "active": True}, {"name": "roundcube", "active": False}]
    assert legacy.sieve_rename(ms, scripts) == "fukumail"
    assert ms.renamed == [(OLD, "fukumail")]
    assert scripts[0] == {"name": "fukumail", "active": True}


def test_sieve_keeps_the_old_name_when_the_server_cant_rename():
    assert legacy.sieve_rename(FakeSieve(fail=True), [{"name": OLD, "active": True}]) == OLD


def test_sieve_leaves_a_new_install_alone():
    ms = FakeSieve()
    assert legacy.sieve_rename(ms, [{"name": "fukumail", "active": True}, {"name": OLD, "active": False}]) == "fukumail"
    assert legacy.sieve_rename(ms, []) == "fukumail"
    assert ms.renamed == []


def test_sieve_reads_rules_saved_under_the_old_marker():
    sv = load_plugin("sieve")
    model = sv.validate({"vacation": {"enabled": True, "subject": "Away", "body": "Back soon", "days": 7}})
    script = sv.build_script(model, ["vacation"])
    assert sv.read_model(script.replace(sv.MARK, legacy.SIEVE_MARK)) == model


def test_the_app_signs_in_with_an_old_cookie_and_renames_it():
    import asyncio

    from starlette.requests import Request
    from starlette.responses import Response

    from fukumail import main
    seen = []

    async def call_next(request):
        seen.append(dict(Request(request.scope).cookies))
        return Response("ok")

    request = Request({"type": "http", "method": "GET", "path": "/api/me", "query_string": b"", "scheme": "https",
                       "server": ("mail.example.com", 443), "root_path": "",
                       "headers": [(b"cookie", f"{OLD}_session=tok1".encode())]})
    response = asyncio.run(main.security_headers(request, call_next))
    assert seen == [{"fukumail_session": "tok1"}]
    cookies = [v.decode() for k, v in response.raw_headers if k == b"set-cookie"]
    assert any(c.startswith("fukumail_session=tok1;") and "HttpOnly" in c and "Secure" in c for c in cookies)
    assert any(c.startswith(f"{OLD}_session=") and "Max-Age=0" in c for c in cookies)


def test_tokens_with_the_old_prefix_still_sign_in(data):
    from types import SimpleNamespace

    from fukumail import security
    db.init()
    db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
    old = legacy.TOKEN_PREFIX + "s3cret"
    db.run("""INSERT INTO api_tokens(user_id, name, token_hash, prefix, created_at, access)
              VALUES(1, 'old', ?, ?, 0, 'read')""", (security.token_hash(old), old[:10]))
    assert security.bearer_user(SimpleNamespace(headers={"authorization": f"Bearer {old}"})).email == "me@example.com"


def test_new_tokens_use_the_new_name(data, monkeypatch):
    from fukumail import service, tokens
    monkeypatch.setattr(tokens, "allowed_most", lambda: "send")
    db.init()
    db.run("INSERT INTO users(id, email, created_at) VALUES(1, 'me@example.com', 0)")
    user = type("U", (), {"id": 1, "token": None})()
    made = service.new_api_token(user, "agent", "read", 30)
    assert made["token"].startswith("fukumail_")
    assert db.one("SELECT prefix FROM api_tokens")["prefix"] == made["token"][:13]
