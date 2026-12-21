"""Outbound connections (fukumail.net): private addresses are refused, and the connection
goes to the address that was checked, so DNS can't change its answer in between
(DNS rebinding). Also the callers that used to look the name up twice."""
import socket

import pytest
from conftest import load_plugin
from fastapi import HTTPException

from fukumail import net

PUBLIC, PRIVATE = "93.184.216.34", "10.0.0.5"


def answers(*ips):
    """A getaddrinfo that answers with these addresses, one per call when several are given
    as a list (to play a rebinding DNS server)."""
    calls = []

    def fake(host, port, *args, **kwargs):
        calls.append(host)
        ip = ips[min(len(calls), len(ips)) - 1]
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, port))]
    return fake, calls


@pytest.mark.parametrize("ip", ["10.1.2.3", "172.16.0.1", "192.168.1.3", "127.0.0.1", "169.254.169.254",
                                "0.0.0.0", "::1", "fd00::1", "fe80::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "224.0.0.1",
                                # shared address space (Tailscale, carrier-grade NAT), site-local,
                                # NAT64 and 6to4 wrapping 127.0.0.1, benchmarking, documentation
                                "100.64.1.1", "100.100.100.100", "fec0::1", "64:ff9b::7f00:1",
                                "2002:7f00:1::", "198.18.0.1", "192.0.2.1"])
def test_blocked_private(ip):
    assert net.blocked(ip)


@pytest.mark.parametrize("ip", [PUBLIC, "1.1.1.1", "2606:4700:4700::1111"])
def test_public_allowed(ip):
    assert not net.blocked(ip)


def test_resolve(monkeypatch):
    fake, _ = answers(PRIVATE)
    monkeypatch.setattr(net.socket, "getaddrinfo", fake)
    with pytest.raises(net.BlockedAddress):
        net.resolve("intranet.example", 443)
    assert net.resolve("intranet.example", 443, allow_private=True) == PRIVATE


def test_resolve_unknown_host(monkeypatch):
    def fail(*a, **k):
        raise socket.gaierror("not found")
    monkeypatch.setattr(net.socket, "getaddrinfo", fail)
    with pytest.raises(net.BlockedAddress):
        net.resolve("nowhere.invalid", 443)


def test_connection_is_pinned_to_the_checked_address(monkeypatch):
    """The DNS server answers public first and private after: only one lookup happens, and
    the socket goes to the public address."""
    fake, calls = answers(PUBLIC, PRIVATE)
    monkeypatch.setattr(net.socket, "getaddrinfo", fake)
    dialled = []

    def create_connection(addr, timeout=None, *a, **k):
        dialled.append(addr)
        raise ConnectionRefusedError("test")
    monkeypatch.setattr(net.socket, "create_connection", create_connection)
    with pytest.raises(OSError):
        net.request("POST", "http://rebind.example/x?y=1", body=b"z")
    assert calls == ["rebind.example"]
    assert dialled == [(PUBLIC, 80)]


def test_connection_refuses_other_schemes():
    with pytest.raises(net.BlockedAddress):
        net.connection("ftp://example.com/file")


# --- the callers ------------------------------------------------------------------

unsub = load_plugin("list-unsubscribe")


def test_one_click_needs_https():
    with pytest.raises(HTTPException) as exc:
        unsub.one_click("http://shop.example/unsub")
    assert exc.value.status_code == 400


def test_one_click_refuses_private(monkeypatch):
    fake, _ = answers(PRIVATE)
    monkeypatch.setattr(net.socket, "getaddrinfo", fake)
    with pytest.raises(HTTPException) as exc:
        unsub.one_click("https://shop.example/unsub")
    assert exc.value.status_code == 400


