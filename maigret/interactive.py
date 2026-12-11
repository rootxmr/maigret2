"""MAIGRET.2 — interactive, menu-driven front end for the Maigret CLI.

Every choice made in the menus is turned into ordinary Maigret command-line
arguments, shown live as a command preview, and run in-process, so the
interface teaches the flags as it goes and never drifts from the real CLI.

Launch with ``maigret2``, ``maigret -i`` or ``python -m maigret.interactive``.
"""

import asyncio
import os
import re
import shlex
import sys
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Set

from colorama import Fore, Style

from . import flaresolverr
from .__version__ import __version__

TOOL_NAME = 'MAIGRET.2'
AUTHOR = '@crby'
TOR_PROXY = 'socks5://127.0.0.1:9050'

# ---------------------------------------------------------------------------
# Styling
# ---------------------------------------------------------------------------

_ANSI = re.compile(r'\x1b\[[0-9;]*m')

# "ANSI Shadow" letters, kept as separate glyphs so the banner is assembled
# with exact alignment instead of being a hand-pasted block.
_GLYPHS = {
    'M': ['███╗   ███╗', '████╗ ████║', '██╔████╔██║', '██║╚██╔╝██║', '██║ ╚═╝ ██║', '╚═╝     ╚═╝'],
    'A': [' █████╗ ', '██╔══██╗', '███████║', '██╔══██║', '██║  ██║', '╚═╝  ╚═╝'],
    'I': ['██╗', '██║', '██║', '██║', '██║', '╚═╝'],
    'G': [' ██████╗ ', '██╔════╝ ', '██║  ███╗', '██║   ██║', '╚██████╔╝', ' ╚═════╝ '],
    'R': ['██████╗ ', '██╔══██╗', '██████╔╝', '██╔══██╗', '██║  ██║', '╚═╝  ╚═╝'],
    'E': ['███████╗', '██╔════╝', '█████╗  ', '██╔══╝  ', '███████╗', '╚══════╝'],
    'T': ['████████╗', '╚══██╔══╝', '   ██║   ', '   ██║   ', '   ██║   ', '   ╚═╝   '],
    '.': ['   ', '   ', '   ', '   ', '██╗', '╚═╝'],
    '2': ['██████╗ ', '╚════██╗', ' █████╔╝', '██╔═══╝ ', '███████╗', '╚══════╝'],
}

_ASCII_BANNER = [
    r' __  __    _    ___  ____  ____   _____  _____    ____  ',
    r'|  \/  |  / \  |_ _|/ ___||  _ \ | ____||_   _|  |___ \ ',
    r'| |\/| | / _ \  | || |  _ | |_) ||  _|    | |      __) |',
    r'| |  | |/ ___ \ | || |_| ||  _ < | |___   | |  _  / __/ ',
    r'|_|  |_/_/   \_\___|\____||_| \_\|_____|  |_| (_)|_____|',
]

# Gradient stops for the banner: electric cyan -> violet -> hot pink.
_GRADIENT = [(0, 255, 214), (0, 170, 255), (140, 90, 255), (255, 60, 200)]
_FALLBACK_GRADIENT = [Fore.CYAN, Fore.CYAN, Fore.BLUE, Fore.BLUE, Fore.MAGENTA, Fore.MAGENTA]


def _truecolor() -> bool:
    env = os.environ
    return (
        env.get('COLORTERM', '').lower() in ('truecolor', '24bit')
        or 'WT_SESSION' in env  # Windows Terminal
        or env.get('TERM_PROGRAM') in ('vscode', 'iTerm.app', 'WezTerm')
    )


def _lerp(stops, t):
    t = min(max(t, 0.0), 1.0) * (len(stops) - 1)
    i = min(int(t), len(stops) - 2)
    a, b, f = stops[i], stops[i + 1], t - i
    return tuple(round(a[k] + (b[k] - a[k]) * f) for k in range(3))


def visible_len(text: str) -> int:
    return len(_ANSI.sub('', text))


