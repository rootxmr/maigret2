"""Profile picture analysis (--avatars), offline."""

import io
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from maigret import avatars
from maigret.avatars import (
    Avatar,
    collect_avatars,
    dhash,
    group_avatars,
    hamming,
    reverse_search_links,
)
from maigret.report import generate_markdown_report, save_html_report
from maigret.result import MaigretCheckResult, MaigretCheckStatus


def picture(seed, size=128, fmt='PNG', quality=90):
    """A synthetic 'photo': shapes placed by seed, so seeds differ visibly."""
    img = Image.new('RGB', (size, size), (240, 240, 240))
    draw = ImageDraw.Draw(img)
    for i in range(6):
        x = (seed * 37 + i * 53) % size
        y = (seed * 91 + i * 29) % size
        r = size // 6
        draw.ellipse((x - r, y - r, x + r, y + r), fill=((seed * 50 + i * 40) % 256, 30, 90))
    out = io.BytesIO()
    img.save(out, fmt, **({'quality': quality} if fmt == 'JPEG' else {}))
    return out.getvalue()


def rescaled(image_bytes, size, quality):
    """What a site does to an uploaded avatar: shrink and re-encode as JPEG."""
    img = Image.open(io.BytesIO(image_bytes)).convert('RGB').resize((size, size))
    out = io.BytesIO()
    img.save(out, 'JPEG', quality=quality)
    return out.getvalue()


def test_same_picture_matches_after_resize_and_recompression():
    source = picture(1, size=400)
    original = dhash(source)
    reencoded = dhash(rescaled(source, 96, quality=60))
    other = dhash(picture(7, size=400))
    assert hamming(original, reencoded) <= avatars.MATCH_THRESHOLD
    assert hamming(original, other) > avatars.MATCH_THRESHOLD


def test_flat_placeholder_has_no_hash():
    out = io.BytesIO()
    Image.new('RGBA', (64, 64), (0, 0, 0, 0)).save(out, 'PNG')
    assert dhash(out.getvalue()) is None


def _avatar(site, username, h):
    return Avatar(username, site, f'https://{site}/{username}', f'https://img/{site}/{username}', h)


def test_groups_need_two_sites_and_ignore_site_default_pictures():
    a = dhash(picture(1))
    b = dhash(picture(7))
    found = [
        _avatar('GitHub', 'alice', a),
        _avatar('Twitter', 'alice_x', a ^ 0b11),  # 2 bits off: same photo
        _avatar('Reddit', 'alice', b),
        # One site showing one picture for two different users is the site's
        # default avatar, which must not link them to anyone.
        _avatar('Forum', 'alice', b),
        _avatar('Forum', 'bob', b),
        _avatar('Solo', 'alice', None),
    ]
    groups = group_avatars(found)
    assert [g.sites for g in groups] == [['GitHub', 'Twitter']]


def test_reverse_search_links_encode_the_image_url():
    links = reverse_search_links('https://cdn.example/a b.jpg?x=1&y=2')
    assert set(links) == {'Google Lens', 'Bing', 'Yandex', 'TinEye'}
    assert links['TinEye'] == (
        'https://tineye.com/search?url=https%3A%2F%2Fcdn.example%2Fa%20b.jpg%3Fx%3D1%26y%3D2'
    )


def _claimed(site, username, image, similar=False):
    status = MaigretCheckResult(username, site, f'https://{site}/{username}', MaigretCheckStatus.CLAIMED)
    status.ids_data = {'image': image} if image else {}
    return {'status': status, 'ids_data': status.ids_data, 'url_user': status.site_url_user,
            'is_similar': similar}


def test_collect_takes_found_accounts_with_http_pictures_only():
    missing = MaigretCheckResult('alice', 'Gone', '', MaigretCheckStatus.AVAILABLE)
    results = {
        'GitHub': _claimed('GitHub', 'alice', 'https://avatars.example/1.png'),
        'NoPic': _claimed('NoPic', 'alice', None),
        'Local': _claimed('Local', 'alice', 'file:///etc/passwd'),
        'Similar': _claimed('Similar', 'alice', 'https://x/2.png', similar=True),
        'Gone': {'status': missing, 'ids_data': {'image': 'https://x/3.png'}},
    }
    found = collect_avatars([('alice', 'username', results)])
    assert [(a.site, a.image_url) for a in found] == [('GitHub', 'https://avatars.example/1.png')]


@pytest.mark.asyncio
@pytest.mark.parametrize('url', [
    'http://127.0.0.1/a.png', 'http://10.0.0.5/a.png', 'http://169.254.169.254/latest',
    'http://localhost/a.png', 'file:///etc/passwd', 'ftp://example.com/a.png',
])
@pytest.mark.parametrize('proxied', [False, True])
async def test_private_image_urls_are_never_fetched(url, proxied):
    assert await avatars._is_fetchable(url, proxied) is False


