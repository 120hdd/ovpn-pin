"""Firefox VPN: Mozilla's IP Protection proxy, signed in to the way Firefox does.

What it is
----------
Not WireGuard. Each exit is an HTTPS CONNECT proxy behind Fastly
(`*.m1.fastly-masque.net:2499`), which takes a short-lived signed pass as a
`Proxy-Authorization: Bearer` header - so it is one more fleet of the exits
this app already knows how to race, test and carry. Only web ports go through
(80, 443, 8080, 8443), and an account has 50 GB a month.

How a person gets one
---------------------
1. Firefox account sign-in, on Mozilla's own page (app/firefoxwindow.py). The
   email, password, captcha and any code go into that page and never through
   here. What comes back is the *session token* the page keeps for itself.
2. That session token buys an OAuth refresh token for the VPN scope
   (`POST /v1/oauth/token`, HAWK-signed with the session token), and is then
   spent (`POST /v1/session/destroy`). Only the refresh token is kept.
3. The refresh token buys an access token, and the access token buys a *pass*
   from Mozilla's guardian (`GET /api/v1/fpn/token`). The pass lasts ten
   minutes. A 403 there means the account was never switched on for the VPN:
   one `POST /api/v1/fpn/activate` and ask again.
4. The pass is written to AUTH_FILE as the two lines every provider uses -
   `bearer` and the pass - and renewed before it runs out. The worker reads
   the file again when it changes (core/ovpn-proxy.py, Exit.authz).

Why not a password box
----------------------
`POST /v1/account/login` from anything that is not a browser comes back 406
with no body: Mozilla's front door puts a client challenge in front of it, and
getting past one from a script is not something this app does. The page does
it for itself, which is why the sign-in is a window.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request

import paths
import upstream
import windscribe

FXA = 'https://api.accounts.firefox.com'
GUARDIAN = 'https://vpn.mozilla.org'
SERVER_LIST = ('https://firefox.settings.services.mozilla.com/v1/buckets/main/'
               'collections/vpn-serverlist/records')

# Firefox's own OAuth client and the scope its VPN asks for.
CLIENT_ID = '5882386c6d801776'
SCOPE = 'profile https://identity.mozilla.com/apps/vpn'

SIGN_IN_URL = 'https://accounts.firefox.com/signin'

# What the proxy is called on the wire, here and in the worker.
PROXY_SUFFIX = '.fastly-masque.net'
PROXY_PORT = 2499

# Two lines - `bearer`, then the current pass - like every provider's file.
AUTH_FILE = os.path.join(paths.DATA_DIR, '.firefox-auth')
# What lets a new pass be bought: the refresh token and the last access token.
ACCOUNT_FILE = os.path.join(paths.DATA_DIR, '.firefox-account')
META_PATH = os.path.join(paths.STATE_DIR, 'firefox-meta.json')
STATE_PATH = os.path.join(paths.STATE_DIR, 'firefox-state.json')
CONFIG_DIR = os.path.join(paths.DATA_DIR, 'pinned')

MARK = '.fx.'
BEARER = 'bearer'
TIMEOUT = 30

# A pass is renewed this long before it runs out, so that nothing opening a
# connection in that last stretch is handed one about to be refused.
PASS_MARGIN = 150
# And an access token the same, which lasts a day.
ACCESS_MARGIN = 120

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) '
      'Gecko/20100101 Firefox/133.0')


class ApiError(RuntimeError):
    """Something between here and Mozilla said no. `errno` is Firefox
    Accounts' own number when it gave one, `status` the HTTP status."""

    def __init__(self, message, status=0, errno=0):
        super().__init__(message)
        self.status, self.errno = status, errno


# -- HAWK: how Firefox Accounts wants a session token used ------------------


def _hkdf(key, info, size, salt=b''):
    prk = hmac.new(salt or b'\0' * 32, key, hashlib.sha256).digest()
    out, block, i = b'', b'', 1
    while len(out) < size:
        block = hmac.new(prk, block + info + bytes([i]), hashlib.sha256).digest()
        out += block
        i += 1
    return out[:size]


