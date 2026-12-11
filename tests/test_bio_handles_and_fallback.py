"""Leads from profile bios, the recursion drift guard, and the webgate
fallback for sites that block plain requests."""

import json
import logging
from unittest.mock import Mock

import pytest
from werkzeug import Response

from maigret.checking import blocked_sites, maigret as search, parse_usernames
from maigret.errors import CheckError
from maigret.result import MaigretCheckResult, MaigretCheckStatus
from maigret.sites import MaigretSite
from maigret.utils import extract_bio_handles, is_rewrite_of

from .test_typed_targets import cli  # noqa: F401,F811  (fixture)


@pytest.mark.parametrize('bio,handles', [
    ('\U0001F47B - dexta.2026', ['dexta.2026']),          # TikTok's "my Snapchat is"
    ('ig: some.one | sc @snapname', ['some.one', 'snapname']),
    ('snapchat: Name_2 \U0001F4F8 insta_name', ['Name_2', 'insta_name']),
    ('follow @real_handle!', ['real_handle']),
    ('mail me: a.b@gmail.com', []),                       # an email is not a handle
    ('just vibes. 18. sydney', []),
    (None, []),
])
def test_bio_handles(bio, handles):
    assert extract_bio_handles(bio) == handles


def test_tiktok_bio_becomes_a_search_lead():
    extracted = {'tiktok_username': 'dexter_._.morgan', 'bio': '\U0001F47B - dexta.2026'}
    assert parse_usernames(extracted, Mock()) == {
        'dexter_._.morgan': 'username',
        'dexta.2026': 'username',
    }


@pytest.mark.parametrize('candidate,searched,rewrite', [
    ('dexta', 'dexta.2026', True),             # cut short by the site
    ('Dexter', 'dexter_._.morgan', True),
    ('dexter_morgan', 'dexter_._.morgan', True),  # punctuation squashed
    ('Dexta2026', 'dexta2026', False),         # same name, other case
    ('zedextata', 'dexta', False),             # a different name
    ('sox0j', 'soxoj', False),
])
def test_rewrite_detection(candidate, searched, rewrite):
    assert is_rewrite_of(candidate, searched) is rewrite


async def test_recursion_does_not_follow_a_site_rewrite(cli):
    run, search_mock, _ = cli
    search_mock.side_effect = [
        {'GTA5-Mods': {'ids_usernames': {'dexta': 'username', 'other.lead': 'username'}}},
        {},
    ]
    calls = await run(['dexta.2026'])
    assert [u for u, _, _ in calls] == ['dexta.2026', 'other.lead']


def _result(error_type=None):
    status = MaigretCheckResult('u', 'S', '', MaigretCheckStatus.UNKNOWN,
                                error=CheckError(error_type) if error_type else None)
    return {'status': status}


def test_only_blocked_unprotected_sites_get_the_fallback():
    cf = {'trigger_protection': ['cf_js_challenge'], 'modules': []}
    sites = {
        'TikTok': MaigretSite('TikTok', {'url': 'x'}),
        'Tagged': MaigretSite('Tagged', {'url': 'x', 'protection': ['cf_js_challenge']}),
        'Slow': MaigretSite('Slow', {'url': 'x'}),
        'Gone': MaigretSite('Gone', {'url': 'x'}),
    }
    results = {
        'TikTok': _result('Bot protection'),
        'Tagged': _result('Bot protection'),   # already went through the webgate
        'Slow': _result('Request timeout'),
        'Gone': _result(),
    }
    assert blocked_sites(results, sites, cf) == ['TikTok']


@pytest.mark.asyncio
async def test_blocked_site_is_retried_through_the_webgate(httpserver):
    # The site itself only ever serves a bot challenge...
    httpserver.expect_request('/@alice').respond_with_data(
        '<html><title>Client Challenge</title></html>', status=403)
    # ...but the solver's browser gets the real profile.
    solver_calls = []

    def solver(request):
        body = json.loads(request.data)
        solver_calls.append(body['url'])
        return Response(json.dumps({'status': 'ok', 'solution': {
            'status': 200, 'response': '"nickname":"alice"'}}), content_type='application/json')

    httpserver.expect_request('/v1', method='POST').respond_with_handler(solver)
    site = MaigretSite('Clip', {
        'url': httpserver.url_for('/@{username}'), 'urlMain': httpserver.url_for('/'),
        'checkType': 'message', 'presenseStrs': ['"nickname":'],
        'absenceStrs': ['statusCode":10221'], 'usernameClaimed': 'a', 'usernameUnclaimed': 'b',
    })
    config = {'trigger_protection': ['cf_js_challenge'], 'modules': [
        {'name': 'fs', 'method': 'json_api', 'url': httpserver.url_for('/v1'), 'max_timeout_ms': 5000}]}

    results = await search(
        username='alice', site_dict={'Clip': site}, logger=logging.getLogger('test'),
        query_notify=Mock(), timeout=5, no_progressbar=True, cloudflare_bypass=config,
        is_parsing_enabled=False, retries=0,
    )

    assert solver_calls == [httpserver.url_for('/@alice')]
    assert results['Clip']['status'].status == MaigretCheckStatus.CLAIMED