@pytest.mark.parametrize("status, ok", [(200, True), (302, True), (404, False)])
def test_one_click_status(monkeypatch, status, ok):
    seen = {}

    def fake_request(method, url, body=None, headers=None, **kw):
        seen.update(method=method, url=url, body=body, headers=headers)
        return status
    monkeypatch.setattr(unsub.net, "request", fake_request)
    if ok:
        assert unsub.one_click("https://shop.example/unsub?u=1") == status
    else:
        with pytest.raises(HTTPException) as exc:
            unsub.one_click("https://shop.example/unsub?u=1")
        assert exc.value.status_code == 502
    assert seen["method"] == "POST" and seen["body"] == b"List-Unsubscribe=One-Click"


def test_push_has_no_unpinned_lookup():
    push = load_plugin("push")
    assert not hasattr(push, "public_host")
    assert push.net is net


BROKEN = ["https://example.com:99999/x", "https://example.com:port/", "https://[x", "https://[::1"]


@pytest.mark.parametrize("url", BROKEN)
def test_a_broken_address_is_refused_with_a_reason(url):
    """Python raises ValueError for these, which used to end as a server error."""
    with pytest.raises(net.BlockedAddress):
        net.connection(url)
    with pytest.raises(HTTPException) as e:
        load_plugin("list-unsubscribe").one_click(url)
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        load_plugin("push").check_endpoint(url)
    assert e.value.status_code == 400
    feedlib = load_plugin("feeds").feedlib
    for call in (feedlib.normalise_url, feedlib.fetch):
        with pytest.raises(feedlib.FeedError):
            call(url)
    davlib = load_plugin("dav").davlib
    with pytest.raises(davlib.DavError) as e:
        davlib.Client(url).url("")
    assert e.value.status == 400


def test_one_broken_link_does_not_end_a_feed_or_a_calendar_list():
    feedlib = load_plugin("feeds").feedlib
    assert feedlib.web_url("http://[") == "" and feedlib.web_url("http://a.example/") == "http://a.example/"
    page = '<link rel="alternate" type="application/rss+xml" href="{}">'
    assert feedlib.find_feed_links(page.format("http://[") + page.format("/rss"), "https://a.example/") == ["https://a.example/rss"]
    answer = '<d:multistatus xmlns:d="DAV:"><d:response><d:href>{}</d:href></d:response><d:response><d:href>/b/</d:href></d:response></d:multistatus>'
    found = load_plugin("dav").davlib.multistatus(answer.format("http://["), "https://a.example/")
    assert [r["href"] for r in found] == ["/b/"]
def test_https_is_pinned_too_and_checks_the_name(monkeypatch):
    """The socket goes to the checked address; the certificate and SNI are for the name."""
    fake, _ = answers(PUBLIC)
    monkeypatch.setattr(net.socket, "getaddrinfo", fake)
    monkeypatch.setattr(net.socket, "create_connection", lambda addr, timeout=None: ("sock", addr))
    for verify in (True, False):
        conn, path = net.connection("https://mail.example/a/b?c=1", verify=verify)
        wrapped = []

        def wrap_socket(sock, server_hostname, wrapped=wrapped):
            wrapped.append((sock, server_hostname))
        monkeypatch.setattr(conn._context, "wrap_socket", wrap_socket)
        conn.connect()
        assert path == "/a/b?c=1" and wrapped == [(("sock", (PUBLIC, 443)), "mail.example")]
        assert conn._context.minimum_version == net.ssl.TLSVersion.TLSv1_2
        assert conn._context.check_hostname is verify


def test_a_request_answers_its_status_and_follows_no_redirect():
    """A redirect could point at a private address that was never checked: it is a status."""
    import http.server
    import threading

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(302)
            self.send_header("Location", "http://10.0.0.5/admin")
            self.end_headers()

        def log_message(self, *args):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        assert net.request("POST", f"http://127.0.0.1:{server.server_port}/u", body=b"List-Unsubscribe=One-Click",
                           allow_private=True, timeout=5) == 302
    finally:
        server.server_close()
    with pytest.raises(net.BlockedAddress):                       # and without allow_private, not at all
        net.request("POST", f"http://127.0.0.1:{server.server_port}/u")
