"""Templates: saved replies and snippets, per person, kept on the server so every device has
them. The HTML is cleaned like everything the composer sends (parse.sanitize_compose)."""
import secrets

from fastapi import Body, Depends, HTTPException

from fukumail import security
from fukumail.mail import parse

MAX = 100                 # templates per person
MAX_HTML = 100_000        # characters of one template's HTML
MAX_TEXT = 50_000


def register(api):
    current_user = security.current_user

    def load(user_id):
        return api.storage(user_id).get("templates") or []

    def save_all(user_id, items):
        api.storage(user_id).set("templates", items)

    def clean(body):
        name = str(body.get("name") or "").strip()[:80]
        if not name:
            raise HTTPException(400, "Give the template a name")
        html = body.get("html") or ""
        text = body.get("text") or ""
        if not isinstance(html, str) or not isinstance(text, str):
            raise HTTPException(400, "html and text must be text")
        if len(html) > MAX_HTML or len(text) > MAX_TEXT:
            raise HTTPException(413, "That template is too long")
        html = parse.sanitize_compose(html) if html else ""
        if not text.strip() and html:
            text = parse.html_to_text(html)
        if not text.strip():
            raise HTTPException(400, "The template is empty")
        return {"name": name, "subject": str(body.get("subject") or "").strip()[:200], "html": html, "text": text}

    @api.router.get("/list")
    def r_list(user=Depends(current_user)):
        return {"templates": load(user.id)}

    @api.router.post("/save")
    def r_save(body: dict = Body(...), user=Depends(current_user)):
        """Add a template, or change the one with this id."""
        item = clean(body)
        items = load(user.id)
        tid = body.get("id")
        if tid:
            for i, old in enumerate(items):
                if old.get("id") == tid:
                    items[i] = {**item, "id": tid}
                    break
            else:
                raise HTTPException(404, "That template is gone. Was it deleted on another device?")
        else:
            if len(items) >= MAX:
                raise HTTPException(400, f"You have {MAX} templates already. Delete one first.")
            tid = secrets.token_hex(6)
            items.append({**item, "id": tid})
        save_all(user.id, items)
        return {"ok": True, "id": tid, "templates": items}

    @api.router.post("/delete")
    def r_delete(body: dict = Body(...), user=Depends(current_user)):
        items = [t for t in load(user.id) if t.get("id") != body.get("id")]
        save_all(user.id, items)
        return {"ok": True, "templates": items}

    @api.mcp_tool("list_templates", "List the user's saved reply templates (name, subject, text). Use one as the "
                  "body of create_draft when it fits; fill in {first_name}, {name}, {my_name} and {date}.", {
                      "type": "object", "properties": {}}, access="read")
    def mcp_list(user, args):
        return {"templates": [{"name": t["name"], "subject": t.get("subject", ""), "text": t["text"]} for t in load(user.id)]}
