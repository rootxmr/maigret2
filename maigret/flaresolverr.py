"""Find, start and stop a local FlareSolverr for --cloudflare-bypass.

Used by the MAIGRET.2 interface so a scan with the bypass on does not fail
because the solver was not started by hand. Only a solver configured on this
machine (localhost) is ever started.
"""

import os
import shutil
import subprocess
import sys
import time
import urllib.request
from typing import Optional
from urllib.parse import urlparse

DEFAULT_URL = 'http://localhost:8191/v1'
LOCAL_HOSTS = ('localhost', '127.0.0.1', '::1')


def solver_url(settings=None) -> str:
    """URL of the first FlareSolverr (json_api) module in the settings."""
    raw = getattr(settings, 'cloudflare_bypass', None) or {}
    for module in raw.get('modules') or []:
        if module.get('method', 'json_api') == 'json_api' and module.get('url'):
            return module['url']
    return DEFAULT_URL


def is_local(url: str) -> bool:
    return (urlparse(url).hostname or '') in LOCAL_HOSTS


def _base(url: str) -> str:
    parsed = urlparse(url)
    return f'{parsed.scheme}://{parsed.netloc}/'


def is_running(url: str, timeout: float = 2) -> bool:
    """Whether a FlareSolverr answers at `url`'s host and port."""
    try:
        # A local service: proxies from the environment must not be used.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(_base(url), timeout=timeout) as resp:
            return resp.status == 200 and b'FlareSolverr' in resp.read(2048)
    except Exception:
        return False


def find_executable() -> Optional[str]:
    """FLARESOLVERR_PATH, then the per-user install location, then PATH."""
    candidates = [os.environ.get('FLARESOLVERR_PATH', '')]
    if sys.platform == 'win32':
        local = os.environ.get('LOCALAPPDATA', '')
        candidates.append(os.path.join(local, 'FlareSolverr', 'flaresolverr', 'flaresolverr.exe'))
    else:
        candidates.append(os.path.expanduser('~/.local/share/FlareSolverr/flaresolverr/flaresolverr'))
    candidates.append(shutil.which('flaresolverr') or '')
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def start(executable: str, url: str) -> subprocess.Popen:
    """Start FlareSolverr in the background, listening on this machine only."""
    env = dict(os.environ)
    # FlareSolverr listens on every interface by default, which would let
    # anyone on the network drive a browser on this machine.
    env['HOST'] = '127.0.0.1'
    env['PORT'] = str(urlparse(url).port or 8191)
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    return subprocess.Popen(
        [executable], env=env, cwd=os.path.dirname(executable),
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=flags,
    )


def wait_until_ready(url: str, proc: Optional[subprocess.Popen] = None,
                     timeout: float = 90, on_tick=None) -> bool:
    """Poll until the solver answers; False on timeout or if it exited."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_running(url):
            return True
        if proc is not None and proc.poll() is not None:
            return False
        if on_tick:
            on_tick()
        time.sleep(1)
    return False


def stop(proc: subprocess.Popen) -> None:
    """Stop a solver started by start(), with the Chrome processes it spawned."""
    if proc.poll() is not None:
        return
    if sys.platform == 'win32':
        subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
