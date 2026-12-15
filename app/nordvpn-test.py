"""What can be checked about NordVPN without signing in to it.

    python app/nordvpn-test.py

The sign-in is not in here: it is a person typing into Nord's own page, and
the proxy sign-ins behind it lock the account after a dozen or so in a few
minutes (nordvpn.SIGNIN_BURST). What is checked is everything around it,
against a stubbed API:

  The exchange token is found in every shape the sign-in can end on, and
  never in the error page's link.

  The fleet: Dedicated IP servers are left out - they refuse every ordinary
  account, and each refusal counts against it - and each city keeps its
  least loaded few.

  The filename and the config are the interface to the rest of the app, so
  they are read back the way the engine reads them: provider, country, city,
  address, the certificate's name, and port 89 on every dial.
"""

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import engine                                                # noqa: E402
import accounts                                              # noqa: E402
import nordvpn as nv                                         # noqa: E402
import paths                                                 # noqa: E402

PASS, FAIL = [], []


def check(name, ok, detail=''):
    (PASS if ok else FAIL).append(name)
    print(f"  [{' ok ' if ok else 'FAIL'}] {name}" + (f'  ({detail})' if detail and not ok else ''))


def server(host, ip, cc, city, load, groups=('legacy_standard',)):
    return {'hostname': host, 'station': ip, 'load': load, 'status': 'online',
            'groups': [{'identifier': g} for g in groups],
            'locations': [{'country': {'code': cc, 'name': cc.upper(),
                                       'city': {'name': city}}}]}


FLEET = [
    server('de1665.nordvpn.com', '187.13.7.17', 'DE', 'Berlin', 10),
    server('de1666.nordvpn.com', '187.13.7.18', 'DE', 'Berlin', 2),
    server('de1667.nordvpn.com', '187.13.7.19', 'DE', 'Berlin', 50),
    server('de1668.nordvpn.com', '187.13.7.20', 'DE', 'Berlin', 5),
    server('de900.nordvpn.com', '187.13.8.1', 'DE', 'Frankfurt', 7),
    # Dedicated IP: refuses ordinary accounts, so never written.
    server('fr951.nordvpn.com', '1.2.3.4', 'FR', 'Paris', 0,
           groups=('legacy_dedicated_ip',)),
    server('uk2336.nordvpn.com', '194.35.232.24', 'GB', 'London', 17),
    # Not a name this app can file, and an address that is not one.
    server('weird.example.com', '5.6.7.8', 'US', 'Nowhere', 1),
    server('us1.nordvpn.com', 'not-an-ip', 'US', 'Dallas', 1),
]


