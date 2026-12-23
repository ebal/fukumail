"""Outbound connections to addresses that people or mail chose.

FukuMail reaches servers it doesn't control: feeds, CalDAV, push services, unsubscribe
links, sending servers someone added. Two rules keep that from reaching the machines next
to FukuMail:

- refuse private, loopback, link-local and other non-public addresses (unless the
  administrator allows them for that feature), and
- connect to the address that was checked. Looking the name up again would let a DNS
  server answer with a public address for the check and a private one for the connection
  (DNS rebinding).
"""
import http.client
import ipaddress
import socket
import ssl
from urllib.parse import urlsplit


class BlockedAddress(Exception):
    """The host can't be found, or is on a network FukuMail may not reach."""


def blocked(ip) -> bool:
    """True for an address FukuMail must not reach on someone's behalf.

    Anything that isn't global is refused, which also covers 100.64.0.0/10 (shared address
    space, used by Tailscale and carrier-grade NAT). The other checks stay because Python
    counts a few non-public ranges as global: NAT64 (64:ff9b::/96, which can wrap
    127.0.0.1) and the old IPv6 site-local range (fec0::/10)."""
    ip = ipaddress.ip_address(ip)
    if ip.version == 6 and ip.ipv4_mapped:       # ::ffff:127.0.0.1 is 127.0.0.1
        ip = ip.ipv4_mapped
    return (not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            or ip.is_multicast or ip.is_unspecified or (ip.version == 6 and ip.is_site_local))


def split(url):
    """(parts, port) of an http(s) URL. Raises BlockedAddress when it isn't one, or is
    broken: urlsplit raises ValueError for "https://[x", and .port for "https://x:99999"."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise BlockedAddress("That address isn't valid") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedAddress(f"Unsupported address: {url}")
    return parts, port or (443 if parts.scheme == "https" else 80)


def resolve(host, port, allow_private=False) -> str:
    """The address to connect to for host:port. Raises BlockedAddress when the name can't
    be found or any of its addresses is private (unless allow_private)."""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError) as exc:
        raise BlockedAddress(f"Can't find {host}") from exc
    if not infos:
        raise BlockedAddress(f"Can't find {host}")
    if not allow_private and any(blocked(info[4][0]) for info in infos):
        raise BlockedAddress(f"{host} is on a private network")
    return infos[0][4][0]


class PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTP to `host`, connected to the address `ip` that was already checked."""

    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS to `host` (certificate and SNI for the name), connected to the address `ip`."""

    def __init__(self, host, port, ip, timeout, context):
        super().__init__(host, port, timeout=timeout, context=context)
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def connection(url, allow_private=False, timeout=10, verify=True):
    """A pinned connection for an http(s) URL, and the path to request. Raises BlockedAddress."""
    parts, port = split(url)
    ip = resolve(parts.hostname, port, allow_private)
    if parts.scheme == "https":
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if not verify:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        conn = PinnedHTTPSConnection(parts.hostname, port, ip, timeout, ctx)
    else:
        conn = PinnedHTTPConnection(parts.hostname, port, ip, timeout)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return conn, path


def request(method, url, body=None, headers=None, allow_private=False, timeout=10, verify=True):
    """One request, without following redirects. Returns the HTTP status.
    Raises BlockedAddress, or OSError / http.client.HTTPException on network trouble."""
    conn, path = connection(url, allow_private, timeout, verify)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        res = conn.getresponse()
        res.read(64 * 1024)          # a little of the body, so the server sees a clean read
        return res.status
    finally:
        conn.close()
