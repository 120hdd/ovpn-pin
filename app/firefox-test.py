"""What can be checked about Firefox VPN without a Mozilla account.

    python app/firefox-test.py

The sign-in is a person on Mozilla's page, and the pass is Mozilla's to give;
what is checked is everything around them against a stubbed network:

  HAWK, the way Firefox Accounts wants a session token used - the key
  derivation against the published test vector, the header's shape.

  The pass: kept in the file the worker reads, renewed before it ends and not
  before, and bought again with a fresh sign-in when Mozilla says 401.

  The fleet: only what a free account can use is written, already pinned, and
  read back the way the engine reads it - provider, country, port, name.

  The worker: `Bearer` instead of `Basic`, the file read again when it
  changes, the name sent and the Fastly root trusted for these hosts only.
"""

import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import accounts                                              # noqa: E402
import engine                                                # noqa: E402
import firefox as fx                                         # noqa: E402
import firefoxwindow                                         # noqa: E402
import nordwindow                                            # noqa: E402
import paths                                                 # noqa: E402

px = engine.px
PASS, FAIL = [], []


def check(name, ok, detail=''):
    (PASS if ok else FAIL).append(name)
    print(f"  [{' ok ' if ok else 'FAIL'}] {name}" + (f'  ({detail})' if detail and not ok else ''))


def jwt(exp, iat=None):
    body = base64.urlsafe_b64encode(json.dumps(
        {'exp': exp, 'iat': iat or exp - 600}).encode()).decode().rstrip('=')
    return f'h.{body}.s'


RECORDS = [
    {'code': 'DE', 'name': 'Germany', 'locked': False, 'cities': [{
        'code': 'MUC', 'name': 'Munich', 'servers': [
            {'hostname': 'muc139.m1.fastly-masque.net', 'port': 2499}]}]},
    {'code': 'US', 'name': 'United States', 'locked': False, 'cities': [{
        'code': 'US', 'name': 'United States', 'servers': [
            {'hostname': 'us.m1.fastly-masque.net', 'port': 2499}]}]},
    {'code': 'GB', 'name': 'United Kingdom', 'locked': True, 'cities': [{
        'code': 'EGLC', 'name': 'London', 'servers': [
            {'hostname': 'eglc860.m1.fastly-masque.net', 'port': 2499}]}]},
    {'code': 'MY', 'name': 'Malaysia', 'locked': False, 'cities': [{
        'code': 'KUL', 'name': 'Malaysia', 'servers': [
            {'hostname': 'kul98.m1.fastly-masque.net', 'port': 2499,
             'quarantined': True}]}]},
    {'code': 'REC', 'name': 'Test pool', 'locked': False, 'cities': [{
        'code': 'REC', 'name': 'Test', 'servers': [
            {'hostname': 'p.m1.fastly-masque.net', 'port': 2499}]}]},
    {'code': 'DE', 'name': 'Germany', 'locked': False, 'cities': [{
        'code': 'MUC', 'name': 'Munich', 'servers': [
            {'hostname': 'muc139.m1.fastly-masque.net', 'port': 2499}]}]},
]