def main():
    print('exchange token')
    token = 'ZTgwMTQxOWZmMjVmNjYyZDM1YmY1NmU2M2M3MDNjNzZhNmYxNDU4YzNlZWQ1NjE2NTMxMzhkZmZiOTQ0YWNlNw=='
    link = f'nordvpn://login?action=login&exchange_token={token.replace("=", "%3D")}&status=done'
    page = f'https://nordaccount.com/product/nordvpn/login/success?exchange_token={token.replace("=", "%3D")}&redirect_upon_open=1'
    check('from the Continue link, unquoted', nv.exchange_from(link) == token)
    check('from the success page address', nv.exchange_from(page) == token)
    check('on its own', nv.exchange_from(token) == token)
    check('not from the error link',
          nv.exchange_from('nordvpn://login?code=905304&status=error') is None)
    check('not from the login page',
          nv.exchange_from('https://nordaccount.com/login/identifier?challenge=abc') is None)
    check('not from nothing', nv.exchange_from('') is None)

    print('pkce')
    verifier, challenge = nv._pkce()
    import hashlib
    check('verifier is hex', all(c in '0123456789abcdef' for c in verifier) and len(verifier) == 48)
    check('challenge is the hex sha256 of the verifier text',
          challenge == hashlib.sha256(verifier.encode()).hexdigest())

    print('fleet')
    real = nv._call
    nv._call = lambda *a, **k: FLEET
    try:
        got = nv.servers(per_city=3)
    finally:
        nv._call = real
    hosts = [s['hostname'] for s in got]
    check('dedicated IP servers left out', 'fr951.nordvpn.com' not in hosts)
    check('names and addresses it cannot file left out',
          not any(h in hosts for h in ('weird.example.com', 'us1.nordvpn.com')))
    berlin = [s['hostname'] for s in got if s['city'] == 'Berlin']
    check('three per city, least loaded first',
          berlin == ['de1666.nordvpn.com', 'de1668.nordvpn.com', 'de1665.nordvpn.com'], berlin)
    codes = {(s['country'], s['city']): s['code'] for s in got}
    check('two cities in one country get two codes',
          codes[('de', 'Berlin')] != codes[('de', 'Frankfurt')], codes)
    check('the certificate name is the proxy one',
          all(s['proxyHost'].endswith('.proxy.nordvpn.com') for s in got))

    print('how many a city keeps')
    real = nv._call
    nv._call = lambda *a, **k: FLEET
    try:
        every = nv.servers(per_city=0)
        two = nv.servers(per_city=2)
    finally:
        nv._call = real
    check('0 keeps every server a city has',
          len([s for s in every if s['city'] == 'Berlin']) == 4)
    check('a number keeps that many',
          [s['hostname'] for s in two if s['city'] == 'Berlin']
          == ['de1666.nordvpn.com', 'de1668.nordvpn.com'])
    check('untouched, ten a city', nv.PER_CITY == 10)
    check('Settings takes any number, 0 for all, and mends the rest',
          [nv.clean_per_city(x) for x in (3, '10', 0, 7, 25, 9999, None, 'x', -1)]
          == [3, 10, 0, 7, 25, nv.MAX_PER_CITY, 10, 10, 10])

    print('configs, read back the way the engine reads them')
    with tempfile.TemporaryDirectory() as dest:
        real = nv._call
        nv._call = lambda *a, **k: FLEET
        real_meta = nv.META_PATH
        nv.META_PATH = os.path.join(dest, 'meta.json')
        try:
            first = nv.write_configs(dest=dest, per_city=3)
            # A timed copy of one exit, the way a sweep renames it, and an
            # exit Nord has since stopped listing.
            name = sorted(f for f in os.listdir(dest) if '.nv.uk2336.' in f)[0]
            os.rename(os.path.join(dest, name), os.path.join(dest, '01.8s-' + name))
            gone = 'de-ber.nv.de1.proxy.nordvpn.com_9.9.9.9.ovpn'
            open(os.path.join(dest, gone), 'w').write('remote 9.9.9.9 89\n')
            mine = 'de-fra.prod.surfshark.com_tcp_1.1.1.1.ovpn'
            open(os.path.join(dest, mine), 'w').write('remote 1.1.1.1 1443\n')
            second = nv.write_configs(dest=dest, per_city=3)
        finally:
            nv._call = real
            nv.META_PATH = real_meta
        files = sorted(os.listdir(dest))
        check('first run writes every exit', first['written'] == 5, first)
        check('second run writes nothing it already has', second['written'] == 0, second)
        check('a timed copy is kept, not written again',
              any(f.startswith('01.8s-') and '.nv.uk2336.' in f for f in files)
              and sum('.nv.uk2336.' in f for f in files) == 1, files)
        check('an exit no longer listed is taken away', gone not in files)
        check('another provider\'s config is left alone', mine in files)

        e = engine.Engine.__new__(engine.Engine)
        scanned = [s for s in e.scan([dest]) if s.provider == accounts.NORDVPN]
        check('the engine reads them all as NordVPN', len(scanned) == 5,
              [s.file for s in scanned])
        s = [x for x in scanned if '.nv.de1666.' in x.file][0]
        check('country and city from the name', (s.country, s.city) == ('de', 'ber'),
              (s.country, s.city))
        ip, host = engine.px.read_config(s.path)
        check('pinned address and certificate name',
              (ip, host) == ('187.13.7.18', 'de1666.proxy.nordvpn.com'), (ip, host))
        check('dialled on 89', paths.exit_port(host) == 89)
        check('Surfshark and Windscribe still on 443',
              paths.exit_port('de-fra.prod.surfshark.com') == 443
              and paths.exit_port('fr-030.totallyacdn.com') == 443)
        argv = paths.worker_argv(ip, host, 8877, nv.AUTH_FILE)
        check('the worker is told the port',
              argv[argv.index('--exit-port') + 1] == '89', argv)
        check('and not told one for 443',
              '--exit-port' not in paths.worker_argv('1.1.1.1', 'x.prod.surfshark.com', 8877, 'a'))
        e.auth_file = paths.AUTH_FILE
        check('opened with the NordVPN credential',
              e.auth_file_for(s) == nv.AUTH_FILE, e.auth_file_for(s))

    print('the sign-in pace')
    budget = engine.SignInBudget(limits={nv.AUTH_FILE: (nv.SIGNIN_BURST, nv.SIGNIN_EVERY)})
    started = time.monotonic()
    for _ in range(nv.SIGNIN_BURST):
        budget.take(nv.AUTH_FILE)
    check('the burst is not held up', time.monotonic() - started < 0.5)
    import threading
    stop = threading.Event()
    threading.Timer(0.8, stop.set).start()
    check('the next one waits its turn', budget.take(nv.AUTH_FILE, stop) is False)
    started = time.monotonic()
    for _ in range(20):
        budget.take('another-provider')
    check('other providers keep their own pace', time.monotonic() - started < 0.5)

    print()
    print('the sign-in window goes out through Relay')
    import json
    import types
    import nordwindow as nw
    check('no Relay, no proxy switch', nw.proxy_argument(None) == '')
    check('Relay\'s port becomes the browser\'s proxy',
          nw.proxy_argument(8899) == '--proxy-server=http://127.0.0.1:8899')
    argv = nw.command('https://nordaccount.com/x', 8899, 'out.json', 'prof')
    check('the window is told page, port, answer file, profile',
          argv[-4:] == ['https://nordaccount.com/x', '8899', 'out.json', 'prof']
          and nw.FLAG in argv)

    def drive(port, landing):
        """nordwindow.run against a stand-in for pywebview whose page sits on
        `landing`. Returns (the answer file's contents, the browser args the
        window would have been started with)."""
        key = 'WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'
        before = os.environ.pop(key, None)
        seen = {}

        class Hook:
            def __iadd__(self, fn):
                return self

        class Win:
            events = types.SimpleNamespace(closed=Hook())
            def get_current_url(self):
                return landing
            def destroy(self):
                pass

        def start(func, **kw):
            seen['args'] = os.environ.get(key, '')
            seen['private'] = kw.get('private_mode')
            seen['profile'] = kw.get('storage_path')
            func()

        fake = types.SimpleNamespace(
            create_window=lambda *a, **k: Win(), start=start)
        saved = sys.modules.get('webview')
        sys.modules['webview'] = fake
        folder = tempfile.mkdtemp()
        out = os.path.join(folder, 'answer.json')
        try:
            nw.run(['https://nordaccount.com/x', str(port or 0), out,
                    os.path.join(folder, 'profile')])
            with open(out, encoding='utf-8') as f:
                return json.load(f), seen
        finally:
            if saved is None:
                sys.modules.pop('webview', None)
            else:
                sys.modules['webview'] = saved
            os.environ.pop(key, None)
            if before is not None:
                os.environ[key] = before

    got, seen = drive(8899, 'https://nordaccount.com/login/success'
                            '?exchange_token=ABCDEF123')
    check('success page: the exchange token comes back', got == {'exchange': 'ABCDEF123'}, got)
    check('the browser is started with Relay as its proxy',
          '--proxy-server=http://127.0.0.1:8899' in seen['args'], seen)
    check('in a profile of its own, not kept',
          seen['private'] is True and bool(seen['profile']), seen)
    got, seen = drive(8899, 'https://nordaccount.com/login/error?code=1234')
    check('error page: said, with its code',
          '1234' in got.get('failed', '') and 'exchange' not in got, got)
    got, seen = drive(None, 'https://nordaccount.com/login/success'
                            '?exchange_token=ZZZ')
    check('Relay not connected: no proxy switch, still signs in',
          got == {'exchange': 'ZZZ'} and '--proxy-server' not in seen['args'], (got, seen))

    print()
    print(f'{len(PASS)} passed, {len(FAIL)} failed')
    print()
    print('The sign-in itself is not covered here - it is a person on Nord\'s page.')
    return 1 if FAIL else 0


if __name__ == '__main__':
    sys.exit(main())
