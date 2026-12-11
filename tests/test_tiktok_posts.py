"""TikTok post listing through a fake FlareSolverr (no network)."""

import json
import logging

import pytest
from werkzeug import Response

from maigret.tiktok import fetch_tiktok_posts, parse_post, parse_post_ids

USER = 'some.user'
LOGGER = logging.getLogger('test')

# IDs carry their creation time in the top 32 bits.
OLD_ID = str(1_600_000_000 << 32 | 1)
MID_ID = str(1_650_000_000 << 32 | 2)
NEW_ID = str(1_700_000_000 << 32 | 3)
WAF_STUB = '<html><script>window.SlardarWAF = 1;</script></html>'


def profile_html(ids):
    links = ''.join(f'<a href="https://www.tiktok.com/@{USER}/{kind}/{i}">x</a>' for kind, i in ids)
    # A repeated link and another user's post must be ignored.
    links += f'<a href="/@{USER}/video/{ids[0][1]}">dup</a><a href="/@other/video/999">o</a>'
    return f'<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{{}}</script>{links}</html>'


def post_html(post_id, photo=False, with_create_time=True):
    item = {
        'id': post_id,
        'desc': f'caption {post_id} #fun @friend',
        'locationCreated': 'GB',
        'poi': {'name': 'Big Ben', 'address': 'Westminster, London'},
        'challenges': [{'title': 'fun'}, {'title': 'london'}],
        'textExtra': [{'hashtagName': 'fun', 'userUniqueId': ''},
                      {'hashtagName': '', 'userUniqueId': 'friend'}],
        'stats': {'playCount': 1234},
    }
    if with_create_time:
        item['createTime'] = int(post_id) >> 32
    if photo:
        item['imagePost'] = {'images': [{}, {}, {}]}
    data = {'__DEFAULT_SCOPE__': {'webapp.video-detail': {'itemInfo': {'itemStruct': item}}}}
    return ('<html><script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">'
            f'{json.dumps(data)}</script></html>')


def make_solver(httpserver, pages, stub_first=()):
    """Fake FlareSolverr serving `pages` by URL; URLs in `stub_first` get the
    WAF stub unless the request waits."""
    calls = []

    def handler(request):
        body = json.loads(request.data)
        calls.append(body)
        url = body['url']
        if url in stub_first and not body.get('waitInSeconds'):
            html = WAF_STUB
        else:
            html = pages.get(url)
        if html is None:
            return Response('boom', status=500)
        payload = {'status': 'ok', 'solution': {'status': 200, 'response': html,
                                                'cookies': [], 'userAgent': 'UA'}}
        return Response(json.dumps(payload), content_type='application/json')

    httpserver.expect_request('/v1', method='POST').respond_with_handler(handler)
    config = {'modules': [{'name': 'rewrite', 'method': 'url_rewrite', 'url': 'http://x/{url}'},
                          {'name': 'fs', 'method': 'json_api', 'url': httpserver.url_for('/v1')}]}
    return config, calls


PROFILE = f'https://www.tiktok.com/@{USER}'


def post_url(post_id):
    return f'{PROFILE}/video/{post_id}'


def test_parse_post_ids_dedupes_and_keeps_order():
    html = profile_html([('video', MID_ID), ('photo', NEW_ID)])
    assert parse_post_ids(html, USER) == [('video', MID_ID), ('photo', NEW_ID)]
    assert parse_post_ids('', USER) == []


def test_parse_post_photo():
    post = parse_post(post_html(NEW_ID, photo=True), NEW_ID, USER)
    assert post == {
        'id': NEW_ID,
        'url': f'{PROFILE}/photo/{NEW_ID}',
        'type': 'photo',
        'posted': '2023-11-14T22:13:20+00:00',
        'desc': f'caption {NEW_ID} #fun @friend',
        'region': 'GB',
        'location_name': 'Big Ben',
        'location_address': 'Westminster, London',
        'hashtags': ['fun', 'london'],
        'mentions': ['friend'],
        'views': 1234,
        'photo_count': 3,
    }


