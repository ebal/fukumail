"""Server-side filters and a vacation reply, through ManageSieve (RFC 5804).

FukuMail keeps one Sieve script of its own (`script_name`, default "fukumail"). The rules
and the vacation reply are stored inside it as a JSON comment, so the editor can read
them back, and turned into Sieve below it. If another script is already active (made
by Roundcube, say), FukuMail's script runs first and then `include`s it, so nothing the
person had stops working. Without the include extension they choose to replace it.

Pure parts (`build_script`, `read_model`, `parse_capabilities`, quoting) are unit tested;
`ManageSieve` is a small client, since Python has none built in.
"""
import base64
import json
import logging
import re
import socket

from fastapi import Body, Depends, HTTPException

from fukumail import legacy, service
from fukumail.config import config
from fukumail.mail import accounts
from fukumail.mail.imap import MailError, server_pin, tls_context
from fukumail.security import current_user

log = logging.getLogger("fukumail.plugin.sieve")

MARK = "# fukumail:v1 "
FIELDS = {"from", "to", "cc", "to_or_cc", "subject", "list_id", "header", "size", "all"}
OPS = {"contains", "not_contains", "is", "not_is", "starts", "ends", "address_is", "not_address_is", "domain_is", "not_domain_is"}
ADDRESS_FIELDS = {"from", "to", "cc", "to_or_cc"}       # "address is" compares just the address
ACTIONS = {"move", "copy", "mark_read", "flag", "forward", "discard"}
HEADER_NAME = re.compile(r"^[A-Za-z0-9-]{1,60}$")
SIZE = re.compile(r"^\d{1,9}[KMG]?$", re.I)
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
EMAIL = re.compile(r"^[^@\s\"]+@[^@\s\"]+\.[^@\s\"]+$")


class SieveError(Exception):
    pass


# --- Sieve text -------------------------------------------------------------------

def q(text):
    """A Sieve quoted string."""
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def glob(text):
    """Literal text inside a :matches pattern."""
    return re.sub(r"([*?\\])", r"\\\1", str(text))


def ql(items):
    items = list(items)
    return q(items[0]) if len(items) == 1 else "[" + ", ".join(q(i) for i in items) + "]"


def _test(cond):
    field, op, value = cond.get("field"), cond.get("op", "contains"), str(cond.get("value", ""))
    if field == "all":
        return "true", set()
    if field == "size":
        return f"size :{'under' if op == 'under' else 'over'} {value.upper()}", set()
    headers = {"to_or_cc": ["to", "cc"], "list_id": ["list-id"], "header": [cond.get("header", "")]}.get(field, [field])
    negate = op.startswith("not_")
    base = op[4:] if negate else op
    if base == "address_is":                  # the address alone, any case: not "xbad@x.org" for "bad@x.org"
        test = f"address :is :all {ql(headers)} {q(value)}"
    elif base == "domain_is":                 # the domain itself and the ones under it, nothing longer
        test = (f"anyof (address :is :domain {ql(headers)} {q(value)}, "
                f"address :matches :domain {ql(headers)} {q('*.' + glob(value))})")
    elif base == "starts":
        test = f"header :matches {ql(headers)} {q(glob(value) + '*')}"
    elif base == "ends":
        test = f"header :matches {ql(headers)} {q('*' + glob(value))}"
    else:
        test = f"header :{base} {ql(headers)} {q(value)}"
    return ("not " + test) if negate else test, set()


def _action(act, need):
    kind = act.get("type")
    if kind == "move":
        need.add("fileinto")
        return [f"fileinto {q(act['folder'])};"]
    if kind == "copy":
        need.update({"fileinto", "copy"})
        return [f"fileinto :copy {q(act['folder'])};"]
    if kind == "mark_read":
        need.add("imap4flags")
        return ['addflag "\\\\Seen";']
    if kind == "flag":
        need.add("imap4flags")
        return ['addflag "\\\\Flagged";']
    if kind == "forward":
        if act.get("keep", True):
            need.add("copy")
            return [f"redirect :copy {q(act['address'])};"]
        return [f"redirect {q(act['address'])};"]
    if kind == "discard":
        return ["discard;"]
    return []


# Flags must be set before the message is filed, so they apply to the stored copy.
ACTION_ORDER = {"mark_read": 0, "flag": 0, "copy": 1, "forward": 1, "move": 2, "discard": 3}


