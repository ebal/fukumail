"""Remote image blocker: decides per message whether remote content may load.

Enforcement happens in the browser through the email frame's Content-Security-Policy,
so CSS backgrounds, srcset and fonts are blocked too, not just <img>.
"""
from fastapi import Depends, HTTPException
from pydantic import BaseModel

from fukumail.security import browser_user, current_user

KINDS = ("message", "sender", "domain")


class Rule(BaseModel):
    kind: str
    value: str


def register(api):
    def rules(user_id):
        data = api.storage(user_id).get("allow", {}) or {}
        return {k: list(data.get(k, [])) for k in KINDS}

    @api.hook("remote_content_allowed")
    def allowed(ctx, parsed, msg):
        if not api.settings.get("block_by_default", True):
            return True
        sender = (parsed.get("from") or {}).get("email", "").lower()
        domain = sender.rsplit("@", 1)[-1] if "@" in sender else ""
        trusted = {d.lower().strip() for d in api.settings.get("trusted_domains") or []}
        r = rules(ctx.user.id)
        return bool(
            (domain and (domain in trusted or domain in r["domain"]))
            or (sender and sender in r["sender"])
            or ((msg or {}).get("msgid") or parsed.get("msgid") or "") in r["message"]
        )

    @api.router.get("/rules")
    def get_rules(user=Depends(current_user)):
        return rules(user.id)

    @api.router.post("/rules")
    def add_rule(rule: Rule, user=Depends(browser_user)):
        if rule.kind not in KINDS or not rule.value.strip():
            raise HTTPException(400, "kind must be message, sender or domain")
        r = rules(user.id)
        value = rule.value.strip() if rule.kind == "message" else rule.value.strip().lower()
        if value not in r[rule.kind]:
            r[rule.kind].append(value)
            r[rule.kind] = r[rule.kind][-2000:]
        api.storage(user.id).set("allow", r)
        return r

    @api.router.delete("/rules")
    def remove_rule(kind: str, value: str, user=Depends(browser_user)):
        r = rules(user.id)
        if kind in r and value in r[kind]:
            r[kind].remove(value)
            api.storage(user.id).set("allow", r)
        return r
