"""Windows keeps its default Proactor loop unless aiodns cannot run on it.

The selector loop that used to be forced on every Windows run is built on
select(), which fails above 512 sockets.
"""

import asyncio
import sys

import pytest

from maigret import checking

windows_only = pytest.mark.skipif(sys.platform != 'win32', reason='Windows only')


def test_probe_is_a_no_op_off_windows(monkeypatch):
    monkeypatch.setattr(checking.sys, 'platform', 'linux')
    assert checking._aiodns_needs_selector_loop() is False


@windows_only
def test_probe_detects_an_aiodns_that_needs_a_selector_loop(monkeypatch):
    def old_aiodns(loop):
        raise RuntimeError('aiodns needs a SelectorEventLoop on Windows.')

    monkeypatch.setattr(checking.aiodns, 'DNSResolver', old_aiodns)
    assert checking._aiodns_needs_selector_loop() is True


@windows_only
def test_import_keeps_the_proactor_loop_with_a_current_aiodns():
    if checking._aiodns_needs_selector_loop():
        pytest.skip('installed aiodns still needs a selector loop')
    policy = asyncio.get_event_loop_policy()
    assert not isinstance(policy, asyncio.WindowsSelectorEventLoopPolicy)
