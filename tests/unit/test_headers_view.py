"""Full headers: every header for the reader, within limits."""
from conftest import hook, load_plugin, registered

hv = load_plugin("headers-view")


def test_headers_within_limits():
    view = hook(registered("headers-view", hv)[0], "message_view")
    headers = [("Subject", "x" * 5000), ("X-Empty", None)] + [("Received", "hop")] * 300
    out = view(None, {"headers": headers}, {})["headers"]
    assert len(out) == hv.MAX_HEADERS and out[0] == ["Subject", "x" * hv.MAX_VALUE] and out[1] == ["X-Empty", ""]
    assert view(None, {}, {}) == {"headers": []}
