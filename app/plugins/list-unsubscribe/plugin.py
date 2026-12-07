"""One-click unsubscribe (RFC 2369 List-Unsubscribe, RFC 8058 List-Unsubscribe-Post).

The one-click POST is made by the server, so it only goes to public https addresses:
private, loopback and link-local targets are refused (no requests into your network).
"""
import http.client
import re
from urllib.parse import unquote, urlsplit

from fastapi import Depends, HTTPException
from pydantic import BaseModel

from halcyon import net, service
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


def one_click(url):
    """POST the one-click unsubscribe (RFC 8058). Only public https addresses, connected to
    the address that was checked, and no redirects."""
    if urlsplit(url).scheme != "https":
        raise HTTPException(400, "This unsubscribe address isn't a public https address")
    try:
        status = net.request("POST", url, body=b"List-Unsubscribe=One-Click", headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "Halcyon Webmail (one-click unsubscribe)"})
    except net.BlockedAddress as exc:
        raise HTTPException(400, "This unsubscribe address isn't a public https address") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise HTTPException(502, f"Couldn't reach the sender's server: {exc}") from exc
    if not 200 <= status < 400:
        raise HTTPException(502, f"The sender's server answered {status}")
    return status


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
