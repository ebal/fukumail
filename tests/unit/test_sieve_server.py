"""Filters against a small ManageSieve server on 127.0.0.1: signing in, reading and saving
the rules and the vacation reply, another active script (included or replaced), the old
script name, and what each failure tells the person."""
import socketserver
import threading
import types

import pytest
from conftest import endpoint, hook, load_plugin, registered
from fastapi import HTTPException

from fukumail import db, legacy, security
from fukumail.mail.imap import MailError
from fukumail.security import User

sv = load_plugin("sieve")
ALL = "fileinto copy imap4flags vacation date relational include"


class Sieve(socketserver.StreamRequestHandler):
    """RFC 5804, the parts FukuMail uses. The class attributes are the server's state."""
    scripts, active, caps, password, log = {}, None, {}, "pw", []

    def caps_lines(self):
        return [f'"{k}"' + (f' "{v}"' if v else "") for k, v in Sieve.caps.items()]

    def say(self, *lines):
        self.wfile.write("".join(f"{line}\r\n" for line in lines).encode())

    def literal(self, line):
        """The command line, and its {n+} literal when there is one."""
        if line.endswith("+}"):
            n = int(line[line.rindex("{") + 1:-2])
            data = self.rfile.read(n).decode()
            self.rfile.readline()
            return line[:line.rindex("{")].strip(), data
        return line, None

    def handle(self):
        self.say(*self.caps_lines(), 'OK "ready"')
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line, data = self.literal(raw.decode().rstrip("\r\n"))
            word, _, rest = line.partition(" ")
            names = [p for p in rest.split('"')[1::2]]
            Sieve.log.append(word)
            if word == "LOGOUT":
                return self.say('OK "bye"')
            if word == "AUTHENTICATE":
                import base64
                ok = base64.b64decode(names[1]).split(b"\0")[2].decode() == Sieve.password
                self.say('OK "signed in"' if ok else 'NO "Authentication failed"')
            elif word == "LISTSCRIPTS":
                self.say(*[f'"{n}"' + (" ACTIVE" if n == Sieve.active else "") for n in Sieve.scripts], 'OK ""')
            elif word == "GETSCRIPT":
                body = Sieve.scripts[names[0]].replace("\n", "\r\n")
                self.say(f"{{{len(body.encode())}}}", body, 'OK ""')
            elif word == "CHECKSCRIPT":
                self.say('NO {16}', "line 1: syntax!") if "reject" in data else self.say('OK ""')
            elif word == "PUTSCRIPT":
                Sieve.scripts[names[0]] = data.replace("\r\n", "\n")
                self.say('OK ""')
            elif word == "SETACTIVE":
                Sieve.active = names[0]
                self.say('OK ""')
            elif word == "RENAMESCRIPT":
                if "RENAME" not in Sieve.caps:
                    self.say('NO "unknown command"')
                    continue
                Sieve.scripts[names[1]] = Sieve.scripts.pop(names[0])
                Sieve.active = names[1] if Sieve.active == names[0] else Sieve.active
                self.say('OK ""')
            else:
                self.say('BYE "what?"')
                return


@pytest.fixture
def server():
    Sieve.scripts, Sieve.active, Sieve.password, Sieve.log = {}, None, "pw", []
    Sieve.caps = {"IMPLEMENTATION": "test", "SIEVE": ALL, "SASL": "PLAIN", "RENAME": ""}
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Sieve)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()
    srv.server_close()


ME = User(1, "me@example.com", "Me", {})


@pytest.fixture
def plugin(empty_db, server, monkeypatch):
    monkeypatch.setenv("APP_SECRET", "s" * 40)
    monkeypatch.setattr(security, "_fernet", None)
    db.run("INSERT INTO users(id, email, display_name, prefs) VALUES (1, 'me@example.com', 'Me', '{}')")
    db.run("""INSERT INTO accounts(id, user_id, email, username, protocol, incoming, smtp, secret)
              VALUES (4, 1, 'me@example.com', 'me', 'imap', '{"host": "mail.example.org"}', '{}', ?)""", (security.encrypt("pw"),))
    settings = {"host": "127.0.0.1", "port": server, "security": "none"}
    m, api = registered("sieve", sv, settings)
    return types.SimpleNamespace(m=m, api=api, settings=settings, read=api.exports["read"], write=api.exports["write"])


RULE = {"name": "Bills", "conditions": [{"field": "from", "op": "contains", "value": "bank"}], "actions": [{"type": "move", "folder": "Bills"}]}


