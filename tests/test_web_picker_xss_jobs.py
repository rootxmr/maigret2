"""Web app: site-picker URLs select their site, saved site names are not
rendered as HTML, and job_results is safe to read while workers write it."""
import os

import pytest

from maigret.sites import MaigretDatabase, MaigretSite
from maigret.web import app as web

CUR_PATH = os.path.dirname(os.path.realpath(__file__))
TEST_DB = os.path.join(CUR_PATH, 'db.json')


@pytest.fixture
def web_app(tmp_path, monkeypatch):
    monkeypatch.setitem(web.app.config, 'TESTING', True)
    monkeypatch.setitem(web.app.config, 'MAIGRET_DB_FILE', TEST_DB)
    monkeypatch.setitem(
        web.app.config, 'SETTINGS_FILE', str(tmp_path / 'web_settings.json')
    )
    monkeypatch.setattr(web, 'job_results', {})
    monkeypatch.setattr(web, 'background_jobs', {})
    return web


def _db():
    db = MaigretDatabase()
    db.sites.append(
        MaigretSite(
            'GitHub',
            {'url': 'https://github.com/{username}', 'urlMain': 'https://github.com/'},
        )
    )
    return db


# --- site picker: URL entries must select the site -------------------------


def test_picker_url_resolves_to_site_name():
    db = _db()
    names = web.resolve_site_names(db, ['https://github.com/'])
    assert names == ['GitHub']
    assert list(db.ranked_sites_dict(names=names)) == ['GitHub']


def test_picker_url_match_ignores_case_and_trailing_slash():
    assert web.resolve_site_names(_db(), ['HTTPS://GitHub.com']) == ['GitHub']


def test_unknown_entries_and_names_pass_through():
    assert web.resolve_site_names(_db(), ['GitHub', 'nope']) == ['GitHub', 'nope']


def test_every_api_sites_option_selects_a_site(web_app):
    db = MaigretDatabase().load_from_path(TEST_DB)
    options = web_app.app.test_client().get('/api/sites').get_json()['sites']
    assert options
    for option in options:
        names = web.resolve_site_names(db, [option])
        assert db.ranked_sites_dict(names=names), option


# --- stored XSS via saved site_list ----------------------------------------


def test_saved_site_name_is_not_rendered_as_html(web_app):
    payload = '<img src=x onerror=alert(1)>'
    web_app.save_settings(dict(web_app.DEFAULT_SETTINGS, site_list=[payload]))
    body = web_app.app.test_client().get('/').get_data(as_text=True)
    assert payload not in body
    # The chips are built with textContent, not by splicing names into HTML.
    assert 'innerHTML = `${site}' not in body
    assert 'siteElement.textContent = site' in body


# --- job_results concurrency / bounds --------------------------------------


class _InsertsOnGet(dict):
    """A result that, when inspected, simulates a worker thread finishing."""

    def get(self, *args, **kwargs):
        web.job_results['late-' + str(len(web.job_results))] = {'status': 'failed'}
        return super().get(*args, **kwargs)


def test_results_tolerates_job_results_growing_during_lookup(web_app):
    web.job_results['a'] = _InsertsOnGet(status='failed')
    web.job_results['b'] = {
        'status': 'completed',
        'session_folder': 'search_b',
        'usernames': ['x'],
        'graph_file': 'g.html',
        'individual_reports': [],
    }
    resp = web_app.app.test_client().get('/results/search_b')
    assert resp.status_code == 200


def test_job_results_are_capped_to_most_recent(web_app):
    for i in range(web.MAX_JOB_RESULTS + 5):
        web.background_jobs[f'j{i}'] = {'completed': True, 'thread': None}
        web.store_job_result(f'j{i}', {'status': 'failed'})
    assert len(web.job_results) == web.MAX_JOB_RESULTS
    assert 'j0' not in web.job_results and 'j4' not in web.job_results
    assert 'j0' not in web.background_jobs
    assert f'j{web.MAX_JOB_RESULTS + 4}' in web.job_results


def test_finished_search_releases_its_thread(web_app, monkeypatch):
    async def fake_search(usernames, options):
        raise RuntimeError('boom')

    monkeypatch.setattr(web, 'search_multiple_usernames', fake_search)
    web.background_jobs['t'] = {'completed': False, 'thread': object()}
    web.process_search_task(['x'], {}, 't')
    assert web.background_jobs['t'] == {'completed': True, 'thread': None}
    assert web.job_results['t']['status'] == 'failed'
    assert web.job_results['t']['started_at']
