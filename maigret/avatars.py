"""Profile picture analysis: cross-account matching and reverse image search.

Accounts that share a profile picture are strong evidence of one owner, much
stronger than a shared username. Pictures are compared by perceptual hash, so
the same photo still matches after a site resizes or recompresses it.

Reverse image search is offered as links the investigator opens: search
engines block automated queries and their terms forbid them.
"""

import asyncio
import ipaddress
import io
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from urllib.parse import quote, urljoin, urlparse

from .result import MaigretCheckStatus

# Fields socid_extractor uses for a profile picture. Banners (image_bg) and
# other decorative images are deliberately left out.
AVATAR_FIELDS = ('image', 'avatar', 'avatar_url', 'profile_image', 'photo')

# Hamming distance (of 64 bits) up to which two pictures count as the same.
# Re-encoding and resizing typically move a dHash by 0-4 bits; unrelated
# photos land around 32.
MATCH_THRESHOLD = 6

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3

REVERSE_SEARCH_ENGINES = {
    'Google Lens': 'https://lens.google.com/uploadbyurl?url={url}',
    'Bing': 'https://www.bing.com/images/search?view=detailv2&iss=sbi&q=imgurl:{url}',
    'Yandex': 'https://yandex.com/images/search?rpt=imageview&url={url}',
    'TinEye': 'https://tineye.com/search?url={url}',
}


@dataclass
class Avatar:
    username: str
    site: str
    profile_url: str
    image_url: str
    hash: Optional[int] = None
    error: Optional[str] = None


@dataclass
class AvatarGroup:
    """Accounts showing the same picture."""

    avatars: List[Avatar] = field(default_factory=list)

    @property
    def image_url(self) -> str:
        return self.avatars[0].image_url

    @property
    def sites(self) -> List[str]:
        return sorted({a.site for a in self.avatars})


def reverse_search_links(image_url: str) -> Dict[str, str]:
    """Reverse image search URLs for a publicly reachable picture."""
    encoded = quote(image_url, safe='')
    return {name: tpl.format(url=encoded) for name, tpl in REVERSE_SEARCH_ENGINES.items()}


def avatar_url_of(ids_data: dict) -> Optional[str]:
    for key in AVATAR_FIELDS:
        value = (ids_data or {}).get(key)
        if isinstance(value, str) and value.startswith(('http://', 'https://')):
            return value
    return None


def collect_avatars(general_results) -> List[Avatar]:
    """Profile pictures of every found (not merely similar) account."""
    avatars = []
    for username, _, results in general_results:
        for site_name, data in results.items():
            status = data.get('status')
            if not status or status.status != MaigretCheckStatus.CLAIMED:
                continue
            if data.get('is_similar'):
                continue
            image_url = avatar_url_of(data.get('ids_data') or status.ids_data or {})
            if image_url:
                avatars.append(
                    Avatar(username, site_name, data.get('url_user', ''), image_url)
                )
    return avatars


def dhash(image_bytes: bytes) -> Optional[int]:
    """64-bit difference hash, or None for a blank/flat image.

    Flat images (placeholders, transparent pixels) all hash to the same value
    and would make unrelated accounts look linked.
    """
    from PIL import Image

    with Image.open(io.BytesIO(image_bytes)) as img:
        img.seek(0)  # first frame of an animated avatar
        rgba = img.convert('RGBA')
        background = Image.new('RGBA', rgba.size, (255, 255, 255, 255))
        gray = Image.alpha_composite(background, rgba).convert('L')
        small = gray.resize((9, 8), Image.Resampling.LANCZOS)
        pixels = list(small.tobytes())  # mode L: one byte per pixel

    if max(pixels) - min(pixels) < 8:
        return None
    value = 0
    for row in range(8):
        for col in range(8):
            left, right = pixels[row * 9 + col], pixels[row * 9 + col + 1]
            value = (value << 1) | (left > right)
    return value


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count('1')


def _host_is_public_literal(host: str) -> bool:
    """False for an IP literal in a private/local range; True for names."""
    try:
        ip = ipaddress.ip_address(host.strip('[]'))
    except ValueError:
        return host.lower() not in ('localhost',) and not host.lower().endswith(
            ('.localhost', '.local', '.internal')
        )
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


