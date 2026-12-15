"""The demo copy: every screen works, nothing leaves the machine.

Started with `--demo`, or by the `demo.flag` file the build drops beside the
demo exe. paths.py has already moved every file this copy writes into a
folder of its own (RelayDemo under LocalAppData, `.demo` beside the repo),
so the real copy's accounts, servers and settings are never read or touched.

What is faked, and only that:

  - Windows is never pointed anywhere. The system proxy and the adapter are
    stand-ins that remember what they were told and change nothing.
  - No proxy process is started. A connect races the demo exits exactly the
    way the real one does - the same find_exit, the same refusal counting -
    but each exit's answer is made up here, and "connected" is a record in
    memory with a traffic meter that ticks along.
  - Provider lists, sign-ins and pinning answer from here instead of from
    Surfshark, Windscribe and the resolver: a small made-up fleet, sign-ins
    that need no puzzle, pinning that writes addresses from 198.18.0.0/15
    (a range set aside for exactly this - it is nobody's).
  - Any account whose name has "refused" in it is turned away by every
    exit, so trying the next account can be watched happening.

Everything else is the real app: the roster, the settings, the split rules,
the pages.
"""

import hashlib
import math
import os
import random
import re
import threading
import time

import paths

# Accounts offered in the add-account sheet. The password is not checked.
ACCOUNTS = [
    {'user': 'demo-alpha', 'label': 'Demo Alpha', 'say': 'lets you in'},
    {'user': 'demo-beta', 'label': 'Demo Beta', 'say': 'lets you in'},
    {'user': 'demo-refused', 'label': 'Demo Refused', 'say': 'always turned away'},
]

# A small fleet, in each provider's own naming - most countries with more
# than one city, so the list can be seen opening into them.
SURFSHARK = [
    ('de', 'fra', 'Frankfurt', 'Germany'), ('de', 'ber', 'Berlin', 'Germany'),
    ('nl', 'ams', 'Amsterdam', 'Netherlands'),
    ('fr', 'par', 'Paris', 'France'), ('fr', 'mrs', 'Marseille', 'France'), ('fr', 'bod', 'Bordeaux', 'France'),
    ('uk', 'lon', 'London', 'United Kingdom'), ('uk', 'man', 'Manchester', 'United Kingdom'),
    ('uk', 'edi', 'Edinburgh', 'United Kingdom'),
    ('tr', 'ist', 'Istanbul', 'Turkey'),
    ('us', 'nyc', 'New York', 'United States'), ('us', 'lax', 'Los Angeles', 'United States'),
    ('us', 'mia', 'Miami', 'United States'),
    ('ca', 'tor', 'Toronto', 'Canada'), ('ca', 'mon', 'Montreal', 'Canada'), ('ca', 'van', 'Vancouver', 'Canada'),
    ('it', 'mil', 'Milan', 'Italy'), ('it', 'rom', 'Rome', 'Italy'),
    ('es', 'mad', 'Madrid', 'Spain'), ('es', 'vlc', 'Valencia', 'Spain'),
    ('se', 'sto', 'Stockholm', 'Sweden'), ('ch', 'zur', 'Zurich', 'Switzerland'),
    ('jp', 'tok', 'Tokyo', 'Japan'), ('sg', 'sng', 'Singapore', 'Singapore'),
    ('am', 'evn', 'Yerevan', 'Armenia'), ('fi', 'hel', 'Helsinki', 'Finland'),
    ('au', 'syd', 'Sydney', 'Australia'), ('au', 'mel', 'Melbourne', 'Australia'),
    ('au', 'per', 'Perth', 'Australia'),
]
WINDSCRIBE = [
    ('de', 'fra', 'Frankfurt'), ('de', 'ber', 'Berlin'), ('nl', 'ams', 'Amsterdam'),
    ('fr', 'par', 'Paris'), ('gb', 'lon', 'London'), ('gb', 'man', 'Manchester'),
    ('tr', 'ist', 'Istanbul'), ('us', 'nyc', 'New York'), ('us', 'lax', 'Los Angeles'),
    ('ca', 'tor', 'Toronto'), ('ca', 'mon', 'Montreal'), ('ch', 'zur', 'Zurich'),
    ('ro', 'buc', 'Bucharest'), ('no', 'osl', 'Oslo'), ('hk', 'hkg', 'Hong Kong'),
    ('es', 'mad', 'Madrid'),
]
# Firefox VPN: one server a country, as Mozilla publishes it. Some of them
# are `locked`, which a free account is let through anyway.
FIREFOX = [
    ('de', 'Germany', 'Berlin', 'ber'), ('nl', 'Netherlands', 'Amsterdam', 'ams'),
    ('fr', 'France', 'Paris', 'par'), ('gb', 'United Kingdom', 'London', 'lon'),
    ('us', 'United States', 'New York', 'nyc'), ('ca', 'Canada', 'Toronto', 'tor'),
    ('se', 'Sweden', 'Stockholm', 'sto'), ('ch', 'Switzerland', 'Zurich', 'zur'),
    ('jp', 'Japan', 'Tokyo', 'tok'), ('sg', 'Singapore', 'Singapore', 'sng'),
    ('au', 'Australia', 'Sydney', 'syd'), ('fi', 'Finland', 'Helsinki', 'hel'),
    ('it', 'Italy', 'Milan', 'mil'), ('es', 'Spain', 'Madrid', 'mad'),
]
# Bumped when the fleet above changes: the demo's servers are written again.
FLEET_VERSION = 2
HOME_IP = '5.160.40.21'     # "your address" before connecting, an Iranian one