def test_nothing_saved_yet(plugin):
    state = plugin.read(ME)
    assert (state["available"], state["script"], state["active"], state["foreign_active"], state["account"]) == (True, "fukumail", False, None, 4)
    assert state["model"]["rules"] == [] and state["can_include"] and "vacation" in state["extensions"]


def test_save_activate_and_read_back(plugin):
    out = plugin.write(ME, {"rules": [RULE], "vacation": {}})
    assert out["active"] and out["included"] is None and Sieve.active == "fukumail"
    assert 'fileinto "Bills";' in Sieve.scripts["fukumail"]
    assert [r["name"] for r in plugin.read(ME)["model"]["rules"]] == ["Bills"]
    plugin.write(ME, {"rules": [], "vacation": {}})
    assert Sieve.log.count("SETACTIVE") == 1                                # already active: not again


def test_another_active_script_is_included(plugin):
    Sieve.scripts, Sieve.active = {"mine": "keep;\n"}, "mine"
    out = plugin.write(ME, {"rules": [RULE], "vacation": {}})
    assert out["included"] == "mine" and 'include :personal :optional "mine";' in Sieve.scripts["fukumail"] and Sieve.active == "fukumail"


def test_another_active_script_without_include(plugin):
    Sieve.caps["SIEVE"] = "fileinto copy imap4flags vacation"
    Sieve.scripts, Sieve.active = {"mine": "keep;\n"}, "mine"
    with pytest.raises(HTTPException) as e:
        plugin.write(ME, {"rules": [RULE], "vacation": {}})
    assert e.value.status_code == 409 and "“mine” are active" in e.value.detail
    assert plugin.write(ME, {"rules": [RULE], "vacation": {}}, replace_other=True)["included"] is None
    assert Sieve.active == "fukumail"


def test_the_old_script_name_is_renamed_or_kept(plugin):
    Sieve.scripts, Sieve.active = {legacy.SIEVE_SCRIPT: "keep;\n"}, legacy.SIEVE_SCRIPT
    assert plugin.read(ME)["script"] == "fukumail" and Sieve.active == "fukumail"
    Sieve.scripts, Sieve.active = {legacy.SIEVE_SCRIPT: "keep;\n"}, legacy.SIEVE_SCRIPT
    del Sieve.caps["RENAME"]
    assert plugin.read(ME)["script"] == legacy.SIEVE_SCRIPT                 # an older server: it stays


def test_a_script_the_server_refuses(plugin):
    rule = {**RULE, "actions": [{"type": "move", "folder": "reject"}]}
    with pytest.raises(HTTPException) as e:
        plugin.write(ME, {"rules": [rule], "vacation": {}})
    assert e.value.status_code == 400 and e.value.detail == "line 1: syntax!" and "fukumail" not in Sieve.scripts


def test_an_extension_the_server_lacks(plugin):
    Sieve.caps["SIEVE"] = "fileinto"
    with pytest.raises(HTTPException) as e:
        plugin.write(ME, {"rules": [{**RULE, "actions": [{"type": "flag"}]}], "vacation": {}})
    assert e.value.status_code == 400 and "imap4flags" in e.value.detail


@pytest.mark.parametrize("change, says", [
    (lambda p: setattr(Sieve, "password", "other"), "didn't accept your sign-in"),
    (lambda p: Sieve.caps.update(SASL="LOGIN"), "doesn't accept password sign-in"),
    (lambda p: p.settings.update(security="starttls"), "doesn't offer STARTTLS"),
    (lambda p: p.settings.update(port=1), "Can't reach the filter server 127.0.0.1:1"),
])
def test_what_each_failure_says(plugin, change, says):
    change(plugin)
    state = plugin.read(ME)
    assert state["available"] is False and says in state["error"] and state["model"]["rules"] == []
    with pytest.raises(HTTPException) as e:
        plugin.write(ME, {"rules": [], "vacation": {}})
    assert e.value.status_code == 502 and says in e.value.detail


def test_the_accounts_own_server(plugin, monkeypatch):
    plugin.settings["host"] = ""
    pinned = []

    def pin(server, port):
        pinned.append((server["host"], port))
        raise MailError("mail.example.org is on a private network")
    monkeypatch.setattr(sv, "server_pin", pin)
    state = plugin.read(ME)
    assert "private network" in state["error"] and pinned == [("mail.example.org", plugin.settings["port"])]
    db.run("""UPDATE accounts SET incoming='{}'""")
    assert plugin.read(ME)["error"] == "No filter server is configured"