def build_script(model, capabilities, include=None):
    """Sieve script for {rules, vacation}. Raises SieveError for something the server
    can't do. `include` names a script to run afterwards."""
    model = validate(model)
    need, body = set(), []
    vac = model["vacation"]
    if vac["enabled"]:
        need.add("vacation")
        args = [f":days {int(vac['days'])}"]
        if vac["subject"]:
            args.append(f":subject {q(vac['subject'])}")
        if vac["addresses"]:
            args.append(f":addresses {ql(vac['addresses'])}")
        if vac["from"]:
            args.append(f":from {q(vac['from'])}")
        line = f"vacation {' '.join(args)} {q(vac['body'])};"
        dates = []
        if vac["start"]:
            dates.append(f'currentdate :value "ge" "date" {q(vac["start"])}')
        if vac["end"]:
            dates.append(f'currentdate :value "le" "date" {q(vac["end"])}')
        if dates:
            need.update({"date", "relational"})
            cond = dates[0] if len(dates) == 1 else f"allof({', '.join(dates)})"
            body += ["# Vacation reply", f"if {cond} {{", f"    {line}", "}"]
        else:
            body += ["# Vacation reply", line]
        body.append("")
    for rule in model["rules"]:
        if not rule["enabled"]:
            continue
        tests = [_test(c)[0] for c in rule["conditions"]] or ["true"]
        cond = tests[0] if len(tests) == 1 else f"{'anyof' if rule['match'] == 'any' else 'allof'}({', '.join(tests)})"
        lines = []
        for act in sorted(rule["actions"], key=lambda a: ACTION_ORDER.get(a["type"], 9)):
            lines += _action(act, need)
        if rule["stop"]:
            lines.append("stop;")
        body.append(f"# {rule['name'] or 'Rule'}".replace("\n", " "))
        body += [f"if {cond} {{"] + [f"    {x}" for x in lines] + ["}"]
    if include:
        need.add("include")
        body += ["", "# Your other filters", f"include :personal :optional {q(include)};"]
    missing = sorted(need - set(capabilities))
    if missing:
        raise SieveError(f"Your mail server doesn't support {', '.join(missing)} in filters")
    head = ["# Written by FukuMail. Edit these filters in FukuMail: changes made here are replaced.",
            *(MARK + chunk for chunk in _chunks(base64.b64encode(json.dumps(model).encode()).decode(), 76))]
    req = [f"require {ql(sorted(need))};"] if need else []
    return "\n".join(head + req + [""] + body).rstrip() + "\n"


def read_model(script):
    """The rules and vacation stored in a script FukuMail wrote (None for other scripts)."""
    lines = [ln[len(mark):].strip() for ln in (script or "").splitlines()
             for mark in (MARK, legacy.SIEVE_MARK) if ln.startswith(mark)]
    if not lines:
        return None
    try:
        return validate(json.loads(base64.b64decode("".join(lines))))
    except (ValueError, SieveError):
        return None


def _text(value):
    """As text that can be sent: half a surrogate pair, which JSON can carry, becomes "?"."""
    return ("" if value is None else str(value)).encode("utf-8", "replace").decode()


def _objects(value, limit, what):
    """The first `limit` objects of a list; anything else is the sender's mistake."""
    if not value:
        return []
    if not isinstance(value, list) or not all(isinstance(x, dict) for x in value[:limit]):
        raise SieveError(f"{what} should be a list of objects")
    return value[:limit]


def _known(value, names):
    return isinstance(value, str) and value in names


