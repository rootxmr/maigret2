"""Privacy self-audit: what a search for your own usernames exposes.

Turns ordinary scan results (plus, when available, TikTok post metadata and
the --avatars analysis) into a report written for the account owner: which
accounts are tied together and how, which personal details the profiles
show, and a checklist of what to lock down, most serious first.
"""

import re
from collections import Counter
from typing import Any, Dict, List, Optional

from .result import MaigretCheckStatus
from .utils import BIO_FIELDS, extract_bio_handles

# Extracted profile fields, grouped by what they give away. A key matches a
# field name exactly, or as its last word ("github_location" -> location).
FIELD_CATEGORIES = {
    'Real name': ('fullname', 'full_name', 'real_name', 'first_name', 'last_name', 'surname'),
    'Location': ('location', 'country', 'country_code', 'city', 'region', 'address',
                 'locale', 'timezone', 'hometown'),
    'Age & birthday': ('birthday', 'birth_date', 'birthdate', 'age', 'born'),
    'Contact details': ('email', 'emails', 'phone', 'phone_number', 'telephone',
                        'website', 'blog_url', 'links'),
    'Work & school': ('company', 'organization', 'occupation', 'job_title', 'employer',
                      'school', 'education', 'university', 'college'),
}
SEVERITY_ORDER = {'high': 0, 'medium': 1, 'low': 2}


def _category_of(key: str) -> Optional[str]:
    k = key.lower()
    for category, names in FIELD_CATEGORIES.items():
        if k in names or k.rsplit('_', 1)[-1] in names:
            return category
    return None


def _bare(value: Any) -> str:
    return re.sub(r'[^0-9a-z]', '', str(value).casefold())


def _found_accounts(general_results):
    for username, _, results in general_results:
        for site_name, data in results.items():
            status = data.get('status')
            if not status or status.status != MaigretCheckStatus.CLAIMED or data.get('is_similar'):
                continue
            yield username, site_name, data, status


def analyze_exposure(general_results, avatars: Optional[dict] = None,
                     tiktok_posts: Optional[List[dict]] = None,
                     tiktok_note: Optional[str] = None) -> Dict[str, Any]:
    """Collect everything the report needs from one search."""
    accounts, details, bio_links = [], [], []
    for username, site_name, data, status in _found_accounts(general_results):
        ids = data.get('ids_data') or status.ids_data or {}
        accounts.append({
            'site': site_name, 'username': username,
            'url': data.get('url_user', ''),
            'confidence': getattr(status, 'confidence', None) or 'unrated',
        })
        for key, value in ids.items():
            if key in BIO_FIELDS:
                for handle in extract_bio_handles(value):
                    bio_links.append({'site': site_name, 'handle': handle, 'text': str(value)})
            category = _category_of(key)
            if category == 'Real name' and _bare(value) == _bare(username):
                # A display name that just repeats the handle reveals nothing new.
                continue
            if category and value not in (None, '', [], {}):
                details.append({'category': category, 'site': site_name,
                                'field': key, 'value': str(value)})

    posts = tiktok_posts or []
    mentions = Counter(m for p in posts for m in p.get('mentions') or [])
    return {
        'accounts': accounts,
        'details': details,
        'bio_links': bio_links,
        'shared_pictures': (avatars or {}).get('matching_pictures', []),
        'posts': posts,
        'post_summary': {
            'count': len(posts),
            'first': min((p['posted'] for p in posts), default=None),
            'last': max((p['posted'] for p in posts), default=None),
            'regions': sorted({p['region'] for p in posts if p.get('region')}),
            'location_tags': [p for p in posts if p.get('location_name')],
            'mentions': mentions,
            'hashtags': Counter(h for p in posts for h in p.get('hashtags') or []),
        },
        'tiktok_note': tiktok_note,
    }


