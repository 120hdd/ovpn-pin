"""NordVPN, signed in to the way its own app signs in.

The transport is Surfshark's: every NordVPN server that lists `proxy_ssl`
runs an HTTPS proxy, it takes the account's *service* credential, and the
line here leaves TLS alone - so it is one more fleet of the exits this app
already knows how to use. Three things differ, and they are why this file
exists rather than a line in surfshark.py.

The credential comes from a sign-in
-----------------------------------
NordVPN stopped accepting the account's email and password from anything but
its own apps in June 2023, and `POST /v1/users/tokens` is behind a Cloudflare
wall that turns scripted logins away. Its own apps do something else, and it
is published - NordSecurity/nordvpn-linux, core/authentication.go:

  1. POST /v1/users/oauth/login  {challenge, preferred_flow, redirect_flow}
     with a PKCE pair made here. Answers an `attempt` and a login address.
  2. That address is opened in a browser. The email and password are typed
     into Nord's own page, which is where any Cloudflare check happens too -
     in front of a person, in a real browser. It ends on
     nordaccount.com/.../login/success?exchange_token=..., whose Continue
     button is nordvpn://login?action=login&exchange_token=...
  3. POST /v1/users/oauth/token  {attempt, verifier, exchange_token}
     answers a token.
  4. GET /v1/users/services/credentials, Basic `token:<token>`, answers the
     service username and password.

Measured end to end on 2026-12-10: all four answered 200, and the credential
from step 4 opened the proxy on DE, GB, US and NL exits - `200 Connection
Established`, and a fetched page reporting the exit's address. Nothing here
types a password, solves a check or pretends to be Nord's app: step 2 is
Nord's page in a window, driven by the person.

The token is not kept. The service credential is what connects, it does not
expire, and Nord's own manual-setup page hands out the same one - so the
token is signed out again (best effort) the moment it has been spent, and
a credential that is later reset is answered by signing in again.

The port is 89 and the name is not the server's
-----------------------------------------------
The proxy answers on 89, not 443 - see paths.exit_port, which every dial
asks. Its certificate is `*.proxy.nordvpn.com`, so the name the
certificate is checked against is `de1665.proxy.nordvpn.com`, not the
`de1665.nordvpn.com` the server list calls it. Both resolve to the same
address; only one matches the certificate.

The list has addresses in it
----------------------------
Unlike the other two, Nord's server list carries each server's address
(`station`), fetched over TLS from api.nordvpn.com - which is what pinning
over DoH exists to get. So the configs are written already pinned, straight
into the pinned folder, and there is no Pin step for Nord: resolving names
the list has already answered would be doing the same lookup twice, and the
second time through the resolver this line lies to.

6,718 servers in 225 cities when this was written. Every one of them is a
sign-in when the exits are timed, so only the least loaded few per city are
written.
"""

import base64
import hashlib
import json
import os
import re
import secrets
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

import paths
import upstream
import windscribe

API = 'https://api.nordvpn.com'

# Where the credential lives: two lines, the shape .ovpn-auth has, so the
# worker reads it without being told which provider wrote it.
AUTH_FILE = os.path.join(paths.DATA_DIR, '.nordvpn-auth')

META_PATH = os.path.join(paths.STATE_DIR, 'nordvpn-meta.json')

# Written pinned, so into the folder pinned configs are read from.
CONFIG_DIR = os.path.join(paths.DATA_DIR, 'pinned')

# In the filename, the way `.ws.` marks Windscribe's: what tells the rest of
# the app which credential opens an exit. "de-ber.nv.de1665.proxy.nordvpn.com"
MARK = '.nv.'

PROXY_DOMAIN = 'proxy.nordvpn.com'

TIMEOUT = 30

# How many servers per city are written, when nobody has chosen. Nord lists
# about five thousand usable ones; ten a city is thirteen hundred configs,
# which a timing run gets through now that timing is a TLS handshake and
# signs in to nothing (Engine.tls_check). Every city still has spares when
# some of its servers are filtered on this line. Settings takes any number
# from 1 to MAX_PER_CITY, or 0 for all.
PER_CITY = 10
MAX_PER_CITY = 500


