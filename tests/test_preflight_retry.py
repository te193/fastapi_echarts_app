import json
from datetime import datetime

import pytest

from etl import daily_update_runner as runner


@pytest.mark.parametrize('codes', [(0,), (1, 0), (1, 2, 0), (1, 2, 7)])
def test_preflight_retries_after_early_waiting_notice_and_final_result(tmp_path, codes):
    calls, waits, notices = [], [], []

    def execute(command, stdout, stderr, emit):
        module = command[2]
        calls.append(module)
        if module == 'etl.dashboard_source_preflight':
            attempt = calls.count(module)
            assert len(notices) <= 1
            stdout.write_text(f'attempt {attempt}\n', encoding='utf-8')
            stderr.write_text(f'code {codes[attempt-1]}\n', encoding='utf-8')
            return codes[attempt-1]
        assert len(waits) == len(codes)-1
        return 0

    def sleep(seconds):
        assert len(notices) == 1
        assert set(calls) == {'etl.dashboard_source_preflight'}
        waits.append(seconds)

    result = runner.run_daily_update(
        project_root=tmp_path, steps=runner.DEFAULT_STEPS[:2], step_executor=execute,
        notifier=notices.append, sleep=sleep, emit=lambda _: None,
        now=lambda: datetime(2026, 11, 5, 8, 30),
    )
    assert waits == [900] * (len(codes)-1)
    assert result.exit_code == codes[-1]
    assert result.step_results[0].attempts == len(codes)
    if codes[-1]:
        assert calls == ['etl.dashboard_source_preflight']*3
        assert [(n.status, n.stage) for n in notices] == [('waiting', 'source_preflight'), ('failed', 'source_preflight')]
    else:
        assert calls[-1] == 'etl.dashboard_daily_update'
        expected = [('waiting', 'source_preflight'), ('success', 'all')] if len(codes) > 1 else [('success', 'all')]
        assert [(n.status, n.stage) for n in notices] == expected
    for attempt in range(1, len(codes)+1):
        archived = tmp_path / 'logs' / f'etl_source_preflight_run_20261105_083000.attempt{attempt}.log'
        assert archived.read_text(encoding='utf-8') == f'attempt {attempt}\n'
    summary = json.loads((tmp_path / 'logs' / 'etl_run_summary_20261105_083000.json').read_text(encoding='utf-8'))
    assert summary['steps'][0]['attempts'] == len(codes)


def test_non_preflight_failure_does_not_retry(tmp_path):
    calls, waits, notices = [], [], []
    def execute(command, *_):
        calls.append(command[2])
        return 9
    result = runner.run_daily_update(
        project_root=tmp_path, steps=runner.DEFAULT_STEPS[1:2], step_executor=execute,
        notifier=notices.append, sleep=waits.append, emit=lambda _: None,
    )
    assert result.exit_code == 9
    assert len(calls) == len(notices) == 1
    assert waits == []


def test_dry_run_does_not_wait_or_send(tmp_path):
    waits, notices = [], []
    result = runner.run_daily_update(
        project_root=tmp_path, steps=runner.DEFAULT_STEPS[:1], dry_run=True,
        step_executor=lambda *_: 1, sleep=waits.append, notifier=notices.append,
        emit=lambda _: None,
    )
    assert result.exit_code == 1
    assert waits == notices == []
