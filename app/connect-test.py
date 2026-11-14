#!/usr/bin/env python3
"""The connect loop around the engine: what happens after a refusal.

The engine is stubbed; everything here is main.Api's own retry logic.
"""

import time

import main


def run(refresh_ok):
    api = main.Api()
    said = []
    api._emit = lambda kind, data=None: said.append(
        (kind, data.get('phase') if isinstance(data, dict) else None))
    calls = {'connect': 0, 'refresh': 0}

    def connect(where, progress, provider=None, only=None, city=None):
        calls['connect'] += 1
        if calls['connect'] == 1:
            api._engine.refused_by = {'windscribe': 6}
            raise RuntimeError('credentials-refused: 6 of 6 exits turned '
                               'this account away')
        return {'provider': 'windscribe', 'country': 'de'}

    def refresh():
        calls['refresh'] += 1
        return {'ok': refresh_ok}

    api._engine.connect = connect
    api._engine.exit_info = None
    api._engine.disconnect = lambda quiet=False: None
    api.windscribeRefresh = refresh
    api._next_account = lambda e, tried: None
    api._mark_active = lambda *a: None
    api.connect('de')
    for _ in range(100):
        if not api._busy:
            break
        time.sleep(0.05)
    return calls, said


def test_windscribe_refreshed_once_then_connects():
    calls, said = run(True)
    assert calls == {'connect': 2, 'refresh': 1}, calls
    assert ('Progress', 'refreshing') in said, said
    assert ('Connected', None) in said, said


def test_refresh_that_fails_is_not_retried():
    calls, said = run(False)
    assert calls == {'connect': 1, 'refresh': 1}, calls
    assert ('Failed', None) in said, said


if __name__ == '__main__':
    test_windscribe_refreshed_once_then_connects()
    print('ok test_windscribe_refreshed_once_then_connects')
    test_refresh_that_fails_is_not_retried()
    print('ok test_refresh_that_fails_is_not_retried')