def fake_ip(name):
    """An address for a name, the same one every time, inside 198.18.0.0/15."""
    h = hashlib.sha1(name.encode('utf-8')).digest()
    return f'198.{18 + (h[0] & 1)}.{h[1]}.{max(1, h[2])}'


def _country_of(ip):
    return None


# -------------------------------------------------------------- stand-ins

class FakeSystemProxy:
    """The Windows proxy setting, remembered and never set."""

    def __init__(self, *a, **k):
        self._on = None

    def engage(self, host, port):
        self._on = int(port)

    def restore(self):
        self._on = None
        return True

    def engaged_for(self, port):
        return self._on == int(port)

    def stashed(self):
        return None

    def __getattr__(self, name):
        return lambda *a, **k: None


class FakeTun:
    """The adapter, remembered and never brought up."""

    def __init__(self, *a, **k):
        self._on = None

    def start(self, port, *a, **k):
        self._on = int(port)

    def stop(self, *a, **k):
        self._on = None

    def engaged_for(self, port):
        return self._on == int(port)

    def __getattr__(self, name):
        return lambda *a, **k: None


class FakeChild:
    def __init__(self):
        self.pid = os.getpid()

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0

    def terminate(self):
        pass

    kill = terminate


def _install_engine(engine, px):
    E = engine.Engine
    original_disconnect = E.disconnect

    def _spawn(self, ip, host, auth_file=None):
        self._demo_next = {'ip': ip, 'name': host}
        return FakeChild(), os.path.join(paths.STATE_DIR, 'demo.out')

    def _wait_listening(self, child, out_path, seconds=20):
        time.sleep(0.6)
        nxt = getattr(self, '_demo_next', None) or {}
        self._demo_rec = {'pid': child.pid, 'ip': nxt.get('ip'),
                          'name': nxt.get('name'), 'since': time.time(),
                          'host': self.listen_host(), 'port': self.port}
        self._demo_bytes = [0, 0]
        self._demo_at = time.time()
        return self._demo_rec

    def running(self):
        return getattr(self, '_demo_rec', None)

    def disconnect(self, quiet=False):
        self._demo_rec = None
        return original_disconnect(self, quiet)

    def traffic(self):
        rec = self.running()
        if not rec:
            return None
        now = time.time()
        dt = max(0.0, now - getattr(self, '_demo_at', now))
        self._demo_at = now
        down = random.uniform(20_000, 900_000)
        up = random.uniform(4_000, 120_000)
        b = self._demo_bytes
        b[0] += int(up * dt)
        b[1] += int(down * dt)
        return {'live': True, 'up': b[0], 'down': b[1], 'upRate': up,
                'downRate': down, 'since': rec['since'], 'stale': False}

    def hosts(self):
        rec = self.running()
        if not rec:
            return None
        now = time.time()
        names = [('www.google.com', 'chrome.exe'), ('web.telegram.org', 'Telegram.exe'),
                 ('github.com', 'chrome.exe'), ('api.spotify.com', 'Spotify.exe'),
                 ('discord.com', 'Discord.exe'), ('www.youtube.com', 'chrome.exe')]
        rows = [{'host': h, 'app': a, 'pid': 1000 + i, 'up': 2000 * (i + 1),
                 'down': 90_000 * (i + 1), 'hits': 3 + i, 'live': i % 2,
                 'first': rec['since'], 'last': now - i}
                for i, (h, a) in enumerate(names)]
        return {'live': True, 'rows': rows, 'total': len(rows),
                'since': rec['since'], 'at': now, 'every': px.LEDGER_EVERY}

    def ask_exit(self, server, creds, timeout=6):
        ip, host = px.read_config(server.path)
        if not host:
            raise OSError('not pinned')
        user, _password = creds[self.auth_file_for(server)]
        time.sleep(random.uniform(0.15, 1.1))
        if 'refused' in (user or '').lower():
            raise OSError(engine.REFUSED)
        if random.random() < 0.22:
            raise OSError('timed out')
        return random.uniform(0.25, 1.6), ip, host

    def tcp_ping(ip, port=443, timeout=4, bind=None):
        time.sleep(random.uniform(0.02, 0.15))
        if random.random() < 0.15:
            raise OSError('timed out')
        return random.uniform(0.045, 0.32)

    def verify(self, timeout=15):
        time.sleep(0.5)
        info = self.exit_info or {}
        rec = self.running() or {}
        return {'ip': info.get('ip') or rec.get('ip'),
                'country': (info.get('country') or '').lower(), 'colo': 'DEMO'}

    def current_ip(self, timeout=8):
        return {'ip': HOME_IP, 'country': 'ir'}

    def lan_clients(self):
        return []

    E._spawn = _spawn
    E._wait_listening = _wait_listening
    E.running = running
    E.disconnect = disconnect
    E.traffic = traffic
    E.hosts = hosts
    E.ask_exit = ask_exit
    E.tcp_ping = staticmethod(tcp_ping)
    E.verify = verify
    E.current_ip = current_ip
    E.lan_clients = lan_clients


