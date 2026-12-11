"""Webgate (FlareSolverr) sessions are closed after a search, and solves are
capped: each session is a Chrome instance the solver keeps running, and a
scan used to leave hundreds of them behind."""

import asyncio
import json
import logging
from unittest.mock import Mock

import pytest
from werkzeug import Response

from maigret.checking import (
    CloudflareWebgateChecker,
    maigret as search,
    prepare_webgate_run,
)
from maigret.sites import MaigretSite


def _protected_site(name):
    return MaigretSite(name, {
        "url": f"https://{name.lower()}.example/{{username}}",
        "urlMain": f"https://{name.lower()}.example",
        "checkType": "message",
        "presenseStrs": ["profile of"],
        "absenceStrs": ["no such user"],
        "protection": ["cf_js_challenge"],
        "usernameClaimed": "a",
        "usernameUnclaimed": "b",
    })


@pytest.mark.asyncio
async def test_reused_sessions_are_destroyed_after_the_search(httpserver):
    commands = []

    def solver(request):
        body = json.loads(request.data)
        commands.append((body["cmd"], body.get("session")))
        if body["cmd"] == "request.get":
            payload = {"status": "ok", "solution": {"status": 200, "response": "profile of alice"}}
        else:
            payload = {"status": "ok"}
        return Response(json.dumps(payload), content_type="application/json")

    httpserver.expect_request("/v1", method="POST").respond_with_handler(solver)
    config = {
        "trigger_protection": ["cf_js_challenge"],
        "reuse_sessions": True,
        "modules": [{"name": "fs", "method": "json_api", "url": httpserver.url_for("/v1"),
                     "max_timeout_ms": 5000}],
    }
    sites = {name: _protected_site(name) for name in ("Alpha", "Beta", "Gamma")}

    results = await search(
        username="alice", site_dict=sites, logger=logging.getLogger("test"),
        query_notify=Mock(), timeout=5, no_progressbar=True, cloudflare_bypass=config,
        is_parsing_enabled=False,
    )

    assert all(r["status"].is_found() for r in results.values())
    opened = {sid for cmd, sid in commands if cmd == "request.get"}
    destroyed = {sid for cmd, sid in commands if cmd == "sessions.destroy"}
    assert len(opened) == 3
    assert destroyed == opened


@pytest.mark.asyncio
async def test_solves_are_capped_per_search():
    config = prepare_webgate_run({
        "trigger_protection": ["cf_js_challenge"],
        "max_concurrency": 2,
        "modules": [{"name": "fs", "method": "json_api", "url": "http://127.0.0.1:1/v1"}],
    })
    active, peak = 0, 0

    async def slow_solve(self):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.05)
        active -= 1
        return "ok", 200, None

    checkers = []
    for i in range(6):
        c = CloudflareWebgateChecker(logger=Mock(), config=config)
        c.prepare(url=f"https://site{i}.example/u")
        checkers.append(c)

    original = CloudflareWebgateChecker._check_modules
    CloudflareWebgateChecker._check_modules = slow_solve
    try:
        await asyncio.gather(*(c.check() for c in checkers))
    finally:
        CloudflareWebgateChecker._check_modules = original

    assert peak == 2


@pytest.mark.asyncio
async def test_by_default_no_session_is_kept_open(httpserver):
    """Without session reuse FlareSolverr closes the browser after each
    request, so nothing accumulates during a long scan."""
    commands = []

    def solver(request):
        body = json.loads(request.data)
        commands.append(body)
        return Response(json.dumps({"status": "ok", "solution": {
            "status": 200, "response": "profile of alice"}}), content_type="application/json")

    httpserver.expect_request("/v1", method="POST").respond_with_handler(solver)
    config = {
        "trigger_protection": ["cf_js_challenge"],
        "modules": [{"name": "fs", "method": "json_api", "url": httpserver.url_for("/v1"),
                     "max_timeout_ms": 5000}],
    }
    await search(
        username="alice", site_dict={"Alpha": _protected_site("Alpha")},
        logger=logging.getLogger("test"), query_notify=Mock(), timeout=5,
        no_progressbar=True, cloudflare_bypass=config, is_parsing_enabled=False,
    )
    assert [c["cmd"] for c in commands] == ["request.get"]
    assert "session" not in commands[0]
