"""What the window actually drives: find an exit, hold it, put the machine back.

Everything protocol-shaped is borrowed from ovpn-proxy.py rather than
reimplemented - the certificate check, the missing SNI, the CONNECT probe.
That file is the thing that was measured and argued over; this one only
decides which exit to ask and what to tell the user while it waits.

The one thing deliberately not reused is pick_live(). It prints to stdout and
calls die(), which exits the process - correct for a command line, useless
behind a window that has to stay up and say what went wrong. So the choosing
is done here, over the same primitives, with progress going to a callback
instead of a terminal.
"""

import concurrent.futures as cf
import importlib.util
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.request

import accounts
import guard
import nordvpn
import firefox
import paths
import surfshark
import split
import tun
import windscribe
from sweep import CREATE_NO_WINDOW, _ps_array, _ps_string
from countries import CITIES, aliases, canon, city_name, continent, country_name

HERE = paths.APP_DIR
ROOT = paths.DATA_DIR


def load_proxy_module():
    """ovpn-proxy.py has a dash in its name, so it cannot be imported the
    ordinary way. Loaded rather than reimplemented: it is the file that was
    measured and argued over, and a second copy of that logic would drift."""
    if not os.path.isfile(paths.PROXY_PY):
        raise FileNotFoundError(paths.PROXY_PY)
    spec = importlib.util.spec_from_file_location('ovpn_proxy', paths.PROXY_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    paths.point_proxy_module_at_data(mod)
    return mod


px = load_proxy_module()

# Pulled out of the filename, which is where the tunnel sweep recorded how
# long that exit took to answer: "01.8s-no-osl.prod.surfshark.com_tcp_1.2.3.4"
#
# `ws` beside `prod` is Windscribe, whose exits arrive as a JSON list of
# hostnames rather than as downloaded configs and are written into the same
# shape on the way in - "us-dal.ws.us-central-117.totallyacdn.com_1.2.3.4".
# Everything downstream of the filename then works on either provider: the
# catalogue, the racing, the re-pinning, the one-per-city dedupe.
#
# `nv` is NordVPN, written already pinned from a list that carries addresses
# - "de-ber.nv.de1665.proxy.nordvpn.com_187.13.7.17" (app/nordvpn.py).
#
# `fx` is Firefox VPN, written the same way - "de-muc.fx.muc139.m1.fastly-
# masque.net_23.235.42.8" (app/firefox.py).
CONFIG = re.compile(r'^(?:(\d+\.\d+)s-)?([a-z]{2})-([a-z]{3})\.(?:prod|ws|nv|fx)\.',
                    re.I)

# The port the proxy sits on. 8877 rather than 8899, which is what the command
# line half of this repo uses for a second proxy beside somebody's own: the two
# are meant to be able to run at the same time, and sharing a number meant that
# starting the app while a terminal proxy was up failed with "address already
# in use" and no obvious cause.
DEFAULT_PORT = 8877

# What the last reachability test found, kept between runs: an exit that
# was refused an hour ago is worth showing as refused now, rather than
# making somebody find out again.
REACH_PATH = os.path.join(paths.STATE_DIR, 'reach.json')

# What a 407 comes back as. ovpn-proxy.py raises it in two places and this
# file has to recognise it, so it is written down once rather than matched on
# a sentence somebody could reasonably reword. It is the difference between
# "this exit is busy" and "this account is being turned away", which are the
# two things the page most needs told apart.
REFUSED = 'no proxy for this account'

# How long a failure is believed. Filtering on this line moves week to week,
# and a country marked blocked by a test from three weeks ago is a country
# nobody tries again - so after this an old "no" goes back to "not asked".
FORGET_FAILURES_AFTER = 7 * 24 * 3600


def failure_kind(why):
    """One exit's failure, as one of the few things it can mean here:
    'refused' (the account), 'filtered' (this line), 'timed out' (this line,
    or the exit being down - the two look the same from here), or 'other'."""
    why = (why or '').lower()
    if REFUSED in why:
        return 'refused'
    if 'filtered' in why:
        return 'filtered'
    if 'timed out' in why or 'timeout' in why:
        return 'timed out'
    return 'other'


def failures_said(kinds):
    """{'timed out': 6, 'filtered': 2} as "6 timed out, 2 filtered", the
    commonest first."""
    return ', '.join(f'{n} {k}' for k, n in sorted(
        kinds.items(), key=lambda x: (-x[1], x[0])) if n)


def clean_port(value):
    """A port or a sentence saying why not.

    Refused out loud rather than snapped quietly back to 8877: this number is
    typed by a person who has a reason for it - something else already holds
    the default - and a field that accepts 88999 and silently keeps 8877 is a
    field that lies about where the app is listening.
    """
    text = str(value if value is not None else '').strip()
    if not text:
        # An empty field means "whatever it was meant to be", not "port
        # nothing" - which is what makes clearing it the way back to 8877.
        return DEFAULT_PORT
    try:
        port = int(text)
    except ValueError:
        raise RuntimeError('That is not a port. Type a number '
                           'between 1024 and 65535.')
    if port > 65535:
        raise RuntimeError('Ports stop at 65535.')
    if port < 1:
        raise RuntimeError('That is not a port. Type a number '
                           'between 1024 and 65535.')
    if port < 1024:
        # Not forbidden by Windows, but every one of them belongs to something
        # that expects to be found there, and a browser pointed at a proxy on
        # 80 is a confusion nobody debugs on the first day.
        raise RuntimeError('Anything below 1024 already belongs to something '
                           'else. Pick a port from 1024 up.')
    return port


def city_key(name):
    """One city, one key, whatever each provider's filename calls it.

    Warsaw is `waw` to one and `war` to the other; Prague is `prg` and `pra`;
    Marseille `mrs` and `mar`. Twenty-four of a hundred and eighty city rows
    were the same place listed twice, each holding half its servers and
    neither saying the other existed - the United Kingdom problem again, one
    level down and twenty-four times over.

    The name is what both agree on, so the name is the identity. Squashed to
    letters and digits because it has to survive being a code in a picker.
    """
    return re.sub(r'[^a-z0-9]', '', (name or '').lower()) or 'x'


_PLACES = {'stamp': None, 'names': {}}


def place_names():
    """What each provider calls a city code, from the notes its own list came
    with: {('surfshark', 'ar-bua'): 'Buenos Aires', ...}.

    The table in countries.py names the codes somebody thought to add, and a
    code it lacked was shown as itself - Buenos Aires read "BUA" and sat in
    the list apart from Windscribe's Buenos Aires, each holding half the
    city. Seven cities were like that. Both providers already say the name:
    Surfshark beside every host it lists, Windscribe beside every server -
    so a server whose own note is missing can borrow the name from another
    server in the same city.

    Read again only when either file changes, because every row of the list
    asks.
    """
    files = (('surfshark', surfshark.META_PATH),
             ('windscribe', windscribe.META_PATH),
             ('nordvpn', nordvpn.META_PATH),
             ('firefox', firefox.META_PATH))
    stamp = []
    for _, path in files:
        try:
            stamp.append(os.path.getmtime(path))
        except OSError:
            stamp.append(None)
    stamp = tuple(stamp)
    if stamp == _PLACES['stamp']:
        return _PLACES['names']
    names = {}
    for who, path in files:
        try:
            with open(path, encoding='utf-8') as f:
                got = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(got, dict):
            continue
        if who == 'surfshark':
            got = got.get('servers')
            if not isinstance(got, dict):
                continue
        for host, note in got.items():
            if not isinstance(note, dict):
                continue
            place = note.get('place') or note.get('city')
            head = str(host).split('.', 1)[0].lower()
            if place and isinstance(place, str) and '-' in head:
                names.setdefault((who, head), place.strip())
    _PLACES['stamp'], _PLACES['names'] = stamp, names
    return names


def place_of(server, note=None):
    """The name of the city one exit is in, from the best source there is.

    Its own note first - Windscribe's name for that very server. Then the
    table, whose names are the ones the two providers were lined up on. Then
    whatever either provider's notes call that code on another server, and
    only when nothing anywhere knows, the code itself.
    """
    if note and note.get('city'):
        name = note['city']
    else:
        code = (server.city or '').lower()
        name = CITIES.get(code)
        if not name:
            head = windscribe.config_stem(server.file).split('.', 1)[0].lower()
            name = place_names().get((server.provider, head)) or city_name(code)
    return SAME_CITY.get(name, name)


# One city the two providers name differently, so it would be listed twice,
# each half on its own. Found by comparing every city both name, 2026-11-14.
SAME_CITY = {'New Delhi': 'Delhi'}

def port_holder(port, host='127.0.0.1'):
    """Whether anything already has that port, and our own record of it if
    the thing holding it is one of ours.

    A bind rather than a connect: something that has the port but is not
    accepting - a half-dead worker, a socket in the wrong state - refuses a
    connect and would read as free, and then the move onto it fails with
    nothing on screen to explain it. SO_REUSEADDR is deliberately not set;
    on Windows it makes a bind succeed over a port already in use, which is
    the one answer this must never give.
    """
    sock = socket.socket()
    try:
        sock.bind((host, int(port)))
        return None
    except OSError:
        return px.read_state(port) or {}
    finally:
        sock.close()


def program_on(port):
    """The full path of the program listening on this local port, or None.

    For the adapter: a proxy of the person's own that the exits are reached
    through has to go around the adapter, or its own way out - to its
    server abroad - would be carried back into it and round again.
    """
    if os.name != 'nt':
        return None
    try:
        pid = px._read_tcp_table().get(int(port))
    except Exception:
        return None
    if not pid:
        return None
    try:
        import ctypes
        from ctypes import wintypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not h:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = wintypes.DWORD(1024)
            if ctypes.windll.kernel32.QueryFullProcessImageNameW(
                    h, 0, buf, ctypes.byref(n)):
                return buf.value
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        return None
    return None


def provider_of(name):
    """Which provider a config filename came from. The mark in the middle of
    the name is the only place it is written down."""
    if windscribe.is_windscribe(name):
        return accounts.WINDSCRIBE
    if nordvpn.is_nordvpn(name):
        return accounts.NORDVPN
    if firefox.is_firefox(name):
        return accounts.FIREFOX
    return accounts.SURFSHARK


def auth_file_of(provider, default):
    """The credentials file a provider's exits are opened with."""
    if provider == accounts.WINDSCRIBE:
        return windscribe.AUTH_FILE
    if provider == accounts.NORDVPN:
        return nordvpn.AUTH_FILE
    if provider == accounts.FIREFOX:
        return firefox.AUTH_FILE
    return default


class Server:
    __slots__ = ('path', 'file', 'seconds', 'country', 'city', 'provider')

    def __init__(self, path, file, seconds, country, city):
        self.path, self.file = path, file
        self.seconds, self.country, self.city = seconds, country, city
        # Read off the filename, which is the only place it is written down -
        # and the same fact that decides which credential opens the exit and
        # whether a bare 200 from it can be believed.
        self.provider = provider_of(file)


# -- sharing it on the Wi-Fi -------------------------------------------------
#
# "Share on Wi-Fi" is two things that have to agree. The worker has to listen
# on more than the loopback (paths.worker_argv, Engine.set_lan_share), and
# Windows Firewall has to let another device reach that port, which it does
# not by default: an unknown inbound TCP port is dropped without a word, and
# from the phone's side that looks exactly like the proxy being down.
#
# The rule is as narrow as it can be made and still do the job:
#
#     inbound, TCP, this port only, from the local subnet only,
#     on Private networks only.
#
# Not "Any" remote address, because a rule that works on a hotel's Wi-Fi is
# an open proxy on a hotel's Wi-Fi. Not the Public profile, because Windows
# puts every network it does not recognise there and the person has not said
# that this one is theirs; where the network is Public the answer is to say
# so and let them decide to call it Private, not to widen the rule until it
# works. And the firewall itself, and every rule that is not ours by exact
# name, is left exactly as it was.
#
# Adding it needs administrator rights, so one UAC prompt, through the same
# elevated-PowerShell pattern the sweep and the adapter use.

FIREWALL_RULE = 'Relay LAN share ({port})'
FIREWALL_STATES = ('ok', 'missing', 'public-network', 'unknown')

# Adapters that are not "the Wi-Fi": the adapter this app creates, Hyper-V and
# WSL's switches, VM hosts, other VPNs. An address on one of those would be
# offered to the person as the thing to type into the phone, and a phone can
# never reach it. ("Local Area Connection*" is Windows' own name for the
# virtual Wi-Fi Direct adapters behind Mobile Hotspot.)
VIRTUAL_ADAPTERS = re.compile(
    r'relaytun|sing-?tun|\btun\d*\b|local area connection\*|vethernet|hyper-v|wsl|virtualbox|vmware|vmnet|'
    r'loopback|bluetooth|\btap\b|tap-|tailscale|wireguard|zerotier|docker|'
    r'npcap|openvpn|tunnel|vpn|isatap|teredo', re.I)


# And a password, which the firewall cannot give. "From the local subnet"
# is everyone on a cafe's Wi-Fi, so sharing cannot be turned on without one:
# devices give it as the proxy password (HTTP) or the SOCKS5 password, and
# the worker refuses anything else (core/ovpn-proxy.py, "who may use it") -
# it will not even start listening beyond the loopback without one.
LAN_PASSWORD_MIN = 8
LAN_PASSWORD_MAX = 128


def lan_password_ok(text):
    """8 to 128 characters of printable ASCII (0x20-0x7E), so a password
    set here can be typed into any phone's proxy screen. The worker's own
    rule, so the two cannot disagree about a password."""
    return px.lan_password_valid(text)


def firewall_rule_name(port):
    return FIREWALL_RULE.format(port=int(port))


def firewall_script(action, port):
    """The PowerShell that adds or removes the rule, as text.

    Built, not run, here - so it can be read and tested without a firewall.
    Only a rule with the exact name is ever touched: no wildcards, so a
    cleanup for port 8877 cannot take out the rule for 8878 or anyone else's.
    """
    port = clean_port(port)
    name = _ps_string(firewall_rule_name(port))
    gone = ('Get-NetFirewallRule -DisplayName ' + name +
            ' -ErrorAction SilentlyContinue | Remove-NetFirewallRule\n')
    if action == 'remove':
        return gone
    if action != 'add':
        raise ValueError(action)
    # Replaced rather than stacked: pressing the switch twice, or a rule left
    # by an older run with a different scope, must end as one rule that says
    # what this says.
    return gone + (
        'New-NetFirewallRule -DisplayName ' + name + ' -Direction Inbound '
        '-Action Allow -Protocol TCP -LocalPort ' + str(port) + ' '
        '-RemoteAddress LocalSubnet -Profile Private -Enabled True '
        "-Description 'Relay: lets devices on your own Wi-Fi use this PC as "
        "their proxy. Removed when Share on Wi-Fi is turned off.' | Out-Null\n")


def firewall_probe_script(port):
    """Reads, never changes: whether our rule is there, and what each
    network adapter with an IPv4 address is - its name, address and whether
    Windows calls its network Private or Public. One call because a
    PowerShell start costs most of a second."""
    port = clean_port(port)
    return (
        "$ErrorActionPreference = 'SilentlyContinue'\n"
        '$name = ' + _ps_string(firewall_rule_name(port)) + '\n'
        '$found = @(Get-NetFirewallRule -DisplayName $name)\n'
        '$good = $false\n'
        'foreach ($r in $found) {\n'
        '  $pf = $r | Get-NetFirewallPortFilter\n'
        '  if ("$($r.Enabled)" -eq "True" -and "$($r.Direction)" -eq "Inbound" '
        '-and "$($r.Action)" -eq "Allow" -and "$($pf.Protocol)" -eq "TCP" '
        '-and "$($pf.LocalPort)" -eq "' + str(port) + '") { $good = $true }\n'
        '}\n'
        '$ads = @(Get-NetIPAddress -AddressFamily IPv4 | '
        "Where-Object { $_.IPAddress -notlike '127.*' } | ForEach-Object {\n"
        '  $p = Get-NetConnectionProfile -InterfaceIndex $_.InterfaceIndex\n'
        '  [pscustomobject]@{ip = $_.IPAddress; alias = $_.InterfaceAlias; '
        'category = "$($p.NetworkCategory)"}\n'
        '})\n'
        '[pscustomobject]@{rule = $good; found = ($found.Count -gt 0); '
        'adapters = $ads} | ConvertTo-Json -Compress -Depth 4\n')


def usable_lan_adapters(adapters):
    """[(address, alias, category)] for the addresses worth giving to a phone:
    private IPv4 on a real adapter. Not loopback, not link-local (what an
    adapter gives itself when it has no network), not CGNAT (a VPN's), and not
    anything on an adapter that is plainly virtual. The Wi-Fi first."""
    out = []
    for a in adapters or []:
        try:
            ip = ipaddress.ip_address(str(a.get('ip', '')))
        except ValueError:
            continue
        alias = str(a.get('alias') or '')
        if (ip.version != 4 or not ip.is_private or ip.is_loopback
                or ip.is_link_local
                or ip in ipaddress.ip_network('100.64.0.0/10')
                or VIRTUAL_ADAPTERS.search(alias)):
            continue
        out.append((str(ip), alias, str(a.get('category') or '')))
    out.sort(key=lambda t: 0 if re.search(r'wi-?fi|wlan|wireless', t[1], re.I)
             else 1)
    return out


def firewall_verdict(info):
    """'ok' | 'missing' | 'public-network' | 'unknown', from the probe's JSON.

    Public wins over missing: adding the rule on a Public network would
    succeed and still do nothing, because it is scoped to Private, so
    offering to add it would be offering a prompt that cannot help.
    """
    if not isinstance(info, dict):
        return 'unknown'
    adapters = info.get('adapters')
    if isinstance(adapters, dict):                 # ConvertTo-Json of one item
        adapters = [adapters]
    lan = usable_lan_adapters(adapters)
    if not lan:
        return 'unknown'
    kinds = {c.lower() for _, _, c in lan if c}
    if kinds and kinds <= {'public'}:
        return 'public-network'
    return 'ok' if info.get('rule') else 'missing'


_PROBE = {'at': 0.0, 'port': None, 'info': None}
PROBE_FRESH = 4.0


def probe_network(port, fresh=False):
    """The probe's answer as a dict, or None if PowerShell would not say.
    Held for a few seconds so a window that asks twice a second does not
    start PowerShell twice a second."""
    if os.name != 'nt':
        return None
    if (not fresh and _PROBE['port'] == port
            and time.time() - _PROBE['at'] < PROBE_FRESH):
        return _PROBE['info']
    info = None
    try:
        done = subprocess.run(
            ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass',
             '-Command', firewall_probe_script(port)],
            capture_output=True, text=True, timeout=25,
            creationflags=CREATE_NO_WINDOW)
        text = (done.stdout or '').strip()
        info = json.loads(text) if text else None
    except (OSError, subprocess.SubprocessError, ValueError):
        info = None
    _PROBE.update(at=time.time(), port=port, info=info)
    return info