def test_filters_need_an_imap_account(plugin):
    db.run("UPDATE accounts SET protocol='pop3'")
    with pytest.raises(HTTPException) as e:
        plugin.read(ME)
    assert e.value.status_code == 404
    with pytest.raises(HTTPException):
        plugin.read(ME, account=99)


def test_routes_and_tools(plugin):
    assert endpoint(plugin.api, "/state")(account=None, user=ME)["available"] is True
    out = endpoint(plugin.api, "/state", "PUT")(body={"rules": [RULE], "vacation": {}, "account": 4}, user=ME)
    assert [r["name"] for r in out["model"]["rules"]] == ["Bills"]
    assert "fileinto" in endpoint(plugin.api, "/preview", "POST")(body={"rules": [RULE]}, user=ME)["script"]
    with pytest.raises(HTTPException) as e:
        endpoint(plugin.api, "/preview", "POST")(body={"rules": [{"name": "x", "actions": []}]}, user=ME)
    assert e.value.status_code == 400 and "nothing to do" in e.value.detail
    tools = plugin.m.mcp_tools
    assert tools["get_mail_filters"]["fn"](ME, {})["available"] is True
    vac = tools["set_vacation_reply"]["fn"](ME, {"enabled": True, "body": "Away until Monday", "days": 3, "subject": None})
    assert (vac["enabled"], vac["days"], vac["body"]) == (True, 3, "Away until Monday") and "vacation :days 3" in Sieve.scripts["fukumail"]
    assert [r["name"] for r in plugin.read(ME)["model"]["rules"]] == ["Bills"]                       # the rules stay


def test_the_vacation_tool_when_filters_are_down(plugin):
    plugin.settings["port"] = 1
    with pytest.raises(HTTPException) as e:
        plugin.m.mcp_tools["set_vacation_reply"]["fn"](ME, {"enabled": False})
    assert e.value.status_code == 502


def test_the_reader_offers_the_list_id(plugin):
    view = hook(plugin.m, "message_view")
    assert view(None, {"list_id": "Dev talk <dev.lists.example.org>"}, {}) == {"list_id": "dev.lists.example.org"}
    assert view(None, {"list_id": "plain-id"}, {}) == {"list_id": "plain-id"}
    assert view(None, {}, {}) is None


# --- odd input is the person's mistake (400), never a server error ----------------------------

ODD = [None, True, 5, 1.5, float("inf"), 10 ** 400, "", "x", "a\r\nb", "\ud800", [], ["x"], [None], [[]], {}, {"a": 1}]


def swapped(value):
    """`value` with every part of it, at any depth, replaced by each odd value in turn."""
    yield from ODD
    if isinstance(value, dict):
        for key in value:
            for other in swapped(value[key]):
                yield {**value, key: other}
    elif isinstance(value, list):
        for i in range(len(value)):
            for other in swapped(value[i]):
                yield [*value[:i], other, *value[i + 1:]]


FULL = {"rules": [{"id": "1", "name": "Bills", "enabled": True, "match": "any", "stop": True,
                   "conditions": [{"field": "header", "op": "is", "value": "1", "header": "X-Spam"}, {"field": "size", "op": "over", "value": "5M"}],
                   "actions": [{"type": "move", "folder": "Bills"}, {"type": "forward", "address": "a@example.org", "keep": True}]}],
        "vacation": {"enabled": True, "subject": "Away", "body": "Until Monday", "days": 3, "start": "2027-01-01", "end": "2027-01-02",
                     "addresses": ["me@example.com"], "from": "me@example.com"}}


def test_no_odd_filter_is_a_server_error(plugin):
    preview, save = endpoint(plugin.api, "/preview", "POST"), endpoint(plugin.api, "/state", "PUT")
    assert "Bills" in preview(body=FULL, user=ME)["script"]
    errors = []

    def attempt(route, body):
        try:
            route(body=body, user=ME)["script"].encode()
        except HTTPException as exc:
            if exc.status_code >= 500:
                errors.append((exc.status_code, exc.detail, body))
        except Exception as exc:  # noqa: BLE001 - what the test looks for: it would be a 500
            errors.append((type(exc).__name__, str(exc)[:80], body))
    for body in swapped(FULL):
        if isinstance(body, dict):              # the API itself refuses any other body
            attempt(preview, body)
    for odd in ODD:
        attempt(save, {"rules": [RULE], "account": odd})
    attempt(save, {"rules": [{**RULE, "name": "\ud800"}]})
    assert not errors, f"{len(errors)} server errors:\n" + "\n".join(str(e)[:260] for e in errors[:400])
