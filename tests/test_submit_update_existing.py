"""Regression tests for --submit updating an existing site and URL templating."""

import json
import logging
from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from maigret.sites import MaigretDatabase, MaigretSite
from maigret.submit import Submitter


ENGINE = {
    "name": "Forum",
    "site": {
        "checkType": "message",
        "url": "{urlMain}{urlSubpath}/members/?username={username}",
        "presenseStrs": ["memberHeader"],
        "absenceStrs": ["member cannot be found"],
    },
    "presenseStrs": ["ForumSoft"],
}


def _db(tmp_path, sites):
    p = tmp_path / "db.json"
    p.write_text(json.dumps({"engines": {"Forum": ENGINE}, "sites": sites, "tags": []}))
    return MaigretDatabase().load_from_path(str(p))


def _engine_site(db, url_main="https://forum.example.com"):
    site = MaigretSite(
        "forum.example.com",
        {
            "urlMain": url_main,
            "engine": "Forum",
            "usernameClaimed": "alice",
            "usernameUnclaimed": "noonewouldeverusethis7",
        },
    )
    return site.update_from_engine(db.engines_dict["Forum"])


async def _run_dialog(submitter, sites, inputs, url):
    with ExitStack() as stack:
        stack.enter_context(
            patch.object(
                submitter, 'detect_known_engine', new=AsyncMock(return_value=(sites, ""))
            )
        )
        stack.enter_context(
            patch.object(
                submitter, 'site_self_check', new=AsyncMock(return_value={"disabled": False})
            )
        )
        stack.enter_context(patch('builtins.input', side_effect=inputs))
        try:
            return await submitter.dialog(url, None)
        finally:
            await submitter.close()


@pytest.mark.asyncio
async def test_update_plain_site_with_detected_engine(settings, tmp_path):
    db = _db(
        tmp_path,
        {
            "OldForum": {
                "urlMain": "https://forum.example.com",
                "url": "https://forum.example.com/u/{username}",
                "checkType": "status_code",
                "usernameClaimed": "bob",
                "usernameUnclaimed": "noonewouldeverusethis7",
                "tags": ["forum"],
            }
        },
    )
    submitter = Submitter(db, settings, logging.getLogger("t"), MagicMock(cookie_file="", proxy=None, verbose=False))
    inputs = ['y', 'OldForum', 'y', '', '']
    result = await _run_dialog(
        submitter, [_engine_site(db)], inputs, "https://forum.example.com/members/alice"
    )

    assert result is True
    assert len(db.sites) == 1
    site = db.sites_dict["OldForum"]
    assert site.engine == "Forum"
    assert site.url == "{urlMain}{urlSubpath}/members/?username={username}"
    assert site.check_type == "message"
    assert site.tags == ["forum"]
    assert site.url_regexp is not None

    # The saved entry points at the engine instead of being empty
    saved = tmp_path / "out.json"
    db.save_to_file(str(saved))
    entry = json.loads(saved.read_text())["sites"]["OldForum"]
    assert entry["engine"] == "Forum"
    assert "url" not in entry and "checkType" not in entry
    assert "presenseStrs" not in entry
    assert entry["usernameClaimed"] == "alice"
    reloaded = MaigretDatabase().load_from_path(str(saved)).sites_dict["OldForum"]
    assert reloaded.url == "{urlMain}{urlSubpath}/members/?username={username}"
    assert reloaded.check_type == "message"


@pytest.mark.asyncio
async def test_update_engine_site_without_engine_drops_engine(settings, tmp_path):
    db = _db(
        tmp_path,
        {
            "OldForum": {
                "urlMain": "https://forum.example.com",
                "engine": "Forum",
                "usernameClaimed": "bob",
                "usernameUnclaimed": "noonewouldeverusethis7",
            }
        },
    )
    new_site = MaigretSite(
        "forum.example.com",
        {
            "url": "https://forum.example.com/u/{username}",
            "urlMain": "https://forum.example.com",
            "usernameClaimed": "alice",
            "usernameUnclaimed": "zzz",
            "checkType": "status_code",
        },
    )
    submitter = Submitter(db, settings, logging.getLogger("t"), MagicMock(cookie_file="", proxy=None, verbose=False))
    inputs = ['y', 'OldForum', 'y', '', '']
    assert await _run_dialog(
        submitter, [new_site], inputs, "https://forum.example.com/u/alice"
    )

    site = db.sites_dict["OldForum"]
    assert site.engine is None
    assert site.url == "https://forum.example.com/u/{username}"
    assert site.check_type == "status_code"
    # The old engine's strings do not linger on the plain entry
    assert site.presense_strs == []
    assert site.absence_strs == []


@pytest.mark.asyncio
async def test_update_existing_site_honours_rename(settings, tmp_path):
    db = _db(
        tmp_path,
        {
            "OldForum": {
                "urlMain": "https://forum.example.com",
                "url": "https://forum.example.com/u/{username}",
                "usernameClaimed": "bob",
                "usernameUnclaimed": "noonewouldeverusethis7",
            }
        },
    )
    submitter = Submitter(db, settings, logging.getLogger("t"), MagicMock(cookie_file="", proxy=None, verbose=False))
    inputs = ['y', 'OldForum', 'y', 'NewForum', '']
    assert await _run_dialog(
        submitter, [_engine_site(db)], inputs, "https://forum.example.com/members/alice"
    )

    assert [s.name for s in db.sites] == ["NewForum"]
    assert db.sites_dict["NewForum"].engine == "Forum"


@pytest.mark.parametrize(
    'url,username,expected',
    [
        ("https://www.github.com/git", "git", "https://www.github.com/{username}"),
        (
            "https://git.example.com/users/git?tab=git",
            "git",
            "https://git.example.com/users/{username}?tab={username}",
        ),
        ("https://alice.example.com/", "alice", "https://{username}.example.com/"),
        ("https://alice.example.com/alice", "alice", "https://alice.example.com/{username}"),
        ("https://example.com/u/Bob", "Bob", "https://example.com/u/{username}"),
        ("https://example.com/", "nobody", "https://example.com/"),
    ],
)
def test_make_url_template_leaves_host_alone(url, username, expected):
    assert Submitter.make_url_template(url, username) == expected