def main():
    print('HAWK')
    # RFC 5869, test case 1 - the one every HKDF has to get right.
    okm = fx._hkdf(bytes.fromhex('0b' * 22), bytes.fromhex('f0f1f2f3f4f5f6f7f8f9'),
                   42, salt=bytes.fromhex('000102030405060708090a0b0c'))
    check('HKDF matches RFC 5869 test case 1',
          okm.hex() == '3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56'
                       'ecc4c5bf34007208d5b887185865', okm.hex())
    session = 'ab' * 32
    header = fx.hawk_header(session, 'POST', '/v1/oauth/token', '{"a":1}',
                            now=1700000000, nonce='n0nc3')
    parts = dict(p.split('=', 1) for p in header[5:].split(', '))
    parts = {k: v.strip('"') for k, v in parts.items()}
    material = fx._hkdf(bytes.fromhex(session),
                        b'identity.mozilla.com/picl/v1/sessionToken', 96)
    payload = base64.b64encode(hashlib.sha256(
        b'hawk.1.payload\napplication/json\n{"a":1}\n').digest()).decode()
    base = ('hawk.1.header\n1700000000\nn0nc3\nPOST\n/v1/oauth/token\n'
            f'api.accounts.firefox.com\n443\n{payload}\n\n')
    mac = base64.b64encode(hmac.new(material[32:64], base.encode(),
                                    hashlib.sha256).digest()).decode()
    check('header: id is the stretched token, never the token',
          parts['id'] == material[:32].hex() and session not in header, header)
    check('header: body hash and mac are what the server will recompute',
          parts['hash'] == payload and parts['mac'] == mac, parts)

    print('the session token the page leaves behind')
    tok = 'cd' * 32
    got = fx.session_from_storage(json.dumps(
        {'u1': {'email': 'a@b.c', 'sessionToken': tok, 'uid': 'u1',
                'verified': True}}))
    check('found by name, with who it is for',
          got == {'session': tok, 'email': 'a@b.c', 'uid': 'u1',
                  'verified': True}, got)
    got = fx.session_from_storage(json.dumps(
        {'u1': {'email': 'a@b.c', 'sessionToken': tok, 'verified': False}}))
    check('an account not yet confirmed says so', got and got['verified'] is False, got)
    check('found in a shape that has moved',
          (fx.session_from_storage('{"x":[{"sessionToken": "%s"}]}' % tok) or {})
          .get('session') == tok)
    check('nothing in there: None',
          fx.session_from_storage('{"u1":{"email":"a@b.c"}}') is None
          and fx.session_from_storage(None) is None
          and fx.session_from_storage('not json') is None)
    check('a token of the wrong shape is not one',
          fx.session_from_storage(json.dumps({'u': {'sessionToken': 'zz'}})) is None)

    print('the pass')
    now = 1_800_000_000
    check('claims are read without being believed',
          fx.claims_of(jwt(now))['exp'] == now and fx.claims_of('garbage') == {})
    check('expiry: the claim, when the clocks agree',
          fx.expires_at({'exp': now + 600, 'iat': now}, received=now + 1) == now + 600)
    check('expiry: its length from arrival, when this clock is far off',
          fx.expires_at({'exp': now + 600, 'iat': now}, received=now + 7200)
          == now + 7200 + 600)
    check('expiry: a pass that ends before it begins is no pass',
          fx.expires_at({'exp': now, 'iat': now + 5}, received=now) == 0.0
          and fx.expires_at({}, received=now) == 0.0)
    q = fx.quota_of({'X-Quota-Limit': '53687091200', 'x-quota-remaining': '5',
                     'X-Quota-Unlimited': 'true', 'x-quota-reset': '2027-01-01'})
    check('quota from the headers of a pass',
          q == {'unlimited': True, 'limit': 53687091200, 'remaining': 5,
                'reset': '2027-01-01'}, q)
    check('quota: a header that is not a number is no quota',
          fx.quota_of({'x-quota-limit': 'lots'}) == {})

    with tempfile.TemporaryDirectory() as tmp:
        fx.AUTH_FILE = os.path.join(tmp, '.firefox-auth')
        fx.ACCOUNT_FILE = os.path.join(tmp, '.firefox-account')
        fx.STATE_PATH = os.path.join(tmp, 'state.json')
        fx.META_PATH = os.path.join(tmp, 'meta.json')
        fx.windscribe._lock_down = lambda path: True       # no icacls in a test
        calls = {'refresh': 0, 'pass': 0, 'fail401': 0}

        def refresh(token):
            calls['refresh'] += 1
            return {'access': f'access{calls["refresh"]}', 'refresh': token,
                    'access_exp': time.time() + 86400}

        def fetch(access):
            calls['pass'] += 1
            if calls['fail401']:
                calls['fail401'] -= 1
                raise fx.ApiError('nope', 401)
            return (f'pass{calls["pass"]}', time.time() + 600,
                    {'limit': 50, 'remaining': 49})

        real = (fx.refresh_access, fx.fetch_pass)
        fx.refresh_access, fx.fetch_pass = refresh, fetch
        try:
            try:
                fx.ensure_pass()
                check('no sign-in: says so', False)
            except RuntimeError as e:
                check('no sign-in: says so, in the word the page knows',
                      str(e) == 'no-firefox-credentials', e)
            st = fx.activate('refresh-token-1')
            with open(fx.AUTH_FILE, encoding='utf-8') as f:
                lines = f.read().split('\n')
            check('activate: the file is `bearer` then the pass, as every provider',
                  lines[:2] == ['bearer', 'pass1'], lines)
            check('activate: quota kept for showing', st['quota'] == {'limit': 50, 'remaining': 49}, st)
            fx.ensure_pass()
            check('a pass with time left is not bought again', calls['pass'] == 1, calls)
            fx.ensure_pass(margin=700)
            check('one about to end is', calls['pass'] == 2, calls)
            before = calls['refresh']
            fx.ensure_pass()
            check('the access token is reused while it lasts',
                  calls['refresh'] == before, calls)
            calls['fail401'] = 1
            fx.ensure_pass(force=True)
            check('401: a new access token, then the pass again',
                  calls['refresh'] == before + 1 and calls['pass'] == 4, calls)
            check('the refresh token survives all of it',
                  fx.load_account()['refresh'] == 'refresh-token-1')
            gone = fx.forget()
            check('forget takes the pass, the account and the state',
                  len(gone) == 3 and not fx.have_credentials(), gone)
        finally:
            fx.refresh_access, fx.fetch_pass = real

        print('the fleet')
        rows = fx._json(json.dumps({'data': RECORDS}).encode())
        real_request = fx._request
        fx._request = lambda *a, **k: (200, {}, json.dumps({'data': RECORDS}).encode())
        try:
            fleet = fx.servers()
            hosts = [s['host'] for s in fleet]
            check('the list: locked countries too, no test pool, no quarantined, no repeats',
                  hosts == ['muc139.m1.fastly-masque.net', 'us.m1.fastly-masque.net',
                            'eglc860.m1.fastly-masque.net'], hosts)
            check('...and without the locked one when asked',
                  [s['host'] for s in fx.servers(include_locked=False)] ==
                  ['muc139.m1.fastly-masque.net', 'us.m1.fastly-masque.net'])
            dest = os.path.join(tmp, 'pinned')
            os.makedirs(dest)
            stale = os.path.join(dest, 'de-old.fx.old139.m1.fastly-masque.net_1.2.3.4.ovpn')
            other = os.path.join(dest, 'de-ber.nv.de1.proxy.nordvpn.com_1.2.3.4.ovpn')
            for p in (stale, other):
                open(p, 'w').write('x')
            ips = {'muc139.m1.fastly-masque.net': '23.235.42.8',
                   'us.m1.fastly-masque.net': '23.235.42.1'}
            ips['eglc860.m1.fastly-masque.net'] = '23.235.42.10'
            out = fx.write_configs(dest, lookup=ips.get)
            names = sorted(os.listdir(dest))
            check('written pinned, stale one taken away, others left alone',
                  out['written'] == 3 and out['removed'] == 1
                  and os.path.exists(other) and not os.path.exists(stale), (out, names))
            de = os.path.join(dest, 'de-muc.fx.muc139.m1.fastly-masque.net_23.235.42.8.ovpn')
            us = os.path.join(dest, 'us-usx.fx.us.m1.fastly-masque.net_23.235.42.1.ovpn')
            check('names the catalogue can read', os.path.isfile(de) and os.path.isfile(us), names)
            m = engine.CONFIG.match(os.path.basename(de))
            check('engine reads country and city from the name',
                  m and m.group(2).lower() == 'de' and m.group(3).lower() == 'muc')
            check('provider_of and the credentials file',
                  engine.provider_of(os.path.basename(de)) == accounts.FIREFOX
                  and engine.auth_file_of(accounts.FIREFOX, 'x') == fx.AUTH_FILE)
            ip, host = px.read_config(de)
            check('read_config finds the address and the name the certificate must serve',
                  (ip, host) == ('23.235.42.8', 'muc139.m1.fastly-masque.net'), (ip, host))
            check('the port every dial uses is Mozilla\'s',
                  paths.exit_port(host) == 2499 and paths.exit_port('x.prod.surfshark.com') == 443
                  and paths.exit_port('de1.proxy.nordvpn.com') == 89)
            note = fx.meta().get('de-muc.fx.muc139.m1.fastly-masque.net', {})
            check('the notes file names the place', note.get('city') == 'Munich', note)
            out = fx.write_configs(dest, lookup=ips.get)
            check('again: nothing rewritten', out['written'] == 0 and out['kept'] == 3, out)
            try:
                fx.write_configs(dest, lookup=lambda h: None)
                check('no name resolves: says so', False)
            except fx.ApiError as e:
                check('no name resolves: says so, and leaves the folder alone',
                      'resolved' in str(e) and os.path.isfile(de), e)
        finally:
            fx._request = real_request

        print('the worker')
        auth = os.path.join(tmp, 'auth')
        open(auth, 'w').write('bearer\nfirst-pass\n')
        e = px.Exit('23.235.42.8', 2499, 'muc139.m1.fastly-masque.net', 'bearer', 'first-pass')
        e.follow = auth
        check('bearer: the scheme is Bearer and the pass is sent as it is',
              e.authz() == 'Bearer first-pass', e.authz())
        check('proxy_auth line', px.proxy_auth(e) == 'Proxy-Authorization: Bearer first-pass\r\n')
        check('a client\'s own credentials are replaced with ours',
              b'Proxy-Authorization: Bearer first-pass' in px.with_our_auth(
                  b'CONNECT a:443 HTTP/1.1\r\nProxy-Authorization: Basic zzz\r\n\r\n', e))
        time.sleep(0.02)
        open(auth, 'w').write('bearer\nsecond-pass\n')
        os.utime(auth, ns=(time.time_ns() + 5_000_000_000,) * 2)
        e._asked = 0.0
        check('the file is read again when it changes', e.authz() == 'Bearer second-pass', e.authz())
        open(auth, 'w').write('bearer\nthird-pass\n')
        os.utime(auth, ns=(time.time_ns() + 9_000_000_000,) * 2)
        check('...but not more than once a second', e.authz() == 'Bearer second-pass')
        os.remove(auth)
        e._asked = 0.0
        check('a file that is gone keeps the last pass', e.authz() == 'Bearer second-pass')
        n = px.Exit('1.2.3.4', 443, 'x.prod.surfshark.com', 'user', 'pw')
        check('everyone else: Basic, no SNI, as before',
              n.authz() == 'Basic ' + base64.b64encode(b'user:pw').decode() and n.sni is False)
        check('Firefox\'s exits send the name and speak HTTP/1.1', e.sni is True)
        check('LocalExit still has none', px.LocalExit('127.0.0.1', 1).authz() == '')

        seen = {}

        class Ctx:
            def wrap_socket(self, raw, server_hostname=None):
                seen['name'] = server_hostname
                raise OSError('stop here')

        class Raw:
            def setsockopt(self, *a): pass
            def close(self): pass

        real_dial = px.dial
        px.dial = lambda *a, **k: Raw()
        try:
            e.ctx = Ctx()
            try:
                e.connect()
            except OSError:
                pass
            check('TLS asks with the name', seen.get('name') == 'muc139.m1.fastly-masque.net', seen)
            seen.clear()
            n.ctx = Ctx()
            try:
                n.connect()
            except OSError:
                pass
            check('and without it for everyone else (it always did)', seen.get('name', 1) is None, seen)
        finally:
            px.dial = real_dial

        # The chain Mozilla serves ends at a root Windows does not carry; the
        # PEM in the worker has to be a certificate OpenSSL accepts.
        import ssl
        ctx = ssl.create_default_context()
        before = ctx.cert_store_stats()['x509_ca']
        ctx.load_verify_locations(cadata=px.FASTLY_ROOT)
        check('the Fastly root loads', ctx.cert_store_stats()['x509_ca'] >= before)
        check('...and is carried only for these hosts',
              px.Exit('1.2.3.4', 443, 'x.prod.surfshark.com', 'u', 'p').ctx
              .cert_store_stats()['x509_ca'] == before)

        print('the window')
        argv = nordwindow.command('https://x', 8877, 'out', 'prof', firefoxwindow.FLAG)
        check('its own flag on the command line',
              argv[-5:] == [firefoxwindow.FLAG, 'https://x', '8877', 'out', 'prof'], argv)
        check('Nord\'s is untouched',
              nordwindow.command('https://x', 0, 'o', 'p')[-5] == nordwindow.FLAG)
        check('the subclass is its own flag and folder name',
              firefoxwindow.Window.FLAG == firefoxwindow.FLAG
              and nordwindow.Window.FLAG == nordwindow.FLAG
              and firefoxwindow.Window.PREFIX != nordwindow.Window.PREFIX)

    print()
    print(f'{len(PASS)} passed, {len(FAIL)} failed')
    return 1 if FAIL else 0


if __name__ == '__main__':
    sys.exit(main())