def clean_per_city(value):
    """How many a city keeps, whatever it was handed: 0 for all, otherwise a
    whole number up to MAX_PER_CITY (more than any city has). Anything that
    is not a number, or is negative, is the default."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return PER_CITY
    if n < 0:
        return PER_CITY
    return min(n, MAX_PER_CITY)

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'

# The group an ordinary account's servers are in. The list also carries
# `legacy_dedicated_ip` servers, which list proxy_ssl and answer 407 to any
# account without a Dedicated IP bought for that server - measured on
# 2026-12-10, 6 of 6 refused while standard servers in the same countries
# took the same credential. Writing them would fill the race with exits that
# can only refuse, and every refusal counts against the account (below).
STANDARD_GROUP = 'legacy_standard'

# How fast the proxies may be signed in to with one account. Nord is far
# stricter than the other two: on 2026-12-10, after roughly a dozen sign-ins
# in a few minutes - several of them refused - every server answered 407 to
# a credential that had worked a minute before, including servers that had
# just let it in. So four at once, then one every fifteen seconds; the
# engine's SignInBudget applies it to this provider's credential only.
SIGNIN_BURST = 4
SIGNIN_EVERY = 15.0

SERVERS_PATH = ('/v1/servers?limit=20000'
                '&filters[servers_technologies][identifier]=proxy_ssl'
                '&fields[servers.groups.identifier]'
                '&fields[servers.hostname]&fields[servers.station]'
                '&fields[servers.load]&fields[servers.status]'
                '&fields[servers.locations.country.code]'
                '&fields[servers.locations.country.name]'
                '&fields[servers.locations.country.city.name]')

# "de1665.nordvpn.com" - the only shape of name this file will write a
# config for. Anything else has no place in a filename the catalogue reads.
HOSTNAME = re.compile(r'^([a-z]{2}(?:-[a-z]{2})?\d+)\.nordvpn\.com$')

IS_IPV4 = re.compile(r'^\d{1,3}(?:\.\d{1,3}){3}$')

# What the success page and its Continue button carry.
EXCHANGE = re.compile(r'exchange_token=([^&#\s]+)')


class ApiError(RuntimeError):
    """Something between here and NordVPN said no."""


# -- talking to the API ----------------------------------------------------


def _call(method, path, body=None, token=None, timeout=TIMEOUT):
    """One request, by whichever way out answers - see upstream.openers.

    A refusal (an HTTP status) is an answer and ends it: asking the same
    thing the other way out gets the same refusal. Only a route that could
    not get an answer at all moves on to the next.
    """
    headers = {'Accept': 'application/json', 'User-Agent': UA}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers['Content-Type'] = 'application/json'
    if token:
        headers['Authorization'] = 'Basic ' + base64.b64encode(
            f'token:{token}'.encode()).decode()

    trouble = []
    for label, opener in upstream.openers():
        request = urllib.request.Request(API + path, data=data,
                                         headers=headers, method=method)
        try:
            with opener(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as e:
            raise ApiError(_refusal(e, path)) from None
        except (OSError, ssl.SSLError) as e:
            trouble.append(f'{label}: {e}')
            continue
        if not raw:
            return {}
        try:
            return json.loads(raw.decode('utf-8', 'replace'))
        except ValueError:
            raise ApiError(f'NordVPN answered {path} with something that is '
                           'not JSON.') from None
    said = 'Could not reach NordVPN - ' + '; '.join(trouble[:2])
    if not any(t.startswith('through Relay') for t in trouble):
        # Only the line was tried, and the line is what is in the way: this
        # request goes through Relay whenever Relay is connected.
        said += ('. Connect Relay first (through any provider), then try '
                 'again - the request will go through it.')
    raise ApiError(said)


def _refusal(e, path):
    """What a refusal says, in a sentence."""
    said = ''
    try:
        got = json.loads(e.read().decode('utf-8', 'replace'))
        said = ((got.get('errors') or {}).get('message')
                or got.get('message') or '')
    except (OSError, ValueError, AttributeError):
        pass
    if e.code == 403 and not said:
        return ('NordVPN turned this request away (403). Its API refuses '
                'some lines - connect through another provider first, '
                'then try again.')
    return f'NordVPN answered {e.code} for {path.split("?")[0]}' + (
        f': {said}' if said else '.')


# -- signing in ------------------------------------------------------------


def _pkce():
    """RFC 7636, the way Nord's own client makes it: the verifier is hex,
    and the challenge is the hex SHA-256 of the verifier's text."""
    verifier = secrets.token_hex(24)
    challenge = hashlib.sha256(verifier.encode()).hexdigest()
    return verifier, challenge