class Painter:
    """Colours and glyphs, degrading to plain ASCII where the terminal can't
    show them (NO_COLOR, piped output, legacy code pages)."""

    def __init__(self, stream=None, color: Optional[bool] = None):
        self.stream = stream or sys.stdout
        if color is None:
            color = 'NO_COLOR' not in os.environ and getattr(self.stream, 'isatty', lambda: False)()
        self.color = color
        self.rgb = color and _truecolor()
        encoding = getattr(self.stream, 'encoding', None) or 'ascii'
        try:
            '█╗║╭─│•✔'.encode(encoding)
            self.unicode = True
        except (UnicodeEncodeError, LookupError):
            self.unicode = False

    # -- primitives ---------------------------------------------------------
    def c(self, text, *styles) -> str:
        if not self.color:
            return text
        return ''.join(styles) + text + Style.RESET_ALL

    def rgbfg(self, rgb) -> str:
        return f'\x1b[38;2;{rgb[0]};{rgb[1]};{rgb[2]}m'

    def gradient_line(self, text: str, row: int, rows: int) -> str:
        if not self.color:
            return text
        if not self.rgb:
            return self.c(text, Style.BRIGHT, _FALLBACK_GRADIENT[row % len(_FALLBACK_GRADIENT)])
        out, width = [], max(len(text) - 1, 1)
        for i, ch in enumerate(text):
            if ch == ' ':
                out.append(ch)
                continue
            # diagonal sweep: colour shifts across and slightly down the art
            t = (i / width) * 0.85 + (row / max(rows - 1, 1)) * 0.15
            out.append(self.rgbfg(_lerp(_GRADIENT, t)) + ch)
        return Style.BRIGHT + ''.join(out) + Style.RESET_ALL

    # -- glyphs -------------------------------------------------------------
    @property
    def box(self):
        if self.unicode:
            return {'tl': '╭', 'tr': '╮', 'bl': '╰', 'br': '╯', 'h': '─', 'v': '│'}
        return {'tl': '+', 'tr': '+', 'bl': '+', 'br': '+', 'h': '-', 'v': '|'}

    @property
    def bullet(self):
        return '•' if self.unicode else '*'

    @property
    def tick(self):
        return '✔' if self.unicode else 'x'

    @property
    def arrow(self):
        return '›' if self.unicode else '>'


def banner_lines(p: Painter) -> List[str]:
    if p.unicode:
        rows = [''.join(_GLYPHS[ch][r] for ch in TOOL_NAME) for r in range(6)]
    else:
        rows = list(_ASCII_BANNER)
    return [p.gradient_line(row, i, len(rows)) for i, row in enumerate(rows)]


# ---------------------------------------------------------------------------
# Scan options -> command-line arguments
# ---------------------------------------------------------------------------

REPORT_FORMATS = [
    # (key, short name, label, flags)
    ('html', 'HTML', 'HTML report', ['-H']),
    ('pdf', 'PDF', 'PDF report', ['-P']),
    ('md', 'MD', 'Markdown report', ['-M']),
    ('csv', 'CSV', 'CSV per username', ['-C']),
    ('json', 'JSON', 'JSON (ndjson) per username', ['-J', 'ndjson']),
    ('txt', 'TXT', 'TXT per username', ['-T']),
    ('xmind', 'XMind', 'XMind mind map', ['-X']),
    ('graph', 'Graph', 'Interactive graph', ['-G']),
    ('neo4j', 'Neo4j', 'Neo4j Cypher export', ['--neo4j']),
]


@dataclass
class ScanOptions:
    avatars: bool = False
    enrich: bool = False
    proxy: Optional[str] = None
    cloudflare_bypass: bool = False
    timeout: Optional[int] = None
    connections: Optional[int] = None
    retries: Optional[int] = None
    scope: str = 'top'  # top | all | tags | sites
    top_sites: Optional[int] = None
    tags: str = ''
    exclude_tags: str = ''
    sites: List[str] = field(default_factory=list)
    reports: Set[str] = field(default_factory=set)
    confidence: bool = False
    print_errors: bool = False
    print_not_found: bool = False
    verbose: bool = False
    privacy_report: bool = False
    recursion: bool = True
    folder: Optional[str] = None

    def to_args(self) -> List[str]:
        args: List[str] = []
        if self.avatars:
            args.append('--avatars')
        if self.enrich:
            args.append('--enrich')
        if self.proxy:
            args += ['--proxy', self.proxy]
        if self.cloudflare_bypass:
            args.append('--cloudflare-bypass')
        if self.timeout:
            args += ['--timeout', str(self.timeout)]
        if self.connections:
            args += ['-n', str(self.connections)]
        if self.retries is not None:
            args += ['--retries', str(self.retries)]
        if self.scope == 'all':
            args.append('-a')
        elif self.scope == 'top' and self.top_sites:
            args += ['--top-sites', str(self.top_sites)]
        elif self.scope == 'tags' and self.tags:
            args += ['--tags', self.tags]
        elif self.scope == 'sites':
            for site in self.sites:
                args += ['--site', site]
        if self.exclude_tags:
            args += ['--exclude-tags', self.exclude_tags]
        for key, _, _, flags in REPORT_FORMATS:
            if key in self.reports:
                args += flags
        if self.confidence:
            args.append('--confidence')
        if self.print_errors:
            args.append('--print-errors')
        if self.print_not_found:
            args.append('--print-not-found')
        if self.verbose:
            args.append('-v')
        if self.privacy_report:
            args.append('--privacy-report')
        if not self.recursion:
            args.append('--no-recursion')
        if self.folder:
            args += ['-fo', self.folder]
        return args

    def scope_label(self) -> str:
        if self.scope == 'all':
            return 'all sites'
        if self.scope == 'tags':
            return f'tags: {self.tags}' if self.tags else 'tags (none set)'
        if self.scope == 'sites':
            return ', '.join(self.sites) if self.sites else 'sites (none set)'
        return f'top {self.top_sites or 500} sites'

    def network_label(self) -> str:
        if self.proxy == TOR_PROXY:
            route = 'Tor'
        elif self.proxy:
            route = self.proxy
        else:
            route = 'direct'
        return route + (' + CF bypass' if self.cloudflare_bypass else '')