def socket_addresses():
    """Private IPv4 addresses of this machine without asking PowerShell: what
    the hostname resolves to, plus the address the default route would use.
    Cannot tell a Wi-Fi from a virtual switch, so it is the fallback."""
    found = []
    try:
        for _, _, _, _, sa in socket.getaddrinfo(
                socket.gethostname(), None, socket.AF_INET):
            found.append(sa[0])
    except OSError:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(('10.255.255.255', 9))   # nothing is sent
            found.append(probe.getsockname()[0])
        finally:
            probe.close()
    except OSError:
        pass
    seen = []
    for ip in found:
        if ip not in seen:
            seen.append(ip)
    return usable_lan_adapters([{'ip': ip, 'alias': '', 'category': ''}
                                for ip in seen])


def run_elevated(script, tag, refused, silent='It did not report back.',
                 timeout=180):
    """Run a PowerShell script as administrator. (ok, message).

    The script is written to a file and run as administrator by a second
    PowerShell started with -Verb RunAs, which is the only way to get a UAC
    prompt - and the only way to learn what happened is a file, since an
    elevated process does not hand its output back (see sweep.py). A prompt
    that is dismissed makes the outer call fail, and is reported as
    `refused`. Shared by the firewall rule here and guard.py's browser
    policies.
    """
    os.makedirs(paths.STATE_DIR, exist_ok=True)
    ps1 = os.path.join(paths.STATE_DIR, f'{tag}.ps1')
    result = os.path.join(paths.STATE_DIR, f'{tag}.result')
    try:
        os.remove(result)
    except OSError:
        pass
    wrapper = (
        "$ErrorActionPreference = 'Stop'\n"
        'try {\n' + script +
        '  Set-Content -LiteralPath ' + _ps_string(result) +
        " -Value 'ok' -Encoding ascii\n"
        '} catch {\n'
        '  Set-Content -LiteralPath ' + _ps_string(result) +
        ' -Value ("error: " + $_.Exception.Message) -Encoding utf8\n'
        '}\n')
    with open(ps1, 'w', encoding='utf-8') as f:
        f.write(wrapper)
    argv = ['-NoProfile', '-ExecutionPolicy', 'Bypass',
            '-WindowStyle', 'Hidden', '-File', ps1]
    try:
        if tun.is_admin():
            subprocess.run(['powershell'] + argv, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=timeout,
                           creationflags=CREATE_NO_WINDOW)
        else:
            raise_it = ('Start-Process powershell -Verb RunAs -Wait '
                        '-WindowStyle Hidden -ArgumentList ' + _ps_array(argv))
            done = subprocess.run(
                ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                 '-Command', raise_it],
                capture_output=True, text=True, timeout=timeout,
                creationflags=CREATE_NO_WINDOW)
            if done.returncode != 0:
                # The one that actually happens: the UAC prompt was dismissed.
                return False, refused
    except (OSError, subprocess.SubprocessError) as e:
        return False, f'could not start it: {e}'
    try:
        with open(result, encoding='utf-8-sig') as f:
            said = f.read().strip()
    except OSError:
        said = ''
    if said == 'ok':
        return True, ''
    if said.startswith('error:'):
        said = said[6:].strip()
    return False, said or silent


def change_firewall(action, port, timeout=180):
    """Add or remove the rule, elevated. (ok, message)."""
    if os.name != 'nt':
        return False, 'Windows Firewall is a Windows thing.'
    try:
        return run_elevated(
            firewall_script(action, port), f'share-{action}',
            refused=('Administrator rights were refused, so '
                     'Windows Firewall was not changed.'),
            silent='Windows Firewall did not report back.', timeout=timeout)
    finally:
        _PROBE['at'] = 0.0



# How many exits of one provider a test handshakes with at the same time, at
# most. A test no longer signs in (Engine.tls_check), so this is no longer
# about the account - it is about the line, which starts dropping new
# connections when a few hundred open in a burst, and about not putting a
# provider's whole fleet in the air at once. Across providers they still run
# side by side: the limit is per provider, not per test.
REACH_PER_PROVIDER = 12

# What a test that signs in asks of one provider at once - the bolt. Every one
# is a login with the account, and a few dozen from one address at once is
# what gets an account locked, so this stays small however high the
# handshake limit above is set.
REACH_PER_PROVIDER_LOGIN = 4

# The second look at the ones that did not answer: how many at once, how long
# each is waited for, and how long the whole of it may take.
SECOND_LOOK_WIDTH = 12
SECOND_LOOK_WAIT = 2.5
SECOND_LOOK_BUDGET = 25.0

# How long a handshake that answered is believed, for deciding whether a bolt
# must look again before it signs in.
ALIVE_FOR = 6 * 3600

# Whether an exit carries, not only answers: CARRY bytes up through it, CARRY_WAIT
# seconds to get them there, and less than CARRY_MIN a second is throttled. Asked
# in relay mode, where it decides: from the server in Iran some exits answer a
# handshake at 186 ms and move nothing bulk at all, and those sat at the top of
# the list in green (2026-12-22). Measured that day through the relay: carrying
# exits 340-370 KB/s on this size, throttled ones 0.
CARRY = 128 << 10
CARRY_WAIT = 6
CARRY_MIN = 32 << 10
REACH_PER_PROVIDER_MAX = 24


def clean_per_provider(n):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return REACH_PER_PROVIDER
    return max(1, min(REACH_PER_PROVIDER_MAX, n))


def provider_gate(pool, per_provider):
    """A context manager per server: holds one of its provider's places.

    None means no limit beyond the run's own width."""
    import contextlib
    if not per_provider:
        return lambda s: contextlib.nullcontext()
    n = clean_per_provider(per_provider)
    sems = {}
    for s in pool:
        key = getattr(s, 'provider', '') or ''
        if key not in sems:
            sems[key] = threading.BoundedSemaphore(n)
    return lambda s: sems.get(getattr(s, 'provider', '') or '',
                              contextlib.nullcontext())

# How fast this app may sign in to a provider with one account. Every probe
# of an exit is a sign-in - a TLS handshake carrying the password - and a
# provider that sees hundreds of them a minute from one address may lock the
# account; the quick timing that asked every country at once did exactly
# that. Forty at once covers a race and a country's test; after that one
# every two seconds, whoever is asking.
SIGNIN_BURST = 40
SIGNIN_EVERY = 2.0

# How long an account turned away everywhere is left alone. Asking again a
# minute later gets the same answer and another few dozen refused sign-ins.
# New credentials - a spare put in use, a password retyped - are a new
# account and are asked straight away.
TURNED_AWAY_FOR = 10 * 60


def _which_account(path):
    """Which account a credentials file holds now, as a digest of it.

    Not the file's name or its time: both of a provider's accounts are put
    in use by writing the same file, so a hold keyed on the file was lost
    the moment the spare was tried - and two accounts turned away would be
    swapped back and forth, eighty sign-ins a press.
    """
    import hashlib
    try:
        with open(path, 'rb') as f:
            return path + ':' + hashlib.sha256(f.read()).hexdigest()[:16]
    except OSError:
        return None


class SignInBudget:
    """A token bucket per credentials file: SIGNIN_BURST at once, then one
    every SIGNIN_EVERY seconds, shared by everything that probes exits."""

    def __init__(self, burst=SIGNIN_BURST, every=SIGNIN_EVERY, limits=None):
        self.burst, self.every = burst, every
        # A stricter pace for some credentials: {path: (burst, every)}.
        # NordVPN's, whose account stops taking sign-ins far sooner than
        # the other two (nordvpn.SIGNIN_BURST).
        self.limits = dict(limits or {})
        self._lock = threading.Lock()
        self._left = {}

    def take(self, key, cancelled=None):
        """Wait for a sign-in's place. False if cancelled while waiting."""
        burst, every = self.limits.get(key, (self.burst, self.every))
        while True:
            with self._lock:
                now = time.monotonic()
                left, at = self._left.get(key, (burst, now))
                left = min(burst, left + (now - at) / every)
                if left >= 1:
                    self._left[key] = (left - 1, now)
                    return True
                self._left[key] = (left, now)
                wait = (1 - left) * every
            if cancelled is not None:
                if cancelled.wait(min(wait, 0.5)):
                    return False
            else:
                time.sleep(min(wait, 0.5))