# ---------------------------------------------------------- the providers

def _install_providers(surfshark, windscribe):
    def ss_servers(timeout=None, wait=True):
        if wait:
            time.sleep(0.8)
        out = []
        for country, code, place, name in SURFSHARK:
            for n in ('', '-v2'):
                host = f'{country}-{code}{n}.prod.surfshark.com'
                out.append({'hostname': host, 'country': country, 'code': code,
                            'place': place, 'countryName': name,
                            'load': random.randint(5, 80)})
        return out

    def ws_servers(*a, wait=True, **k):
        if wait:
            time.sleep(0.8)
        out = []
        for country, city, nick in WINDSCRIBE:
            for i in (1, 2):
                out.append({'country': country, 'city': nick, 'code': city,
                            'hostname': f'{country}-{city}-{i:03d}.totallyacdn.com',
                            'nick': '', 'load': random.randint(5, 80),
                            'gbps': 10 if i == 1 else 1, 'p2p': True,
                            'premium': country not in ('de', 'nl', 'fr', 'gb', 'us', 'ca', 'ch', 'tr', 'ro', 'no'),
                            'health': random.randint(5, 80)})
        return out

    def begin_login(username, password):
        time.sleep(0.4)
        return {'token': 'demo-token', 'captcha': None}

    def finish_login(username, password, token, solution, *a, **k):
        time.sleep(0.6)
        name = (username or 'demo').strip().lower()
        return {'session_auth_hash': f'demo-session-{name}', 'username': name,
                'premium': True, 'plan': account_status(None)}

    def proxy_credentials(session_auth_hash):
        name = str(session_auth_hash or '').replace('demo-session-', '') or 'demo'
        return (f'{name}-proxy', 'demo-password')

    def account_status(session_auth_hash):
        # Pro, so the demo's fleet is the one it already seeds.
        return {'premium': True, 'status': 1, 'used': 0, 'max': -1,
                'reset': '', 'expires': '', 'at': int(time.time())}

    surfshark.servers = ss_servers
    windscribe.servers = ws_servers
    windscribe.begin_login = begin_login
    windscribe.finish_login = finish_login
    windscribe.proxy_credentials = proxy_credentials
    windscribe.account_status = account_status


def _install_firefox(firefox):
    """Firefox VPN without Mozilla: a made-up list, addresses and pass."""
    def servers(timeout=None, include_locked=True):
        return [{'country': code, 'name': name, 'city': city,
                 'host': f'{short}1.m1.fastly-masque.net', 'port': 2499,
                 'locked': code not in ('de', 'nl', 'us')}
                for code, name, city, short in FIREFOX]

    def _fresh(force=False, margin=0):
        quota = {'limit': 50 * 1024 ** 3, 'remaining': 41 * 1024 ** 3,
                 'reset': '2027-01-01T00:00:00Z'}
        firefox._write_private(firefox.AUTH_FILE, 'bearer\ndemo-pass\n')
        firefox._save_state(exp=time.time() + 600, at=int(time.time()), quota=quota)
        return firefox.state()

    firefox.servers = servers
    firefox.resolve = lambda host, timeout=8: fake_ip(host)
    firefox.complete = lambda session: {'refresh': 'demo-refresh'}
    firefox.activate = lambda refresh: (firefox.save_account(refresh), _fresh())[1]
    firefox.ensure_pass = _fresh
    firefox.touch = lambda: None


