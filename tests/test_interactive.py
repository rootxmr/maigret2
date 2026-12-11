"""MAIGRET.2 interactive interface, driven by scripted keystrokes."""

import io
import sys

import pytest

from maigret import interactive
from maigret.interactive import (
    TOR_PROXY,
    WIDTH,
    Interface,
    ScanOptions,
    dossier_preset,
    visible_len,
    wants_interactive,
)


def drive(keys, color=False, encoding='utf-8'):
    """Run the interface on `keys`; return (argv lists launched, output)."""
    launched = []
    stream = io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors='strict')
    script = iter(keys)

    def fake_input(prompt):
        stream.write(prompt + '\n')
        try:
            return next(script)
        except StopIteration:
            raise EOFError

    ui = Interface(input_fn=fake_input, stream=stream,
                   runner=lambda argv: launched.append(argv) or 0, color=color)
    assert ui.run() == 0
    stream.flush()
    return launched, stream.buffer.getvalue().decode(encoding)


def test_hunt_with_defaults_runs_plain_search():
    launched, out = drive(['1', 'alice bob', ''])
    assert launched == [['alice', 'bob']]
    assert 'upgraded build of Maigret by @crby' in out
    assert 'original Maigret by soxoj' in out


def test_dossier_preset_then_tor_and_extra_report():
    keys = ['2', 'alice', '3', '3', '0', '5', '4', '0', '']
    launched, out = drive(keys)
    assert launched == [[
        'alice', '--avatars', '--enrich', '--proxy', TOR_PROXY,
        '-H', '-M', '-C', '-J', 'ndjson', '--confidence',
    ]]
    # the preview shows the exact command before launching
    assert 'maigret alice --avatars --enrich --proxy ' + TOR_PROXY in out


def test_scope_timeout_folder_and_recursion():
    keys = [
        '1', 'alice',
        '4', '3', 'gaming,us', '5', 'dating', '0',  # tags + exclusion
        '3', '5', '12', '0',                        # timeout
        '7',                                        # recursion off
        '8', 'out dir',                             # folder
        '',
    ]
    launched, _ = drive(keys)
    assert launched == [[
        'alice', '--timeout', '12', '--tags', 'gaming,us',
        '--exclude-tags', 'dating', '--no-recursion', '-fo', 'out dir',
    ]]


def test_id_search_parse_stats_and_web():
    keys = ['4', '2', '76561197960287930', '', '',
            '5', 'https://example.com/u/alice', '', '',
            '7', '',
            '6', '8080', '']
    launched, _ = drive(keys)
    assert launched == [
        ['--id-type', 'steam_id', '76561197960287930'],
        ['--parse', 'https://example.com/u/alice'],
        ['--stats'],
        ['--web', '8080'],
    ]


def test_reset_clears_the_preset():
    launched, _ = drive(['2', 'alice', '9', ''])
    assert launched == [['alice']]


def test_bad_input_is_explained_not_fatal():
    launched, out = drive(['x', '1', '-rf', '1', 'alice', '42', ''])
    assert '"x" is not on the menu' in out
    assert 'Usernames cannot start with "-"' in out
    assert '"42" is not an option here' in out
    assert launched == [['alice']]


def test_missing_input_file_goes_back(tmp_path):
    names = tmp_path / 'ids.txt'
    names.write_text('alice\n')
    launched, out = drive(['3', str(tmp_path / 'nope.txt'), '3', str(names), ''])
    assert 'No such file' in out
    assert launched == [['--input-file', str(names)]]


@pytest.mark.parametrize('color', [False, True])
def test_every_line_fits_the_panel(color, monkeypatch):
    monkeypatch.setenv('COLORTERM', 'truecolor')
    keys = ['2', 'a_very_long_username ' * 6,
            '3', '2', 'socks5://user:password@proxy.example.com:1080', '0',
            '4', '4', 'GitHub,Twitter,Reddit,Instagram,Facebook', '0',
            '5', '1', '2', '6', '7', '8', '9', '0',
            '6', '1', '2', '3', '4', '0',
            '8', 'C:\\some\\really\\long\\folder\\name\\for\\reports',
            '0', '9']
    _, out = drive(keys, color=color)
    for line in out.splitlines():
        plain = interactive._ANSI.sub('', line).lstrip()
        if plain.startswith(('LAUNCHING', '$', '›', '>')):
            continue  # free-running command text, not inside a panel
        assert visible_len(line) <= WIDTH + 2, line


def test_ascii_fallback_on_a_legacy_code_page():
    launched, out = drive(['1', 'alice', ''], encoding='cp1252')
    assert launched == [['alice']]
    assert '█' not in out and '╭' not in out
    assert '|_|  |_/_/' in out  # ASCII banner


def test_options_to_args_cover_every_setting():
    opts = ScanOptions(
        avatars=True, enrich=True, proxy='http://p:1', cloudflare_bypass=True,
        timeout=5, connections=50, retries=0, scope='sites', sites=['GitHub', 'Reddit'],
        reports={'pdf', 'graph', 'neo4j', 'xmind', 'txt'}, print_errors=True,
        print_not_found=True, verbose=True,
    )
    assert opts.to_args() == [
        '--avatars', '--enrich', '--proxy', 'http://p:1', '--cloudflare-bypass',
        '--timeout', '5', '-n', '50', '--retries', '0', '--site', 'GitHub',
        '--site', 'Reddit', '-P', '-T', '-X', '-G', '--neo4j', '--print-errors',
        '--print-not-found', '-v',
    ]
    assert ScanOptions(scope='all').to_args() == ['-a']
    assert dossier_preset().avatars and 'html' in dossier_preset().reports


def test_generated_arguments_are_accepted_by_the_real_parser():
    from maigret.maigret import setup_arguments_parser
    from maigret.settings import Settings

    settings = Settings()
    settings.load()
    parser = setup_arguments_parser(settings)
    opts = dossier_preset()
    opts.proxy, opts.timeout, opts.scope, opts.tags = TOR_PROXY, 9, 'tags', 'coding'
    args = parser.parse_args(['alice', *opts.to_args()])
    assert args.avatars and args.enrich and args.proxy == TOR_PROXY
    assert args.timeout == 9 and args.html and args.md and args.json == 'ndjson'


def test_run_maigret_reports_exit_code_and_restores_argv(monkeypatch):
    async def fake_main():
        assert sys.argv == ['maigret', '--stats']
        sys.exit(3)

    monkeypatch.setattr('maigret.maigret.main', fake_main)
    before = list(sys.argv)
    assert interactive.run_maigret(['--stats']) == 3
    assert sys.argv == before


def test_interactive_flag_detection():
    assert wants_interactive(['-i']) and wants_interactive(['--interactive'])
    assert not wants_interactive([]) and not wants_interactive(['-i', 'alice'])