def validate(model):
    """Clean a {rules, vacation} model from the browser; raises SieveError."""
    model = model or {}
    if not isinstance(model, dict):
        raise SieveError("Filters should be an object with rules and a vacation reply")
    rules = []
    for r in _objects(model.get("rules"), 200, "Rules"):
        conds, acts, title = [], [], _text(r.get("name") or "").strip()
        for c in _objects(r.get("conditions"), 20, "Conditions"):
            field, op, value = c.get("field"), c.get("op", "contains"), _text(c.get("value")).strip()
            if not _known(field, FIELDS):
                raise SieveError(f"Unknown condition: {field}")
            if field == "size":
                if op not in ("over", "under") or not SIZE.match(value):
                    raise SieveError("Size needs a number such as 500K or 2M")
            elif field != "all":
                if not _known(op, OPS):
                    raise SieveError(f"Unknown comparison: {op}")
                if op.endswith(("address_is", "domain_is")) and field not in ADDRESS_FIELDS:
                    raise SieveError("“address is” and “domain is” work with From, To and Cc")
                if not value:
                    raise SieveError(f"“{title or 'Rule'}” has a condition with no text")
            cond = {"field": field, "op": op, "value": value[:500]}
            if field == "header":
                cond["header"] = _text(c.get("header"))
                if not HEADER_NAME.match(cond["header"]):
                    raise SieveError("Header names are letters, digits and dashes")
            conds.append(cond)
        for a in _objects(r.get("actions"), 20, "Actions"):
            kind = a.get("type")
            if not _known(kind, ACTIONS):
                raise SieveError(f"Unknown action: {kind}")
            act = {"type": kind}
            if kind in ("move", "copy"):
                act["folder"] = _text(a.get("folder")).strip()
                if not act["folder"]:
                    raise SieveError("Choose a folder to move to")
            if kind == "forward":
                act["address"] = _text(a.get("address")).strip()
                if not EMAIL.match(act["address"]):
                    raise SieveError("Forward needs an email address")
                act["keep"] = bool(a.get("keep", True))
            acts.append(act)
        if not acts:
            raise SieveError(f"“{title or 'Rule'}” has nothing to do. Add an action.")
        rules.append({"id": _text(r.get("id") or len(rules))[:40], "name": title[:120].strip(),
                      "enabled": bool(r.get("enabled", True)), "match": "any" if r.get("match") == "any" else "all",
                      "conditions": conds, "actions": acts, "stop": bool(r.get("stop", True))})
    v = model.get("vacation") or {}
    if not isinstance(v, dict):
        raise SieveError("The vacation reply should be an object")
    try:
        days = int(v.get("days") or 7)
    except (TypeError, ValueError, OverflowError) as exc:
        raise SieveError("The days of the vacation reply should be a number from 1 to 30") from exc
    addresses = v.get("addresses") or []
    if not isinstance(addresses, list):
        raise SieveError("The addresses of the vacation reply should be a list")
    vac = {"enabled": bool(v.get("enabled")), "subject": _text(v.get("subject") or "")[:200].strip(),
           "body": _text(v.get("body") or "")[:5000], "days": max(1, min(days, 30)),
           "start": _text(v.get("start") or ""), "end": _text(v.get("end") or ""),
           "addresses": [_text(x).strip() for x in addresses if _text(x).strip()][:20],
           "from": _text(v.get("from") or "").strip()}
    for key in ("start", "end"):
        if vac[key] and not DATE.match(vac[key]):
            raise SieveError("Dates look like 2026-12-24")
    if vac["start"] and vac["end"] and vac["end"] < vac["start"]:
        raise SieveError("The vacation ends before it starts")
    if vac["enabled"] and not vac["body"].strip():
        raise SieveError("Write the vacation message")
    for addr in vac["addresses"] + ([vac["from"]] if vac["from"] else []):
        if not EMAIL.match(addr):
            raise SieveError(f"Not an email address: {addr}")
    return {"rules": rules, "vacation": vac}


def _chunks(text, n):
    return [text[i:i + n] for i in range(0, len(text), n)] or [""]


# --- ManageSieve protocol ------------------------------------------------------------

def parse_capabilities(lines):
    """Capability lines ('"SIEVE" "fileinto vacation"', '"STARTTLS"') → dict."""
    caps = {}
    for line in lines:
        parts = re.findall(r'"((?:[^"\\]|\\.)*)"', line)
        if parts:
            caps[parts[0].upper()] = parts[1] if len(parts) > 1 else ""
    return caps