def begin_login():
    """Step 1. What to open, and what step 3 will need to finish.

    The pair is kept by the caller rather than here: it belongs to one
    sign-in, and a module-level copy is how two windows end up finishing
    each other's.
    """
    verifier, challenge = _pkce()
    got = _call('POST', '/v1/users/oauth/login',
                {'challenge': challenge, 'preferred_flow': 'login',
                 'redirect_flow': 'default'})
    url, attempt = got.get('redirect_uri'), got.get('attempt')
    if not url or not attempt:
        raise ApiError('NordVPN did not start a sign-in.')
    return {'url': url, 'attempt': attempt, 'verifier': verifier}


def exchange_from(text):
    """The exchange token out of whatever the sign-in ended on: the success
    page's address, the Continue button's nordvpn:// link, or the token on
    its own. None when there is none - including an error page, whose link
    is nordvpn://login?code=...&status=error."""
    text = (text or '').strip()
    if not text:
        return None
    found = EXCHANGE.search(text)
    if found:
        return urllib.parse.unquote(found.group(1)) or None
    # A bare token: base64 of 64 hex digits, so long and of one alphabet.
    if re.fullmatch(r'[A-Za-z0-9+/=_-]{40,200}', text):
        return text
    return None


def finish_login(pending, exchange_token):
    """Step 3. The token, from the exchange token and the pair step 1 made."""
    got = _call('POST', '/v1/users/oauth/token',
                {'attempt': pending['attempt'],
                 'verifier': pending['verifier'],
                 'exchange_token': exchange_token})
    if not got.get('token'):
        raise ApiError('NordVPN finished the sign-in without a token.')
    return got


def current_user(token):
    """Who signed in: {'username', 'email'}. Asked for the roster's label,
    since step 3 answers a user id and nothing a person would recognise."""
    got = _call('GET', '/v1/users/current', token=token)
    return {'username': str(got.get('username') or ''),
            'email': str(got.get('email') or '')}


def service_credentials(token):
    """Step 4. (username, password) - the credential the proxy takes."""
    got = _call('GET', '/v1/users/services/credentials', token=token)
    user, password = got.get('username'), got.get('password')
    if not user or not password:
        raise ApiError('NordVPN returned no service credentials. Is there a '
                       'NordVPN plan on this account?')
    return str(user), str(password)


def sign_out(token):
    """Spend the token. Best effort: a token left alive is a login listed on
    the account until it expires, and nothing here needs it again."""
    try:
        _call('POST', '/v1/users/oauth/logout', {}, token=token, timeout=10)
        return True
    except ApiError:
        return False


def complete(pending, exchange_token):
    """Steps 3 and 4 and the sign-out, as one: what the window hands back
    becomes a credential and a name to file it under."""
    got = finish_login(pending, exchange_token)
    token = got['token']
    try:
        user, password = service_credentials(token)
        try:
            who = current_user(token)
        except ApiError:
            who = {'username': '', 'email': ''}
    finally:
        sign_out(token)
    return {'user': user, 'password': password,
            'email': who['email'], 'username': who['username']}


# -- what is kept on disk --------------------------------------------------


def save_credentials(user, password):
    os.makedirs(os.path.dirname(AUTH_FILE) or '.', exist_ok=True)
    with open(AUTH_FILE, 'w', encoding='utf-8', newline='') as f:
        f.write(f'{user}\n{password}\n')
    windscribe._lock_down(AUTH_FILE)
    return AUTH_FILE


def have_credentials():
    try:
        with open(AUTH_FILE, encoding='utf-8') as f:
            lines = [line.strip() for line in f if line.strip()]
        return len(lines) >= 2
    except OSError:
        return False


def forget():
    try:
        os.remove(AUTH_FILE)
        return [AUTH_FILE]
    except OSError:
        return []


# -- the fleet -------------------------------------------------------------


