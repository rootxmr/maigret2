"""Privacy self-audit (--privacy-report)."""

import asyncio
from unittest.mock import Mock

from maigret import maigret as cli
from maigret.privacy import analyze_exposure, checklist, render_markdown
from maigret.result import MaigretCheckResult, MaigretCheckStatus


def _found(site, username, ids=None, confidence='high', similar=False):
    status = MaigretCheckResult(username, site, f'https://{site.lower()}.example/{username}',
                                MaigretCheckStatus.CLAIMED)
    status.ids_data = ids or {}
    status.confidence = confidence
    return {'status': status, 'ids_data': status.ids_data, 'url_user': status.site_url_user,
            'is_similar': similar}


def _missing(site, username):
    status = MaigretCheckResult(username, site, '', MaigretCheckStatus.AVAILABLE)
    return {'status': status}


POSTS = [
    {'id': '2', 'url': 'u2', 'type': 'video', 'posted': '2026-02-02T12:52:00+00:00',
     'desc': 'beach day | with @a', 'region': 'AU', 'location_name': 'Some Beach',
     'location_address': 'x', 'hashtags': ['summer'], 'mentions': ['a', 'b'], 'views': 10,
     'photo_count': 0},
    {'id': '1', 'url': 'u1', 'type': 'photo', 'posted': '2025-05-08T07:12:00+00:00',
     'desc': '', 'region': 'AU', 'location_name': None, 'location_address': None,
     'hashtags': [], 'mentions': ['a'], 'views': None, 'photo_count': 3},
]


def _results():
    return [('alice', 'username', {
        'TikTok': _found('TikTok', 'alice', {'bio': '\U0001F47B - alice.snap', 'tiktok_id': '1'}),
        'GitHub': _found('GitHub', 'alice', {'location': 'Brisbane', 'fullname': 'Alice Example',
                                             'company': 'Acme', 'github_email': 'a@b.example'}),
        'Forum': _found('Forum', 'alice', confidence='low'),
        'Similar': _found('Similar', 'alicia', similar=True),
        'Gone': _missing('Gone', 'alice'),
    })]


def test_exposure_is_collected_by_category():
    audit = analyze_exposure(_results(), tiktok_posts=POSTS)
    assert sorted(a['site'] for a in audit['accounts']) == ['Forum', 'GitHub', 'TikTok']
    cats = {(d['category'], d['field']) for d in audit['details']}
    assert cats == {('Location', 'location'), ('Real name', 'fullname'),
                    ('Work & school', 'company'), ('Contact details', 'github_email')}
    assert audit['bio_links'] == [{'site': 'TikTok', 'handle': 'alice.snap',
                                   'text': '\U0001F47B - alice.snap'}]
    ps = audit['post_summary']
    assert ps['count'] == 2 and ps['regions'] == ['AU']
    assert ps['first'].startswith('2025-05-08') and ps['last'].startswith('2026-02-02')
    assert ps['mentions'] == {'a': 2, 'b': 1}
    assert [p['id'] for p in ps['location_tags']] == ['2']


def test_checklist_puts_the_serious_things_first():
    audit = analyze_exposure(_results(), tiktok_posts=POSTS, avatars={'matching_pictures': [
        {'accounts': [{'site': 'GitHub', 'username': 'alice'}, {'site': 'TikTok', 'username': 'alice'}]}]})
    items = checklist(audit)
    severities = [i['severity'] for i in items]
    assert severities == sorted(severities, key=['high', 'medium', 'low'].index)
    texts = ' '.join(i['text'] for i in items)
    assert 'location tag (Some Beach)' in texts
    assert 'Location shown on GitHub' in texts and 'Contact details shown on GitHub' in texts
    assert 'points to "alice.snap"' in texts
    assert 'same profile picture is on GitHub, TikTok' in texts
    assert 'tag 2 other account(s)' in texts
    assert '1 low-confidence account(s)' in texts
    assert items[-1]['text'].startswith('Look through your own photos')


def test_markdown_report_has_every_section_and_escapes_tables():
    md = render_markdown(analyze_exposure(_results(), tiktok_posts=POSTS), 'alice')
    for heading in ('# Privacy self-audit for alice', '## What to change', '## Accounts found',
                    '## Accounts your bios point to', '## Personal details in your profiles',
                    '## TikTok posts', '## Not covered'):
        assert heading in md
    assert 'beach day \\| with @a' in md          # a pipe can't break the table
    assert '2026-02-02 12:52 | video' in md


def test_tiktok_note_is_shown_when_posts_were_not_read():
    md = render_markdown(analyze_exposure(_results(), tiktok_note='run with --cloudflare-bypass'), 'alice')
    assert 'run with --cloudflare-bypass' in md


def test_cli_reads_tiktok_posts_only_with_the_bypass(monkeypatch):
    fetched = []

    async def fake_fetch(username, cf, logger, limit=12):
        fetched.append(username)
        return POSTS

    monkeypatch.setattr('maigret.tiktok.fetch_tiktok_posts', fake_fetch)
    context = {'username': 'alice'}
    with_bypass = asyncio.run(cli.run_privacy_report(_results(), context, {'modules': []}, Mock(), Mock()))
    without = asyncio.run(cli.run_privacy_report(_results(), context, None, Mock(), Mock()))

    assert fetched == ['alice']
    assert '## TikTok posts' in with_bypass and 'Some Beach' in with_bypass
    assert 'run with --cloudflare-bypass' in without


def test_display_name_that_repeats_the_username_is_not_a_real_name():
    results = [('dexter_._.morgan', 'username', {
        'TikTok': _found('TikTok', 'dexter_._.morgan', {'fullname': 'dexter_._.morgan'}),
        'GitHub': _found('GitHub', 'dexter_._.morgan', {'fullname': 'Dexter Example'}),
    })]
    details = analyze_exposure(results)['details']
    assert [(d['site'], d['value']) for d in details] == [('GitHub', 'Dexter Example')]