def hawk_header(session_hex, method, path, payload, now=None, nonce=None,
                host='api.accounts.firefox.com', port=443):
    """The Authorization header for one request signed with a session token.

    The token is never sent: it is stretched into an id and a key, and the
    key signs the method, path and a hash of the body.
    """
    material = _hkdf(bytes.fromhex(session_hex),
                     b'identity.mozilla.com/picl/v1/sessionToken', 96)
    token_id, key = material[:32].hex(), material[32:64]
    ts = str(int(time.time() if now is None else now))
    nonce = nonce or secrets.token_hex(4)
    body = base64.b64encode(hashlib.sha256(
        f'hawk.1.payload\napplication/json\n{payload}\n'.encode()).digest()
    ).decode()
    base = (f'hawk.1.header\n{ts}\n{nonce}\n{method}\n{path}\n{host}\n{port}\n'
            f'{body}\n\n')
    mac = base64.b64encode(hmac.new(key, base.encode(),
                                    hashlib.sha256).digest()).decode()
    return (f'Hawk id="{token_id}", ts="{ts}", nonce="{nonce}", '
            f'hash="{body}", mac="{mac}"')


# -- talking to Mozilla ------------------------------------------------------


def _request(url, method='GET', body=None, headers=None, timeout=TIMEOUT):
    """(status, headers, body bytes), by whichever way out answers - see
    upstream.openers. A refusal is an answer and is returned as one; only a
    route that got no answer at all moves on to the next."""
    head = {'User-Agent': UA, 'Accept': '*/*'}
    head.update(headers or {})
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else body.encode()
        head.setdefault('Content-Type', 'application/json')
    trouble = []
    for label, opener in upstream.openers():
        request = urllib.request.Request(url, data=data, headers=head,
                                         method=method)
        try:
            with opener(request, timeout=timeout) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()
        except (OSError, ssl.SSLError) as e:
            trouble.append(f'{label}: {e}')
    said = 'Could not reach Mozilla - ' + '; '.join(trouble[:2])
    if not any(t.startswith('through Relay') for t in trouble):
        said += ('. Connect Relay first (through any provider), then try '
                 'again - the request will go through it.')
    raise ApiError(said)


def _json(raw):
    try:
        got = json.loads((raw or b'{}').decode('utf-8', 'replace'))
        return got if isinstance(got, dict) else {}
    except ValueError:
        return {}


def _fxa(method, path, body=None, session=None):
    payload = json.dumps(body, separators=(',', ':')) if body is not None else None
    headers = {}
    if session:
        headers['Authorization'] = hawk_header(
            session, method, '/v1' + path, payload or '')
    status, _, raw = _request(FXA + '/v1' + path, method, payload, headers)
    got = _json(raw)
    if status >= 400:
        if status == 406 and not raw:
            raise ApiError('Mozilla\'s front door asked this client to prove '
                           'it is a browser (406). Sign in through the window '
                           'instead.', status)
        raise ApiError(got.get('message') or got.get('error')
                       or f'Mozilla answered {status} for {path}',
                       status, int(got.get('errno') or 0))
    return got


def oauth_from_session(session_hex, tries=5):
    """Step 2: the refresh token for the VPN scope. Retried briefly while
    Firefox Accounts still says the session is not confirmed (errno 104, 138)
    - the page keeps asking for a code after it has handed the token over."""
    body = {'client_id': CLIENT_ID, 'grant_type': 'fxa-credentials',
            'access_type': 'offline', 'scope': SCOPE}
    for attempt in range(tries):
        try:
            got = _fxa('POST', '/oauth/token', body, session=session_hex)
            break
        except ApiError as e:
            if e.errno in (104, 138) and attempt + 1 < tries:
                time.sleep(3)
                continue
            raise
    if not got.get('access_token') or not got.get('refresh_token'):
        raise ApiError('Mozilla issued no token for the VPN.')
    return {'access': got['access_token'], 'refresh': got['refresh_token'],
            'access_exp': time.time() + int(got.get('expires_in') or 3600)}


def refresh_access(refresh_token):
    got = _fxa('POST', '/oauth/token', {
        'client_id': CLIENT_ID, 'grant_type': 'refresh_token',
        'refresh_token': refresh_token, 'scope': SCOPE})
    if not got.get('access_token'):
        raise ApiError('Mozilla did not renew the sign-in.')
    return {'access': got['access_token'],
            'refresh': got.get('refresh_token') or refresh_token,
            'access_exp': time.time() + int(got.get('expires_in') or 3600)}


def destroy_session(session_hex):
    """Spend the session token. A session left alive is listed on the Mozilla
    account as a device called "unknown", and nothing here needs it again."""
    try:
        _fxa('POST', '/session/destroy', {}, session=session_hex)
        return True
    except ApiError:
        return False


def _guardian(access, method, path):
    return _request(GUARDIAN + path, method, None, {
        'Authorization': f'Bearer {access}',
        'Content-Type': 'application/json', 'Cache-Control': 'max-age=0'})