def checklist(audit: Dict[str, Any]) -> List[Dict[str, str]]:
    """What to change, most serious first."""
    items = []

    def add(severity, text):
        items.append({'severity': severity, 'text': text})

    ps = audit['post_summary']
    if ps['location_tags']:
        places = sorted({p['location_name'] for p in ps['location_tags']})
        add('high', f"{len(ps['location_tags'])} post(s) carry a location tag ({', '.join(places)}). "
                    'Remove the tags: they show exactly where you were.')
    by_category: Dict[str, List[dict]] = {}
    for d in audit['details']:
        by_category.setdefault(d['category'], []).append(d)
    severity_of = {'Contact details': 'high', 'Location': 'high', 'Real name': 'medium',
                   'Age & birthday': 'medium', 'Work & school': 'medium'}
    for category, found in by_category.items():
        sites = sorted({d['site'] for d in found})
        add(severity_of[category], f'{category} shown on {", ".join(sites)}. '
                                   'Remove it or make it less specific in those profiles.')
    for link in audit['bio_links']:
        add('medium', f"Your bio on {link['site']} points to \"{link['handle']}\". "
                      'Anyone can follow it from one account to the other.')
    for match in audit['shared_pictures']:
        shared_on = ', '.join(a['site'] for a in match['accounts'])
        add('medium', f'The same profile picture is on {shared_on}, which ties these accounts '
                      'together. Use different pictures if they should stay separate.')
    if ps['mentions']:
        add('low', f"Your posts tag {len(ps['mentions'])} other account(s), which shows who your friends are.")
    if ps['regions']:
        add('low', f"Every post records the region it was uploaded from ({', '.join(ps['regions'])}).")
    low = [a for a in audit['accounts'] if a['confidence'] == 'low']
    if low:
        add('low', f'{len(low)} low-confidence account(s) may belong to other people; '
                   'check them before acting on them.')
    add('low', 'Look through your own photos and videos for faces, school uniforms, house '
               'exteriors, street signs and number plates: no automated check sees those.')
    items.sort(key=lambda i: SEVERITY_ORDER[i['severity']])
    return items


def _md(text: Any) -> str:
    return str(text).replace('|', '\\|').replace('\n', ' ')


def render_markdown(audit: Dict[str, Any], username: str) -> str:
    lines = [f'# Privacy self-audit for {_md(username)}', '']
    lines += ['## What to change', '']
    for item in checklist(audit):
        lines.append(f"- **{item['severity'].upper()}**: {_md(item['text'])}")
    lines.append('')

    lines += ['## Accounts found', '',
              'High confidence means the profile was confirmed from the page itself; '
              'low confidence results are often other people with the same name.', '',
              '| Site | Username | Confidence | URL |', '|---|---|---|---|']
    order = {'high': 0, 'medium': 1, 'low': 2}
    for a in sorted(audit['accounts'], key=lambda a: (order.get(a['confidence'], 3), a['site'])):
        lines.append(f"| {_md(a['site'])} | {_md(a['username'])} | {a['confidence']} | {_md(a['url'])} |")
    lines.append('')

    if audit['bio_links']:
        lines += ['## Accounts your bios point to', '']
        for link in audit['bio_links']:
            lines.append(f"- {_md(link['site'])} bio \"{_md(link['text'])}\" -> **{_md(link['handle'])}**")
        lines.append('')

    if audit['details']:
        lines += ['## Personal details in your profiles', '', '| What | Site | Field | Value |',
                  '|---|---|---|---|']
        for d in sorted(audit['details'], key=lambda d: (d['category'], d['site'])):
            lines.append(f"| {d['category']} | {_md(d['site'])} | {_md(d['field'])} | {_md(d['value'])[:120]} |")
        lines.append('')

    if audit['shared_pictures']:
        lines += ['## Profile pictures shared across sites', '']
        for match in audit['shared_pictures']:
            lines.append('- ' + ', '.join(f"{_md(a['site'])} ({_md(a['username'])})" for a in match['accounts']))
        lines.append('')

    ps = audit['post_summary']
    if ps['count']:
        lines += ['## TikTok posts', '',
                  f"{ps['count']} public post(s), {ps['first'][:10]} to {ps['last'][:10]}. "
                  f"Upload region(s): {', '.join(ps['regions']) or 'not recorded'}.", '',
                  '| Posted (UTC) | Type | Caption | Location tag | Tags people | Views |',
                  '|---|---|---|---|---|---|']
        for p in audit['posts']:
            lines.append(
                f"| {p['posted'][:16].replace('T', ' ')} | {p['type']} | {_md(p['desc'])[:60]} | "
                f"{_md(p.get('location_name') or '')} | {len(p.get('mentions') or [])} | {p.get('views') or ''} |"
            )
        lines.append('')
    elif audit.get('tiktok_note'):
        lines += ['## TikTok posts', '', _md(audit['tiktok_note']), '']

    lines += ['## Not covered', '',
              'This report covers what username searches and profile data reveal. It does not '
              'look at faces or at the content of photos and videos, and it only sees the '
              'usernames that were searched.', '']
    return '\n'.join(lines)