def dossier_preset() -> ScanOptions:
    """Everything that adds evidence, with reports an investigator keeps."""
    return ScanOptions(
        avatars=True, enrich=True, confidence=True, reports={'html', 'md', 'json'}
    )


def format_command(argv: List[str]) -> str:
    quote = shlex.quote if os.name != 'nt' else (lambda a: f'"{a}"' if re.search(r'[\s&|<>^]', a) else a)
    return 'maigret ' + ' '.join(quote(a) for a in argv)


# ---------------------------------------------------------------------------
# Running Maigret
# ---------------------------------------------------------------------------


def run_maigret(argv: List[str]) -> int:
    """Run the regular CLI in-process with `argv`; return its exit code."""
    from .maigret import main

    saved = sys.argv
    sys.argv = ['maigret', *argv]
    try:
        asyncio.run(main())
        return 0
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except KeyboardInterrupt:
        print('\n[!] Interrupted.')
        return 130
    except Exception as e:  # keep the menu alive whatever the run does
        print(f'\n[!] Maigret stopped: {type(e).__name__}: {e}')
        return 1
    finally:
        sys.argv = saved


# ---------------------------------------------------------------------------
# The interface
# ---------------------------------------------------------------------------


class Back(Exception):
    """Leave the current screen."""


class Quit(Exception):
    """Leave the interface."""


WIDTH = 74

# Descriptions are kept within the panel: at most 38 characters.
MAIN_MENU = [
    ('Hunt a username', 'find accounts on thousands of sites'),
    ('Deep dossier', 'avatars, enrich, confidence, reports'),
    ('Batch from a file', 'one identifier per line'),
    ('Search by account ID', 'VK, Steam, GAIA, ORCID, Bilibili...'),
    ('Investigate a profile URL', 'pull IDs from a page, then search'),
    ('Web interface', 'graphs and reports in your browser'),
    ('Database stats', 'sites, engines and tags'),
    ('Site health check', 'find broken site checks'),
    ('Flag reference', 'what every option does'),
]

ID_TYPES = [
    'vk_id', 'steam_id', 'gaia_id', 'yandex_public_id', 'ok_id',
    'orcid', 'bilibili_id', 'qq_id', 'yelp_userid', 'wikimapia_uid', 'uidme_uguid',
]