class ManageSieve:
    """Just enough of RFC 5804: STARTTLS, AUTHENTICATE PLAIN, LISTSCRIPTS, GETSCRIPT,
    CHECKSCRIPT, PUTSCRIPT, SETACTIVE, LOGOUT."""

    def __init__(self, host, port, security="starttls", verify=True, timeout=15, address=None):
        # address: where to connect when it was checked beforehand (TLS still checks host).
        self.host, self.verify = host, verify
        try:
            sock = socket.create_connection((address or host, int(port)), timeout=timeout)
        except OSError as exc:
            raise SieveError(f"Can't reach the filter server {host}:{port} ({exc.strerror or exc})") from exc
        if security == "ssl":
            sock = tls_context(verify).wrap_socket(sock, server_hostname=host)
        self.sock = sock
        self.file = sock.makefile("rb")
        self.caps = parse_capabilities(self._response()[0])
        if security == "starttls":
            if "STARTTLS" not in self.caps:
                raise SieveError("The filter server doesn't offer STARTTLS. Ask your administrator to check the setting.")
            self._command("STARTTLS")
            self.file.close()
            self.sock = tls_context(verify).wrap_socket(self.sock, server_hostname=host)
            self.file = self.sock.makefile("rb")
            self.caps = parse_capabilities(self._response()[0])

    @property
    def extensions(self):
        return set(self.caps.get("SIEVE", "").lower().split())

    def login(self, username, password):
        if "PLAIN" not in self.caps.get("SASL", "").upper().split():
            raise SieveError("The filter server doesn't accept password sign-in (SASL PLAIN)")
        token = base64.b64encode(f"\0{username}\0{password}".encode()).decode()
        try:
            self._command(f'AUTHENTICATE "PLAIN" "{token}"')
        except SieveError as exc:
            raise SieveError("The filter server didn't accept your sign-in") from exc

    def list(self):
        lines, _ = self._command("LISTSCRIPTS")
        out = []
        for line in lines:
            m = re.match(r'^"((?:[^"\\]|\\.)*)"( ACTIVE)?', line)
            if m:
                out.append({"name": m.group(1).replace('\\"', '"').replace("\\\\", "\\"), "active": bool(m.group(2))})
        return out

    def get(self, name):
        lines, _ = self._command(f"GETSCRIPT {q(name)}")
        return "\n".join(lines)

    def check(self, script):
        self._command("CHECKSCRIPT", script)

    def put(self, name, script):
        self._command(f"PUTSCRIPT {q(name)}", script)

    def activate(self, name):
        self._command(f"SETACTIVE {q(name)}")

    def rename(self, old, new):
        self._command(f"RENAMESCRIPT {q(old)} {q(new)}")

    def close(self):
        try:
            self.sock.sendall(b"LOGOUT\r\n")
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    # plumbing
    def _command(self, line, literal=None):
        data = line.encode()
        if literal is not None:
            raw = literal.replace("\r\n", "\n").replace("\n", "\r\n").encode()
            data += f" {{{len(raw)}+}}\r\n".encode() + raw
        try:
            self.sock.sendall(data + b"\r\n")
        except OSError as exc:
            raise SieveError(f"Lost the connection to the filter server ({exc})") from exc
        lines, status = self._response()
        return lines, status

    def _readline(self):
        try:
            line = self.file.readline(65536)
        except OSError as exc:
            raise SieveError(f"Lost the connection to the filter server ({exc})") from exc
        if not line:
            raise SieveError("The filter server closed the connection")
        return line.decode("utf-8", "replace").rstrip("\r\n")

    def _response(self):
        """Lines up to OK; NO/BYE raise with the server's message. Literals {n} are read
        whole and returned as one line each."""
        lines = []
        while True:
            line = self._readline()
            m = re.search(r"\{(\d+)\+?\}$", line)
            if m and not re.match(r"^(OK|NO|BYE)\b", line):
                lines.append(self.file.read(int(m.group(1))).decode("utf-8", "replace").replace("\r\n", "\n"))
                continue
            status = re.match(r"^(OK|NO|BYE)\b(.*)$", line)
            if status:
                text = status.group(2).strip()
                lit = re.search(r"\{(\d+)\+?\}$", text)
                if lit:
                    text = text[:lit.start()] + self.file.read(int(lit.group(1))).decode("utf-8", "replace")
                    self._readline()
                text = re.sub(r'^\([^)]*\)\s*', "", text).strip().strip('"')
                if status.group(1) != "OK":
                    raise SieveError(text or "The filter server refused")
                return lines, text
            lines.append(line)


# --- plugin ---------------------------------------------------------------------------

