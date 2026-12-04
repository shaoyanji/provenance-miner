"""SSRF guard for customer-supplied URLs.

The worker fetches URLs a customer hands us, from inside our network. Without a
guard that is a read primitive against Postgres, Redis, the object store and
the cloud metadata endpoint. Two layers, both required:

1. :func:`validate_url` — a static check, no network. Run by the API at submit
   time so an obviously bad URL is a ``validation_error``, not a failed run.
2. :func:`guarded_open` — the fetch itself. The address check happens on the
   resolved IP *at connect time* and the socket connects to that exact vetted
   address, so a hostname that resolves to a public IP for the check and a
   private one for the connection (DNS rebinding) gains nothing. Every redirect
   hop opens a new connection through the same guard.

Only ``http`` and ``https`` are allowed. Anything that is not a globally
routable unicast address is blocked: loopback, RFC 1918, link-local (including
169.254.169.254), CGNAT, unique-local, multicast, reserved, unspecified, and
IPv6 forms that embed an IPv4 address (v4-mapped, 6to4, NAT64, Teredo).
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

ALLOWED_SCHEMES = frozenset({"http", "https"})
MAX_REDIRECTS = 5

_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost"})
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain", ".home.arpa")

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class SSRFError(ValueError):
    """A URL or address the guard refuses to touch. The message is safe to show."""


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 address tunnels or maps to, if any."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[1]
    if ip in _NAT64 or ip in _NAT64_LOCAL:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    # IPv4-compatible (::a.b.c.d), deprecated but still parsed by some stacks.
    if int(ip) >> 32 == 0 and int(ip) > 1:
        return ipaddress.IPv4Address(int(ip))
    return None


def is_public_ip(ip: IPAddress) -> bool:
    """True only for a globally routable unicast address."""
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(ip)
        if embedded is not None:
            return is_public_ip(embedded)
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local)
    ):
        return False
    return ip.is_global


def _parse_ip_literal(host: str) -> IPAddress | None:
    """Parse a host as an IP, including the legacy forms a resolver accepts.

    ``inet_aton`` turns ``2130706433``, ``0x7f.1`` and ``127.1`` into
    127.0.0.1, so the guard must read them the same way the socket layer will.
    """
    candidate = host.strip("[]")
    try:
        return ipaddress.ip_address(candidate.split("%", 1)[0])
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(candidate))
    except (OSError, ValueError):
        return None


def validate_url(url: str) -> str:
    """Static check of a customer URL. Returns the URL, or raises :class:`SSRFError`.

    No DNS lookup happens here; :func:`guarded_open` re-checks the resolved
    address when the fetch is actually made.
    """
    if not isinstance(url, str) or not url.strip():
        raise SSRFError("url is empty")
    if any(ch in url for ch in ("\r", "\n", "\t", " ")) or "\\" in url:
        raise SSRFError("url contains whitespace or a backslash")
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise SSRFError(f"url is malformed: {exc}") from None
    del port

    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SSRFError(f"scheme {scheme or '(none)'!r} is not allowed; use http or https")
    if parts.username is not None or parts.password is not None:
        raise SSRFError("urls with embedded credentials are not allowed")

    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        raise SSRFError("url has no host")
    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES):
        raise SSRFError(f"host {host!r} is not a public host")

    ip = _parse_ip_literal(host)
    if ip is not None and not is_public_ip(ip):
        raise SSRFError(f"address {ip} is not publicly routable")
    return url


def resolve_public(host: str, port: int) -> list[tuple[int, tuple[Any, ...]]]:
    """Resolve ``host`` and return its addresses, refusing if *any* is non-public.

    All-or-nothing on purpose: a name with one public and one private record is
    exactly what a rebinding attack looks like.
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFError(f"could not resolve host {host!r}: {exc}") from None
    if not infos:
        raise SSRFError(f"host {host!r} has no addresses")

    out: list[tuple[int, tuple[Any, ...]]] = []
    for family, _type, _proto, _canon, sockaddr in infos:
        ip = ipaddress.ip_address(str(sockaddr[0]).split("%", 1)[0])
        if not is_public_ip(ip):
            raise SSRFError(f"host {host!r} resolves to non-public address {ip}")
        out.append((family, sockaddr))
    return out


def check_url(url: str) -> str:
    """:func:`validate_url` plus a DNS resolution check. Used just before a fetch."""
    validate_url(url)
    parts = urllib.parse.urlsplit(url)
    default_port = 443 if parts.scheme.lower() == "https" else 80
    resolve_public(parts.hostname or "", parts.port or default_port)
    return url


def _connect_vetted(host: str, port: int, timeout: float | None) -> socket.socket:
    """Open a TCP connection to ``host`` only via an address that passed the guard."""
    last_error: OSError | None = None
    for family, sockaddr in resolve_public(host, port):
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            if timeout is not None:
                sock.settimeout(timeout)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_error = exc
            sock.close()
    raise last_error or OSError(f"could not connect to {host}:{port}")


class _GuardedHTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = _connect_vetted(self.host, self.port, self.timeout)


class _GuardedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("context", ssl.create_default_context())
        self._guard_context: ssl.SSLContext = kwargs["context"]
        super().__init__(*args, **kwargs)

    def connect(self) -> None:
        sock = _connect_vetted(self.host, self.port, self.timeout)
        # SNI and certificate verification still use the hostname, not the IP.
        self.sock = self._guard_context.wrap_socket(sock, server_hostname=self.host)


class _GuardedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_GuardedHTTPConnection, req)


class _GuardedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
        return self.do_open(_GuardedHTTPSConnection, req)


class _GuardedRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(
        self, req: urllib.request.Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> urllib.request.Request | None:
        try:
            validate_url(newurl)
        except SSRFError as exc:
            raise urllib.error.URLError(f"redirect blocked by SSRF guard: {exc}") from None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _build_opener() -> urllib.request.OpenerDirector:
    """An opener with only the guarded handlers.

    Built by hand rather than with ``build_opener`` so no proxy, ``file:``,
    ``ftp:`` or ``data:`` handler is ever installed.
    """
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.UnknownHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
        _GuardedRedirectHandler(),
        _GuardedHTTPHandler(),
        _GuardedHTTPSHandler(),
    ):
        opener.add_handler(handler)
    return opener


def guarded_open(url: str, timeout: float, user_agent: str, *, max_bytes: int = 5_000_000) -> bytes:
    """Fetch ``url`` through the guard and return at most ``max_bytes`` of body.

    Raises :class:`SSRFError` for a blocked URL or address, and the usual
    ``urllib.error`` exceptions for transport failures.
    """
    validate_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})  # noqa: S310
    try:
        with _build_opener().open(request, timeout=timeout) as response:
            body: bytes = response.read(max_bytes + 1)
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, SSRFError):
            raise exc.reason from None
        raise
    if len(body) > max_bytes:
        raise ValueError(f"response larger than {max_bytes} bytes")
    return body