def test_parse_post_time_from_id_and_bad_input():
    post = parse_post(post_html(OLD_ID, with_create_time=False), OLD_ID, USER)
    assert post['type'] == 'video' and post['photo_count'] == 0
    assert post['posted'] == '2020-09-13T12:26:40+00:00'
    assert parse_post('<html>nothing</html>', OLD_ID, USER) is None
    broken = '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">{not json</script>'
    assert parse_post(broken, OLD_ID, USER) is None


@pytest.mark.asyncio
async def test_posts_newest_first_with_limit(httpserver):
    # Pinned old post first on the page, as TikTok shows it.
    ids = [('video', OLD_ID), ('photo', NEW_ID), ('video', MID_ID)]
    pages = {PROFILE: profile_html(ids), post_url(OLD_ID): post_html(OLD_ID),
             post_url(NEW_ID): post_html(NEW_ID, photo=True), post_url(MID_ID): post_html(MID_ID)}
    config, calls = make_solver(httpserver, pages)

    posts = await fetch_tiktok_posts(USER, config, LOGGER, limit=2)

    assert [p['id'] for p in posts] == [NEW_ID, MID_ID]
    assert posts[0]['type'] == 'photo' and posts[0]['photo_count'] == 3
    assert all(set(p) == set(posts[0]) for p in posts)
    assert len(calls) == 3  # profile + two posts, the old one never fetched
    assert calls[0]['waitInSeconds'] == 10
    assert all('session' not in c and c['cmd'] == 'request.get' for c in calls)


@pytest.mark.asyncio
async def test_waf_stub_is_retried_with_a_wait(httpserver):
    pages = {PROFILE: profile_html([('video', MID_ID)]), post_url(MID_ID): post_html(MID_ID)}
    config, calls = make_solver(httpserver, pages, stub_first={post_url(MID_ID)})

    posts = await fetch_tiktok_posts(USER, config, LOGGER)

    assert [p['id'] for p in posts] == [MID_ID]
    post_calls = [c for c in calls if c['url'] == post_url(MID_ID)]
    assert len(post_calls) == 2
    assert 'waitInSeconds' not in post_calls[0]
    assert post_calls[1]['waitInSeconds'] == 6
    assert all('session' not in c for c in calls)


@pytest.mark.asyncio
async def test_solver_errors_give_partial_results(httpserver):
    # MID's page errors (500), OLD's page is garbage: only NEW is returned.
    ids = [('video', OLD_ID), ('video', NEW_ID), ('video', MID_ID)]
    pages = {PROFILE: profile_html(ids), post_url(NEW_ID): post_html(NEW_ID),
             post_url(OLD_ID): '<html>garbage</html>'}
    config, _ = make_solver(httpserver, pages)

    posts = await fetch_tiktok_posts(USER, config, LOGGER)

    assert [p['id'] for p in posts] == [NEW_ID]


@pytest.mark.asyncio
async def test_failed_profile_gives_nothing(httpserver):
    config, calls = make_solver(httpserver, {})
    assert await fetch_tiktok_posts(USER, config, LOGGER) == []
    assert len(calls) == 1  # an HTTP error is not retried


@pytest.mark.asyncio
async def test_without_a_solver_nothing_is_requested():
    config = {'modules': [{'name': 'r', 'method': 'url_rewrite', 'url': 'http://x/{url}'}]}
    assert await fetch_tiktok_posts(USER, config, LOGGER) == []
    assert await fetch_tiktok_posts(USER, None, LOGGER) == []
    # Nothing listens on port 1: a connection error must not raise.
    down = {'modules': [{'method': 'json_api', 'url': 'http://127.0.0.1:1/v1'}]}
    assert await fetch_tiktok_posts(USER, down, LOGGER) == []
