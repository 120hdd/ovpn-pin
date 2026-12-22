#!/usr/bin/env python3
"""Reading the Windows proxy when WinINET refuses for a moment.

It answered error 87 a dozen times in a few seconds on 2026-12-21, and each
refusal ended a Connect from inside its first disconnect. WinINET is faked
here; the registry and the stash are the real code, pointed at fakes.
"""

import os
import tempfile

import winproxy


class FakeDll:
    """InternetQueryOptionW that refuses the first `refusals` reads."""

    def __init__(self, refusals):
        self.refusals = refusals
        self.calls = 0

    def InternetQueryOptionW(self, *a):
        self.calls += 1
        return self.calls > self.refusals


def with_dll(dll, fn):
    was, pause = winproxy._dll, winproxy.READ_PAUSE
    winproxy._dll, winproxy.READ_PAUSE = (lambda: dll), 0
    try:
        return fn()
    finally:
        winproxy._dll, winproxy.READ_PAUSE = was, pause


def test_a_passing_refusal_is_asked_again():
    dll = FakeDll(refusals=winproxy.READ_TRIES - 1)
    out = with_dll(dll, winproxy.read_current)
    assert dll.calls == winproxy.READ_TRIES, dll.calls
    assert set(out) == set(winproxy.NAMES.values()), out


def test_one_that_stays_is_still_an_error():
    dll = FakeDll(refusals=99)
    try:
        with_dll(dll, winproxy.read_current)
    except OSError as e:
        assert 'could not read the proxy settings' in str(e), e
    else:
        raise AssertionError('a read that never works said nothing')
    assert dll.calls == winproxy.READ_TRIES, dll.calls


def test_engaged_for_falls_back_to_the_registry_then_the_stash():
    with tempfile.TemporaryDirectory() as d:
        sp = winproxy.SystemProxy(os.path.join(d, 'proxy-saved.json'))
        was = winproxy.read_legacy
        try:
            winproxy.read_legacy = lambda: {'ProxyEnable': 1,
                                            'ProxyServer': '127.0.0.1:8877'}
            assert with_dll(FakeDll(99), lambda: sp.engaged_for(8877))
            assert not with_dll(FakeDll(99), lambda: sp.engaged_for(9000))
            winproxy.read_legacy = lambda: {'ProxyEnable': 0,
                                            'ProxyServer': '127.0.0.1:8877'}
            assert not with_dll(FakeDll(99), lambda: sp.engaged_for(8877))

            def no_registry():
                raise OSError('no registry either')
            winproxy.read_legacy = no_registry
            assert not with_dll(FakeDll(99), lambda: sp.engaged_for(8877)), \
                'nothing stashed: nothing of ours to take back'
            sp._stash({'wininet': {}, 'legacy': {}})
            assert with_dll(FakeDll(99), lambda: sp.engaged_for(8877)), \
                'a stash: this app changed the machine'
        finally:
            winproxy.read_legacy = was


def test_the_real_wininet_answers():
    out = winproxy.read_current()
    assert 'flags' in out and 'server' in out, out


if __name__ == '__main__':
    for t in (test_a_passing_refusal_is_asked_again,
              test_one_that_stays_is_still_an_error,
              test_engaged_for_falls_back_to_the_registry_then_the_stash,
              test_the_real_wininet_answers):
        t()
        print(f'ok {t.__name__}')
    print('all passed')
