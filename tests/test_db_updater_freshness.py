"""_best_local must not prefer a cached database older than the bundled one."""

import json

import pytest

from maigret import db_updater


@pytest.fixture
def local(tmp_path, monkeypatch):
    cache = tmp_path / 'data.json'
    cache.write_text('{"sites": {}, "engines": {}, "tags": []}', encoding='utf-8')
    bundled_meta = tmp_path / 'db_meta.json'
    state = tmp_path / 'autoupdate_state.json'
    monkeypatch.setattr(db_updater, 'MAIGRET_HOME', str(tmp_path))
    monkeypatch.setattr(db_updater, 'CACHED_DB_PATH', str(cache))
    monkeypatch.setattr(db_updater, 'STATE_PATH', str(state))
    monkeypatch.setattr(db_updater, 'BUNDLED_META_PATH', str(bundled_meta))

    def setup(cached_at=None, bundled_at=None):
        if cached_at is not None:
            state.write_text(json.dumps({'last_meta': {'updated_at': cached_at}}))
        if bundled_at is not None:
            bundled_meta.write_text(json.dumps({'updated_at': bundled_at}))
        return str(cache)

    return setup


def test_bundled_newer_than_cache_wins(local):
    local(cached_at='2025-01-01T00:00:00Z', bundled_at='2026-06-01T00:00:00Z')
    assert db_updater._best_local() == db_updater.BUNDLED_DB_PATH


def test_cache_newer_than_bundled_wins(local):
    cache = local(cached_at='2026-06-02T00:00:00Z', bundled_at='2026-06-01T00:00:00Z')
    assert db_updater._best_local() == cache


def test_same_date_keeps_cache(local):
    cache = local(cached_at='2026-06-01T00:00:00Z', bundled_at='2026-06-01T00:00:00Z')
    assert db_updater._best_local() == cache


@pytest.mark.parametrize(
    'cached_at,bundled_at',
    [
        (None, '2026-06-01T00:00:00Z'),  # no updater state
        ('2025-01-01T00:00:00Z', None),  # no bundled meta
        ('garbage', '2026-06-01T00:00:00Z'),
        ('2025-01-01T00:00:00Z', 'garbage'),
    ],
)
def test_unknown_freshness_keeps_cache(local, cached_at, bundled_at):
    cache = local(cached_at=cached_at, bundled_at=bundled_at)
    assert db_updater._best_local() == cache


def test_no_autoupdate_uses_newer_bundled_db(local):
    local(cached_at='2025-01-01T00:00:00Z', bundled_at='2026-06-01T00:00:00Z')
    assert (
        db_updater.resolve_db_path('resources/data.json', no_autoupdate=True)
        == db_updater.BUNDLED_DB_PATH
    )


def test_real_bundled_meta_is_readable():
    assert db_updater._bundled_updated_at() is not None
