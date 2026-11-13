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

# A small fleet, in each provider's own naming.
SURFSHARK = [
    ('de', 'fra', 'Frankfurt', 'Germany'), ('de', 'ber', 'Berlin', 'Germany'),
    ('nl', 'ams', 'Amsterdam', 'Netherlands'), ('fr', 'par', 'Paris', 'France'),
    ('uk', 'lon', 'London', 'United Kingdom'), ('tr', 'ist', 'Istanbul', 'Turkey'),
    ('ae', 'dub', 'Dubai', 'United Arab Emirates'), ('us', 'nyc', 'New York', 'United States'),
    ('us', 'lax', 'Los Angeles', 'United States'), ('ca', 'tor', 'Toronto', 'Canada'),
    ('se', 'sto', 'Stockholm', 'Sweden'), ('ch', 'zur', 'Zurich', 'Switzerland'),
    ('jp', 'tok', 'Tokyo', 'Japan'), ('sg', 'sng', 'Singapore', 'Singapore'),
    ('am', 'evn', 'Yerevan', 'Armenia'), ('fi', 'hel', 'Helsinki', 'Finland'),
]
WINDSCRIBE = [
    ('de', 'fra', 'Frankfurt'), ('nl', 'ams', 'Amsterdam'), ('fr', 'par', 'Paris'),
    ('gb', 'lon', 'London'), ('tr', 'ist', 'Istanbul'), ('us', 'nyc', 'New York'),
    ('ca', 'tor', 'Toronto'), ('ch', 'zrh', 'Zurich'), ('ro', 'buh', 'Bucharest'),
    ('no', 'osl', 'Oslo'), ('hk', 'hkg', 'Hong Kong'), ('es', 'mad', 'Madrid'),
]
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

    def _spawn(self, ip, host, auth_file=None, tunnel=None):
        self._demo_next = {'ip': ip or tunnel, 'name': host or 'your server'}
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
    def ss_servers(timeout=None):
        time.sleep(0.8)
        out = []
        for country, code, place, name in SURFSHARK:
            for n in ('', '-v2'):
                host = f'{country}-{code}{n}.prod.surfshark.com'
                out.append({'hostname': host, 'country': country, 'code': code,
                            'place': place, 'countryName': name,
                            'load': random.randint(5, 80)})
        return out

    def ws_servers(*a, **k):
        time.sleep(0.8)
        out = []
        for country, city, nick in WINDSCRIBE:
            for i in (1, 2, 3):
                out.append({'country': country, 'city': nick, 'code': city,
                            'hostname': f'{country}-{i:03d}.totallyacdn.com',
                            'nick': nick, 'load': random.randint(5, 80),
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
                'premium': True}

    def proxy_credentials(session_auth_hash):
        name = str(session_auth_hash or '').replace('demo-session-', '') or 'demo'
        return (f'{name}-proxy', 'demo-password')

    surfshark.servers = ss_servers
    windscribe.servers = ws_servers
    windscribe.begin_login = begin_login
    windscribe.finish_login = finish_login
    windscribe.proxy_credentials = proxy_credentials


# ---------------------------------------------------------------- pinning

def _install_pin(pin, sweep):
    REMOTE = re.compile(r'^remote\s+\S+(\s+\d+)?', re.M)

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
                    host = re.sub(r'(_tcp)?\.ovpn$', '', name)
                    host = host.split('.ws.')[-1] if '.ws.' in host else host
                    ip = fake_ip(host)
                    with open(os.path.join(folder, name), encoding='utf-8',
                              errors='replace') as f:
                        text = f.read()
                    port_m = REMOTE.search(text)
                    port_s = (port_m.group(1) or ' 443').strip() if port_m else '443'
                    body = REMOTE.sub(f'remote {ip} {port_s}', text, count=1) \
                        if port_m else text + f'\nremote {ip} 443\n'
                    stamp = time.strftime('%Y-%m-%d %H:%M')
                    head = (f'# pinned by Relay demo on {stamp} - made-up address\n'
                            f'#   {host} -> {ip}\n')
                    written = name[:-5] + f'_{ip}.ovpn'
                    with open(os.path.join(out, written), 'w', encoding='utf-8',
                              newline='\n') as f:
                        f.write(head + body)
                    outcome = 'reachable' if random.random() < 0.85 else 'unreachable'
                    self._result(emit, name, written, outcome, ip=ip,
                                 port=int(port_s) if port_s.isdigit() else 443)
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
    """The few Api methods that reach a server of their own."""

    def testTunnel(self):
        time.sleep(1.2)
        return {'ok': True, 'demo': True, **(self.tunnelPlan() or {})}

    def fixLanShareFirewall(self):
        return {'ok': True}

    def _through_tunnel(self, country, mode, provider=None, only=None, city=None):
        progress = lambda p: self._emit('Progress', p)
        if mode == 'tunnel':
            progress({'phase': 'starting'})
            child, out = self._engine._spawn(None, None, tunnel='203.0.113.7')
            self._engine._wait_listening(child, out)
            self._engine.child = child
            self._engine._engage(progress, keep=None, watch=child.pid)
            self._engine.exit_info = {'ip': '203.0.113.7', 'host': 'your server',
                                      'country': 'de', 'city': 'Frankfurt',
                                      'provider': 'tunnel', 'answered': 0.4,
                                      'pid': child.pid, 'since': time.time()}
            return self._engine.status()
        return self._engine.connect(country, progress, provider=provider,
                                    only=only, city=city)

    def demoAccounts(self):
        return {'ok': True, 'accounts': ACCOUNTS}

    Api.testTunnel = testTunnel
    Api.fixLanShareFirewall = fixLanShareFirewall
    Api._through_tunnel = _through_tunnel
    Api.demoAccounts = demoAccounts


def install():
    """Swap the outward-facing parts for stand-ins. Called once, before the
    engine or the window exist."""
    import engine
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
    os.makedirs(paths.STATE_DIR, exist_ok=True)