def _seed_firefox(firefox, accounts, pin):
    """One Firefox account, signed in and with its servers pinned, so the
    demo opens with it. Once: the marker says it was done, and a person who
    removed it is not given it back."""
    import json
    assert paths.DEMO, 'the demo seeds only its own folder'
    mark = os.path.join(paths.STATE_DIR, 'demo-firefox.json')
    if os.path.isfile(mark):
        return
    account = accounts.put(accounts.FIREFOX, 'Firefox demo',
                           'demo-firefox@example.test',
                           proxy=('refresh', 'demo-refresh'))
    if accounts.is_active(account):
        firefox.activate('demo-refresh')
    firefox.write_configs(dest=pin.out_dir())
    # A demo that has been used already remembers which providers the list
    # is drawn from; the new one has to be among them to be seen.
    path = os.path.join(paths.STATE_DIR, 'settings.json')
    try:
        with open(path, encoding='utf-8') as f:
            saved = json.load(f)
        if isinstance(saved.get('providers'), list) and 'firefox' not in saved['providers']:
            saved['providers'].append('firefox')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(saved, f, indent=2)
    except (OSError, ValueError):
        pass
    with open(mark, 'w', encoding='utf-8') as f:
        json.dump({'version': 1}, f)


# ---------------------------------------------------------------- pinning

REMOTE = re.compile(r'^remote\s+\S+(\s+\d+)?', re.M)


def pin_file(folder, name, out):
    """Write one config's pinned copy into out, with a made-up address.
    Returns (written name, address, port)."""
    host = re.sub(r'(_tcp)?\.ovpn$', '', name)
    host = host.split('.ws.')[-1] if '.ws.' in host else host
    ip = fake_ip(host)
    with open(os.path.join(folder, name), encoding='utf-8', errors='replace') as f:
        text = f.read()
    port_m = REMOTE.search(text)
    port_s = (port_m.group(1) or ' 443').strip() if port_m else '443'
    body = REMOTE.sub(f'remote {ip} {port_s}', text, count=1) \
        if port_m else text + f'\nremote {ip} 443\n'
    stamp = time.strftime('%Y-%m-%d %H:%M')
    head = (f'# pinned by Relay demo on {stamp} - made-up address\n'
            f'#   {host} -> {ip}\n')
    written = name[:-5] + f'_{ip}.ovpn'
    with open(os.path.join(out, written), 'w', encoding='utf-8', newline='\n') as f:
        f.write(head + body)
    return written, ip, int(port_s) if port_s.isdigit() else 443


def _install_pin(pin, sweep):

    class DemoPin(pin.Pin):
        def blockers(self, folder, out, route, port, quick=False):
            if not sweep.configs_in(folder):
                return [{'say': f'Nothing waiting in {folder}.'}]
            return []

        def _run(self, folder, out, route, port, max_ips, test, emit):
            try:
                os.makedirs(out, exist_ok=True)
                names = sweep.configs_in(folder)
                self.total = len(names)
                self.route = 'direct'
                emit({'phase': 'route', 'via': 'direct'})
                emit({'phase': 'resolving', 'done': 0, 'total': self.total,
                      'route': 'direct'})
                for name in names:
                    if self.stopping:
                        return self._finish(emit, cancelled=True)
                    time.sleep(0.05)
                    written, ip, port_n = pin_file(folder, name, out)
                    outcome = 'reachable' if random.random() < 0.85 else 'unreachable'
                    self._result(emit, name, written, outcome, ip=ip, port=port_n)
                self._finish(emit)
            except Exception as e:      # the demo should say, not hang
                self._finish(emit, error=str(e))

    pin.Pin = DemoPin

    class DemoSweep(sweep.Sweep):
        def start(self, *a, **k):
            return {'ok': False, 'error': 'Timing every exit through the '
                    'full test is not part of the demo. Test reach on the '
                    'Servers screen works.'}

    sweep.Sweep = DemoSweep


# ------------------------------------------------------------- the api