def register(api):
    def setting(key, default):
        v = api.settings.get(key)
        return default if v in (None, "") else v

    def account_for(user, account_id=None):
        accs = [a for a in accounts.for_user(user.id) if a.protocol == "imap"]
        if account_id is not None:
            try:
                accs = [a for a in accs if a.id == int(account_id)]
            except (TypeError, ValueError, OverflowError) as exc:
                raise HTTPException(400, "account should be a number") from exc
        if not accs:
            raise HTTPException(404, "Filters need an IMAP account")
        return accs[0]

    def connect(acc):
        host = setting("host", "") or acc.incoming.get("host")
        if not host:
            raise SieveError("No filter server is configured")
        port = int(setting("port", 4190))
        try:   # the account's own server, typed at sign-in: same address check as for mail
            address = None if setting("host", "") else server_pin(acc.incoming, port)
        except MailError as exc:
            raise SieveError(str(exc)) from exc
        ms = ManageSieve(host, port, setting("security", "starttls"),
                         verify=bool(config.get("mail.tls_verify", True)), address=address)
        try:
            ms.login(acc.username, acc.password)
        except Exception:
            ms.close()
            raise
        return ms

    def snapshot(ms):
        name = setting("script_name", "fukumail")
        scripts = ms.list()
        if name == "fukumail":
            name = legacy.sieve_rename(ms, scripts)
        mine = next((s for s in scripts if s["name"] == name), None)
        foreign = next((s["name"] for s in scripts if s["active"] and s["name"] != name), None)
        model = read_model(ms.get(name)) if mine else None
        return {"available": True, "script": name, "active": bool(mine and mine["active"]),
                "foreign_active": foreign, "extensions": sorted(ms.extensions),
                "can_include": "include" in ms.extensions,
                "model": model or validate({}), "scripts": [s["name"] for s in scripts]}

    def fail(exc):
        log.info("ManageSieve: %s", exc)
        return {"available": False, "error": str(exc), "model": validate({})}

    def read(user, account=None):
        acc = account_for(user, account)
        try:
            ms = connect(acc)
        except SieveError as exc:
            return {**fail(exc), "account": acc.id}
        try:
            return {**snapshot(ms), "account": acc.id}
        except SieveError as exc:
            return {**fail(exc), "account": acc.id}
        finally:
            ms.close()

    def write(user, model, account=None, replace_other=False):
        # Filters can forward mail and the vacation reply answers it: both send.
        service.check_may_send(user, "change filters or the vacation reply")
        acc = account_for(user, account)
        try:
            ms = connect(acc)
        except SieveError as exc:
            raise HTTPException(502, str(exc)) from exc
        try:
            state = snapshot(ms)
            if state["foreign_active"] and not state["can_include"] and not replace_other:
                raise HTTPException(409, f"Your filters “{state['foreign_active']}” are active. Replace them with "
                                         "FukuMail's, or keep them and don't save here.")
            include = state["foreign_active"] if state["foreign_active"] and not replace_other else None
            script = build_script(model, ms.extensions, include=include)
            ms.check(script)
            ms.put(state["script"], script)
            if not state["active"]:
                ms.activate(state["script"])
            return {**snapshot(ms), "account": acc.id, "included": include}
        except SieveError as exc:
            raise HTTPException(400, str(exc)) from exc
        finally:
            ms.close()

    # The screener adds and removes its "screened out" rules through these.
    api.export(read=read, write=write)

    @api.hook("message_view")
    def view(ctx, parsed, msg):
        # The List-Id lets "Filter messages like this" match a mailing list, not one sender.
        lid = parsed.get("list_id") or ""
        m = re.search(r"<([^<>]+)>", lid)
        return {"list_id": (m.group(1) if m else lid).strip()} if lid else None

    @api.router.get("/state")
    def get_state(account: int = None, user=Depends(current_user)):
        """Rules, vacation reply and what the server supports."""
        return read(user, account)

    @api.router.put("/state")
    def put_state(body: dict = Body(...), user=Depends(current_user)):
        """Save {rules, vacation}; `replace_other: true` replaces another active script
        when the server can't include it."""
        return write(user, {"rules": body.get("rules"), "vacation": body.get("vacation")},
                     body.get("account"), bool(body.get("replace_other")))

    @api.router.post("/preview")
    def preview(body: dict = Body(...), user=Depends(current_user)):
        """The Sieve script these settings would produce (nothing is saved)."""
        try:
            return {"script": build_script(body, ["fileinto", "copy", "imap4flags", "vacation", "date",
                                                  "relational", "include"])}
        except SieveError as exc:
            raise HTTPException(400, str(exc)) from exc

    @api.mcp_tool("get_mail_filters", "Read the user's server-side mail filters and vacation reply.", {
        "type": "object", "properties": {}}, access="read")
    def mcp_get(user, args):
        return read(user)

    @api.mcp_tool("set_vacation_reply",
                  "Turn the out-of-office reply on or off. Dates are YYYY-MM-DD; days = how often the same "
                  "sender gets it. Ask the user before changing it.", {
                      "type": "object", "properties": {
                          "enabled": {"type": "boolean"}, "subject": {"type": "string"}, "body": {"type": "string"},
                          "start": {"type": "string"}, "end": {"type": "string"}, "days": {"type": "integer"}},
                      "required": ["enabled"]}, access="send")
    def mcp_vacation(user, args):
        service.check_may_send(user, "change filters or the vacation reply")
        state = read(user)
        if not state.get("available"):
            raise HTTPException(502, state.get("error") or "Filters are not available")
        model = state["model"]
        model["vacation"] = {**model["vacation"], **{k: v for k, v in args.items() if v is not None}}
        return write(user, model)["model"]["vacation"]
