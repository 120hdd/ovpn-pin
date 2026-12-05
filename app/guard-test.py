"""guard.py without touching the machine: what it would write, and the tables.

    python app/guard-test.py
"""

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import guard  # noqa: E402
import tun    # noqa: E402


def test_tables():
    fr = guard.country_place('fr')
    assert fr['zone'] == 'Europe/Paris' and 48 < fr['lat'] < 49, fr
    assert guard.country_place('uk')['zone'] == 'Europe/London'
    assert guard.country_place('au')['zone'] == 'Australia/Sydney'
    assert guard.country_place('zz') is None
    assert guard.windows_zone('Europe/Paris') == 'Romance Standard Time'
    assert guard.windows_zone('America/New_York') == 'Eastern Standard Time'
    # The new names a geolocation service answers with, not only CLDR's.
    assert guard.windows_zone('Asia/Kolkata') == 'India Standard Time'
    assert guard.windows_zone('Europe/Kyiv'), 'Kyiv'


def test_chromium_pref():
    with tempfile.TemporaryDirectory() as d:
        base = os.path.join(d, 'Google', 'Chrome', 'User Data')
        for prof in ('Default', 'Profile 2', 'System Profile'):
            os.makedirs(os.path.join(base, prof))
            with open(os.path.join(base, prof, 'Preferences'), 'w') as f:
                json.dump({'webrtc': {'multiple_routes_enabled': True}, 'x': 1}, f)
        found = guard.chromium_profiles('chrome.exe', {'LOCALAPPDATA': d})
        assert sorted(os.path.basename(os.path.dirname(p)) for p in found) == ['Default', 'Profile 2']
        p = found[0]
        assert guard.set_chromium_pref(p, True)
        got = json.load(open(p))
        assert got['webrtc'] == {'multiple_routes_enabled': True,
                                 'ip_handling_policy': 'disable_non_proxied_udp'} and got['x'] == 1
        assert not guard.set_chromium_pref(p, True)            # already so
        assert guard.set_chromium_pref(p, False)
        assert 'ip_handling_policy' not in json.load(open(p))['webrtc']
        # A value the person chose is not ours to take out.
        json.dump({'webrtc': {'ip_handling_policy': 'default'}}, open(p, 'w'))
        assert not guard.set_chromium_pref(p, False)


def test_firefox_block():
    with tempfile.TemporaryDirectory() as d:
        prof = os.path.join(d, 'abc.default')
        os.makedirs(prof)
        open(os.path.join(prof, 'prefs.js'), 'w').close()
        mine = 'user_pref("browser.startup.page", 3);\n'
        with open(os.path.join(prof, 'user.js'), 'w', encoding='utf-8') as f:
            f.write(mine)
        was, guard.FIREFOX_PROFILES = guard.FIREFOX_PROFILES, d
        try:
            assert guard.set_firefox('webrtc', guard.WEBRTC_PREFS, True) == 1
            assert guard.set_firefox('webrtc', guard.WEBRTC_PREFS, True) == 1
            text = open(os.path.join(prof, 'user.js'), encoding='utf-8').read()
            assert text.count('// Relay webrtc: begin') == 1, 'twice on is once'
            assert text.startswith(mine), 'the person\'s own lines stay first'
            assert 'proxy_only_if_behind_proxy", true' in text
            guard.set_firefox('webrtc', guard.WEBRTC_PREFS, False)
            assert open(os.path.join(prof, 'user.js'), encoding='utf-8').read() == mine
        finally:
            guard.FIREFOX_PROFILES = was


def test_open_browsers():
    listing = ('"chrome.exe","9","Console","1","90 K"\n'
               '"Relay.exe","2","Console","1","9 K"\n'
               '"firefox.exe","4","Console","1","1 K"\n')
    assert guard.open_browsers(listing) == ['Chrome', 'Firefox']
    assert guard.open_browsers('') == []


def test_tunnel_rule():
    rules = {'mode': 'bypass', 'names': ['digikala.com'], 'nets': ['5.0.0.0/8'],
             'apps': ['Brave.exe'], 'guardUdp': list(guard.BROWSERS)}
    route = tun.build_config(8877, split_rules=rules)['route']['rules']
    guarded = [r for r in route if r.get('network') == 'udp' and r.get('process_name')]
    assert len(guarded) == 1, route
    assert 'chrome.exe' in guarded[0]['process_name']
    assert 'brave.exe' not in guarded[0]['process_name'], 'a browser sent around on purpose'
    # Before the rule that sends the Iranian ranges straight out.
    straight = next(i for i, r in enumerate(route) if r.get('ip_cidr'))
    assert route.index(guarded[0]) < straight
    no_guard = tun.build_config(8877, split_rules=dict(rules, guardUdp=[]))['route']['rules']
    assert not [r for r in no_guard if r.get('network') == 'udp' and r.get('process_name')]


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            fn()
            print('ok', name)