def claims_of(token):
    """The payload of a pass, unverified - only its times are of use here."""
    try:
        part = token.split('.')[1]
        part += '=' * (-len(part) % 4)
        got = json.loads(base64.urlsafe_b64decode(part))
        return got if isinstance(got, dict) else {}
    except (IndexError, ValueError):
        return {}


def expires_at(claims, received=None):
    """When a pass stops working, on this machine's clock.

    The claims are Mozilla's clock. When this one disagrees by more than a
    minute the pass is taken to be good for its stated length from the moment
    it arrived, as Firefox does - otherwise a clock that is slow here would
    keep a dead pass for hours.
    """
    now = time.time() if received is None else received
    exp = float(claims.get('exp') or 0)
    start = float(claims.get('nbf') or claims.get('iat') or 0)
    if not exp or exp <= start:
        return 0.0
    if abs(start - now) > 60:
        return now + (exp - start)
    return exp


def quota_of(headers):
    """The 50 GB figure Mozilla reports on every pass, or {} when it did not."""
    low = {str(k).lower(): v for k, v in (headers or {}).items()}
    out = {}
    try:
        if str(low.get('x-quota-unlimited', '')).lower() == 'true':
            out['unlimited'] = True
        if 'x-quota-limit' in low:
            out['limit'] = int(low['x-quota-limit'])
        if 'x-quota-remaining' in low:
            out['remaining'] = int(low['x-quota-remaining'])
        if 'x-quota-reset' in low:
            out['reset'] = str(low['x-quota-reset'])
    except ValueError:
        return {}
    return out


def fetch_pass(access):
    """Step 3. (pass, expires, quota). 403 switches the account on once."""
    status, headers, raw = _guardian(access, 'GET', '/api/v1/fpn/token')
    if status == 403:
        _guardian(access, 'POST', '/api/v1/fpn/activate')
        status, headers, raw = _guardian(access, 'GET', '/api/v1/fpn/token')
    if status == 429:
        raise ApiError('This Firefox account has used its 50 GB for the '
                       'month.', status)
    if status != 200:
        raise ApiError(
            f'Mozilla\'s VPN service answered {status}'
            + (' - the sign-in was refused.' if status in (401, 403) else '.'),
            status)
    token = _json(raw).get('token')
    if not token:
        raise ApiError('Mozilla\'s VPN service sent no pass.')
    return token, expires_at(claims_of(token)), quota_of(headers)


# -- what is kept on disk ----------------------------------------------------

_LOCK = threading.RLock()


def _write_private(path, text):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='') as f:
        f.write(text)
    windscribe._lock_down(tmp)
    os.replace(tmp, path)


def _read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def save_account(refresh, access=None, access_exp=0):
    _write_private(ACCOUNT_FILE, json.dumps({
        'refresh': refresh, 'access': access, 'access_exp': access_exp}))


def load_account():
    got = _read_json(ACCOUNT_FILE)
    return got if got.get('refresh') else {}


def have_credentials():
    return bool(load_account())


def state():
    """What the last pass said: when it ends, the quota. No secret in it."""
    return _read_json(STATE_PATH)


def _save_state(**fields):
    got = state()
    got.update(fields)
    try:
        os.makedirs(paths.STATE_DIR, exist_ok=True)
        tmp = f'{STATE_PATH}.{os.getpid()}'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(got, f)
        os.replace(tmp, STATE_PATH)
    except OSError:
        pass


def forget():
    gone = []
    for path in (AUTH_FILE, ACCOUNT_FILE, STATE_PATH):
        try:
            os.remove(path)
            gone.append(path)
        except OSError:
            pass
    return gone


def ensure_pass(force=False, margin=PASS_MARGIN):
    """A pass that is good for a while longer, in AUTH_FILE. Returns the
    state. Cheap when there is one: it only reads two small files."""
    with _LOCK:
        account = load_account()
        if not account:
            raise RuntimeError('no-firefox-credentials')
        have = state()
        if (not force and os.path.isfile(AUTH_FILE)
                and float(have.get('exp') or 0) - time.time() > margin):
            return have

        access, access_exp = account.get('access'), float(
            account.get('access_exp') or 0)
        if not access or access_exp - time.time() < ACCESS_MARGIN:
            fresh = refresh_access(account['refresh'])
            access, access_exp = fresh['access'], fresh['access_exp']
            save_account(fresh['refresh'], access, access_exp)
        try:
            token, exp, quota = fetch_pass(access)
        except ApiError as e:
            if e.status != 401:
                raise
            fresh = refresh_access(load_account()['refresh'])
            save_account(fresh['refresh'], fresh['access'], fresh['access_exp'])
            token, exp, quota = fetch_pass(fresh['access'])

        _write_private(AUTH_FILE, f'{BEARER}\n{token}\n')
        _save_state(exp=exp, at=int(time.time()), quota=quota)
        return state()


