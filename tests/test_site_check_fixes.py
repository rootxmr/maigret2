"""Sites that silently normalise the username in the URL and then show a
*different* account. The fix is a regexCheck so maigret reports such
usernames as "Unsupported username format" instead of a false positive."""

import re
from pathlib import Path

import pytest

from maigret.sites import MaigretDatabase

DATA_JSON = Path(__file__).resolve().parents[1] / "maigret" / "resources" / "data.json"


@pytest.fixture(scope="module")
def db():
    return MaigretDatabase().load_from_path(str(DATA_JSON))


def _accepts(site, username):
    # Mirrors maigret.checking: re.search(site.regex_check, username)
    return re.search(site.regex_check, username) is not None


@pytest.mark.parametrize(
    "site_name, bad_usernames",
    [
        # Calendly's urlProbe is a Rails API: /api/booking/profiles/dexta.2026
        # treats ".2026" as a format and returns the profile of "dexta",
        # while the real page calendly.com/dexta.2026 is a 404.
        ("Calendly", ["dexta.2026", "john.json"]),
        # Wikidot turns any run of non-alphanumerics into one "-", so
        # user:info/dexter_._.morgan shows user "Dexter_morgan".
        ("Wikidot", ["dexter_._.morgan", "dexter.morgan", "dexter__morgan", "_dexter", "dexter-"]),
        # VidLii usernames are alphanumeric; /user/dexter_._.morgan shows "Dexter".
        ("vidlii.com", ["dexter_._.morgan", "dexter.morgan", "dexter_morgan"]),
        # GTA5-Mods is Rails too: /users/dexta.2026 renders user "Dexta".
        ("GTA5-Mods", ["dexta.2026", "STK10.html"]),
    ],
)
def test_normalised_usernames_are_rejected(db, site_name, bad_usernames):
    site = db.sites_dict[site_name]
    assert site.regex_check
    for username in bad_usernames:
        assert not _accepts(site, username), username


@pytest.mark.parametrize(
    "site_name, good_usernames",
    [
        ("Calendly", ["dexta", "john-smith", "john_smith"]),
        ("Wikidot", ["blue", "dexter_morgan", "dexter-morgan", "Dexter2026"]),
        ("vidlii.com", ["Dexter", "dexter2026"]),
        ("GTA5-Mods", ["dexta", "dexta_2026", "dexta-2026"]),
    ],
)
def test_claimed_and_plain_usernames_still_checked(db, site_name, good_usernames):
    site = db.sites_dict[site_name]
    assert _accepts(site, site.username_claimed)
    assert _accepts(site, site.username_unclaimed)
    for username in good_usernames:
        assert _accepts(site, username), username