async def _is_fetchable(url: str, proxied: bool) -> bool:
    """Whether a scraped image URL may be fetched.

    Image URLs come from profile pages, so they can name intranet or cloud
    metadata hosts. Without a proxy the host must resolve to public addresses.
    Through a proxy the request leaves from the proxy, and resolving locally
    would leak every hostname to the local resolver, so only obviously
    private names and IP literals are refused.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        return False
    if proxied:
        return _host_is_public_literal(parsed.hostname)
    from .report import _is_safe_report_image_url

    return await asyncio.to_thread(_is_safe_report_image_url, url)


async def _download(session, url: str, proxied: bool, timeout: float) -> bytes:
    # Redirects are followed by hand so every hop passes the same check.
    for _ in range(MAX_REDIRECTS + 1):
        if not await _is_fetchable(url, proxied):
            raise ValueError('refusing a non-public image URL')
        async with session.get(url, allow_redirects=False, timeout=timeout) as resp:
            if resp.status in (301, 302, 303, 307, 308) and 'Location' in resp.headers:
                url = urljoin(url, resp.headers['Location'])
                continue
            if resp.status != 200:
                raise ValueError(f'HTTP {resp.status}')
            body = bytearray()
            async for chunk in resp.content.iter_chunked(65536):
                body.extend(chunk)
                if len(body) > MAX_IMAGE_BYTES:
                    raise ValueError('image too large')
            return bytes(body)
    raise ValueError('too many redirects')


async def hash_avatars(
    avatars: List[Avatar], proxy: Optional[str] = None, timeout: float = 15,
    max_connections: int = 10,
) -> None:
    """Download each distinct picture once and store its hash on the avatars."""
    from aiohttp import ClientSession

    from .activation import _activation_session
    from .checking import PYTHON_SOCKS_TRANSPORT, normalize_proxy_scheme

    proxy = normalize_proxy_scheme(proxy, PYTHON_SOCKS_TRANSPORT)
    by_url: Dict[str, List[Avatar]] = {}
    for avatar in avatars:
        by_url.setdefault(avatar.image_url, []).append(avatar)

    semaphore = asyncio.Semaphore(max_connections)
    session: ClientSession
    async with _activation_session(proxy) as session:

        async def process(url: str, owners: List[Avatar]):
            async with semaphore:
                try:
                    data = await _download(session, url, bool(proxy), timeout)
                    value = await asyncio.to_thread(dhash, data)
                    error = None if value is not None else 'blank image'
                except Exception as e:  # network, decoding, refusal
                    value, error = None, str(e) or type(e).__name__
            for owner in owners:
                owner.hash, owner.error = value, error

        await asyncio.gather(*(process(u, o) for u, o in by_url.items()))


def group_avatars(avatars: List[Avatar], threshold: int = MATCH_THRESHOLD) -> List[AvatarGroup]:
    """Groups of accounts on at least two sites that show the same picture.

    A picture shared by different usernames on one site is treated as that
    site's default avatar and ignored: matching it would link strangers.
    """
    hashed = [a for a in avatars if a.hash is not None]

    site_defaults: set = set()
    for i, a in enumerate(hashed):
        for b in hashed[i + 1:]:
            if (
                a.site == b.site
                and a.username.casefold() != b.username.casefold()
                and hamming(a.hash, b.hash) <= threshold  # type: ignore[arg-type]
            ):
                site_defaults.update((id(a), id(b)))
    hashed = [a for a in hashed if id(a) not in site_defaults]

    # Union-find over "looks the same" pairs.
    parent = list(range(len(hashed)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(hashed):
        for j in range(i + 1, len(hashed)):
            if hamming(a.hash, hashed[j].hash) <= threshold:  # type: ignore[arg-type]
                parent[find(i)] = find(j)

    clusters: Dict[int, List[Avatar]] = {}
    for i, a in enumerate(hashed):
        clusters.setdefault(find(i), []).append(a)

    groups = [AvatarGroup(c) for c in clusters.values() if len({a.site for a in c}) > 1]
    groups.sort(key=lambda g: len(g.sites), reverse=True)
    return groups


def unique_pictures(avatars: List[Avatar], groups: List[AvatarGroup]) -> List[str]:
    """One image URL per distinct picture, matched groups first."""
    grouped = {id(a) for g in groups for a in g.avatars}
    urls = [g.image_url for g in groups]
    seen = set(urls)
    for a in avatars:
        if id(a) not in grouped and a.image_url not in seen:
            seen.add(a.image_url)
            urls.append(a.image_url)
    return urls


async def analyze_avatars(general_results, proxy=None, timeout: float = 15) -> dict:
    """Collect, hash and group the profile pictures of found accounts."""
    avatars = collect_avatars(general_results)
    if avatars:
        await hash_avatars(avatars, proxy=proxy, timeout=timeout)
    groups = group_avatars(avatars)
    return {
        'avatars': avatars,
        'groups': groups,
        'pictures': [
            {'image_url': url, 'links': reverse_search_links(url)}
            for url in unique_pictures(avatars, groups)
        ],
    }


def avatar_summary_json(analysis: dict) -> dict:
    """JSON-serialisable form of analyze_avatars() output."""
    return {
        'matching_pictures': [
            {
                'image_url': g.image_url,
                'accounts': [
                    {'site': a.site, 'username': a.username, 'url': a.profile_url,
                     'image_url': a.image_url}
                    for a in g.avatars
                ],
                'reverse_search': reverse_search_links(g.image_url),
            }
            for g in analysis['groups']
        ],
        'pictures': analysis['pictures'],
    }
