"""Activation requests must leave through the scan's proxy (issue #3323).

Activation mints IP-bound tokens and cookies. When it bypassed --proxy it
exposed the caller's real address and minted tokens for the wrong exit IP.
"""

import asyncio
import json
from unittest.mock import Mock

import pytest

from maigret.activation import ParsingActivator
from maigret.checking import check_site_for_username
from maigret.result import MaigretCheckStatus
from maigret.sites import MaigretSite


class RecordingHttpProxy:
    """Minimal HTTP proxy: records each request line and answers every
    request itself with a fixed JSON body. aiohttp_socks opens a CONNECT
    tunnel even for http:// targets, so the tunnelled request is answered
    too (it is plain HTTP, since the targets here are http://)."""

    def __init__(self, body):
        self.body = json.dumps(body).encode()
        self.request_lines = []
        self.server = None

    async def _read_request_line(self, reader):
        head = await reader.readuntil(b"\r\n\r\n")
        line = head.split(b"\r\n", 1)[0].decode()
        self.request_lines.append(line)
        return line

    async def _handle(self, reader, writer):
        line = await self._read_request_line(reader)
        if line.startswith("CONNECT "):
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            await self._read_request_line(reader)
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            b"Content-Length: " + str(len(self.body)).encode() + b"\r\n"
            b"Connection: close\r\n\r\n" + self.body
        )
        await writer.drain()
        # Let the client hang up first: closing with the exchange still in
        # flight sends an RST on Windows (WinError 10053) before it is read.
        await asyncio.wait_for(reader.read(), timeout=5)
        writer.close()
        await writer.wait_closed()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()

    @property
    def url(self):
        host, port = self.server.sockets[0].getsockname()[:2]
        return f"http://{host}:{port}"


def _vimeo_site():
    # .invalid never resolves (RFC 2606): the request can only succeed if it
    # really goes through the proxy rather than straight to the host.
    return MaigretSite(
        "Vimeo",
        {
            "url": "https://vimeo.invalid/{username}",
            "urlMain": "https://vimeo.invalid",
            "headers": {"User-Agent": "test", "Authorization": "jwt stale"},
            "activation": {"url": "http://vimeo.invalid/viewer"},
        },
    )


@pytest.mark.asyncio
async def test_activation_goes_through_configured_proxy(monkeypatch):
    # An environment proxy must not override the explicit one.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    site = _vimeo_site()

    async with RecordingHttpProxy({"jwt": "via-proxy"}) as proxy:
        await ParsingActivator.vimeo(site, Mock(), timeout=5, proxy=proxy.url)

    assert proxy.request_lines[0] == "CONNECT vimeo.invalid:80 HTTP/1.1"
    assert proxy.request_lines[1] == "GET /viewer HTTP/1.1"
    assert site.headers["Authorization"] == "jwt via-proxy"


@pytest.mark.asyncio
async def test_check_passes_checker_proxy_to_activation(monkeypatch):
    site = MaigretSite(
        "Proxied",
        {
            "url": "https://proxied.example/{username}",
            "urlMain": "https://proxied.example",
            "checkType": "status_code",
            "activation": {"method": "capture", "marks": ["NEEDS_ACTIVATION"]},
            "protocol": "https",
        },
    )

    class FakeChecker:
        proxy = "socks5h://127.0.0.1:1080"

        def __init__(self):
            self.calls = 0
            self.url = self.headers = self.payload = None
            self.allow_redirects, self.timeout, self.method = True, 0, "get"

        def prepare(self, url, headers=None, allow_redirects=True, timeout=0,
                    method="get", payload=None, encoding=None):
            self.url, self.headers = url, headers

        async def check(self):
            self.calls += 1
            return ("NEEDS_ACTIVATION" if self.calls == 1 else "ok"), 200, None

    seen = {}

    async def capture(site, logger, **kwargs):
        seen.update(kwargs)

    monkeypatch.setattr(
        ParsingActivator, "capture", staticmethod(capture), raising=False
    )
    options = {
        "parsing": False,
        "cookie_jar": None,
        "forced": True,
        "id_type": "username",
        "timeout": 3,
        "proxy": "http://ignored-when-checker-has-one:1",
        "checkers": {"https": FakeChecker()},
    }

    _, result = await check_site_for_username(site, "a", options, Mock(), Mock())

    # socks5h is the libcurl spelling; aiohttp_socks needs socks5 (proxy-side
    # DNS either way), so activation must not crash on the curl checker's URL.
    assert seen["proxy"] == "socks5://127.0.0.1:1080"
    assert result["status"].status == MaigretCheckStatus.CLAIMED