def servers(timeout=TIMEOUT, per_city=PER_CITY):
    """Every proxy server Nord publishes, least loaded first within each
    city, cut to `per_city` per city, in this app's own vocabulary."""
    body = _call('GET', SERVERS_PATH, timeout=timeout)
    if not isinstance(body, list):
        raise ApiError('NordVPN returned something that is not a list of '
                       'servers.')

    entries = []
    for s in body:
        if not isinstance(s, dict) or s.get('status') not in (None, 'online'):
            continue
        groups = {str(g.get('identifier') or '')
                  for g in s.get('groups') or [] if isinstance(g, dict)}
        if STANDARD_GROUP not in groups:
            continue
        host = str(s.get('hostname') or '').lower()
        found = HOSTNAME.match(host)
        ip = str(s.get('station') or '')
        if not found or not IS_IPV4.match(ip):
            continue
        try:
            country = s['locations'][0]['country']
        except (KeyError, IndexError, TypeError):
            continue
        code = str(country.get('code') or '').lower()
        city = str((country.get('city') or {}).get('name') or '')
        if len(code) != 2 or not city:
            continue
        load = s.get('load')
        entries.append({'country': code, 'city': city,
                        'countryName': str(country.get('name') or ''),
                        'hostname': host,
                        'proxyHost': f'{found.group(1)}.{PROXY_DOMAIN}',
                        'ip': ip,
                        'load': load if isinstance(load, int) else None})

    # Codes assigned over the whole list at once, for the reasons in
    # windscribe._city_codes - the same function, so the two providers'
    # cities are coded the same way.
    codes = windscribe._city_codes({(e['country'], e['city'])
                                    for e in entries})
    entries.sort(key=lambda e: (e['country'], e['city'],
                                e['load'] is None, e['load'] or 0,
                                e['hostname']))
    out, seen = [], {}
    for e in entries:
        key = (e['country'], e['city'])
        if per_city and seen.get(key, 0) >= per_city:
            continue
        seen[key] = seen.get(key, 0) + 1
        e['code'] = codes[key]
        out.append(e)
    if not out:
        raise ApiError('NordVPN published no proxy servers this app can '
                       'file.')
    return out


def config_name(server):
    return (f"{server['country']}-{server['code']}{MARK}"
            f"{server['proxyHost']}_{server['ip']}.ovpn")


def config_text(server):
    """A pinned config in the shape the pinning script writes, so that
    read_config finds the address on the remote line and the name the
    certificate must serve on the second comment line."""
    when = time.strftime('%Y-%m-%d %H:%M')
    return (f'# pinned from NordVPN\'s server list on {when} - '
            'api.nordvpn.com over TLS\n'
            f"#   {server['proxyHost']} -> {server['ip']}\n"
            '# NordVPN exit - this app talks to the proxy on '
            f'{paths.exit_port(server["proxyHost"])} and never runs OpenVPN '
            'against it.\n'
            'client\n'
            'dev tun\n'
            'proto tcp\n'
            f"remote {server['ip']} {paths.exit_port(server['proxyHost'])}\n")


def is_nordvpn(name):
    """Whether a config filename came from here."""
    return MARK in (name or '')


def write_configs(dest=None, per_city=PER_CITY, timeout=TIMEOUT):
    """Fetch the list and make the folder's Nord exits exactly that list.

    Unlike Surfshark's folder, every `.nv.` file is this module's own: none
    of them is somebody's download. So a server Nord no longer lists, or one
    that has moved address, is taken away rather than left to be raced -
    everything else in the folder is left exactly as it is.
    """
    dest = dest or CONFIG_DIR
    fleet = servers(timeout, per_city)
    os.makedirs(dest, exist_ok=True)

    wanted = {config_name(s): s for s in fleet}
    try:
        already = [f for f in os.listdir(dest)
                   if f.endswith('.ovpn') and is_nordvpn(f)]
    except OSError as e:
        raise ApiError(f'Could not read {dest}: {e}')

    # A timed copy ("01.8s-de-ber.nv....") is the same exit with a measured
    # time on the front, and is kept for as long as its exit is wanted.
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
    for name, server in wanted.items():
        if name in have:
            continue
        try:
            with open(os.path.join(dest, name), 'w', encoding='utf-8',
                      newline='\n') as f:
                f.write(config_text(server))
            written += 1
        except OSError:
            failed += 1

    try:
        os.makedirs(paths.STATE_DIR, exist_ok=True)
        note = {windscribe.config_stem(n): {
                    'city': s['city'], 'country': s['countryName'],
                    'load': s['load'], 'host': s['hostname']}
                for n, s in wanted.items()}
        tmp = f'{META_PATH}.{os.getpid()}'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(note, f)
        os.replace(tmp, META_PATH)
    except OSError:
        pass

    return {'folder': dest, 'total': len(fleet),
            'countries': len({s['country'] for s in fleet}),
            'cities': len({(s['country'], s['city']) for s in fleet}),
            'written': written, 'removed': removed,
            'kept': len(wanted) - written - failed, 'failed': failed}


def meta():
    """What the published list said about each exit, by config stem."""
    try:
        with open(META_PATH, encoding='utf-8') as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}
