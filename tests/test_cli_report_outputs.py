"""Per-target report files and console output of the CLI, offline."""

import asyncio
import io
import os
import sys
from unittest.mock import Mock

from .test_typed_targets import cli, module  # noqa: F401,F811  (fixture)


async def test_same_value_of_different_id_types_keeps_both_reports(cli, tmp_path):
    run, _, _ = cli
    await run(['--csv'], 'username:12345\nvk_id:12345\n')
    names = sorted(p.name for p in tmp_path.glob('report_*.csv'))
    # The first keeps the ordinary name; the second used to overwrite it.
    assert names == ['report_12345.csv', 'report_12345_vk_id.csv']


async def test_interrupted_target_still_gets_its_per_target_report(
    cli, monkeypatch
):
    run, search, _ = cli
    search.side_effect = asyncio.CancelledError()
    saved = Mock()
    monkeypatch.setattr(module, 'save_json_report', saved)

    await run(['-J', 'ndjson', 'alice'])

    # -J ndjson is the file scripts read; Ctrl+C used to skip it entirely.
    assert len(saved.call_args_list) == 1
    filename, username = saved.call_args.args[:2]
    assert os.path.basename(filename) == 'report_alice_ndjson.json'
    assert username == 'alice'


async def test_text_report_survives_a_cp1252_stdout(cli, monkeypatch):
    """A redirected stdout on Windows is cp1252, which cannot hold most
    scripts: the short report used to crash the run after the scan."""
    run, _, _ = cli
    monkeypatch.setattr(
        module, 'get_plaintext_report', Mock(return_value='Найдено: Алиса')
    )
    stdout = io.TextIOWrapper(io.BytesIO(), encoding='cp1252', errors='strict')
    monkeypatch.setattr(sys, 'stdout', stdout)

    await run(['alice'])

    stdout.flush()
    assert 'Short text report' in stdout.buffer.getvalue().decode('cp1252')