class Interface:
    def __init__(
        self,
        input_fn: Callable[[str], str] = input,
        stream=None,
        runner: Callable[[List[str]], int] = run_maigret,
        color: Optional[bool] = None,
        clear: bool = True,
    ):
        self.input = input_fn
        self.out = stream or sys.stdout
        self.p = Painter(self.out, color)
        self.runner = runner
        self.clear_screen = clear and self.p.color
        self.message = ''
        self.solver = flaresolverr
        self.solver_proc = None  # a FlareSolverr this interface started

    # -- output -------------------------------------------------------------
    def say(self, text: str = '') -> None:
        try:
            self.out.write(text + '\n')
        except UnicodeEncodeError:
            enc = getattr(self.out, 'encoding', None) or 'ascii'
            self.out.write(text.encode(enc, 'replace').decode(enc) + '\n')
        self.out.flush()

    def clear(self) -> None:
        if self.clear_screen:
            self.out.write('\x1b[2J\x1b[H')

    def header(self) -> None:
        p = self.p
        self.clear()
        self.say()
        for line in banner_lines(p):
            self.say('  ' + line)
        self.say()
        tagline = (
            p.c(f'  v{__version__}', Style.DIM)
            + p.c('  ' + p.bullet + '  ', Style.DIM)
            + p.c('upgraded build of Maigret by ', Fore.WHITE)
            + p.c(AUTHOR, Style.BRIGHT, Fore.MAGENTA)
        )
        self.say(tagline)
        self.say(p.c('  username OSINT  ' + p.bullet
                     + '  original Maigret by soxoj, MIT license', Style.DIM))
        self.say()

    def panel(self, title: str, rows: List[str], footer: Optional[str] = None) -> None:
        p, b = self.p, self.p.box
        inner = WIDTH - 4
        title_text = f' {title} '
        top = (
            p.c(b['tl'] + b['h'], Fore.BLUE)
            + p.c(title_text, Style.BRIGHT, Fore.CYAN)
            + p.c(b['h'] * (WIDTH - 3 - len(title_text)) + b['tr'], Fore.BLUE)
        )
        self.say('  ' + top)
        for row in rows:
            pad = max(inner - visible_len(row), 0)
            self.say('  ' + p.c(b['v'], Fore.BLUE) + ' ' + row + ' ' * pad + ' ' + p.c(b['v'], Fore.BLUE))
        self.say('  ' + p.c(b['bl'] + b['h'] * (WIDTH - 2) + b['br'], Fore.BLUE))
        if footer:
            self.say('  ' + footer)

    def key(self, k: str) -> str:
        return self.p.c(f'[{k}]', Style.BRIGHT, Fore.CYAN)

    def flag(self, text: str) -> str:
        return self.p.c(text, Fore.MAGENTA)

    def state(self, on: bool, label_on='ON', label_off='off') -> str:
        if on:
            return self.p.c(f'{self.p.tick} {label_on}', Style.BRIGHT, Fore.GREEN)
        return self.p.c(label_off, Style.DIM)

    def notice(self) -> None:
        if self.message:
            self.say('  ' + self.p.c(self.message, Fore.YELLOW))
            self.message = ''

    # -- input --------------------------------------------------------------
    def ask(self, prompt: str, default: Optional[str] = None, allow_empty=False) -> str:
        hint = f' [{default}]' if default else ''
        arrow = self.p.c(self.p.arrow, Style.BRIGHT, Fore.MAGENTA)
        try:
            value = self.input(f'  {arrow} {prompt}{hint}: ').strip()
        except EOFError:
            raise Quit
        if not value and default is not None:
            return default
        if not value and not allow_empty:
            raise Back
        return value

    def ask_int(self, prompt: str, default: Optional[int] = None, minimum: int = 0) -> Optional[int]:
        while True:
            raw = self.ask(prompt, str(default) if default is not None else None, allow_empty=True)
            if not raw:
                return None
            if raw.isdigit() and int(raw) >= minimum:
                return int(raw)
            self.say(self.p.c(f'    enter a whole number of at least {minimum}', Fore.YELLOW))

    def choose(self, prompt='Choose') -> str:
        arrow = self.p.c(self.p.arrow, Style.BRIGHT, Fore.MAGENTA)
        try:
            return self.input(f'\n  {arrow} {prompt}: ').strip().lower()
        except EOFError:
            raise Quit

    # -- screens ------------------------------------------------------------
    def main_menu(self) -> None:
        while True:
            self.header()
            rows = []
            for i, (label, desc) in enumerate(MAIN_MENU, 1):
                rows.append(f'{self.key(str(i))} {self.p.c(label.ljust(26), Style.BRIGHT, Fore.WHITE)}'
                            f'{self.p.c(desc[:WIDTH - 36], Style.DIM)}')
            rows.append('')
            rows.append(f'{self.key("0")} {self.p.c("Exit", Fore.WHITE)}')
            self.panel('MAIN MENU', rows)
            self.notice()
            choice = self.choose('Pick a mode 1-9')
            if choice in ('0', 'q', 'exit', 'quit'):
                raise Quit
            if not choice.isdigit() or not 1 <= int(choice) <= len(MAIN_MENU):
                self.message = f'"{choice}" is not on the menu: type a number from 1 to 9.'
                continue
            try:
                self.dispatch(int(choice))
            except Back:
                continue

    def dispatch(self, choice: int) -> None:
        if choice == 1:
            targets = self.ask_usernames()
            self.scan_options(targets, ScanOptions(), 'HUNT A USERNAME')
        elif choice == 2:
            targets = self.ask_usernames()
            self.scan_options(targets, dossier_preset(), 'DEEP DOSSIER')
        elif choice == 3:
            path = self.ask('Path to the file of identifiers')
            if not os.path.isfile(path):
                self.message = f'No such file: {path}'
                raise Back
            self.scan_options(['--input-file', path], ScanOptions(), 'BATCH FROM A FILE')
        elif choice == 4:
            self.scan_options(self.ask_id_target(), ScanOptions(), 'SEARCH BY ACCOUNT ID')
        elif choice == 5:
            url = self.ask('Profile URL to parse')
            self.scan_options(['--parse', url], ScanOptions(), 'INVESTIGATE A PROFILE URL')
        elif choice == 6:
            port = self.ask_int('Port for the web interface', 5000, minimum=1)
            self.say(self.p.c('\n  Open the address below in a browser. Ctrl+C stops the server.', Style.DIM))
            self.launch(['--web', str(port or 5000)])
        elif choice == 7:
            self.launch(['--stats'])
        elif choice == 8:
            self.health_check()
        elif choice == 9:
            self.flag_reference()

    def ask_usernames(self) -> List[str]:
        self.say()
        self.say(self.p.c('  Separate several usernames with spaces. Enter on its own goes back.', Style.DIM))
        raw = self.ask('Username(s)')
        names = raw.split()
        bad = [n for n in names if n.startswith('-')]
        if bad:
            # a leading dash would be read as a flag by the CLI
            self.message = f'Usernames cannot start with "-": {", ".join(bad)}'
            raise Back
        return names

    def ask_id_target(self) -> List[str]:
        self.header()
        rows = [f'{self.key(str(i))} {t}' for i, t in enumerate(ID_TYPES[:9], 1)]
        rows.append(self.p.c('    or type any other supported ID type by name', Style.DIM))
        self.panel('ID TYPE', rows)
        choice = self.choose('ID type')
        if choice.isdigit() and 1 <= int(choice) <= 9:
            id_type = ID_TYPES[int(choice) - 1]
        elif choice in ID_TYPES:
            id_type = choice
        else:
            self.message = f'Unknown ID type: {choice or "(none)"}'
            raise Back
        value = self.ask(f'{id_type} value(s)')
        return ['--id-type', id_type, *value.split()]

    def scan_options(self, targets: List[str], opts: ScanOptions, title: str) -> None:
        while True:
            self.header()
            p = self.p
            reports = ', '.join(short for k, short, _, _ in REPORT_FORMATS if k in opts.reports)
            items = [
                ('Profile picture analysis', self.flag('--avatars'), self.state(opts.avatars)),
                ('Deep enrichment', self.flag('--enrich'), self.state(opts.enrich)),
                ('Network & proxy', p.arrow, self.value(opts.network_label(), Fore.GREEN if opts.proxy else Style.DIM)),
                ('Site scope', p.arrow, self.value(opts.scope_label(), Fore.WHITE)),
                ('Reports', p.arrow, self.value(reports, Fore.GREEN) if reports else p.c('none', Style.DIM)),
                ('Output detail', p.arrow, self._detail_label(opts)),
                ('Recursive search', self.flag('' if opts.recursion else '--no-recursion'),
                 self.state(opts.recursion)),
                ('Output folder', self.flag('-fo'), self.value(opts.folder or 'reports (default)', Style.DIM)),
                ('Reset all options', '', ''),
            ]
            target_text = ' '.join(targets)
            if len(target_text) > WIDTH - 14:
                target_text = target_text[: WIDTH - 17] + '...'
            rows = [p.c('Target: ', Style.DIM) + p.c(target_text, Style.BRIGHT, Fore.WHITE), '']
            for i, (label, flag_text, value) in enumerate(items, 1):
                left = f'{self.key(str(i))} {label}'
                left += ' ' * max(28 - visible_len(left), 1) + flag_text
                rows.append(left + ' ' * max(46 - visible_len(left), 1) + value)
            rows.append('')
            rows.append(f'{self.key("Enter")} {p.c("Launch scan", Style.BRIGHT, Fore.GREEN)}    '
                        f'{self.key("0")} Back')
            argv = targets + opts.to_args()
            self.panel(title, rows, footer=p.c('$ ', Style.DIM) + p.c(format_command(argv), Fore.YELLOW))
            self.notice()

            choice = self.choose('Toggle 1-9, Enter to launch')
            if choice == '':
                self.launch(argv)
                return
            if choice == '0':
                raise Back
            if choice == '1':
                opts.avatars = not opts.avatars
            elif choice == '2':
                opts.enrich = not opts.enrich
            elif choice == '3':
                self.network_menu(opts)
            elif choice == '4':
                self.scope_menu(opts)
            elif choice == '5':
                self.reports_menu(opts)
            elif choice == '6':
                self.detail_menu(opts)
            elif choice == '7':
                opts.recursion = not opts.recursion
            elif choice == '8':
                opts.folder = self.ask('Folder for reports (blank for default)', allow_empty=True) or None
            elif choice == '9':
                opts = ScanOptions()
            else:
                self.message = f'"{choice}" is not an option here.'

    def value(self, text: str, *styles, width: int = 23) -> str:
        """A right-column value, shortened to fit inside the panel."""
        if len(text) > width:
            text = text[: width - 3] + '...'
        return self.p.c(text, *styles)

    def _detail_label(self, opts: ScanOptions) -> str:
        on = [n for n, v in (('confidence', opts.confidence), ('errors', opts.print_errors),
                             ('not-found', opts.print_not_found), ('verbose', opts.verbose),
                             ('privacy', opts.privacy_report)) if v]
        return self.value(', '.join(on), Fore.GREEN) if on else self.p.c('standard', Style.DIM)

    def submenu(self, title: str, rows: List[str]) -> str:
        self.header()
        rows = rows + ['', f'{self.key("0")} Done']
        self.panel(title, rows)
        self.notice()
        return self.choose('Choose')

    def network_menu(self, opts: ScanOptions) -> None:
        while True:
            p = self.p
            rows = [
                f'{self.key("1")} Direct connection          {self.state(not opts.proxy, "active", "")}',
                f'{self.key("2")} Custom proxy URL           {self.flag("--proxy")}  '
                + self.state(bool(opts.proxy) and opts.proxy != TOR_PROXY, 'active', ''),
                f'{self.key("3")} Route everything via Tor   {self.flag("--proxy " + TOR_PROXY)}  '
                + self.state(opts.proxy == TOR_PROXY, 'active', ''),
                f'{self.key("4")} Cloudflare bypass          {self.flag("--cloudflare-bypass")}  '
                + self.state(opts.cloudflare_bypass),
                f'{self.key("5")} Timeout per request        {self.flag("--timeout")}  '
                + p.c(f'{opts.timeout or 30}s', Fore.WHITE),
                f'{self.key("6")} Parallel connections       {self.flag("-n")}  '
                + p.c(str(opts.connections or 100), Fore.WHITE),
                f'{self.key("7")} Retries of failed checks   {self.flag("--retries")}  '
                + p.c(str(opts.retries if opts.retries is not None else 'default'), Fore.WHITE),
                '',
                p.c('  Tor needs a running Tor service (Tor Browser listens on 9150).', Style.DIM),
                p.c('  Cloudflare bypass: ' + self.solver_status(), Style.DIM),
            ]
            choice = self.submenu('NETWORK & PROXY', rows)
            if choice in ('0', ''):
                return
            try:
                if choice == '1':
                    opts.proxy = None
                elif choice == '2':
                    opts.proxy = self.ask('Proxy URL (http://, socks5://)')
                elif choice == '3':
                    opts.proxy = TOR_PROXY
                elif choice == '4':
                    opts.cloudflare_bypass = not opts.cloudflare_bypass
                elif choice == '5':
                    opts.timeout = self.ask_int('Timeout in seconds', opts.timeout or 30, minimum=1)
                elif choice == '6':
                    opts.connections = self.ask_int('Parallel connections', opts.connections or 100, minimum=1)
                elif choice == '7':
                    opts.retries = self.ask_int('Retries', opts.retries if opts.retries is not None else 1)
                else:
                    self.message = f'"{choice}" is not an option here.'
            except Back:
                pass

    def scope_menu(self, opts: ScanOptions) -> None:
        while True:
            rows = [
                f'{self.key("1")} Top sites by popularity    {self.flag("--top-sites N")}  '
                + self.state(opts.scope == 'top', f'top {opts.top_sites or 500}', ''),
                f'{self.key("2")} Every site in the database {self.flag("-a")}  '
                + self.state(opts.scope == 'all', 'active', ''),
                f'{self.key("3")} Sites with tags            {self.flag("--tags")}  '
                + self.state(opts.scope == 'tags', opts.tags or 'active', ''),
                f'{self.key("4")} Specific sites only        {self.flag("--site")}  '
                + self.state(opts.scope == 'sites', ', '.join(opts.sites)[:20] or 'active', ''),
                f'{self.key("5")} Exclude tags               {self.flag("--exclude-tags")}  '
                + self.state(bool(opts.exclude_tags), opts.exclude_tags, 'none'),
                '',
                self.p.c('  Tags: social, coding, gaming, dating, us, ru (see Database stats)',
                         Style.DIM),
            ]
            choice = self.submenu('SITE SCOPE', rows)
            if choice in ('0', ''):
                return
            try:
                if choice == '1':
                    opts.scope = 'top'
                    opts.top_sites = self.ask_int('How many top sites', opts.top_sites or 500, minimum=1)
                elif choice == '2':
                    opts.scope = 'all'
                elif choice == '3':
                    opts.tags = self.ask('Tags, comma separated', opts.tags or None)
                    opts.scope = 'tags'
                elif choice == '4':
                    opts.sites = self.ask('Site names, comma separated').replace(' ', '').split(',')
                    opts.sites = [s for s in opts.sites if s]
                    opts.scope = 'sites'
                elif choice == '5':
                    opts.exclude_tags = self.ask('Tags to exclude (blank for none)', allow_empty=True)
                else:
                    self.message = f'"{choice}" is not an option here.'
            except Back:
                pass

    def reports_menu(self, opts: ScanOptions) -> None:
        while True:
            rows = []
            for i, (k, _, label, flags) in enumerate(REPORT_FORMATS, 1):
                left = f'{self.key(str(i))} {label}'
                left += ' ' * max(34 - visible_len(left), 1) + self.flag(' '.join(flags))
                rows.append(left + ' ' * max(50 - visible_len(left), 1) + self.state(k in opts.reports))
            choice = self.submenu('REPORTS', rows)
            if choice in ('0', ''):
                return
            if choice.isdigit() and 1 <= int(choice) <= len(REPORT_FORMATS):
                opts.reports ^= {REPORT_FORMATS[int(choice) - 1][0]}
            else:
                self.message = f'"{choice}" is not an option here.'

    def detail_menu(self, opts: ScanOptions) -> None:
        fields = [
            ('confidence', 'Confidence level per account', '--confidence'),
            ('print_errors', 'Show blocked / failed checks', '--print-errors'),
            ('print_not_found', 'Show sites without the user', '--print-not-found'),
            ('verbose', 'Verbose statistics', '-v'),
            ('privacy_report', 'Privacy self-audit report', '--privacy-report'),
        ]
        while True:
            rows = []
            for i, (attr, label, flag_text) in enumerate(fields, 1):
                left = f'{self.key(str(i))} {label}'
                left += ' ' * max(36 - visible_len(left), 1) + self.flag(flag_text)
                rows.append(left + ' ' * max(54 - visible_len(left), 1) + self.state(getattr(opts, attr)))
            choice = self.submenu('OUTPUT DETAIL', rows)
            if choice in ('0', ''):
                return
            if choice.isdigit() and 1 <= int(choice) <= len(fields):
                attr = fields[int(choice) - 1][0]
                setattr(opts, attr, not getattr(opts, attr))
            else:
                self.message = f'"{choice}" is not an option here.'

    def health_check(self) -> None:
        rows = [
            f'{self.key("1")} Quick check, report only     {self.flag("--self-check")}',
            f'{self.key("2")} Check with diagnosis         {self.flag("--self-check --diagnose")}',
            f'{self.key("3")} Check one tag only           {self.flag("--self-check --tags")}',
        ]
        choice = self.submenu('SITE HEALTH CHECK', rows)
        if choice == '1':
            self.launch(['--self-check'])
        elif choice == '2':
            self.launch(['--self-check', '--diagnose'])
        elif choice == '3':
            self.launch(['--self-check', '--tags', self.ask('Tag')])

    def flag_reference(self) -> None:
        p = self.p
        # descriptions fit the panel: at most 48 characters
        entries = [
            ('--avatars', 'match profile pictures; reverse image search'),
            ('--privacy-report', 'self-audit: what your accounts expose'),
            ('--enrich', 'query extra APIs of found profiles'),
            ('--proxy URL', 'route every request via HTTP/SOCKS proxy'),
            ('--cloudflare-bypass', 'use local FlareSolverr on protected sites'),
            ('--top-sites N / -a', 'top N sites by popularity / all sites'),
            ('--tags, --site', 'limit the scan to tagged or named sites'),
            ('--confidence', 'rate found accounts high, medium or low'),
            ('--print-errors', 'tell blocked checks apart from real misses'),
            ('--no-recursion', "don't search usernames found on profiles"),
            ('-H -P -M -C -J', 'HTML, PDF, Markdown, CSV, JSON reports'),
            ('-fo PATH', 'folder for report files'),
        ]
        rows = [f'{p.c(flag.ljust(22), Fore.MAGENTA)}{p.c(text, Fore.WHITE)}' for flag, text in entries]
        rows += ['', p.c('Every scan screen shows the exact command it will run.', Style.DIM),
                 p.c('Run `maigret --help` for the complete list.', Style.DIM)]
        self.submenu('FLAG REFERENCE', rows)

    def solver_status(self) -> str:
        if self.solver_proc is not None and self.solver_proc.poll() is None:
            return 'FlareSolverr running (started here)'
        if self.solver.find_executable():
            return 'FlareSolverr starts automatically when needed'
        return 'FlareSolverr not found (set FLARESOLVERR_PATH)'

    def _solver_url(self) -> str:
        from .settings import Settings

        settings = Settings()
        try:
            settings.load()
        except Exception:
            pass
        return self.solver.solver_url(settings)

    def ensure_solver(self) -> bool:
        """Start the local FlareSolverr if it isn't running; True when ready."""
        p, fs = self.p, self.solver
        url = self._solver_url()
        if fs.is_running(url):
            return True
        if not fs.is_local(url):
            self.say(p.c(f'  The configured solver {url} is not reachable, and only a '
                         'local one can be started from here.', Fore.YELLOW))
            return False
        executable = fs.find_executable()
        if not executable:
            self.say(p.c('  FlareSolverr is not installed where MAIGRET.2 looks for it. '
                         'Set FLARESOLVERR_PATH to flaresolverr.exe.', Fore.YELLOW))
            return False
        self.say(p.c('  Starting FlareSolverr', Fore.CYAN) + p.c(' (first start takes ~10-30s)', Style.DIM))
        self.solver_proc = fs.start(executable, url)

        def tick():
            self.out.write(p.c('.', Fore.CYAN))
            self.out.flush()

        self.out.write('  ')
        ready = fs.wait_until_ready(url, self.solver_proc, on_tick=tick)
        self.say()
        if ready:
            self.say('  ' + p.c(f'{p.tick} FlareSolverr ready', Style.BRIGHT, Fore.GREEN)
                     + p.c(' (stopped again when you exit MAIGRET.2)', Style.DIM))
            return True
        self.say(p.c('  FlareSolverr did not start.', Fore.YELLOW))
        fs.stop(self.solver_proc)
        self.solver_proc = None
        return False

    def stop_solver(self) -> None:
        if self.solver_proc is not None:
            self.solver.stop(self.solver_proc)
            self.solver_proc = None
            self.say('  ' + self.p.c('Stopped the FlareSolverr started by MAIGRET.2.', Style.DIM))

    def launch(self, argv: List[str]) -> None:
        p = self.p
        if '--cloudflare-bypass' in argv and not self.ensure_solver():
            answer = self.ask('Run without the Cloudflare bypass? (y/N)', 'n').lower()
            if answer not in ('y', 'yes'):
                return
            argv = [a for a in argv if a != '--cloudflare-bypass']
        rule = (p.box['h'] * (WIDTH - 2))
        self.say()
        self.say('  ' + p.gradient_line(rule, 0, 1))
        self.say('  ' + p.c('LAUNCHING ', Style.BRIGHT, Fore.GREEN) + p.c(format_command(argv), Fore.YELLOW))
        self.say('  ' + p.gradient_line(rule, 0, 1))
        self.say()
        code = self.runner(argv)
        self.say()
        if code in (0, None):
            status = p.c('finished', Style.BRIGHT, Fore.GREEN)
        else:
            status = p.c(f'exited with code {code}', Fore.YELLOW)
        self.say('  ' + p.c(TOOL_NAME, Style.BRIGHT, Fore.CYAN) + ' run ' + status)
        try:
            self.input(p.c('  Press Enter to return to the menu ', Style.DIM))
        except EOFError:
            raise Quit

    def run(self) -> int:
        try:
            self.main_menu()
        except (Quit, KeyboardInterrupt):
            pass
        finally:
            self.stop_solver()
        self.say()
        self.say('  ' + self.p.c(f'{TOOL_NAME} out. Stay sharp.', Style.BRIGHT, Fore.MAGENTA))
        return 0


def wants_interactive(argv: List[str]) -> bool:
    return argv in (['-i'], ['--interactive'])


def main() -> None:
    try:
        from colorama import just_fix_windows_console

        just_fix_windows_console()
    except ImportError:  # colorama < 0.4.6
        from colorama import init

        init()
    sys.exit(Interface().run())


if __name__ == '__main__':
    main()
