"""MAIGRET.2 starts a local FlareSolverr when Cloudflare bypass is on."""

import io
import subprocess
from types import SimpleNamespace

import pytest

from maigret import flaresolverr
from maigret.interactive import Interface

SCAN_WITH_BYPASS = ['1', 'alice', '3', '4', '0', '']  # hunt, bypass on, launch


class FakeSolver:
    """Stands in for the flaresolverr module."""

    def __init__(self, running=False, executable='C:/fs/flaresolverr.exe', starts=True):
        self.running = running
        self.executable = executable
        self.starts = starts
        self.started, self.stopped = [], []

    solver_url = staticmethod(lambda settings=None: 'http://localhost:8191/v1')
    is_local = staticmethod(flaresolverr.is_local)

    def is_running(self, url, timeout=2):
        return self.running

    def find_executable(self):
        return self.executable

    def start(self, executable, url):
        self.started.append((executable, url))
        return SimpleNamespace(poll=lambda: None)

    def wait_until_ready(self, url, proc=None, timeout=90, on_tick=None):
        if on_tick:
            on_tick()
        self.running = self.starts
        return self.starts

    def stop(self, proc):
        self.stopped.append(proc)


def drive(keys, solver):
    launched = []
    out = io.TextIOWrapper(io.BytesIO(), encoding='utf-8')
    script = iter(keys)

    def fake_input(prompt):
        out.write(prompt + '\n')
        try:
            return next(script)
        except StopIteration:
            raise EOFError

    ui = Interface(input_fn=fake_input, stream=out,
                   runner=lambda argv: launched.append(argv) or 0, color=False)
    ui.solver = solver
    ui.run()
    out.flush()
    return launched, out.buffer.getvalue().decode('utf-8')


def test_running_solver_is_used_as_is():
    solver = FakeSolver(running=True)
    launched, _ = drive(SCAN_WITH_BYPASS, solver)
    assert launched == [['alice', '--cloudflare-bypass']]
    assert solver.started == [] and solver.stopped == []


def test_solver_is_started_before_the_scan_and_stopped_on_exit():
    solver = FakeSolver()
    launched, out = drive(SCAN_WITH_BYPASS, solver)
    assert solver.started == [('C:/fs/flaresolverr.exe', 'http://localhost:8191/v1')]
    assert launched == [['alice', '--cloudflare-bypass']]
    assert 'FlareSolverr ready' in out
    assert len(solver.stopped) == 1
    assert 'Stopped the FlareSolverr started by MAIGRET.2' in out


@pytest.mark.parametrize('answer,expected', [
    ('y', [['alice']]),   # run without the bypass
    ('', []),             # default: don't run
])
def test_missing_solver_asks_before_running_without_bypass(answer, expected):
    solver = FakeSolver(executable=None)
    launched, out = drive(SCAN_WITH_BYPASS + [answer], solver)
    assert 'FLARESOLVERR_PATH' in out
    assert launched == expected
    assert solver.started == []


def test_solver_that_fails_to_start_is_cleaned_up():
    solver = FakeSolver(starts=False)
    launched, out = drive(SCAN_WITH_BYPASS + ['n'], solver)
    assert 'FlareSolverr did not start' in out
    assert launched == [] and len(solver.stopped) == 1


def test_remote_solver_is_never_started(monkeypatch):
    solver = FakeSolver()
    solver.solver_url = lambda settings=None: 'http://solver.example:8191/v1'
    launched, out = drive(SCAN_WITH_BYPASS + ['n'], solver)
    assert solver.started == [] and launched == []
    assert 'only a local one can be started' in out


# -- the module itself -------------------------------------------------------

def test_solver_url_comes_from_settings():
    settings = SimpleNamespace(cloudflare_bypass={'modules': [
        {'method': 'url_rewrite', 'url': 'http://x/?url={url}'},
        {'method': 'json_api', 'url': 'http://127.0.0.1:9000/v1'},
    ]})
    assert flaresolverr.solver_url(settings) == 'http://127.0.0.1:9000/v1'
    assert flaresolverr.solver_url(None) == flaresolverr.DEFAULT_URL


def test_is_running_needs_a_flaresolverr_answer(httpserver):
    httpserver.expect_request('/').respond_with_data('{"msg":"FlareSolverr is ready!"}')
    assert flaresolverr.is_running(httpserver.url_for('/v1'))
    httpserver.clear()
    httpserver.expect_request('/').respond_with_data('some other service')
    assert not flaresolverr.is_running(httpserver.url_for('/v1'))


def test_started_solver_listens_on_this_machine_only(monkeypatch, tmp_path):
    seen = {}

    def fake_popen(args, **kwargs):
        seen.update(kwargs, args=args)
        return SimpleNamespace()

    monkeypatch.setattr(subprocess, 'Popen', fake_popen)
    exe = tmp_path / 'flaresolverr.exe'
    flaresolverr.start(str(exe), 'http://localhost:9191/v1')
    assert seen['args'] == [str(exe)]
    assert seen['env']['HOST'] == '127.0.0.1'
    assert seen['env']['PORT'] == '9191'


def test_find_executable_prefers_the_environment_variable(monkeypatch, tmp_path):
    exe = tmp_path / 'custom-flaresolverr.exe'
    exe.write_text('')
    monkeypatch.setenv('FLARESOLVERR_PATH', str(exe))
    assert flaresolverr.find_executable() == str(exe)
