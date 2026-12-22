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


#------------------------------------------------- an exit that goes quiet

STALLED = {'quiet': 45.0, 'misses': 20, 'targets': 8}


def exit_watch(verify_ok=False, found='de-fra.prod.surfshark.com_tcp_1.2.3.2.ovpn',
               health=STALLED, after_check=None):
    """main.Api with the engine stubbed as a connection that is up, and
    whose worker says `health` of its exit. Returns the Api and a record of
    what was asked of the engine and told to the page."""
    api = main.Api()
    said, asked = [], {'verify': 0, 'replacement': [], 'connect': []}

    def emit(kind, data=None):
        said.append(kind)
    api._emit = emit
    eng = api._engine
    eng.expected_up = True
    eng.exit_info = {'country': 'de', 'file': 'de-fra.prod.surfshark.com_tcp_1.2.3.1.ovpn',
                     'host': 'de-1.example'}
    readings = [health, after_check if after_check is not None else health]
    eng.exit_health = lambda: readings.pop(0) if len(readings) > 1 else readings[0]
    eng.status = lambda: {'state': 'on'}

    def verify(timeout=15):
        asked['verify'] += 1
        if not verify_ok:
            raise OSError('timed out')
        return {'ip': '1.2.3.2'}
    eng.verify = verify

    def replacement(skip, progress=None):
        asked['replacement'].append(set(skip))
        return found
    eng.replacement = replacement

    def connect(where, progress, provider=None, only=None, city=None):
        asked['connect'].append(only)
        eng.exit_info = {'country': 'de', 'file': only}
        return {'provider': 'surfshark', 'country': 'de'}
    eng.connect = connect
    eng.disconnect = lambda quiet=False, hold=False: None
    api._next_account = lambda e, tried: None
    api._mark_active = lambda *a: None
    api._ws_watch = lambda result: None
    api._confirm = lambda: None
    main.accounts.active = lambda provider: None
    return api, said, asked


def wait_idle(api):
    for _ in range(100):
        if not api._busy:
            return
        time.sleep(0.05)


def test_the_stall_rule_needs_all_three():
    # A quiet line, a few dead sites, one program retrying one dead address:
    # each ordinary alone, and none of them an exit that has gone.
    assert main.exit_stalled(STALLED)
    assert not main.exit_stalled(None)
    assert not main.exit_stalled(dict(STALLED, quiet=10.0))      # just answered
    assert not main.exit_stalled(dict(STALLED, misses=2))         # a couple of sites
    assert not main.exit_stalled(dict(STALLED, targets=1))        # one place, retried


def test_a_healthy_exit_is_left_alone():
    api, said, asked = exit_watch(health={'quiet': 400.0, 'misses': 0, 'targets': 0})
    assert api._check_exit() == 'fine'
    assert asked == {'verify': 0, 'replacement': [], 'connect': []}, asked


def test_an_exit_that_answers_the_check_is_kept():
    # The worker's count says quiet; the check through it gets an answer.
    api, said, asked = exit_watch(verify_ok=True)
    assert api._check_exit() == 'answered'
    assert asked['replacement'] == [] and asked['connect'] == [], asked


def test_a_check_that_fails_after_the_exit_answered_is_kept():
    # The check itself failed (a reset partway), but the exit answered it:
    # the worker's word afterwards is that it is not silent.
    api, said, asked = exit_watch(after_check={'quiet': 1.0, 'misses': 0, 'targets': 0})
    assert api._check_exit() == 'answered'
    assert asked['replacement'] == [], asked


def test_a_quiet_exit_is_switched_and_the_page_told_why():
    api, said, asked = exit_watch()
    quiet = api._engine.exit_info['file']
    assert api._check_exit() == 'switched'
    wait_idle(api)
    assert asked['replacement'] == [{quiet}], asked
    assert asked['connect'] == ['de-fra.prod.surfshark.com_tcp_1.2.3.2.ovpn'], asked
    assert 'Connected' in said and 'ExitSwitched' in said, said
    assert said.index('ExitSwitched') > said.index('Connected'), said
    assert api._switch_note is None


def test_nothing_else_answering_changes_nothing_and_backs_off():
    # The line itself may be down: the connection in place is the one that
    # comes back by itself when it does, so it is not torn down.
    api, said, asked = exit_watch(found=None)
    assert api._check_exit() == 'stayed'
    assert asked['connect'] == [], asked
    assert said[-2:] == ['Connected', 'ExitStalled'], said
    # And not raced again on the next look, three seconds later.
    assert api._check_exit() == 'idle'
    assert len(asked['replacement']) == 1, asked


def test_a_relay_connection_is_not_watched():
    api, said, asked = exit_watch()
    api._engine.exit_info = dict(api._engine.exit_info, tunnel=True)
    assert api._check_exit() == 'idle'
    assert asked['verify'] == 0, asked


def test_relays_own_port_is_never_the_way_to_connect():
    # Settings may name Relay's own port for lookups and sign-ins. Connecting
    # through it is a loop: every Connect said "nothing is listening on
    # 127.0.0.1:8877" (2026-12-21).
    api = main.Api()
    api._engine.port = 8877
    api._multi.slots = lambda: [{'port': 10808, 'file': 'jp-tok.ovpn'}]
    api._settings = {'pinRoute': 'proxy', 'proxyUse': 'all', 'pinPort': 8877}
    assert api._upstream_via() is None, 'the main port'
    api._settings['pinPort'] = 10808
    assert api._upstream_via() is None, "a second exit's port, up or not"
    api._settings['pinPort'] = 10809
    assert api._upstream_via() == ('127.0.0.1', 10809), 'a proxy of their own'
    api._settings['proxyUse'] = 'lookups'
    assert api._upstream_via() is None, 'lookups only'
    # System pointed at us, with nothing of theirs stashed: direct, not a loop.
    api._settings = {'pinRoute': 'system', 'proxyUse': 'all'}
    was, main.pin.system_proxy = main.pin.system_proxy, lambda: ('127.0.0.1', 10808)
    stash = api._sysproxy.stashed
    api._sysproxy.stashed = lambda: None
    try:
        assert api._upstream_via() is None, 'System set to a second exit'
    finally:
        main.pin.system_proxy = was
        api._sysproxy.stashed = stash


if __name__ == '__main__':
    test_relays_own_port_is_never_the_way_to_connect()
    print('ok test_relays_own_port_is_never_the_way_to_connect')
    for t in (test_the_stall_rule_needs_all_three,
              test_a_healthy_exit_is_left_alone,
              test_an_exit_that_answers_the_check_is_kept,
              test_a_check_that_fails_after_the_exit_answered_is_kept,
              test_a_quiet_exit_is_switched_and_the_page_told_why,
              test_nothing_else_answering_changes_nothing_and_backs_off,
              test_a_relay_connection_is_not_watched):
        t()
        print(f'ok {t.__name__}')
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
