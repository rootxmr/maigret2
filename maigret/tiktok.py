"""List a TikTok account's public posts through a local FlareSolverr.

TikTok answers plain HTTP clients with a JavaScript challenge, so pages are
rendered by the FlareSolverr already configured for --cloudflare-bypass. The
profile page only carries post links in its rendered DOM; each post's
metadata (caption, place, hashtags, views) comes from the rehydration JSON
on the post's own page.

Requests are made one at a time: a headless Chrome per page is heavy, and
parallel solves have overloaded the investigator's machine before.
"""

import asyncio
import json
import re
from datetime import datetime, timezone
from typing import List, Optional, Tuple

import aiohttp

MAX_TIMEOUT_MS = 60000
# The profile grid is filled in by scripts after load.
PROFILE_WAIT = 10
# Second try after TikTok served its challenge stub instead of the page.
RETRY_WAIT = 6

REHYDRATION_ID = '__UNIVERSAL_DATA_FOR_REHYDRATION__'
WAF_MARKER = 'SlardarWAF'
_REHYDRATION_RE = re.compile(
    r'<script[^>]*id="' + REHYDRATION_ID + r'"[^>]*>(.*?)</script>', re.S)


def _endpoint(cf_bypass) -> Optional[str]:
    for module in (cf_bypass or {}).get('modules') or []:
        if module.get('method') == 'json_api' and module.get('url'):
            return module['url']
    return None


def _is_real_page(html: str) -> bool:
    return REHYDRATION_ID in html and WAF_MARKER not in html


def parse_post_ids(html: str, username: str) -> List[Tuple[str, str]]:
    """(type, id) of the post links on a rendered profile page, in page order."""
    pattern = re.compile(r'/@' + re.escape(username) + r'/(video|photo)/(\d+)')
    seen, posts = set(), []
    for kind, post_id in pattern.findall(html or ''):
        if post_id not in seen:
            seen.add(post_id)
            posts.append((kind, post_id))
    return posts


def _posted(post_id: str, create_time) -> Optional[str]:
    try:
        ts = int(create_time) if create_time else int(post_id) >> 32
        return datetime.fromtimestamp(ts, timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _int_or_none(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _unique(values) -> List[str]:
    return list(dict.fromkeys(v for v in values if v))


def parse_post(html: str, post_id: str, username: str) -> Optional[dict]:
    """The post's metadata from its page's rehydration JSON; None if absent."""
    match = _REHYDRATION_RE.search(html or '')
    if not match:
        return None
    try:
        data = json.loads(match.group(1))
        item = data['__DEFAULT_SCOPE__']['webapp.video-detail']['itemInfo']['itemStruct']
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(item, dict) or not item:
        return None

    images = (item.get('imagePost') or {}).get('images') or []
    kind = 'photo' if images else 'video'
    extras = item.get('textExtra') or []
    hashtags = [c.get('title') for c in item.get('challenges') or [] if isinstance(c, dict)]
    if not any(hashtags):
        hashtags = [e.get('hashtagName') for e in extras if isinstance(e, dict)]
    poi = item.get('poi') or {}
    post_id = str(item.get('id') or post_id)
    return {
        'id': post_id,
        'url': f'https://www.tiktok.com/@{username}/{kind}/{post_id}',
        'type': kind,
        'posted': _posted(post_id, item.get('createTime')),
        'desc': item.get('desc') or '',
        'region': item.get('locationCreated') or None,
        'location_name': poi.get('name') or None,
        'location_address': poi.get('address') or None,
        'hashtags': _unique(hashtags),
        'mentions': _unique(e.get('userUniqueId') for e in extras if isinstance(e, dict)),
        'views': _int_or_none((item.get('stats') or {}).get('playCount')),
        'photo_count': len(images),
    }


async def _solve(session, endpoint: str, url: str, wait: int = 0) -> str:
    """Rendered HTML of `url` via FlareSolverr; '' on any failure."""
    # No "session": FlareSolverr keeps a Chrome alive per session.
    payload = {'cmd': 'request.get', 'url': url, 'maxTimeout': MAX_TIMEOUT_MS}
    if wait:
        payload['waitInSeconds'] = wait
    timeout = aiohttp.ClientTimeout(total=MAX_TIMEOUT_MS / 1000 + wait + 15)
    async with session.post(endpoint, json=payload, timeout=timeout) as resp:
        if resp.status != 200:
            raise aiohttp.ClientError(f'solver answered HTTP {resp.status}')
        body = await resp.json(content_type=None)
    return ((body or {}).get('solution') or {}).get('response') or ''


async def _fetch(session, endpoint, url, logger, wait=0) -> str:
    """Solve `url`, retrying once with a wait when TikTok sent its challenge."""
    try:
        html = await _solve(session, endpoint, url, wait)
        if not _is_real_page(html):
            html = await _solve(session, endpoint, url, max(wait, RETRY_WAIT))
        return html
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, AttributeError) as e:
        logger.debug(f'TikTok: solving {url} failed: {e}')
        return ''


async def fetch_tiktok_posts(username: str, cf_bypass: dict, logger, limit: int = 12) -> List[dict]:
    """Up to `limit` public posts of `username`, newest first. Never raises."""
    endpoint = _endpoint(cf_bypass)
    if not endpoint or limit <= 0:
        return []
    posts: List[dict] = []
    try:
        async with aiohttp.ClientSession(trust_env=False) as session:
            profile = f'https://www.tiktok.com/@{username}'
            html = await _fetch(session, endpoint, profile, logger, wait=PROFILE_WAIT)
            ids = parse_post_ids(html, username)
            logger.debug(f'TikTok: {len(ids)} post links on {profile}')
            # IDs grow with time, so this puts pinned posts in their place.
            ids.sort(key=lambda p: int(p[1]), reverse=True)
            for _, post_id in ids[:limit]:
                page = await _fetch(session, endpoint, f'{profile}/video/{post_id}', logger)
                post = parse_post(page, post_id, username)
                if post:
                    posts.append(post)
                else:
                    logger.debug(f'TikTok: no data for post {post_id}')
    except Exception as e:
        logger.debug(f'TikTok: listing posts of {username} failed: {e}')
    posts.sort(key=lambda p: p['posted'] or '', reverse=True)
    return posts
