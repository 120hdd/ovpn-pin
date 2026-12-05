#!/usr/bin/env python3
"""The connect loop around the engine: what happens after a refusal.

The engine is stubbed; everything here is main.Api's own retry logic.
"""

import time

import main


def run(refresh_ok, limit=None, kept_plan=None, failed=None):
    api = main.Api()
    said = []

    def emit(kind, data=None):
        said.append((kind, data.get('phase') if isinstance(data, dict) else None))
        if kind == 'Failed' and failed is not None:
            failed.append(data)
    api._emit = emit
    calls = {'connect': 0, 'refresh': 0, 'logged': 0}

    def connect(where, progress, provider=None, only=None, city=None):
        calls['connect'] += 1
        if calls['connect'] == 1 or limit or kept_plan:
            api._engine.refused_by = {'windscribe': 6}
            raise RuntimeError('credentials-refused: 6 of 6 exits turned '
                               'this account away')
        return {'provider': 'windscribe', 'country': 'de'}

    def refresh():
        calls['refresh'] += 1
        return {'ok': refresh_ok, 'limit': limit or ''}

    api._engine.connect = connect
    api._engine.exit_info = None
    api._engine.disconnect = lambda quiet=False: None
    api.windscribeRefresh = refresh
    api._next_account = lambda e, tried: None
    api._mark_active = lambda *a: None
    # Nothing here may read the real roster or ask the real Windscribe.
    api._ws_plan = lambda account=None, ask=True: kept_plan
    api._ws_watch = lambda result: None
    api._log_account = lambda account, s: calls.__setitem__(
        'logged', calls['logged'] + 1)
    main.accounts.active = lambda provider: None
    api.connect('de')
    for _ in range(100):
        if not api._busy:
            break
        time.sleep(0.05)
    return calls, said


def test_windscribe_refreshed_once_then_connects():
    calls, said = run(True)
    assert calls == {'connect': 2, 'refresh': 1, 'logged': 0}, calls
    assert ('Progress', 'refreshing') in said, said
    assert ('Connected', None) in said, said


def test_refresh_that_fails_is_not_retried():
    calls, said = run(False)
    assert calls == {'connect': 1, 'refresh': 1, 'logged': 0}, calls
    assert ('Failed', None) in said, said


def test_used_up_month_says_so_and_is_not_raced_again():
    # The refresh asks the API what the account is allowed; out of data, the
    # connect stops there with that sentence rather than racing again.
    failed = []
    calls, said = run(True, limit='This Windscribe account has used up its '
                      'free data for the month', failed=failed)
    assert calls['connect'] == 1 and calls['refresh'] == 1, calls
    assert calls['logged'] == 1, calls
    assert failed and failed[0]['kind'] == 'windscribe-limit', failed
    assert 'free data' in failed[0]['detail'], failed


def test_kept_answer_used_when_the_api_cannot_be_asked():
    # The refresh fails (their API refuses this line), so what Windscribe
    # said last time is what explains the refusal - while still true.
    failed = []
    import datetime
    reset = (datetime.date.today() - datetime.timedelta(days=3)).isoformat()
    plan = {'premium': False, 'status': 2, 'used': 10 * 1024 ** 3,
            'max': 10 * 1024 ** 3, 'reset': reset, 'at': int(time.time())}
    calls, said = run(False, kept_plan=plan, failed=failed)
    assert failed and failed[0]['kind'] == 'windscribe-limit', failed
    assert '10 of 10 GB' in failed[0]['detail'], failed[0]['detail']


def test_kept_answer_past_its_reset_is_not_believed():
    failed = []
    plan = {'premium': False, 'status': 2, 'used': 1, 'max': 10,
            'reset': '2020-01-01', 'at': 0}
    run(False, kept_plan=plan, failed=failed)
    assert failed and failed[0]['kind'] == 'credentials-refused', failed


if __name__ == '__main__':
    test_windscribe_refreshed_once_then_connects()
    print('ok test_windscribe_refreshed_once_then_connects')
    test_refresh_that_fails_is_not_retried()
    print('ok test_refresh_that_fails_is_not_retried')
    test_used_up_month_says_so_and_is_not_raced_again()
    print('ok test_used_up_month_says_so_and_is_not_raced_again')
    test_kept_answer_used_when_the_api_cannot_be_asked()
    print('ok test_kept_answer_used_when_the_api_cannot_be_asked')
    test_kept_answer_past_its_reset_is_not_believed()
    print('ok test_kept_answer_past_its_reset_is_not_believed')