def complete(session_hex):
    """What the sign-in window handed back, made into a refresh token and the
    session spent. Nothing is written here: whether this account becomes the
    one in use is the roster's to say (see activate)."""
    got = oauth_from_session(session_hex)
    destroy_session(session_hex)
    return got


def activate(refresh):
    """Make this refresh token the account in use, and buy its first pass.
    Returns the state, with the quota in it."""
    with _LOCK:
        save_account(refresh)
        try:
            os.remove(AUTH_FILE)
        except OSError:
            pass
        _save_state(exp=0, quota={})
        return ensure_pass(force=True)


# -- the session token, as the sign-in page leaves it ------------------------

SESSION = re.compile(r'"sessionToken"\s*:\s*"([0-9a-f]{64})"')


def session_from_storage(value):
    """{'session', 'email', 'uid', 'verified'} out of what the page keeps in
    localStorage under `__fxa_storage.accounts`, or None."""
    try:
        got = json.loads(value)
    except (TypeError, ValueError):
        got = None
    if isinstance(got, dict):
        for uid, entry in got.items():
            if isinstance(entry, dict) and re.fullmatch(
                    r'[0-9a-f]{64}', str(entry.get('sessionToken') or '')):
                return {'session': entry['sessionToken'],
                        'email': str(entry.get('email') or ''),
                        'uid': str(entry.get('uid') or uid),
                        'verified': entry.get('verified') is not False}
    found = SESSION.search(value or '')
    if found:
        return {'session': found.group(1), 'email': '', 'uid': '',
                'verified': True}
    return None


# -- the fleet ---------------------------------------------------------------


def resolve(host, timeout=8):
    """The address a server name answers on, or None. These names are
    Fastly's own and each has one address, so asking this machine's resolver
    is enough - where it is poisoned the server is simply not written, and
    Get servers can be run again once Relay is connected."""
    try:
        socket.setdefaulttimeout(timeout)
        for info in socket.getaddrinfo(host, PROXY_PORT, socket.AF_INET,
                                       socket.SOCK_STREAM):
            return info[4][0]
    except OSError:
        return None
    finally:
        socket.setdefaulttimeout(None)
    return None


def _city_code(host):
    """Three letters for the filename, out of `kul98.m1...`; the catalogue
    wants exactly that many."""
    letters = re.match(r'[a-z]+', host.lower())
    return ((letters.group(0) if letters else 'xxx') + 'xxx')[:3]


def servers(timeout=TIMEOUT, include_locked=True):
    """The published list, one entry per server worth writing:
    {country, code, name, host, port, locked}.

    Mozilla marks most countries `locked`, which reads as paid-only, but a
    free account's pass was accepted by every one of them (all 33 answered
    on 2026-12-15), so they are kept; `include_locked=False` leaves them
    out. Quarantined servers are the ones Mozilla itself has taken out of
    rotation.
    """
    status, _, raw = _request(SERVER_LIST, 'GET', None,
                              {'Accept': 'application/json'}, timeout)
    if status != 200:
        raise ApiError(f'Mozilla\'s server list answered {status}.', status)
    rows = _json(raw).get('data')
    if not isinstance(rows, list):
        raise ApiError('Mozilla\'s server list was not in a shape this app '
                       'knows.')
    out, seen = [], set()
    for row in rows:
        code = str(row.get('code') or '').lower()
        if not re.fullmatch(r'[a-z]{2}', code):
            continue                       # REC is a test pool, not a country
        locked = bool(row.get('locked'))
        if locked and not include_locked:
            continue
        for city in row.get('cities') or []:
            for server in city.get('servers') or []:
                host = str(server.get('hostname') or '').lower()
                if (not host.endswith(PROXY_SUFFIX) or server.get('quarantined')
                        or host in seen):
                    continue
                seen.add(host)
                out.append({'country': code, 'name': str(row.get('name') or ''),
                            'city': str(city.get('name') or row.get('name') or ''),
                            'host': host,
                            'port': int(server.get('port') or PROXY_PORT),
                            'locked': locked})
    if not out:
        raise ApiError('Mozilla published no VPN servers this app can use.')
    return out


def config_name(server, ip):
    return (f"{server['country']}-{_city_code(server['host'])}{MARK}"
            f"{server['host']}_{ip}.ovpn")