def install_api(Api, accounts):
    """The few Api methods that would touch Windows or the outside."""

    def fixLanShareFirewall(self):
        return {'ok': True}

    def demoAccounts(self):
        return {'ok': True, 'accounts': ACCOUNTS}

    def firefoxSignIn(self, label=''):
        # Mozilla's page is a window of its own; the demo has nothing to show
        # in it, so the sign-in is simply over.
        time.sleep(0.8)
        return self._fx_finish('0' * 64, 'demo-firefox@example.test', label)

    Api.firefoxSignIn = firefoxSignIn
    Api.fixLanShareFirewall = fixLanShareFirewall
    Api.demoAccounts = demoAccounts


def install():
    """Swap the outward-facing parts for stand-ins. Called once, before the
    engine or the window exist."""
    import accounts
    import engine
    import firefox
    import oneinstance
    import pin
    import surfshark
    import sweep
    import tun
    import windscribe
    import winproxy
    px = engine.px

    winproxy.SystemProxy = FakeSystemProxy
    tun.Tun = FakeTun
    tun.available = lambda *a, **k: True
    tun.is_admin = lambda *a, **k: True
    oneinstance.MUTEX = 'Local\\RelayDemo.SingleInstance'
    oneinstance.EVENT = 'Local\\RelayDemo.ShowWindow'
    _install_engine(engine, px)
    _install_providers(surfshark, windscribe)
    _install_pin(pin, sweep)
    _install_multi()
    _install_firefox(firefox)
    os.makedirs(paths.STATE_DIR, exist_ok=True)
    _seed(surfshark, windscribe, pin, sweep)
    _seed_firefox(firefox, accounts, pin)


def _install_multi():
    """Multi connection's workers, as records in memory with made-up
    traffic. Nothing listens: the demo shows the list, not a proxy."""
    import multi
    live = {}

    def _launch(self, ip, host, port, auth):
        time.sleep(0.4)
        child = FakeChild()
        live[int(port)] = {'pid': -int(port), 'host': paths.LOOPBACK_HOST,
                           'port': str(port), 'ip': ip, 'name': host,
                           'since': time.strftime('%Y-%m-%d %H:%M:%S'),
                           'at': time.time()}
        child.pid = -int(port)
        return child, None

    def _record(self, port):
        return live.get(int(port))

    def _kill(self, rec):
        live.pop(int(rec['port']), None)

    def _traffic(self, port):
        rec = live.get(int(port))
        if not rec:
            return None
        age = time.time() - rec['at']
        down = 180000 + 90000 * math.sin(age / 3 + int(port))
        up = 22000 + 9000 * math.cos(age / 4 + int(port))
        return {'at': time.time(), 'up': int(age * 21000),
                'down': int(age * 170000), 'up_bps': up, 'down_bps': down}

    multi.Multi._launch = _launch
    multi.Multi._record = _record
    multi.Multi._kill = _kill
    multi.Multi._traffic = _traffic


def _seed(surfshark, windscribe, pin, sweep):
    """The demo's own servers, pinned and ready, written again whenever the
    fleet above changes. Only ever inside the demo's data folder."""
    import json
    import shutil
    import tempfile
    assert paths.DEMO, 'the demo seeds only its own folder'
    mark = os.path.join(paths.STATE_DIR, 'demo-fleet.json')
    try:
        with open(mark, encoding='utf-8') as f:
            if json.load(f).get('version') == FLEET_VERSION:
                return
    except (OSError, ValueError):
        pass
    root = os.path.abspath(paths.DATA_DIR)
    out = pin.out_dir()
    for folder in (out, surfshark.CONFIG_DIR, windscribe.CONFIG_DIR):
        here = os.path.abspath(folder)
        if os.path.isdir(here) and os.path.commonpath([here, root]) == root:
            for name in os.listdir(here):
                if name.endswith('.ovpn'):
                    os.remove(os.path.join(here, name))
    os.makedirs(out, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix='relay-demo-')
    try:
        ss_dir = os.path.join(tmp, 'ss')
        ws_dir = os.path.join(tmp, 'ws')
        real_ss, real_ws = surfshark.servers, windscribe.servers
        surfshark.servers = lambda *a, **k: real_ss(wait=False)
        windscribe.servers = lambda *a, **k: real_ws(wait=False)
        try:
            surfshark.write_configs(dest=ss_dir)
            windscribe.write_configs(dest=ws_dir)
        finally:
            surfshark.servers, windscribe.servers = real_ss, real_ws
        for folder in (ss_dir, ws_dir):
            for name in sweep.configs_in(folder):
                pin_file(folder, name, out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    with open(mark, 'w', encoding='utf-8') as f:
        json.dump({'version': FLEET_VERSION}, f)
