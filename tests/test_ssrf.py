"""The SSRF guard. Pure unit tests: no network, no services."""

from __future__ import annotations

import socket
import urllib.error
import urllib.request

import pytest

from pmcloud import ssrf
from pmcloud.ssrf import SSRFError, check_url, guarded_open, validate_url

BLOCKED = [
    # schemes
    "file:///etc/passwd",
    "ftp://example.com/x",
    "gopher://example.com/",
    "data:text/plain,hi",
    "javascript:alert(1)",
    "//example.com/no-scheme",
    "example.com",
    # localhost
    "http://localhost/",
    "http://LOCALHOST:8000/",
    "http://localhost./",
    "http://foo.localhost/",
    "http://127.0.0.1/",
    "http://127.1.2.3:6379/",
    "http://[::1]/",
    "http://0.0.0.0/",
    "http://[::]/",
    # private CIDRs
    "http://10.0.0.1/",
    "http://10.255.255.255/",
    "http://172.16.0.1/",
    "http://172.31.255.254/",
    "http://192.168.1.1/",
    "http://[fc00::1]/",
    "http://[fd12:3456:789a::1]/",
    # link-local, incl. the cloud metadata endpoint
    "http://169.254.169.254/latest/meta-data/",
    "http://169.254.0.1/",
    "http://[fe80::1]/",
    # other non-routable ranges
    "http://100.64.0.1/",
    "http://192.0.2.1/",
    "http://224.0.0.1/",
    "http://255.255.255.255/",
    # ways of spelling a private address that naive filters miss
    "http://2130706433/",
    "http://0x7f000001/",
    "http://0177.0.0.1/",
    "http://127.1/",
    "http://[::ffff:127.0.0.1]/",
    "http://[::ffff:10.0.0.1]/",
    "http://[64:ff9b::7f00:1]/",
    # internal names, credentials, malformed
    "http://db.internal/",
    "http://printer.local/",
    "http://user:pass@example.com/",
    "http://example.com\\@127.0.0.1/",
    "http://exa mple.com/",
    "http://example.com/\r\nHost: evil",
    "http://",
    "http://example.com:99999/",
    "",
]


@pytest.mark.parametrize("url", BLOCKED)
def test_blocked(url: str) -> None:
    with pytest.raises(SSRFError):
        validate_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/",
        "https://example.com/path?q=1#frag",
        "https://sub.example.co.uk:8443/a",
        "http://8.8.8.8/",
        "https://[2606:4700:4700::1111]/",
    ],
)
def test_allowed(url: str) -> None:
    assert validate_url(url) == url


def _fake_dns(monkeypatch: pytest.MonkeyPatch, *answers: list[str]) -> None:
    """Make getaddrinfo return each answer list in turn (the last one repeats)."""
    queue = list(answers)

    def getaddrinfo(host, port, *args, **kwargs):
        addresses = queue.pop(0) if len(queue) > 1 else queue[0]
        return [
            (
                socket.AF_INET6 if ":" in a else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (a, port, 0, 0) if ":" in a else (a, port),
            )
            for a in addresses
        ]

    monkeypatch.setattr(ssrf.socket, "getaddrinfo", getaddrinfo)


@pytest.mark.parametrize(
    "address", ["10.0.0.5", "127.0.0.1", "169.254.169.254", "192.168.0.10", "::1", "fe80::1"]
)
def test_public_name_resolving_to_private_address_is_blocked(monkeypatch, address) -> None:
    _fake_dns(monkeypatch, [address])
    with pytest.raises(SSRFError, match="non-public"):
        check_url("http://innocent.example.com/")


def test_one_private_record_among_public_ones_blocks_the_host(monkeypatch) -> None:
    _fake_dns(monkeypatch, ["93.184.216.34", "10.0.0.5"])
    with pytest.raises(SSRFError):
        check_url("http://mixed.example.com/")


def test_public_resolution_passes(monkeypatch) -> None:
    _fake_dns(monkeypatch, ["93.184.216.34"])
    assert check_url("https://example.com/x") == "https://example.com/x"


def test_unresolvable_host_is_blocked(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise socket.gaierror("nope")

    monkeypatch.setattr(ssrf.socket, "getaddrinfo", boom)
    with pytest.raises(SSRFError, match="could not resolve"):
        check_url("http://nxdomain.example.com/")


def test_fetch_blocks_before_connecting(monkeypatch) -> None:
    def no_sockets(*args, **kwargs):
        raise AssertionError("a socket was opened for a blocked URL")

    monkeypatch.setattr(ssrf.socket, "socket", no_sockets)
    with pytest.raises(SSRFError):
        guarded_open("http://169.254.169.254/latest/meta-data/", 1.0, "test")


def test_dns_rebinding_is_caught_at_connect_time(monkeypatch) -> None:
    """Public at check time, private at connect time: the fetch must still refuse."""
    _fake_dns(monkeypatch, ["93.184.216.34"], ["127.0.0.1"])
    assert check_url("http://rebind.example.com/")

    def no_sockets(*args, **kwargs):
        raise AssertionError("connected to a rebound private address")

    monkeypatch.setattr(ssrf.socket, "socket", no_sockets)
    with pytest.raises(SSRFError, match="non-public"):
        guarded_open("http://rebind.example.com/", 1.0, "test")


@pytest.mark.parametrize(
    "target",
    ["http://169.254.169.254/", "http://localhost/admin", "file:///etc/passwd", "http://10.0.0.1/"],
)
def test_redirect_to_blocked_target_is_refused(target: str) -> None:
    handler = ssrf._GuardedRedirectHandler()
    request = urllib.request.Request("http://example.com/")
    with pytest.raises(urllib.error.URLError, match="SSRF guard"):
        handler.redirect_request(request, None, 302, "Found", {}, target)


def test_opener_has_no_file_ftp_or_proxy_handlers() -> None:
    kinds = {type(h).__name__ for h in ssrf._build_opener().handlers}
    assert not kinds & {"FileHandler", "FTPHandler", "DataHandler", "ProxyHandler"}
