"""Compact & full headers: hands the browser every raw header (decoded) for the full view."""

MAX_HEADERS = 200
MAX_VALUE = 4000


def register(api):
    @api.hook("message_view")
    def view(ctx, parsed, msg):
        headers = parsed.get("headers") or []
        return {"headers": [[k, (v or "")[:MAX_VALUE]] for k, v in headers[:MAX_HEADERS]]}
