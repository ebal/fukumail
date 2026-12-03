"""One-click unsubscribe (RFC 2369 List-Unsubscribe, RFC 8058 List-Unsubscribe-Post).

The one-click POST is made by the server, so it only goes to public https addresses:
private, loopback and link-local targets are refused (no requests into your network).
"""
import ipaddress
import re
import socket
import urllib.error
import urllib.request
from urllib.parse import unquote, urlsplit

from fastapi import Depends, HTTPException
from pydantic import BaseModel

from halcyon import service
from halcyon.mail import parse
from halcyon.security import current_user

TARGETS = re.compile(r"<([^>]+)>")


def options(parsed):
    """{"one_click": url|None, "mailto": addr|None, "web": url|None} from the headers."""
    header = parsed.get("list_unsubscribe") or ""
    post = ""
    for k, v in parsed.get("headers") or []:
        if k.lower() == "list-unsubscribe-post":
            post = v
    urls = TARGETS.findall(header)
    https = next((u for u in urls if u.lower().startswith("https://")), None)
    http = next((u for u in urls if u.lower().startswith("http")), None)
    mailto = next((u for u in urls if u.lower().startswith("mailto:")), None)
    return {
        "one_click": https if https and "one-click" in post.lower().replace(" ", "") else None,
        "mailto": mailto,
        "web": http,
    }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _public(host):
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            return False
    return True


def one_click(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or not _public(parts.hostname):
        raise HTTPException(400, "This unsubscribe address isn't a public https address")
    req = urllib.request.Request(url, data=b"List-Unsubscribe=One-Click", method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded",
                                          "User-Agent": "Halcyon Webmail (one-click unsubscribe)"})
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=10) as res:
            return res.status
    except urllib.error.HTTPError as exc:
        if 200 <= exc.code < 400:
            return exc.code
        raise HTTPException(502, f"The sender's server answered {exc.code}") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise HTTPException(502, f"Couldn't reach the sender's server: {exc}") from exc


class Target(BaseModel):
    account: int
    folder: str
    uid: int


def register(api):
    @api.hook("message_view")
    def view(ctx, parsed, msg):
        opts = options(parsed)
        if not any(opts.values()):
            return None
        return {"one_click": bool(opts["one_click"]), "mailto": bool(opts["mailto"]), "web": opts["web"]}

    @api.router.post("/unsubscribe")
    def unsubscribe(body: Target, user=Depends(current_user)):
        raw = service.raw_source(user, body.account, body.folder, body.uid)
        opts = options(parse.parse_message(raw))
        if opts["one_click"]:
            one_click(opts["one_click"])
            how = "one-click"
        elif opts["mailto"]:
            addr, _, query = opts["mailto"][7:].partition("?")
            subject = re.search(r"(?:^|&)subject=([^&]*)", query, re.I)
            service.send(user, {"account": body.account, "to": [unquote(addr)],
                                "subject": unquote(subject.group(1)) if subject else "unsubscribe",
                                "text": "unsubscribe"})
            how = "email"
        else:
            raise HTTPException(400, "This sender only offers an unsubscribe page")
        if api.settings.get("archive_after"):
            try:
                service.archive(user, body.account, body.folder, [body.uid])
            except HTTPException:
                pass
        return {"ok": True, "how": how, "archived": bool(api.settings.get("archive_after"))}
