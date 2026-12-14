"""Server side of the example plugin. register(api) is called once at start-up."""
from fastapi import Depends

from fukumail.security import current_user


def register(api):
    @api.hook("message_view")
    def view(ctx, parsed, msg):
        # The return value reaches the browser as msg.plugins["hello"].
        return {"greeting": api.settings.get("greeting", "Hello!"), "from": parsed.get("from")}

    @api.router.post("/count")  # POST /api/plugins/hello/count (it changes something, so not GET)
    def count(user=Depends(current_user)):
        store = api.storage(user.id)
        n = store.get("visits", 0) + 1
        store.set("visits", n)
        return {"visits": n}

    @api.mcp_tool("say_hello", "Greets someone by name.",
                  {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]})
    def say_hello(user, args):
        return {"text": f"{api.settings.get('greeting', 'Hello!')} {args['name']}"}