@pytest.mark.asyncio
async def test_proxied_check_does_not_resolve_names_locally(monkeypatch):
    def resolve(*args, **kwargs):
        raise AssertionError('a local DNS lookup leaks the hostname past the proxy')

    monkeypatch.setattr('socket.getaddrinfo', resolve)
    assert await avatars._is_fetchable('https://avatars.example/1.png', proxied=True)


@pytest.mark.asyncio
async def test_hash_avatars_downloads_each_picture_once(httpserver, monkeypatch):
    async def allow(url, proxied):
        return True

    monkeypatch.setattr(avatars, '_is_fetchable', allow)
    httpserver.expect_request('/same.png').respond_with_data(
        picture(1), content_type='image/png'
    )
    httpserver.expect_request('/missing.png').respond_with_data('', status=404)
    same = httpserver.url_for('/same.png')
    found = [
        Avatar('alice', 'GitHub', '', same),
        Avatar('alice', 'Gitlab', '', same),
        Avatar('alice', 'Gone', '', httpserver.url_for('/missing.png')),
    ]

    await avatars.hash_avatars(found, timeout=5)

    assert found[0].hash is not None and found[0].hash == found[1].hash
    assert found[2].hash is None and 'HTTP 404' in found[2].error
    assert len([r for r, _ in httpserver.log if r.path == '/same.png']) == 1


@pytest.mark.asyncio
async def test_redirects_are_checked_hop_by_hop(httpserver, monkeypatch):
    """A public picture URL must not bounce the fetch to an internal host."""
    first = httpserver.url_for('/avatar.png')
    httpserver.expect_request('/avatar.png').respond_with_data(
        '', status=302, headers={'Location': 'http://169.254.169.254/latest/meta-data'}
    )

    async def only_the_first_hop(url, proxied):
        return url == first

    monkeypatch.setattr(avatars, '_is_fetchable', only_the_first_hop)
    found = [Avatar('alice', 'GitHub', '', first)]
    await avatars.hash_avatars(found, timeout=5)
    assert found[0].hash is None
    assert 'non-public' in found[0].error


def _context_with_avatars():
    results = {'GitHub': _claimed('GitHub', 'alice', 'https://avatars.example/1.png')}
    results['GitHub']['found'] = True
    return {
        'username': 'alice',
        'results': [('alice', 'username', results)],
        'avatars': {
            'matching_pictures': [{
                'image_url': 'https://avatars.example/1.png',
                'accounts': [
                    {'site': 'GitHub', 'username': 'alice', 'url': 'https://GitHub/alice',
                     'image_url': 'https://avatars.example/1.png'},
                    {'site': 'Twitter', 'username': 'alice_x', 'url': 'https://Twitter/alice_x',
                     'image_url': 'https://pbs.example/2.jpg'},
                ],
                'reverse_search': reverse_search_links('https://avatars.example/1.png'),
            }],
            'pictures': [{'image_url': 'https://avatars.example/1.png',
                          'links': reverse_search_links('https://avatars.example/1.png')}],
        },
    }


def test_markdown_report_lists_shared_pictures_and_search_links():
    md = generate_markdown_report(_context_with_avatars())
    assert '## Profile pictures' in md
    assert 'Same picture on several sites:** GitHub (alice), Twitter (alice_x)' in md
    assert '[TinEye](https://tineye.com/search?url=https%3A%2F%2Favatars.example%2F1.png)' in md


def test_html_report_links_every_photo_to_reverse_search(tmp_path):
    context = _context_with_avatars()
    context.update(brief='', supposed_data={}, countries_tuple_list=[],
                   interests_tuple_list=[], first_seen=None, generated_at='now')
    path = tmp_path / 'r.html'
    save_html_report(str(path), context)
    html = path.read_text(encoding='utf-8')
    assert 'Reverse image search:' in html
    assert 'https://lens.google.com/uploadbyurl?url=https%3A%2F%2Favatars.example%2F1.png' in html
    assert 'Same profile picture:' in html


def test_cli_prints_matches(monkeypatch):
    """run_avatar_analysis reports cross-site matches with their search links."""
    import asyncio

    from maigret import maigret as cli

    group = avatars.AvatarGroup([_avatar('GitHub', 'alice', 1), _avatar('Twitter', 'al', 1)])

    async def fake_analyze(general_results, proxy=None, timeout=15):
        return {'avatars': group.avatars, 'groups': [group],
                'pictures': [{'image_url': group.image_url,
                              'links': reverse_search_links(group.image_url)}]}

    monkeypatch.setattr(avatars, 'analyze_avatars', fake_analyze)
    notify = Mock()
    args = Mock(proxy=None, timeout=10)
    summary = asyncio.run(cli.run_avatar_analysis([], args, notify, Mock()))

    assert 'Same profile picture on 2 sites: GitHub (alice), Twitter (al)' in str(
        notify.success.call_args_list
    )
    assert summary['matching_pictures'][0]['accounts'][1]['site'] == 'Twitter'