def config_text(server, ip):
    """A pinned config in the shape the pinning script writes, so that
    read_config finds the address on the remote line and the name the
    certificate must serve on the second comment line."""
    when = time.strftime('%Y-%m-%d %H:%M')
    return (f'# pinned from Firefox VPN\'s server list on {when}\n'
            f"#   {server['host']} -> {ip}\n"
            '# Firefox VPN exit - an HTTPS proxy behind Fastly, reached on '
            f"{server['port']}; this app never runs OpenVPN against it.\n"
            'client\n'
            'dev tun\n'
            'proto tcp\n'
            f"remote {ip} {server['port']}\n")


def is_firefox(name):
    return MARK in (name or '')


def write_configs(dest=None, timeout=TIMEOUT, include_locked=True,
                  lookup=None):
    """Make the folder's Firefox exits exactly the published list, already
    pinned. Every `.fx.` file is this module's own, so one Mozilla no longer
    lists - or that has moved - is taken away; nothing else is touched."""
    dest = dest or CONFIG_DIR
    lookup = lookup or resolve
    fleet = servers(timeout, include_locked)
    os.makedirs(dest, exist_ok=True)

    wanted, note, unresolved = {}, {}, 0
    for s in fleet:
        ip = lookup(s['host'])
        if not ip:
            unresolved += 1
            continue
        name = config_name(s, ip)
        wanted[name] = (s, ip)
        note[windscribe.config_stem(name)] = {
            'city': s['city'], 'country': s['name'], 'host': s['host'],
            'locked': s['locked']}
    if not wanted:
        raise ApiError('None of Mozilla\'s server names could be resolved '
                       'from here. Connect Relay first, then try again.')

    try:
        already = [f for f in os.listdir(dest)
                   if f.endswith('.ovpn') and is_firefox(f)]
    except OSError as e:
        raise ApiError(f'Could not read {dest}: {e}')
    removed = 0
    for name in already:
        if windscribe.STEM_HEAD.sub('', name) in wanted:
            continue
        try:
            os.remove(os.path.join(dest, name))
            removed += 1
        except OSError:
            pass
    have = {windscribe.STEM_HEAD.sub('', n) for n in already}
    written, failed = 0, 0
    for name, (s, ip) in wanted.items():
        if name in have:
            continue
        try:
            with open(os.path.join(dest, name), 'w', encoding='utf-8',
                      newline='\n') as f:
                f.write(config_text(s, ip))
            written += 1
        except OSError:
            failed += 1

    try:
        os.makedirs(paths.STATE_DIR, exist_ok=True)
        tmp = f'{META_PATH}.{os.getpid()}'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(note, f)
        os.replace(tmp, META_PATH)
    except OSError:
        pass

    return {'folder': dest, 'total': len(wanted),
            'countries': len({s['country'] for s, _ in wanted.values()}),
            'cities': len(wanted),
            'written': written, 'removed': removed, 'unresolved': unresolved,
            'kept': len(wanted) - written - failed, 'failed': failed}


def meta():
    return _read_json(META_PATH)


# -- keeping the pass fresh while it is in use -------------------------------

_KEEPER = {'thread': None, 'used': 0.0}
# Set by the engine: whether a connection through these exits is up right
# now. A tunnel held open for hours needs a new pass every ten minutes
# whether or not anything has asked for one.
IN_USE = None
# How long after the last use the pass keeps being renewed. A connection that
# is up counts as use (see touch()), so this only covers the gap after one.
KEEP_FOR = 30 * 60


def touch():
    """Something is about to use the pass, or still is."""
    _KEEPER['used'] = time.time()
    _start_keeper()


def _start_keeper():
    with _LOCK:
        thread = _KEEPER['thread']
        if thread is not None and thread.is_alive():
            return
        thread = threading.Thread(target=_keep, daemon=True,
                                  name='firefox-pass')
        _KEEPER['thread'] = thread
        thread.start()


def _in_use():
    try:
        if IN_USE and IN_USE():
            _KEEPER['used'] = time.time()
    except Exception:
        pass
    return time.time() - _KEEPER['used'] < KEEP_FOR


def _keep():
    while _in_use():
        wait = 30.0
        try:
            st = ensure_pass()
            wait = max(20.0, min(300.0, float(st.get('exp') or 0)
                                 - time.time() - PASS_MARGIN + 5))
        except (ApiError, RuntimeError):
            wait = 45.0
        time.sleep(wait)
    with _LOCK:
        _KEEPER['thread'] = None