class Engine:
    """One connection at a time, and always able to say what state it is in."""

    def __init__(self, sysproxy, folder=None, auth_file=None,
                 set_system_proxy=True, port=None, route_with='proxy',
                 split_settings=None, lan_share=False, kill_switch=True,
                 lan_password=None):
        self.sysproxy = sysproxy
        self.folder = folder or paths.servers_dir()
        # Every folder worth looking in, the primary one first. A list rather
        # than a single folder because the two providers arrive by different
        # routes and land in different places - Surfshark's configs are
        # downloaded and pinned, Windscribe's are fetched and pinned - and
        # "use both at once" has to mean something without asking anyone to
        # merge two folders by hand first.
        self.folders = [self.folder]
        # Which providers to offer. None is all of them, which is what an app
        # that has only ever had one provider should keep doing.
        self.providers = None
        # A set of filenames to keep, or None for no such limit. What a
        # folder cannot express: "the places I starred" is a handful of exits
        # from every folder at once, and copying them into a folder of their
        # own to say so would go stale the moment one was re-pinned.
        self.only_files = None
        # What the list shows, narrowed further (the favourites). Unlike
        # only_files it does not limit what can be connected to.
        self.view_files = None
        self.auth_file = auth_file or paths.AUTH_FILE
        # Where it listens. Settable because 8877 is only free until it is
        # not - a second copy of this, a proxy the person already runs, a
        # corporate agent - and a fixed port turns that into an app that
        # cannot connect and cannot say why.
        try:
            self.port = clean_port(port)
        except RuntimeError:
            self.port = DEFAULT_PORT
        # Off, this serves the proxy and leaves Windows alone - for someone
        # who would rather point one browser at the port by hand than have
        # every program on the machine moved at once.
        self.set_system_proxy = set_system_proxy
        # And when it is moved, how: the proxy setting, which a program may
        # ignore, or an adapter, which it cannot. See tun.py.
        self.route_with = route_with if route_with in tun.KINDS else 'proxy'
        # Which connections go around the exit (split.py), as the settings
        # keep it. Carried by whichever of the two is routing Windows.
        self.split = split_settings
        # Whether the proxy is offered to other devices on the Wi-Fi: the
        # worker listens on 0.0.0.0 instead of 127.0.0.1 and an iPhone can
        # set this machine as its HTTP proxy. Off, the port is reachable
        # from this machine alone, which is what it always was.
        self.lan_share = bool(lan_share)
        # What devices on the Wi-Fi give as the proxy password. Handed to
        # the worker in its environment, never on its command line, which
        # `stop` prints and the process table lists.
        self.lan_password = lan_password or None
        # A proxy of the person's own to reach the exits through, as
        # (host, port), or None to dial them straight. Set by the window from
        # the upstream-proxy settings; see the via property.
        self._via = None
        # Where the exits are being judged from: None for this line, or a
        # word naming the upstream relay ('relay-<host>') while it is on.
        # Each has its own reach file - see reach_path.
        self.vantage = None
        # gost, while a connection goes through the upstream relay: the
        # program the adapter has to leave alone. None otherwise.
        self.relay_carrier = None
        self.relay_keep = []
        # "Block internet if the connection drops". On, the machine stays
        # pointed at the worker's port - the proxy setting or the adapter -
        # through a switch to another exit and after the worker dies, so
        # nothing leaks out on the bare line in between; only Disconnect, or
        # quitting, puts it back. See disconnect(hold=) and blocked().
        self.kill_switch = kill_switch is not False
        # Settings -> Connection, WebRTC leak protection: in Tunnel mode,
        # browsers' UDP refused where the split sends them straight out.
        self.webrtc_guard = False
        # Whether a worker is meant to be up: set when a connect succeeds,
        # cleared the moment a disconnect starts. A worker that is gone while
        # this is set went without being asked - which is what the window's
        # watcher looks for.
        self.expected_up = False
        self.tun = tun.Tun(px.alive)
        self.child = None
        self.exit_info = None
        self.lock = threading.Lock()
        self.cancelled = threading.Event()
        self.signins = SignInBudget(limits={
            nordvpn.AUTH_FILE: (nordvpn.SIGNIN_BURST, nordvpn.SIGNIN_EVERY)})
        # {account: when} - turned away everywhere, and taken anywhere, as
        # last found. The account is _which_account() of its file.
        self.turned_away = {}
        self.taken_at = {}
        # Firefox VPN's pass lasts ten minutes; a connection through its
        # exits keeps it renewed for as long as it is up.
        firefox.IN_USE = lambda: str(
            (self.exit_info or {}).get('host') or ''
        ).endswith(paths.FIREFOX_PROXY_SUFFIX)

    @property
    def via(self):
        return self._via

    @via.setter
    def via(self, where):
        """Kept on ovpn-proxy's module too, because the race and the
        reachability test dial exits from this process with its Exit, and
        those have to go the same way the worker will."""
        self._via = tuple(where) if where else None
        px.VIA = self._via

    # -- what there is to connect to --------------------------------------

    def sources(self):
        """The folders to read, primary first and without repeats."""
        out = []
        for folder in [self.folder] + list(self.folders or []):
            if folder and folder not in out:
                out.append(folder)
        return out

    def servers(self):
        """The exits on offer: everything found, less what is filtered out."""
        return [s for s in self.scan()
                if (self.providers is None or s.provider in self.providers)
                and (self.only_files is None or s.file in self.only_files)]

    def shown(self):
        """The exits the list shows: those on offer, less any view filter."""
        return [s for s in self.servers()
                if self.view_files is None or s.file in self.view_files]

    def counts_by_provider(self):
        """How many exits each provider has, whatever is selected.

        Its own method rather than servers() with the filter turned off for a
        moment: the filter is read by a connect racing on another thread, and
        borrowing it to count with is a way to have that race see a provider
        it was told not to offer.
        """
        out = {}
        for s in self.scan():
            out[s.provider] = out.get(s.provider, 0) + 1
        return out

    def scan(self, folders=None):
        """Every config in the folders read (or in `folders`, for a caller
        that needs more than what is on offer - the phone export)."""
        out, seen = [], set()
        for folder in (folders if folders is not None else self.sources()):
            try:
                names = os.listdir(folder)
            except OSError:
                continue
            for name in sorted(names):
                if not name.endswith('.ovpn') or name in seen:
                    # The same config pinned into two folders is one exit, and
                    # counting it twice would weight the race towards it.
                    continue
                m = CONFIG.match(name)
                if not m:
                    continue
                seen.add(name)
                out.append(Server(os.path.join(folder, name), name,
                                  float(m.group(1)) if m.group(1) else None,
                                  # canon, because one provider writes `uk`
                                  # and the other `gb`, and they are one
                                  # country wherever they were pinned.
                                  canon(m.group(2)), m.group(3).lower()))
        return out

    def catalogue(self):
        """Countries, not servers. Ninety-one endpoints is a list nobody
        reads; seventy-five countries is a thing people already have opinions
        about. Which city inside one is our problem, not theirs."""
        found = self.fresh_reach()
        notes = windscribe.meta()
        by_country = {}
        cities = {}
        for s in self.shown():
            note = notes.get(windscribe.config_stem(s.file)) or {}
            # The city is the level Windscribe's own client groups by, and it
            # is the one worth having: "Paris" is a place somebody means,
            # where "fr-030.totallyacdn.com" is an address it happens to be
            # at. The three-letter code comes out of the filename, and the
            # name and nickname out of the notes beside it - so a city still
            # groups correctly when the notes are missing, it just reads as
            # its code.
            key = city_key(place_of(s, note))
            city = cities.setdefault((s.country, key), {
                'code': key, 'country': s.country,
                'name': place_of(s, note),
                'nick': note.get('nick') or '',
                'count': 0, 'tested': 0, 'ok': 0, 'refused': 0, 'ping': None,
                'load': note.get('load'), 'gbps': note.get('gbps'),
                'p2p': note.get('p2p'), 'by': {}})
            city['count'] += 1
            city['by'][s.provider] = city['by'].get(s.provider, 0) + 1
            # The least loaded of the group is the honest figure for a city
            # that has more than one: it is the one the connection would be
            # handed if it asked now.
            if note.get('load') is not None and (
                    city['load'] is None or note['load'] < city['load']):
                city['load'] = note['load']

            rec_city = found.get(s.file)
            if rec_city:
                city['tested'] += 1
                if rec_city.get('ok') is False and REFUSED in (rec_city.get('why') or ''):
                    city['refused'] += 1
                if rec_city.get('ok'):
                    city['ok'] += 1
                    ms = rec_city.get('ms')
                    if ms is not None and (city['ping'] is None
                                           or ms < city['ping']):
                        city['ping'] = ms

            c = by_country.setdefault(s.country, {'code': s.country,
                                                  'cities': set(),
                                                  'count': 0,
                                                  'best': None,
                                                  'by': {},
                                                  'tested': 0,
                                                  'ok': 0,
                                                  'refused': 0,
                                                  'ping': None,
                                                  'byOk': {},
                                                  'byTested': {},
                                                  'byPing': {}})
            c['cities'].add(s.city)
            c['count'] += 1

            # What the last test found about this exit, folded up per country
            # and per provider. Kept as separate keys rather than folded into
            # `by` so that a country nobody has tested still answers the only
            # question the list used to be able to answer - how many are here.
            rec = found.get(s.file)
            if rec:
                c['tested'] += 1
                # Per provider as well, because "this country was tested" is
                # not "this provider's share of it was". Windscribe's exits
                # measured and Surfshark's never asked left every Surfshark
                # row reading "blocked here" - which is not a softer way of
                # saying untested, it is the opposite of true.
                c['byTested'][s.provider] = c['byTested'].get(s.provider, 0) + 1
                # Turned away rather than unreachable: the account, not the
                # line - so the row can say which.
                if rec.get('ok') is False and REFUSED in (rec.get('why') or ''):
                    c['refused'] += 1
                if rec.get('ok'):
                    c['ok'] += 1
                    c['byOk'][s.provider] = c['byOk'].get(s.provider, 0) + 1
                    ms = rec.get('ms')
                    if ms is not None:
                        if c['ping'] is None or ms < c['ping']:
                            c['ping'] = ms
                        was = c['byPing'].get(s.provider)
                        if was is None or ms < was:
                            c['byPing'][s.provider] = ms
            # Per provider as well as in total, because a country backed by
            # eleven Surfshark exits and one Windscribe one is a different
            # proposition from the reverse, and the row that says only "12
            # relays" cannot tell you which you are about to get.
            c['by'][s.provider] = c['by'].get(s.provider, 0) + 1
            if s.seconds is not None and (c['best'] is None
                                          or s.seconds < c['best']):
                c['best'] = s.seconds
        out = []
        for code, c in by_country.items():
            out.append({'code': code,
                        'name': country_name(code),
                        # Which group of the list it sits in.
                        'continent': continent(code),
                        'alias': aliases(code),
                        'cities': len(c['cities']),
                        # The cities themselves, quickest first, so that
                        # opening a country shows the one worth taking at the
                        # top rather than whichever is alphabetically first.
                        'cityList': sorted(
                            (v for k, v in cities.items() if k[0] == code),
                            key=lambda x: (x['tested'] and not x['ok'],
                                           x['ping'] is None,
                                           x['ping'] if x['ping'] is not None
                                           else 0, x['name'])),
                        'count': c['count'],
                        'by': c['by'],
                        'tested': c['tested'],
                        'ok': c['ok'],
                        'refused': c['refused'],
                        'ping': c['ping'],
                        'byOk': c['byOk'],
                        'byTested': c['byTested'],
                        'byPing': c['byPing'],
                        'best': c['best']})
        # Answering first, then quickest, then the rest.
        #
        # A country every one of whose addresses was refused belongs at the
        # bottom whatever its name: it is the one thing about a list of
        # places to connect through that is worth reordering for. Untested
        # sits between the two - not known to be blocked, not known to be
        # quick - and an unmeasured exit is still not a fast one.

        def rank(c):
            blocked = c['tested'] and not c['ok']
            return (bool(blocked),
                    c['ping'] is None,
                    c['ping'] if c['ping'] is not None else 0,
                    c['best'] is None, c['best'] or 0, c['name'])

        out.sort(key=rank)
        return out

    # -- credentials -------------------------------------------------------

    @staticmethod
    def read_auth(path):
        """The two lines of a credentials file, or a RuntimeError.

        Not px.read_auth, for the reason this file gives at the top about
        pick_live: that one is written for a command line, where the way to
        report a missing file is to print four lines about where to get one
        and exit. Behind a window it still prints them - to the console in a
        terminal run, and into the diagnostics file in a built copy - and
        then the caller catches the exception and carries on perfectly well.
        So the app was answering "not signed in" correctly while spraying

            [fail] cannot read credentials from ...\\.ovpn-auth

        every time the settings sheet opened, which reads as the thing that
        just went wrong rather than as a question that was asked and
        answered. Nothing was wrong; a provider simply had no account.

        Same two lines, same rule about blanks, no opinions about it.
        """
        try:
            with open(path, encoding='utf-8') as f:
                lines = [line.strip() for line in f if line.strip()]
        except OSError:
            raise RuntimeError('no-credentials')
        if len(lines) < 2:
            raise RuntimeError('no-credentials')
        return lines[0], lines[1]

    def credentials(self):
        return self.read_auth(self.auth_file)

    def auth_file_for(self, server):
        """Which credentials file opens this exit.

        Not a setting, because one folder can hold both providers - a sweep
        that measured Surfshark and Windscribe exits into the same site
        folder is a reasonable thing to have done - and a single answer for
        the whole folder would be wrong for half of it. The filename says
        which provider the exit came from, so the filename decides.
        """
        name = getattr(server, 'file', server)
        return auth_file_of(provider_of(name), self.auth_file)

    def credentials_for(self, server):
        path = self.auth_file_for(server)
        if path == self.auth_file:
            return self.credentials()
        if path == firefox.AUTH_FILE:
            # A pass lasts ten minutes, so there is one to buy before there
            # is anything to read. Raises no-firefox-credentials when nobody
            # has signed in.
            try:
                firefox.touch()
                firefox.ensure_pass()
            except firefox.ApiError as e:
                raise RuntimeError(f'firefox-pass: {e}')
        try:
            return self.read_auth(path)
        except RuntimeError:
            # Named apart from the other one because the fix is different:
            # this credential is signed in for, not typed.
            if path == nordvpn.AUTH_FILE:
                raise RuntimeError('no-nordvpn-credentials')
            if path == firefox.AUTH_FILE:
                raise RuntimeError('no-firefox-credentials')
            raise RuntimeError('no-windscribe-credentials')

    def username(self):
        """The name on file, for showing back. The password is never returned
        anywhere - a field that arrives pre-filled with a password is a
        password on screen, and the only thing that buys is the ability to
        read it over somebody's shoulder."""
        try:
            return self.credentials()[0]
        except Exception:
            return None

    def save_credentials(self, user, password):
        """Two lines, written where every half of this repo already looks.

        Not the login email. Surfshark issues a separate service username and
        password for manual setups, and the account one is refused by every
        exit with the same silence as a wrong password - which reads as "no
        server accepted just now" and sends people looking at their servers
        folder. Hence the shape check below: an address in this field is
        wrong often enough to be worth naming.
        """
        user = (user or '').strip()
        password = (password or '').strip()
        if not user or not password:
            raise RuntimeError('Both the username and the password are needed.')
        if '\n' in user or '\n' in password:
            raise RuntimeError('One line each - no line breaks.')
        if '@' in user:
            raise RuntimeError(
                'That looks like your login email. Surfshark issues a separate '
                'service username for manual setups - it is on the same page '
                'as the config files.')

        os.makedirs(os.path.dirname(self.auth_file) or '.', exist_ok=True)
        tmp = self.auth_file + '.tmp'
        # Written and moved into place rather than truncated and filled: a
        # crash between the two would otherwise leave an empty credentials
        # file, and the app cannot tell that apart from never having had one.
        with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
            f.write(f'{user}\n{password}\n')
        os.replace(tmp, self.auth_file)
        self._lock_down(self.auth_file)

        # .env is the side the shell and PowerShell halves edit, and where
        # they disagree with .ovpn-auth, .env wins - Sync-CachedAuthFile
        # rewrites the auth file from it on the next sweep. So a password set
        # here and not set there would come back changed, hours later,
        # blaming the server. Only touched when it already carries a value:
        # an empty OVPN_USER is a file nobody is using.
        return {'env': self._sync_env(user, password)}

    ENV_LINE = re.compile(r'^(\s*)(OVPN_USER|OVPN_PASS)(\s*=\s*)(.*)$')

    def _sync_env(self, user, password):
        """Only when .env already carries a value, and only when that value
        has stopped being true. An OVPN_USER nobody has filled in is a file
        nobody is using, and rewriting it would be this app leaving marks on
        something it was not asked about."""
        path = os.path.join(ROOT, '.env')
        try:
            with open(path, 'rb') as f:
                raw = f.read()
        except OSError:
            return False
        # Whatever this file already ends its lines with, it keeps. The shell
        # half of the repo is read by bash, where a stray \r turns a password
        # into a different password.
        ending = '\r\n' if b'\r\n' in raw else '\n'
        text = raw.decode('utf-8', 'replace')

        changed, out = False, []
        for line in text.split('\n'):
            bare = line.rstrip('\r')
            m = self.ENV_LINE.match(bare)
            if not m or not m.group(4).strip():
                out.append(bare)
                continue
            want = user if m.group(2) == 'OVPN_USER' else password
            if m.group(4).strip().strip('\'"') != want:
                changed = True
            out.append(f'{m.group(1)}{m.group(2)}{m.group(3)}{want}')
        if not changed:
            return False

        while out and not out[-1]:
            out.pop()
        try:
            with open(path, 'w', encoding='utf-8', newline='') as f:
                f.write(ending.join(out) + ending)
        except OSError:
            return False
        return True

    @staticmethod
    def _lock_down(path):
        """Use the same SID-based protection as the other secret files."""
        return windscribe._lock_down(path)

    # -- choosing one ------------------------------------------------------

    def fresh_reach(self, here=False):
        """What the last tests found, less what has stopped being true.

        Two kinds of "no" go. A failure older than FORGET_FAILURES_AFTER,
        because the line it was measured on has moved since. And a refusal
        of the account ("no proxy for this account") made before that
        provider's credential file last changed: it was about the account
        that was in use then, not this one. On 2026-11-14 the list showed
        nearly every country "Blocked here", and 213 of its 256 failures
        were refusals of an account that had since been replaced - while the
        line itself had filtered three.
        """
        now = time.time()
        since = {}
        out = {}
        for name, rec in self.reach(here).items():
            if not isinstance(rec, dict):
                continue
            if rec.get('ok') is False:
                at = rec.get('at') or 0
                if now - at > FORGET_FAILURES_AFTER:
                    continue
                if REFUSED in (rec.get('why') or ''):
                    path = self.auth_file_for(name)
                    if path not in since:
                        try:
                            since[path] = os.path.getmtime(path)
                        except OSError:
                            since[path] = 0
                    if at < since[path]:
                        continue
            out[name] = rec
        return out

    def candidates(self, country, provider=None, only=None, city=None):
        """The addresses worth asking, in the order worth asking them.

        The rule differs by what was asked for, and getting this wrong made
        the app unusable once already.

        For a named country, EVERY address it has is a candidate. Roughly one
        exit in twenty will take the credentials at any moment, so trying one
        address per city meant picking Switzerland - twelve servers, one city
        - staked the whole connection on a single coin flip, and picking
        Albania staked twenty-one servers' worth of chances on one. Across
        the whole set only 91 of 533 addresses were ever tried.

        For "fastest available" the dedupe is right: one per city already
        gives ninety-odd independent chances, and asking all 533 at once
        measures how hard you are hammering the provider rather than which
        exit is quick.
        """
        # One named config beats every other rule here: it was picked off a
        # list of exits with their own measured times, and racing its
        # neighbours instead would be answering a question nobody asked.
        if only:
            return [s for s in self.servers() if s.file == only]
        # A city picked under its provider's code - "ar/bua" - read as the
        # city it is, so the other provider's servers there count too.
        if city:
            city = self.renamed_cities().get((country, city.lower()), city)
        pool = [s for s in self.servers()
                if (country in (None, 'auto') or s.country == country)
                and (provider is None or s.provider == provider)
                and (city is None or self.in_city(s, city))]
        pool.sort(key=lambda s: (s.seconds is None, s.seconds or 0))
        if country in (None, 'auto'):
            seen, out = set(), []
            for s in pool:
                key = f'{s.country}-{s.city}'
                if key not in seen:
                    seen.add(key)
                    out.append(s)
            return out[:140]
        return pool[:80]

    def city_label(self, country, city):
        """A city as a person would say it, from a pick's "fr/paris"."""
        notes = windscribe.meta()
        for s in self.servers():
            if s.country == country and self.in_city(s, city, notes):
                return self.city_of(s, notes)[1]
        return city_name(city)

    def renamed_cities(self):
        """{(country, provider's code): key} for every city whose key is not
        its code - what a pick saved under the code now has to say."""
        notes = windscribe.meta()
        out = {}
        # Every provider, not only the ones switched on: the pick has to be
        # read right while its own provider is off, which is exactly when
        # the other provider's half of the city is all there is.
        for s in self.scan():
            code = (s.city or '').lower()
            key = self.city_of(s, notes)[0]
            if code and key != code:
                out.setdefault((s.country, code), key)
            # And a city's key from before SAME_CITY made it one with
            # another: "in/newdelhi" is Delhi now.
            for was, now in SAME_CITY.items():
                out.setdefault((s.country, city_key(was)), city_key(now))
        return out

    def why_none(self, country, provider=None, only=None, city=None):
        """Why a pick found nothing to race, as a failure kind.

        "No servers in that folder" was the only answer, and on 2026-11-14
        it was the wrong one three times in a row: the servers were all
        there, but the one provider that had them was switched off while its
        account was being replaced. That is a different fix - turn it back
        on - and the window can only say so if it is told.
        """
        if self.providers is not None:
            if city:
                city = self.renamed_cities().get((country, city.lower()), city)
            notes = windscribe.meta()
            off = sorted({
                s.provider for s in self.scan()
                if s.provider not in self.providers
                and (s.file == only if only else (
                    (country in (None, 'auto') or s.country == country)
                    and (provider is None or s.provider == provider)
                    and (city is None or self.in_city(s, city, notes))))})
            if off:
                return 'provider-off: ' + ','.join(off)
        return 'no-servers'

    def in_city(self, server, city, notes=None):
        """Whether this exit is in the city a pick names. By the city's key,
        and by the provider's own code too: a pick saved before a city got
        its proper name says "ar/bua", and it still means Buenos Aires."""
        return (self.city_of(server, notes)[0] == city
                or (server.city or '').lower() == city)

    def city_of(self, server, notes=None):
        """The key and the display name of the city an exit is in."""
        notes = windscribe.meta() if notes is None else notes
        note = notes.get(windscribe.config_stem(server.file)) or {}
        name = place_of(server, note)
        return city_key(name), name

    def exits(self, country, provider=None, city=None, pool=None):
        """Every individual exit in one country, with what is known about it.

        The list has always been countries, because ninety-one endpoints is
        not something anybody reads. But once each one has a measured answer
        and a time beside it, the individual exits are worth being able to
        look at - "why is this country slow" and "is this one blocked" are
        questions about a server, not about a place.
        """
        found = self.fresh_reach()
        notes = windscribe.meta()
        out = []
        for s in (self.shown() if pool is None else pool):
            if s.country != country:
                continue
            if provider and s.provider != provider:
                continue
            if city and not self.in_city(s, city, notes):
                continue
            rec = found.get(s.file) or {}
            try:
                ip, host = px.read_config(s.path)
            except SystemExit:
                ip, host = None, None
            note = notes.get(windscribe.config_stem(s.file)) or {}
            out.append({'file': s.file, 'city': s.city,
                        'cityName': place_of(s, note),
                        'nick': note.get('nick') or '',
                        'load': note.get('load'), 'gbps': note.get('gbps'),
                        'p2p': note.get('p2p'), 'provider': s.provider,
                        'host': host or '', 'ip': ip or '',
                        'ok': rec.get('ok'), 'ms': rec.get('ms'),
                        'why': rec.get('why', ''), 'at': rec.get('at')})
        # Answering first and quickest first; untested after those, refused
        # last. The same order as the countries, for the same reason.
        out.sort(key=lambda e: (e['ok'] is False, e['ok'] is None,
                                e['ms'] if e['ms'] is not None else 0,
                                e['host']))
        return out

    def with_credentials(self, pool):
        """The exits in that pool that something can actually open, and the
        credentials to open them with.

        Read once per provider, not once per probe - and before the race
        rather than inside it, so "you have no credentials" is an answer that
        arrives immediately instead of eighty timeouts later.
        """
        creds, missing = {}, {}
        for s in list(pool):
            path = self.auth_file_for(s)
            if path in creds or path in missing:
                continue
            try:
                creds[path] = self.credentials_for(s)
            except RuntimeError as e:
                missing[path] = str(e)
        if missing:
            # Half a pool is still a pool. Only if nothing is left does the
            # missing credential become the thing that stopped the connect.
            pool = [s for s in pool if self.auth_file_for(s) in creds]
            if not pool:
                raise RuntimeError(sorted(missing.values())[0])
        return pool, creds

    @staticmethod
    def tcp_ping(ip, port=443, timeout=4, bind=None):
        """How long the address takes to answer, and nothing else.

        This is the number that belongs beside a location, and it was not
        the number being shown. What was shown was the whole of ask_exit -
        open a socket, negotiate TLS, verify a certificate by hand, send a
        CONNECT, and for Windscribe tunnel a request and read a page back.
        That is four round trips and a handshake, and on this line it came
        to 1.2-2.6 seconds, which is a true measurement of something nobody
        asked about. A single round trip to Europe from here is nearer 60ms.

        Deliberately its own connection rather than a phase of the other one:
        the verdict wants a full handshake and the ping wants none of it, and
        timing part of a longer conversation would keep giving the answer
        that conversation had rather than the one the address has.
        """
        began = time.monotonic()
        if px.VIA:
            # Through a proxy, its `200` comes back from the proxy itself
            # before the exit has been reached, so the time to that says
            # nothing. A TLS hello does go all the way, and its answer is
            # the first thing that can only have come from the exit.
            sock = px.dial(ip, port, timeout)
            try:
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                sock = ctx.wrap_socket(sock)
            except Exception:
                sock.close()
                raise
        else:
            sock = socket.create_connection(
                (ip, port), timeout=timeout,
                source_address=(bind, 0) if bind else None)
        took = time.monotonic() - began
        try:
            sock.close()
        except OSError:
            pass
        return took

    def ask_exit(self, server, creds, timeout=6):
        """Whether this one exit takes the credentials, and how long it took.

        The same question the race asks, in the same way, which is the point:
        a reachability test that probed differently would be measuring
        something other than whether connecting is about to work.
        """
        ip, host = px.read_config(server.path)
        if not host:
            raise OSError('not pinned')
        path = self.auth_file_for(server)
        if not self.signins.take(path, self.cancelled):
            raise OSError('cancelled')
        user, password = creds[path]
        if windscribe.is_windscribe(server.file):
            # A `200` from Windscribe is not an answer. Its nghttpx says 200
            # to an unauthenticated CONNECT too and then forwards nothing, so
            # can_connect() - which is right for Surfshark, where the same
            # request is refused with 407 - would report every exit alive and
            # hand back one that silently drops everything. Ask with a whole
            # request instead.
            #
            # Twice the budget, because it is doing about twice the work:
            # can_connect stops at the CONNECT, this one tunnels, does an
            # inner handshake and fetches a page. windscribe.md measured cold
            # dials at up to 4.7s, which is inside six seconds only just -
            # and an exit failed for being slow is one the race never comes
            # back to.
            # Twice the budget, capped. A successful open measured 1.1s to
            # 6.7s on this line, so eight seconds loses almost nothing real -
            # and a blocked address spends every one of them, which is what
            # the tail of a run is made of.
            took = windscribe.verify_tunnel(
                px, ip, host, user, password, min(timeout * 2, 8))['ttfb']
        else:
            # On 443, except NordVPN's on 89 - paths.exit_port.
            took = px.can_connect(
                px.Exit(ip, paths.exit_port(host), host, user, password),
                timeout)
        return took, ip, host

    def carry_exit(self, server, creds, timeout=CARRY_WAIT):
        """Bytes a second this exit carries up (px.carry_rate), opened with
        its own provider's account the way ask_exit opens it. A sign-in, so
        it takes the same turn at the account as one."""
        ip, host = px.read_config(server.path)
        if not host:
            raise OSError('not pinned')
        path = self.auth_file_for(server)
        if not self.signins.take(path, self.cancelled):
            raise OSError('cancelled')
        user, password = creds[path]
        return px.carry_rate(
            px.Exit(ip, paths.exit_port(host), host, user, password),
            timeout, CARRY)

    def _carry_pass(self, pool, found, creds, progress, held, width):
        """Each exit that took the account, asked to carry an upload.
        Throttled ones are written down as failed, with how much they did
        carry, so the row says why in words."""
        ready = [s for s in pool if (found.get(s.file) or {}).get('ok') is True]
        if not ready:
            return

        def one(s):
            if self.cancelled.is_set():
                raise OSError('cancelled')
            with held(s):
                if self.cancelled.is_set():
                    raise OSError('cancelled')
                return self.carry_exit(s, creds)

        done = 0
        progress({'phase': 'carrying', 'done': 0, 'total': len(ready)})
        ex = cf.ThreadPoolExecutor(max_workers=width)
        try:
            futures = {ex.submit(one, s): s for s in ready}
            for fut in cf.as_completed(list(futures)):
                done += 1
                s = futures[fut]
                rec = found.get(s.file) or {}
                try:
                    rate = fut.result()
                    rec['up'] = int(rate // 1024)
                    if rate < CARRY_MIN:
                        rec['ok'] = False
                        rec['throttled'] = True
                        rec['why'] = (
                            'throttled ' + ('at your server' if self.vantage
                                            else 'on this line')
                            + f': answers, carried {int(rate // 1024)} KB/s up')
                except Exception as e:
                    if self.cancelled.is_set():
                        break
                    rec['ok'] = False
                    rec['why'] = self.said(e)
                rec['at'] = int(time.time())
                found[s.file] = rec
                progress({'phase': 'carrying', 'done': done,
                          'total': len(ready), 'file': s.file,
                          'country': s.country, 'result': rec})
                if self.cancelled.is_set():
                    break
        finally:
            for f in futures:
                f.cancel()
            ex.shutdown(wait=False, cancel_futures=True)
            self._save_reach(found)

    def tls_check(self, server, timeout=6):
        """Whether this exit answers a TLS handshake, and how long that took.

        The first half of what ask_exit does, and the half that needs no
        account: open a TCP connection, complete TLS, check the chain, check
        that the certificate is for the name the exit was pinned from. An
        exit that gets through this is up, reachable on this line and
        serving the right certificate - which is what a timing run is for.

        Nothing is sent after the handshake, so no credential is offered and
        nothing counts against the account. NordVPN locks one after about a
        dozen sign-ins in a few minutes, so asking five thousand exits to
        sign in was never an option; asking them to complete a handshake is.
        What it cannot say is whether the account would be taken - only
        connecting finds that out.
        """
        ip, host = px.read_config(server.path)
        if not host:
            raise OSError('not pinned')
        began = time.monotonic()
        exit_ = px.Exit(ip, paths.exit_port(host), host, '', '')
        tls = exit_.connect(timeout)
        took = time.monotonic() - began
        try:
            tls.close()
        except OSError:
            pass
        return took, ip, host

    # -- which of them are actually reachable -----------------------------

    @property
    def reach_path(self):
        """The reach file for where the exits are judged from now.

        Two, because they are two different questions. From this line,
        whether the exit answers here; through the upstream relay, whether
        it answers the server - and the server's network is not this one.
        On 2026-12-16 every NordVPN exit answered this PC in half a second
        and not one of them completed a handshake with the server, so a
        list timed from here said "alive" over exits the relay could not
        carry a byte to. Kept apart, turning the relay off brings this
        line's times back instead of the server's having written over them.
        """
        if not self.vantage:
            return REACH_PATH
        root, ext = os.path.splitext(REACH_PATH)
        word = re.sub(r'[^A-Za-z0-9.-]+', '_', str(self.vantage))
        return f'{root}-{word}{ext}'

    def said(self, e):
        """Why an exit failed, short enough to keep. "filtered here" is
        about wherever the exit was dialled from, and through the relay
        that is the server, not this line."""
        text = str(e).strip()
        if self.vantage:
            text = text.replace('filtered here', 'filtered at your server')
        return text[:60] or 'no answer'

    def note_reach(self, records):
        """Write verdicts that no test produced, by filename - an exit the
        relay cannot carry, one a connection found dead - into the reach
        file for where they are true."""
        if not records:
            return
        found = self.reach()
        found.update(records)
        self._save_reach(found)

    def reach(self, here=False):
        """What the last test found, by config filename. here=True is this
        line's file whatever the vantage: deleting an exit is a judgement
        about the exit, and one the server cannot reach may be fine here."""
        try:
            with open(REACH_PATH if here else self.reach_path,
                      encoding='utf-8') as f:
                got = json.load(f)
            return got if isinstance(got, dict) else {}
        except (OSError, ValueError):
            return {}

    def test_reach(self, progress, width=24, timeout=5, only=None,
                   per_provider=None, check='login', carry=False):
        """Ask every exit on offer whether it answers, and how fast.

        Two kinds of run, and the order they are meant to be used in:

          check='tls'    Testing servers. A TCP connection and a TLS
                         handshake, no account asked. Says which addresses
                         are alive on this line, for the whole list, as often
                         as wanted.
          check='login'  The bolt, the real ping. Opens the proxy with the
                         account, which is a sign-in per exit - so it only
                         ever asks an exit that has just answered a
                         handshake. A dead address is never signed in to, and
                         nothing is spent on it.

        carry, with a login run, then asks each exit that took the account to
        carry an upload (carry_exit). An exit that answers and carries nothing
        is marked so - ok False, `why` starting "throttled" - which puts it at
        the bottom of the list and out of the way of connecting. Asked for in
        relay mode, where it is the difference that matters.

        This is the thing the app could never say. An exit that is filtered
        on this line looks exactly like one that is simply slow, and the only
        way to tell them apart is to ask - so the answer was always "try
        connecting and see", which spends the same time and throws the
        finding away.

        Kept between runs, because the finding is worth more than the run: a
        country whose every address was refused an hour ago is worth showing
        as blocked now, rather than making somebody discover it again.
        """
        pool = [s for s in self.servers()
                if not only or s.file in only]
        if not pool:
            raise RuntimeError('no-servers')
        login = check != 'tls'
        creds = {}
        if login:
            pool, creds = self.with_credentials(pool)
            # The same hold as connecting: this is as many sign-ins as a race.
            pool = [s for s in pool
                    if not self._still(self.turned_away, self.auth_file_for(s))]
            if not pool:
                raise RuntimeError(
                    'This account was turned away everywhere just now. It is '
                    'left alone for a few minutes so the provider does not '
                    'lock it - put another account in use, or test again '
                    'later.')
        # A handshake needs no credentials and no hold: it neither needs an
        # account nor spends one (see tls_check).
        self.cancelled.clear()
        found = self.reach()
        # What each exit was last found to be, before this run writes over it:
        # a login run skips the handshake for the ones just found alive.
        before = {k: dict(v) for k, v in found.items() if isinstance(v, dict)}
        done, total = 0, len(pool)
        progress({'phase': 'testing', 'done': 0, 'total': total, 'login': login})
        held = provider_gate(pool, per_provider)

        """Two passes, because the two questions cost different amounts.

        A ping is one round trip and comes back in a tenth of a second. The
        verdict - does this exit take the credentials - is a TLS handshake, a
        certificate checked by hand, a CONNECT, and for Windscribe a request
        tunnelled through and read back; on a blocked address it is a
        timeout, and the timeouts are what the whole run used to wait for.

        Asked together, every ping arrived at the speed of the slowest thing
        beside it, and the list sat empty for a minute before filling in at
        once. Asked apart, the times land in the first few seconds and the
        verdicts follow.
        """
        def ping_one(s):
            if self.cancelled.is_set():
                raise OSError('cancelled')
            ip, _host = px.read_config(s.path)
            with held(s):
                if self.cancelled.is_set():
                    raise OSError('cancelled')
                return self.tcp_ping(ip, timeout=timeout), ip

        answered = []
        missed = []
        ex = cf.ThreadPoolExecutor(max_workers=max(width, 24))
        try:
            futures = {ex.submit(ping_one, s): s for s in pool}
            for fut in cf.as_completed(list(futures)):
                done += 1
                s = futures[fut]
                try:
                    ms, ip = fut.result()
                    rec = {'ok': None, 'ms': int(ms * 1000), 'ip': ip,
                           'at': int(time.time())}
                    answered.append(s)
                except Exception as e:
                    # No answer at the address at all: there is nothing to
                    # ask a second question of, so it does not go through the
                    # slow pass and does not wait out a TLS timeout that was
                    # never going to complete.
                    rec = {'ok': False, 'ms': None,
                           'why': self.said(e),
                           'at': int(time.time())}
                    if not self.cancelled.is_set():
                        missed.append(s)
                found[s.file] = rec
                # The country as well as the file, so the list can lift the
                # row it belongs to as the time lands (window.onReach).
                progress({'phase': 'pinging', 'done': done, 'total': total,
                          'file': s.file, 'country': s.country,
                          'result': rec})
                if self.cancelled.is_set():
                    break
        finally:
            for f in futures:
                f.cancel()
            ex.shutdown(wait=False, cancel_futures=True)
            self._save_reach(found)

        answered += self._second_look(missed, found, timeout, progress, total,
                                      held)

        # -- and then whether they take the credentials -------------------

        if login:
            # Alive first. Only an exit that answers a handshake is worth a
            # sign-in; the ones that were not found alive lately get one now.
            answered = self._alive_first(answered, before, found, timeout,
                                         width, held, progress)
            held = provider_gate(answered, min(
                per_provider or REACH_PER_PROVIDER_LOGIN,
                REACH_PER_PROVIDER_LOGIN))

        def verify_one(s):
            if self.cancelled.is_set():
                raise OSError('cancelled')
            with held(s):
                if self.cancelled.is_set():
                    raise OSError('cancelled')
                if login:
                    return self.ask_exit(s, creds, timeout)
                return self.tls_check(s, timeout)

        done = 0
        # Wide, and measured that way: narrowing this to twelve made each
        # handshake quicker and the run half as fast again, because what
        # the tail is made of is timeouts waiting in line rather than
        # handshakes competing.
        ex = cf.ThreadPoolExecutor(max_workers=width)
        try:
            futures = {ex.submit(verify_one, s): s for s in answered}
            for fut in cf.as_completed(list(futures)):
                done += 1
                s = futures[fut]
                rec = found.get(s.file) or {}
                try:
                    took, _ip, _host = fut.result()
                    rec['ok'] = True
                    rec['opened'] = round(took, 3)
                    rec['check'] = 'login' if login else 'tls'
                except Exception as e:
                    rec['ok'] = False
                    rec['why'] = self.said(e)
                rec['at'] = int(time.time())
                found[s.file] = rec
                progress({'phase': 'testing', 'done': done, 'login': login,
                          'total': len(answered), 'file': s.file,
                          'country': s.country, 'result': rec})
                if self.cancelled.is_set():
                    break
        finally:
            for f in futures:
                f.cancel()
            ex.shutdown(wait=False, cancel_futures=True)
            self._save_reach(found)

        if carry and login and not self.cancelled.is_set():
            self._carry_pass(pool, found, creds, progress, held, width)

        ok = sum(1 for s in pool if found.get(s.file, {}).get('ok'))
        # Counted rather than left in the per-exit rows. "0 of 37 answered"
        # is true of a line that is filtering every address and of an account
        # every address is turning away, and only one of those is about the
        # exits - so the run says which it found.
        refused = sum(1 for s in pool
                      if REFUSED in (found.get(s.file, {}).get('why') or ''))
        return {'tested': done, 'total': total, 'ok': ok, 'refused': refused,
                'cancelled': self.cancelled.is_set()}

    def _alive_first(self, answered, before, found, timeout, width, held,
                     progress):
        """The exits worth signing in to: those that answer a handshake.

        One found alive within ALIVE_FOR already (by Testing servers or by an
        earlier bolt) is believed. The rest - never tested, found dead, or
        found alive long ago - get the handshake now, which signs in to
        nothing. The ones that fail it are marked so and go no further.
        """
        now = time.time()

        def lately(s):
            r = before.get(s.file) or {}
            return r.get('ok') is True and now - float(r.get('at') or 0) < ALIVE_FOR

        alive = [s for s in answered if lately(s)]
        need = [s for s in answered if not lately(s)]
        if not need or self.cancelled.is_set():
            return alive + ([] if self.cancelled.is_set() else need)

        def check_one(s):
            if self.cancelled.is_set():
                raise OSError('cancelled')
            with held(s):
                return self.tls_check(s, timeout)

        done = 0
        ex = cf.ThreadPoolExecutor(max_workers=width)
        try:
            futures = {ex.submit(check_one, s): s for s in need}
            for fut in cf.as_completed(list(futures)):
                done += 1
                s = futures[fut]
                rec = found.get(s.file) or {}
                try:
                    took, _ip, _host = fut.result()
                    rec['opened'] = round(took, 3)
                    rec['check'] = 'tls'
                    alive.append(s)
                except Exception as e:
                    rec['ok'] = False
                    rec['why'] = self.said(e)
                rec['at'] = int(time.time())
                found[s.file] = rec
                progress({'phase': 'checking', 'done': done,
                          'total': len(need), 'file': s.file,
                          'result': rec})
                if self.cancelled.is_set():
                    break
        finally:
            for f in futures:
                f.cancel()
            ex.shutdown(wait=False, cancel_futures=True)
            self._save_reach(found)
        return alive

    def _second_look(self, missed, found, timeout, progress, total,
                     held=None):
        """Ask the ones that did not answer again, quietly and narrowly.

        Measured, and the reason this exists. A run over 389 addresses left
        94 of them recorded as "timed out" - and every one of those, probed
        on its own a minute later, answered in about 90ms. The same 389 at
        the same width, run again, lost two. So what the first run wrote down
        was not a property of those addresses: it was a moment on the line,
        and the line here is one where a few hundred new connections in a
        burst get some of them dropped.

        That mattered because the answer is kept. A verdict of "no answer"
        takes an exit out of the ordering and shows it as blocked until
        somebody thinks to test again, so one bad thirty seconds cost a
        provider its whole fleet - which is exactly how Surfshark came back
        from a test with two of thirty-seven and looked broken.

        Six at a time rather than twenty-four, because volume is what this
        is about: the same addresses at the same width pass when there are
        fewer of them in the air. Once only - an address that will not answer
        twice is being kept from us, and a third ask is a slower run rather
        than a truer one.
        """
        if not missed or self.cancelled.is_set():
            return []
        progress({'phase': 'pinging', 'done': total, 'total': total,
                  'again': len(missed)})
        back = []
        held = held or provider_gate(missed, None)
        # Bounded, because it was not: on a line that drops a few hundred of
        # two thousand, six at a time with the full wait was minutes in which
        # the screen said "2141 of 2141" and nothing moved. Twelve at a time,
        # a shorter wait, and a budget - what has not been asked again by
        # then stands as the first pass left it, which is what a run that
        # was stopped there would have left too.
        deadline = time.time() + SECOND_LOOK_BUDGET
        wait = min(timeout, SECOND_LOOK_WAIT)
        left = len(missed)

        def again(s):
            if time.time() > deadline or self.cancelled.is_set():
                raise OSError('skipped')
            with held(s):
                return self.tcp_ping(px.read_config(s.path)[0], timeout=wait)

        ex = cf.ThreadPoolExecutor(max_workers=SECOND_LOOK_WIDTH)
        try:
            futures = {ex.submit(again, s): s for s in missed}
            for fut in cf.as_completed(list(futures)):
                s = futures[fut]
                left -= 1
                try:
                    ms = fut.result()
                except Exception:
                    progress({'phase': 'pinging', 'done': total,
                              'total': total, 'again': left})
                    continue          # it stands as the first pass left it
                found[s.file] = {'ok': None, 'ms': int(ms * 1000),
                                 'ip': px.read_config(s.path)[0],
                                 'at': int(time.time())}
                back.append(s)
                progress({'phase': 'pinging', 'done': total, 'total': total,
                          'again': left, 'file': s.file,
                          'country': s.country, 'result': found[s.file]})
                if self.cancelled.is_set():
                    break
        finally:
            for f in futures:
                f.cancel()
            ex.shutdown(wait=False, cancel_futures=True)
            self._save_reach(found)
        return back

    def _save_reach(self, found):
        path = self.reach_path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f'{path}.{os.getpid()}'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(found, f)
            os.replace(tmp, path)
        except OSError:
            pass

    def address_for(self, country):
        """One exit address for that country, without asking it anything.

        find_exit() races the candidates because it is about to carry traffic
        through one and wants a live one. Here the connection is made from
        the tunnel server, not from this machine, so a probe from here would
        measure the wrong leg - and fail on exits that are only blocked on
        this line. The list is already ordered by what the sweep timed, so
        the first entry is the best answer available without asking.
        """
        ordered = self.candidates(country)
        if not ordered:
            raise RuntimeError('no-servers')
        server = ordered[0]
        ip, host = px.read_config(server.path)
        return server, ip, host

    def find_exit(self, country, progress, width=8, timeout=6,
                  provider=None, only=None, city=None, skip=()):
        """Race the candidates and take the first that says yes.

        First rather than best. An earlier version waited for two so it could
        pick the quicker, and paid the difference between them on every
        connect - which is not worth a second of somebody's time.

        Width 8 rather than something impressive. Measured on this line,
        racing wider makes it slower, because the handshakes compete for the
        same upstream:

            width  6   0.86s  1.02s  1.14s
            width 10   1.11s  1.16s  1.02s
            width 16   1.39s  1.38s  1.36s
            width 24   1.89s  2.25s  2.14s

        Eight also stages itself: the pool keeps feeding candidates in, so a
        bad moment when only one exit in twenty is accepting still works
        through the list, just over a few more rounds.
        """
        ordered = self.candidates(country, provider, only, city)
        if not ordered:
            raise RuntimeError(self.why_none(country, provider, only, city))
        # `skip` is the exit being replaced (replacement()): it is the one
        # place already known not to answer.
        if skip:
            ordered = [s for s in ordered if s.file not in skip]
            if not ordered:
                raise RuntimeError('no-servers')
        ordered, creds = self.with_credentials(ordered)
        # An account turned away everywhere a moment ago is not asked again
        # until its credentials change or TURNED_AWAY_FOR has passed: the
        # answer would be the same, and each asking is dozens of refused
        # sign-ins that make a lock more likely.
        held = [s for s in ordered
                if self._still(self.turned_away, self.auth_file_for(s))]
        if held:
            ordered = [s for s in ordered if s not in held]
            if not ordered:
                path = self.auth_file_for(held[0])
                mins = max(1, round((TURNED_AWAY_FOR - (
                    time.time() - self.turned_away[_which_account(path)]))
                    / 60))
                self.refused_by = {held[0].provider: len(held)}
                raise RuntimeError(
                    'credentials-refused: this account was turned away '
                    'everywhere just now, and is left alone for '
                    f'{mins} more minute{"s" if mins != 1 else ""} '
                    'so the provider does not lock it')

        self.cancelled.clear()
        winners, asked, done = [], len(ordered), 0
        # Why the ones that failed failed. Thrown away until now, and the
        # cost of that was the worst message this app has ever shown: with
        # every exit answering 407, the page said "no server accepted just
        # now, that happens - wait a moment and try again", and waiting was
        # the one thing that could never work. The reason was in hand and
        # discarded one line later.
        refused = 0
        # Which providers did the refusing, so the caller can try another
        # account of that provider rather than of every provider.
        self.refused_by = {}
        # Every reason, counted by kind, for the message when none answers:
        # "6 timed out, 2 filtered" is a line blocking this place, and "try
        # again" was all the window could say about it. And what the race
        # learned for certain, kept for the list - a connect is the test that
        # gets run most, and every finding of it was thrown away.
        kinds = {}
        learned = {}
        progress({'phase': 'probing', 'asked': 0, 'total': asked})

        def probe(s):
            if self.cancelled.is_set():
                raise OSError('cancelled')
            took, ip, host = self.ask_exit(s, creds, timeout)
            return took, s, ip, host

        ex = cf.ThreadPoolExecutor(max_workers=width)
        try:
            futures = [ex.submit(probe, s) for s in ordered]
            whose = {f: s.provider for f, s in zip(futures, ordered)}
            which = dict(zip(futures, ordered))
            for fut in cf.as_completed(futures):
                done += 1
                if done % 4 == 0 or done == asked:
                    progress({'phase': 'probing', 'asked': done,
                              'total': asked})
                try:
                    winners.append(fut.result())
                    took, won = winners[-1][0], winners[-1][1]
                    learned[won.file] = {'ok': True, 'why': '',
                                         'opened': round(took, 3)}
                except Exception as e:
                    kind = ('cancelled' if self.cancelled.is_set()
                            else failure_kind(str(e)))
                    if kind != 'cancelled':
                        kinds[kind] = kinds.get(kind, 0) + 1
                    # Only what says something about the exit or the account
                    # for certain. A timeout in a race of eight is as often
                    # the race as the exit, and a week of "blocked" on the
                    # strength of it would be a guess kept as a fact.
                    if kind in ('refused', 'filtered'):
                        learned[which[fut].file] = {
                            'ok': False, 'why': str(e).strip()[:60]}
                    if REFUSED in str(e):
                        refused += 1
                        who = whose.get(fut)
                        self.refused_by[who] = self.refused_by.get(who, 0) + 1
                if winners or self.cancelled.is_set():
                    break
        finally:
            # wait=False, or Cancel takes as long as the slowest probe still
            # in flight - up to the full timeout, with the window frozen on
            # "connecting" the entire time. The threads are daemons and the
            # cancelled flag stops them doing anything further.
            for f in futures:
                f.cancel()
            ex.shutdown(wait=False, cancel_futures=True)
            self._learn(learned)

        if self.cancelled.is_set():
            raise RuntimeError('cancelled')
        if not winners:
            # Two failures wearing one name until now, and they want opposite
            # things doing about them.
            #
            # A few exits refusing is ordinary - a good many refuse at any
            # one time and the same one takes you an hour later, which is
            # what "wait and try again" is the right answer to.
            #
            # Every exit refusing is not that. A 407 is the account being
            # turned away, and it is the same account at every address, so
            # thirty of them saying it is thirty pieces of evidence about one
            # thing. Trying again is the one thing that cannot help.
            #
            # More than half rather than all of them, because a run also
            # collects timeouts from the line, and a handful of those should
            # not turn a clear answer back into a vague one.
            if refused >= 3 and refused > done / 2:
                # A place is not the fleet. Roughly one exit in twenty takes
                # the account at any moment, so a city of seven all saying
                # 407 is what a good account gets as often as not - and
                # calling it the account sent people to retype a password
                # that was right, and swapped in their spare account, and
                # back again on the next try. So before the account is
                # blamed, the provider's other exits are asked: one taking
                # it means the account is fine and this place is not.
                narrowed = only or country not in (None, 'auto')
                if narrowed and not self.cancelled.is_set():
                    progress({'phase': 'checking'})
                    who = {p for p, n in self.refused_by.items() if n}
                    if self.account_elsewhere(
                            who, {s.file for s in ordered}, timeout, width):
                        raise RuntimeError(
                            f'place-refused: {refused} of {done} exits here '
                            'turned this account away')
                    if self.cancelled.is_set():
                        raise RuntimeError('cancelled')
                for s in ordered:
                    if s.provider in self.refused_by:
                        self._keep(self.turned_away, self.auth_file_for(s))
                raise RuntimeError(
                    f'credentials-refused: {refused} of {done} exits turned '
                    'this account away')
            said = failures_said(kinds)
            raise RuntimeError(f'all-refused: {said}' if said
                               else 'all-refused')
        return winners[0]

    def _still(self, kept, path):
        """Whether a verdict kept for this credentials file still holds:
        the same file, and not older than TURNED_AWAY_FOR."""
        got = kept.get(_which_account(path))
        return bool(got) and time.time() - got < TURNED_AWAY_FOR

    def _keep(self, kept, path):
        key = _which_account(path)
        if key:
            kept[key] = time.time()

    def account_elsewhere(self, providers, skip=(), timeout=6, width=8,
                          sample=8):
        """Whether any exit of these providers outside `skip` takes the
        account: True, False, or None when there was nothing to ask.

        One per country, up to `sample` of them, those that answered before
        first - the widest spread for the fewest handshakes, because the
        question is about the account and not about any one place.
        """
        found = self.fresh_reach()
        pool = [s for s in self.servers()
                if s.provider in providers and s.file not in skip]
        # Taken somewhere within the last ten minutes, by these very
        # credentials: asked again, that is eight more sign-ins to learn it.
        if pool and all(self._still(self.taken_at, self.auth_file_for(s))
                        for s in pool):
            return True
        pool.sort(key=lambda s: (0 if (found.get(s.file) or {}).get('ok')
                                 else 1 if s.file not in found else 2))
        seen, picked = set(), []
        for s in pool:
            if s.country in seen:
                continue
            seen.add(s.country)
            picked.append(s)
            if len(picked) >= sample:
                break
        if not picked:
            return None
        try:
            picked, creds = self.with_credentials(picked)
        except RuntimeError:
            return None
        learned = {}
        ex = cf.ThreadPoolExecutor(max_workers=width)
        try:
            futures = {ex.submit(self.ask_exit, s, creds, timeout): s
                       for s in picked}
            for fut in cf.as_completed(futures):
                s = futures[fut]
                try:
                    took = fut.result()[0]
                except Exception as e:
                    if REFUSED in str(e):
                        learned[s.file] = {'ok': False,
                                           'why': str(e).strip()[:60]}
                else:
                    learned[s.file] = {'ok': True, 'why': '',
                                       'opened': round(took, 3)}
                    self._keep(self.taken_at, self.auth_file_for(s))
                    return True
                if self.cancelled.is_set():
                    return None
            return False
        finally:
            for f in futures:
                f.cancel()
            ex.shutdown(wait=False, cancel_futures=True)
            self._learn(learned)

    def _learn(self, learned):
        """What a connect found out, written into the test results.

        Merged into what is there rather than replacing it, so an exit's
        ping from the last test keeps its place beside the newer verdict."""
        if not learned:
            return
        try:
            found = self.reach()
            now = int(time.time())
            for name, rec in learned.items():
                found[name] = dict(found.get(name) or {}, **rec, at=now)
            self._save_reach(found)
        except Exception:
            pass

    # -- holding it --------------------------------------------------------

    def listen_host(self):
        """The address the worker binds: every interface while sharing,
        otherwise the loopback and nothing else."""
        return paths.LAN_HOST if self.lan_share else paths.LOOPBACK_HOST

    def _spawn(self, ip, host, auth_file=None, tunnel=None):
        """The proxy runs as its own process, exactly as `--detach` starts
        it. Keeping it out of this one means a wedged connection cannot take
        the window down with it, and the window closing does not have to be
        the thing that stops it.

        The credentials file is passed in rather than read off self, because
        the exit that won the race decides it: a Windscribe exit started with
        the Surfshark credential comes up, listens, and refuses everything.
        """
        out_path = os.path.join(paths.STATE_DIR, f'proxy-{self.port}.out')
        os.makedirs(paths.STATE_DIR, exist_ok=True)
        argv = paths.worker_argv(ip, host, self.port,
                                 auth_file or self.auth_file,
                                 listen=self.listen_host(), via=self.via,
                                 tunnel=tunnel)
        env = dict(os.environ)
        env.pop(px.LAN_PASSWORD_ENV, None)
        if self.lan_share:
            if not lan_password_ok(self.lan_password):
                # The window never gets here - sharing cannot be turned on
                # without a password - but the worker would refuse anyway,
                # and this says why in words rather than in its log.
                raise RuntimeError('Share on Wi-Fi needs a password of 8 or '
                                   'more characters')
            env[px.LAN_PASSWORD_ENV] = self.lan_password
        flags = 0x08 | 0x200 if os.name == 'nt' else 0   # DETACHED, NEW_GROUP
        with open(out_path, 'w', encoding='utf-8') as out:
            return subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=out,
                stderr=subprocess.STDOUT, creationflags=flags,
                env=env), out_path

    def _wait_listening(self, child, out_path, seconds=20):
        for _ in range(seconds * 4):
            rec = px.read_state(self.port)
            if rec and rec['pid'] == child.pid:
                return rec
            if child.poll() is not None:
                break
            time.sleep(0.25)
        try:
            with open(out_path, encoding='utf-8') as f:
                said = f.read().strip()
        except OSError:
            said = ''
        if child.poll() is None:
            try:
                px.kill(child.pid)
            except Exception:
                pass

        # Told apart from every other way of not starting, because it is the
        # only one where trying again cannot possibly help and the fix is a
        # thing the person has to go and do. The usual cause is a second copy
        # of this app still running - its worker holds the port, and the
        # window here says the connection did not come up, which sends
        # somebody to look at the servers when nothing is wrong with them.
        # Kept from the front, unlike the others: this message opens with the
        # host and port that could not be had and then names the process
        # holding it, and the last 400 characters of it begin halfway through
        # a word about socket addresses.
        if 'cannot listen on' in said:
            raise RuntimeError(f'port-taken: {said[:600]}')
        raise RuntimeError(f'did-not-start: {said[-400:]}')

    def holding(self):
        """Whether a switch should keep the machine pointed at the port while
        the worker behind it is replaced: the kill switch is on, and the
        machine is pointed at us now."""
        # The firewall's hold counts: it is the kill switch still at work
        # after the adapter went, and lifting it before the next worker is
        # up would put the seconds in between on the bare line. The lock's
        # hold does not: it is there whether or not anything was connected,
        # and no switch lifts it.
        return bool(self.kill_switch
                    and (self.engaged() or self.tun.held_by_kill_switch()))

    def engaged(self):
        """Whether Windows is pointed at this port, either way."""
        try:
            return bool(self.tun.engaged_for(self.port)
                        or self.sysproxy.engaged_for(self.port))
        except Exception:
            return False

    def blocked(self):
        """The kill switch at work: Windows pointed at a port with no worker
        behind it, on purpose, so nothing goes out until a reconnect or a
        Disconnect. What the window shows instead of "Disconnected"."""
        if self.running():
            return False
        return bool((self.kill_switch and self.engaged())
                    or self.tun.held_by_firewall())

    def kill_holding(self):
        """What a drop finds: whether the kill switch is keeping the line
        held, so the window says Blocked and leaves things as they are -
        or not, and the machine is put back the way Disconnect would.

        With the kill switch off, the lock's hold does not count: it is
        there whatever happened to the connection, so the drop is still
        tidied up and the lock goes on holding by itself."""
        if self.running():
            return False
        if self.kill_switch:
            return bool(self.engaged() or self.tun.held_by_firewall())
        return bool(self.tun.held_by_kill_switch())

    def connect(self, country, progress, provider=None, only=None,
                city=None, relay=None):
        """`relay` is (carrier, keep) when self.via is the upstream relay's
        port that leaves at the server: the worker then dials the exit
        through the server, end to end, and the adapter has to leave the
        relay client (carrier) and the server's addresses (keep) alone."""
        with self.lock:
            # A switch from one exit to another. With the kill switch on, the
            # machine stays pointed at the port while the old worker goes and
            # the new one is found, so the seconds in between fail rather
            # than leaving on the bare line.
            self.disconnect(quiet=True, hold=self.holding())

            took, server, ip, host = self.find_exit(
                country, progress, provider=provider, only=only,
                city=city)
            progress({'phase': 'starting', 'country': server.country,
                      'city': server.city})

            carrier, keep = relay or (None, [])
            self.relay_carrier = carrier
            self.relay_keep = list(keep or [])
            child, out_path = self._spawn(ip, host,
                                          self.auth_file_for(server))
            self._wait_listening(child, out_path)
            self.child = child

            self._engage(progress, keep=[ip] + self.relay_keep,
                         watch=child.pid)

            self.exit_info = {'ip': ip, 'host': host, 'country': server.country,
                              'city': server.city, 'provider': server.provider,
                              'file': server.file,
                              'answered': round(took, 2),
                              'pid': child.pid, 'since': time.time()}
            if relay:
                # Through the relay, though not by its exit chain: what
                # "the relay is carrying this" asks (Api._relay_carrying).
                self.exit_info['relayed'] = True
            self.expected_up = True
            # Deliberately NOT verified here. The connection is live the
            # moment the machine is pointed at a listening proxy; asking a
            # website to confirm it is a second network round trip, and
            # holding the word "connected" back for it made every connect a
            # second slower than it had to be. The caller confirms
            # afterwards and fills the address in when it arrives.
            return self.status()

    def connect_tunnel(self, address, label, progress, carrier=None,
                       exit_ip=None, provider=None, keep=None, file=None):
        """Come up on the relay client, whose local end is already listening.

        The half of connect() that chooses an exit has nothing to do here:
        the server was pointed at the exit before this was called, and which
        address the far end leaves by is its business, not ours. What is left
        is the same in both - spawn the worker, wait for it to listen, point
        the machine at it - so the window, the meter and the host list cannot
        tell the difference.
        """
        with self.lock:
            self.disconnect(quiet=True, hold=self.holding())
            progress({'phase': 'starting', 'country': label, 'city': ''})

            self.relay_carrier = carrier
            # The relay server's addresses, routed around the adapter: see
            # tunnel.Tunnel.dial_ips. The same on every exit through the one
            # server, so the adapter is kept as it is across switches.
            self.relay_keep = list(keep or [])
            child, out_path = self._spawn(None, None, tunnel=address)
            self._wait_listening(child, out_path)
            self.child = child

            self._engage(progress, keep=self.relay_keep, watch=child.pid)

            self.exit_info = {'ip': address, 'host': '', 'country': label,
                              'city': '', 'answered': 0.0,
                              'provider': provider, 'exitIp': exit_ip,
                              'pid': child.pid, 'since': time.time(),
                              'tunnel': True,
                              # The exit the server was set to, by config:
                              # what the exit watch moves away from.
                              'exitFile': file}
            self.expected_up = True
            return self.status()

    def disconnect(self, quiet=False, hold=False):
        """The machine goes back first, then the proxy stops.

        That order matters and is the only one that is safe: stopping the
        proxy while the machine still points at it leaves every request
        failing for as long as the restore takes, and if anything goes wrong
        in between, it leaves it failing for good.

        Unless failing is the point. With `hold` - a switch to another exit
        with the kill switch on - the machine is left pointed at the port
        and only the worker stops, so what is in flight fails until the next
        worker answers there. Disconnect, quitting and recovery never pass it.
        """
        self.expected_up = False
        # Only put Windows back if Windows is currently pointed at *us*.
        #
        # Two copies of this app share a data folder, and so share the file
        # that remembers what the proxy settings were before one of them
        # touched them. A second copy running on its own port would otherwise
        # find that stash on disconnect and "restore" it - taking the machine
        # off the first copy's connection, which is somebody's actual VPN.
        # Ours to put back means ours to have changed. The adapter is held to
        # the same rule.
        if not hold:
            self.release()
        rec = px.read_state(self.port)
        if rec:
            try:
                px.kill(rec['pid'])
            except Exception:
                pass

        # Reaped, and the handle let go of with it.
        #
        # Not housekeeping. On Windows a process object outlives the process
        # for as long as anyone holds a handle, and this object held one on
        # every proxy it started - so a force-killed worker stayed "running"
        # to anything that asked, its record survived, and the next connect
        # was refused with "a proxy is already up on port 8877" naming a pid
        # that had been dead for half an hour. alive() no longer answers that
        # way, and this stops the handle being held in the first place.
        child, self.child = self.child, None
        if child is not None:
            try:
                child.wait(timeout=5)
            except Exception:
                pass

        # And the record itself. Killed with /F, the worker never gets to
        # remove its own line, so the file keeps a proxy that is not there.
        # read_states() already leaves the dead ones out; writing back what
        # it returns is what takes them out of the file.
        try:
            px.put_states(px.read_states())
        except Exception:
            pass
        # The worker tidies its own meter file when it is interrupted, but a
        # kill on Windows gives it no chance to. Removing it here rather than
        # leaving it to be aged out means the next connection on this port
        # cannot be handed the last one's totals for a second and a half.
        try:
            px.clear_traffic(self.port)
            px.clear_hosts(self.port)
        except Exception:
            pass
        self.child = None
        self.exit_info = None
        if not quiet:
            return self.status()

    # -- pointing the machine at it ----------------------------------------

    def _engage(self, progress=None, keep=None, watch=None):
        """Point Windows at the worker, the way the settings say to.

        Not at all when the machine is to be left alone, and otherwise one
        way or the other, never both: an adapter carrying everything with
        the proxy setting still pointing at the same port would send each
        browser request through the worker twice.

        `keep` is the exit the worker dials, which the adapter must route
        around; `watch` is the worker, which the adapter goes down with.
        """
        adapter = self.set_system_proxy and self.route_with == 'tun'
        self.hand_split(adapter)
        if not self.set_system_proxy:
            # Windows left alone - which means put back: not on a port the
            # connection before this one held, nor under its adapter.
            if self.sysproxy.stashed():
                self.sysproxy.restore()
            if self.tun.running() and not self.tun.engaged_for(self.port):
                self.tun.stop()
            if self.tun.held_by_firewall():
                self.tun.release_firewall()
            return
        if adapter:
            if progress:
                progress({'phase': 'adapter'})
            # The person's own proxy, when the exit is reached through it,
            # carries the tunnel as much as gost does.
            carrier = program_on(self.via[1]) if self.via else None
            if self.relay_carrier:
                # Through the upstream relay, gost is what reaches the
                # server: its own connections have to stay off the adapter
                # or they would loop back into it.
                carrier = self.relay_carrier
            rules = split.rules(self.split)
            # Without a split, UDP is refused for everything already.
            if rules and self.webrtc_guard:
                rules = dict(split.private(rules), guardUdp=list(guard.BROWSERS))
            keeps = (list(keep) if isinstance(keep, (list, tuple))
                     else [keep] if keep else [])
            want = dict(keep=keeps, own=[sys.executable],
                        carriers=[carrier] if carrier else [],
                        split_rules=rules)
            # The adapter that held the line through a switch is kept as it
            # is, when it is the adapter this connection would have started
            # anyway: taking it down to bring the same one up again would be
            # a gap on the bare line and a second UAC prompt. It is told the
            # new worker to watch instead. The new exit's address is not in
            # its route exclusions, and does not need to be - the worker's
            # connection to it is left out by process, as this app's are.
            if (self.kill_switch and self.tun.engaged_for(self.port)
                    and self.tun.same_config(self.port, **want)):
                self.tun.rewatch(watch)
                self.tun.set_hold(True)
                return
            self.tun.start(self.port, watch=watch, hold=self.kill_switch,
                           **want)
            if self.sysproxy.stashed():
                self.sysproxy.restore()
        else:
            if progress:
                progress({'phase': 'routing'})
            self.sysproxy.engage('127.0.0.1', self.port)
            # A firewall hold from an adapter that died (tun.KILL_PS) let this
            # worker out - it is one of the programs it allows - but nothing
            # else. With the proxy setting carrying traffic again it has done
            # its job; no adapter is coming to lift it, so it is lifted here.
            if self.tun.held_by_firewall():
                self.tun.release_firewall()
            # And an adapter still up for another port would go on carrying
            # the whole machine there.
            if self.tun.running() and not self.tun.engaged_for(self.port):
                self.tun.stop()

    def hand_split(self, adapter=None):
        """Give the split rules to whichever is deciding: the worker, by its
        file, unless the adapter is - then the worker is told "off", so a
        connection sing-box already decided is not decided again by
        something that sees less of it.
        """
        if adapter is None:
            adapter = self.set_system_proxy and self.route_with == 'tun'
        split.write_worker_file(None if adapter else self.split,
                                resolver=None if adapter else tun.line_dns(),
                                leakproof=self.webrtc_guard)

    def release(self):
        """Take Windows off the worker, whichever way it was put on - and
        only if it was put on for this port (see disconnect)."""
        if self.tun.engaged_for(self.port):
            self.tun.stop()
        if self.sysproxy.engaged_for(self.port):
            self.sysproxy.restore()
        # And the kill switch's firewall hold, left when sing-box went by
        # itself (tun.KILL_PS). Disconnect and quitting are the "let go" it
        # waits for; one UAC prompt from an unelevated window.
        if self.tun.held_by_firewall():
            self.tun.release_firewall()
        # Whatever still reaches the worker now - a program pointed at the
        # port by hand - is the worker's to decide again.
        self.hand_split(adapter=False)

    def reroute(self):
        """A changed setting, applied to a connection that is already up.

        The machine comes off whichever way it is on and goes back on the
        way the settings now say. The worker is not touched, so the exit
        that was raced for stays the exit.
        """
        rec = self.running()
        if not rec:
            return False
        keep = (self.exit_info or {}).get('ip') or rec.get('ip')
        self.release()
        self._engage(keep=keep, watch=rec['pid'])
        return True

    # -- moving it ---------------------------------------------------------

    def set_port(self, port):
        """Listen somewhere else, and take a live connection with you.

        Applied now rather than at the next connect. The alternative is a
        field reading 9050 while Windows is still pointed at 8877, and the
        one thing this window cannot do is show a number that has stopped
        being true - it is the only evidence anyone has that the app is doing
        what it says.

        So while something is up, this is a move: the machine goes back, the
        worker is stopped, and the same exit is dialled again on the new port.
        The exit is not re-chosen. It was raced for and accepted the
        credentials, and throwing that away to change a port number would
        cost the several seconds of probing that finding it took.
        """
        port = clean_port(port)
        if port == self.port:
            return {'moved': False, 'busy': False, **self.status()}

        with self.lock:
            rec = self.running()
            if not rec:
                # Nothing is up, so this is only a number to remember. A port
                # somebody else holds is still allowed: whatever has it may
                # well be gone by the time anyone presses Connect. Said, not
                # refused - the caller passes the warning on.
                self.port = port
                return {'moved': False, 'busy': port_holder(port) is not None,
                        **self.status()}

            # exit_info is empty when this window did not start the proxy -
            # closing it leaves the connection up on purpose, and the next
            # launch adopts it. The state file knows which exit it is, and a
            # move that skipped this case would change the number while
            # leaving the old worker running and the machine pointed at it.
            info = self.exit_info or {'ip': rec['ip'], 'host': rec['name']}

            # Connected, the same tolerance would be a working connection
            # traded for one that cannot come up. Checked before anything is
            # torn down, so a refusal costs nothing.
            held = port_holder(port, self.listen_host())
            if held is not None:
                raise RuntimeError(
                    f'Something is already on 127.0.0.1:{port}'
                    + (f' - our own proxy to {held["name"]}, pid {held["pid"]}.'
                       if held.get('pid') else
                       ', and it is not ours. Pick another port.'))

            # Held through the move with the kill switch on: the old port
            # stays the machine's until the new one is engaged in its place.
            held = self.holding()
            self.disconnect(quiet=True, hold=held)
            old = self.port
            self.port = port
            if info.get('tunnel'):
                child, out_path = self._spawn(None, None, tunnel=info['ip'])
            else:
                # With the credential of the exit it is moving, as the race
                # chose it - not the default one, which opens only Surfshark.
                child, out_path = self._spawn(
                    info['ip'], info['host'],
                    auth_file_of(info.get('provider'), None))
            self._wait_listening(child, out_path)
            self.child = child
            if held and self.tun.engaged_for(old):
                # An adapter carrying traffic to the old port is no use on
                # the new one; _engage brings up the right one.
                self.tun.stop()
            self._engage(keep=(getattr(self, 'relay_keep', None) if info.get('tunnel')
                               else info.get('ip')),
                         watch=child.pid)
            # Everything already known about this exit survives the move -
            # the country, how fast it answered, and the address Cloudflare
            # confirmed. Only the process is new.
            self.exit_info = {**info, 'pid': child.pid}
            self.expected_up = True
            return {'moved': True, 'busy': False, **self.status()}

    def set_lan_share(self, on, force=False):
        """Offer the connection to the other devices on the Wi-Fi, or stop.

        Applied now for the same reason set_port is: a switch that says
        "sharing" while the worker still listens on the loopback is a phone
        that cannot connect and a window that gives no hint why. The listen
        address is fixed when the worker binds, so a live connection is a
        move - the machine goes back, the worker is stopped and the same
        exit is dialled again, listening on the other address. The exit is
        not re-chosen, for the reason given there.

        Returns what the window needs: 'now' when a running worker was
        restarted, 'next' when there was nothing up and it will simply bind
        the new address when it starts.

        `force` restarts a worker that is already sharing: it holds the old
        password in its environment, so a new password needs a new worker.
        """
        on = bool(on)
        with self.lock:
            rec = self.running()
            if not rec:
                # Nothing is up, so this is only a choice to remember.
                self.lan_share = on
                return {'applied': 'next', 'moved': False}

            # What the running worker actually bound, from the record it
            # wrote, rather than from what this object believes: a copy of
            # the window that was closed and reopened adopts a worker started
            # under the old setting, and the two can disagree.
            wide = rec.get('host') not in (paths.LOOPBACK_HOST, 'localhost')
            self.lan_share = on
            if wide == on and not force:
                return {'applied': 'now', 'moved': False}

            info = self.exit_info or {'ip': rec['ip'], 'host': rec['name']}
            self.disconnect(quiet=True, hold=self.holding())
            # A Windscribe exit opens with its own credential; the one that
            # was raced for decides, as it did the first time.
            auth = auth_file_of(info.get('provider'), None)
            if info.get('tunnel'):
                child, out_path = self._spawn(None, None, tunnel=info['ip'])
            else:
                child, out_path = self._spawn(info['ip'], info['host'], auth)
            self._wait_listening(child, out_path)
            self.child = child
            self._engage(keep=(getattr(self, 'relay_keep', None) if info.get('tunnel')
                               else info.get('ip')),
                         watch=child.pid)
            self.exit_info = {**info, 'pid': child.pid}
            self.expected_up = True
            return {'applied': 'now', 'moved': True}

    def lan_clients(self):
        """Distinct devices other than this one that used the shared proxy in
        the last few minutes, read from the file the worker keeps."""
        if not self.lan_share:
            return []
        try:
            return px.read_clients(self.port)
        except Exception:
            return []

    def lan_listening(self):
        """Whether the running worker is really bound beyond the loopback -
        what the record it wrote says, not what this object was told."""
        rec = self.running()
        return bool(rec) and rec.get('host') not in (
            paths.LOOPBACK_HOST, 'localhost')

    # -- is it actually working -------------------------------------------

    def verify(self, timeout=15):
        """Ask something on the other side who it thinks we are.

        Through the local proxy rather than around it, so this exercises the
        whole chain the browser will use rather than just the far end.

        Cloudflare's trace endpoint rather than one of the ip-lookup
        services: it is plain key=value, it is not rate limited, and it does
        not decide to answer 406 to a request it does not like the shape of.
        This readout is the only evidence the user has that the app is doing
        what it claims, so it cannot be built on something that says no when
        it is busy.
        """
        proxy = f'http://127.0.0.1:{self.port}'
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({'http': proxy, 'https': proxy}))
        req = urllib.request.Request(
            'https://www.cloudflare.com/cdn-cgi/trace',
            headers={'User-Agent': px.UA_BROWSER})
        with opener.open(req, timeout=timeout) as r:
            body = r.read(4096).decode('utf-8', 'replace')
        seen = dict(line.split('=', 1) for line in body.splitlines()
                    if '=' in line)
        return {'ip': seen.get('ip'),
                'country': (seen.get('loc') or '').lower(),
                'colo': seen.get('colo')}

    def current_ip(self, timeout=8):
        """The address you present right now, asked without the proxy.

        Deliberately not through any opener that might inherit the system
        proxy setting - if this went through our own proxy it would report
        the exit and quietly claim nothing had changed.
        """
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            'https://www.cloudflare.com/cdn-cgi/trace',
            headers={'User-Agent': px.UA_BROWSER})
        with opener.open(req, timeout=timeout) as r:
            body = r.read(4096).decode('utf-8', 'replace')
        seen = dict(line.split('=', 1) for line in body.splitlines()
                    if '=' in line)
        return {'ip': seen.get('ip'), 'country': (seen.get('loc') or '').lower()}

    # -- what state are we in ---------------------------------------------

    def running(self):
        rec = px.read_state(self.port)
        return rec if rec and px.alive(rec['pid']) else None

    # How stale a reading may be before it stops counting as one. The worker
    # writes every second, so three is a couple of missed writes - a busy
    # machine, a slow disk - rather than a proxy that has gone.
    STALE_AFTER = 3.5

    def traffic(self):
        """How much has gone each way, or nothing if nobody is counting.

        Nothing, rather than zeroes, when there is no proxy: zeroes are a
        real reading of a quiet line and the window draws them as one. A
        connection that has ended has no reading at all, and saying so is
        what lets the meter be put away instead of frozen at its last value.

        The pid is checked against the state file as well as the timestamp.
        A worker killed outright never gets to delete its file, so the one
        left on disk can belong to a proxy that stopped and a new proxy on
        the same port would otherwise inherit its totals.
        """
        rec = self.running()
        if not rec:
            return None
        got = px.read_traffic(self.port)
        if not got or got.get('pid') != rec['pid']:
            return None
        stale = (time.time() - float(got.get('at') or 0)) > self.STALE_AFTER
        return {'live': True,
                'up': int(got.get('up') or 0),
                'down': int(got.get('down') or 0),
                # A stale file's rate is the rate a second before whatever
                # went wrong, which on screen is a line still moving for a
                # connection that may not be. The totals are the last true
                # thing it said, so those are kept and the rates are not.
                'upRate': 0.0 if stale else float(got.get('up_bps') or 0),
                'downRate': 0.0 if stale else float(got.get('down_bps') or 0),
                'since': float(got.get('since') or 0),
                'stale': stale}

    def exit_health(self):
        """What the worker has seen of its exit (px.ExitHealth): seconds
        since it last answered, and how many tries to how many different
        places went unanswered since. Nothing when there is no worker, its
        file is someone else's or stale, or it does not say.

        Stale is nothing here rather than a reading: a number from a worker
        that stopped writing is the last thing it saw, not what is true now,
        and this one decides whether to leave an exit."""
        rec = self.running()
        if not rec:
            return None
        got = px.read_traffic(self.port)
        if not got or got.get('pid') != rec['pid']:
            return None
        if (time.time() - float(got.get('at') or 0)) > self.STALE_AFTER:
            return None
        seen = got.get('exit')
        if not isinstance(seen, dict):
            return None
        try:
            return {'quiet': float(seen.get('quiet') or 0),
                    'misses': int(seen.get('misses') or 0),
                    'targets': int(seen.get('targets') or 0)}
        except (TypeError, ValueError):
            return None

    def replacement(self, skip, progress=None):
        """Another exit in the same country as the one in use, raced while
        the one in use stays up. Its config's filename, or None.

        Raced first and switched to after, never the other way round: when
        nothing answers it is as often this line that has gone as the exit,
        and then the connection in place is the one that comes back by
        itself when the line does. Tearing it down first would turn a minute
        without a line into a Disconnect somebody has to notice and undo.

        The country rather than the pick: a pick of one named exit is the
        exit that went quiet, and its country is what the person chose it
        for. Any provider there - which company carries it matters less than
        whether anything does."""
        info = self.exit_info or {}
        country = info.get('country')
        if not country or info.get('tunnel'):
            return None
        try:
            _, server, _, _ = self.find_exit(
                country, progress or (lambda p: None), skip=tuple(skip or ()))
        except Exception:
            return None
        return server.file

    def hosts(self):
        """What went where, and which program asked for it.

        Checked the same way as traffic(): the pid on the file against the pid
        in the state file, so a list left behind by a proxy that was killed is
        not shown as this one's. Nothing is trusted from the rows themselves -
        a hostname in here is whatever a program on this machine asked for,
        and it reaches the page as text to be put in a list.
        """
        rec = self.running()
        if not rec:
            return None
        got = px.read_hosts(self.port)
        if not got or got.get('pid') != rec['pid']:
            return None
        rows = [{'host': str(r.get('host') or '')[:120],
                 'app': (str(r['app'])[:60] if r.get('app') else None),
                 'pid': int(r.get('pid') or 0),
                 'up': int(r.get('up') or 0),
                 'down': int(r.get('down') or 0),
                 'hits': int(r.get('hits') or 0),
                 'live': int(r.get('live') or 0),
                 'first': float(r.get('first') or 0),
                 'last': float(r.get('last') or 0)}
                for r in (got.get('rows') or [])]
        return {'live': True, 'rows': rows,
                'total': int(got.get('total') or len(rows)),
                'since': float(got.get('since') or 0),
                'at': float(got.get('at') or 0),
                # The list is written every other second, so a page that
                # polls faster than that is looking at the same answer twice.
                # Said out loud rather than left to be worked out from `at`.
                'every': px.LEDGER_EVERY}

    def status(self):
        rec = self.running()
        adapter = self.tun.engaged_for(self.port)
        engaged = adapter or self.sysproxy.engaged_for(self.port)
        state = 'off'
        if rec and (engaged or not self.set_system_proxy):
            state = 'on'
        elif rec or engaged:
            # One without the other is not a working connection, and saying
            # "connected" here would be a lie the user pays for in failed
            # page loads.
            state = 'broken'
        out = {'state': state, 'port': self.port,
               'folder': self.folder,
               'systemProxy': self.set_system_proxy,
               'routeWith': self.route_with,
               'tun': adapter,
               # Pointed at a port nobody answers, on purpose (kill switch).
               # Or held by the firewall, once the adapter itself is gone.
               'blocked': bool(not rec and ((self.kill_switch and engaged)
                                            or self.tun.held_by_firewall())),
               # "Internet only through Relay" is on: the firewall's hold
               # is the resting state, and only a connection or turning the
               # lock off gets anything out.
               'locked': self.tun.locked(),
               'killSwitch': self.kill_switch,
               'owed_restore': bool(self.sysproxy.stashed())}
        if rec:
            out['exit'] = {'ip': rec['ip'], 'host': rec['name'],
                           'since': rec['since']}
        if self.exit_info:
            out['exit'] = {**out.get('exit', {}), **self.exit_info}
            out['exit'].pop('since', None)
        return out
