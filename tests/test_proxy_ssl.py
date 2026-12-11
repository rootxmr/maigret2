"""Checks over a proxy must ignore certificate errors like direct checks do."""

import ssl
from unittest.mock import Mock, patch

import pytest

from maigret.checking import SimpleAiohttpChecker


class _Stop(Exception):
    pass


@pytest.mark.asyncio
@pytest.mark.parametrize('proxy', ['socks5://127.0.0.1:9050', 'http://127.0.0.1:8080'])
async def test_proxy_connector_gets_the_non_verifying_ssl_context(proxy):
    captured = {}

    def fake_from_url(url, **kwargs):
        captured.update(kwargs)
        raise _Stop

    checker = SimpleAiohttpChecker(proxy=proxy, logger=Mock())
    checker.prepare(url='https://expired.example/user')
    with patch('aiohttp_socks.ProxyConnector.from_url', side_effect=fake_from_url):
        with pytest.raises(_Stop):
            await checker.check()

    # Without it aiohttp verified certificates again, so sites with expired
    # or self-signed certs failed only when a proxy was in use.
    context = captured['ssl']
    assert context.verify_mode == ssl.CERT_NONE
    assert context.check_hostname is False
