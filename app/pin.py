"""Pinning a folder of configs to real addresses, from the window.

A downloaded .ovpn points at a hostname, and on a censored line that hostname
is the weak link: the resolver answers with an address on your own LAN,
OpenVPN dials it, and nothing ever leaves the building. Resolving that name
over DoH and writing the answer into the config is what fixes it, and
Resolve-OvpnRemote.ps1 is the thing that does it.

That script is not reimplemented here, for the same reason the sweep is not.
It is the file that was measured and argued over - which answers count as
forged, how a config's line endings survive being rewritten, how the
PowerShell that ships with Windows reads the JSON - and a second copy of that
in Python would drift from it within a week. This starts it, reads what it
says, and turns that into something a window can show.

Why this is a quarter the length of sweep.py, which does the same job for the
other script: pinning needs no administrator rights and no openvpn.exe.
Nothing is elevated, so there is a pipe to read rather than a log file to
poll from the other side of a boundary, and stopping it is killing it rather
than asking it to notice a file appearing.

The one thing this adds to the script is the choice the window has to offer.
The script's own default is neither of the two answers - it tries direct and
goes hunting for a local proxy the moment that fails, which is the right
reflex at a terminal and is a third answer nobody chose in a window with two
buttons on it. So the window always says which, every time: -Proxy for one,
-NoProxy for the other.
"""

import json
import math
import os
import re
import socket
import subprocess
import threading
import urllib.request

import paths
import sweep

# The two answers, and the port the one that needs a number defaults to -
# v2rayN, Nekoray and sing-box all listen there, which is why it is first in
# the script's own list of ports to try.
ROUTES = ('system', 'proxy', 'direct')


def system_proxy():
    """Windows' own proxy setting as (host, port), or None when it is off.

    The default way to look names up: whatever this machine is already set
    to go out by - Relay itself while it is connected, another tool's proxy,
    or nothing at all, in which case the lookups go straight out.
    """
    if os.name != 'nt':
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r'Software\Microsoft\Windows\CurrentVersion\Internet Settings') as k:
            on = winreg.QueryValueEx(k, 'ProxyEnable')[0]
            server = winreg.QueryValueEx(k, 'ProxyServer')[0]
    except OSError:
        return None
    if not on or not server:
        return None
    return parse_proxy_server(server)


def parse_proxy_server(server):
    """Windows' ProxyServer value as (host, port), or None."""
    server = str(server or '').strip()
    if '=' in server:
        # "http=host:port;https=host:port" - the HTTPS one carries DoH.
        parts = dict(x.split('=', 1) for x in server.split(';') if '=' in x)
        server = parts.get('https') or parts.get('http') or ''
    server = re.sub(r'^[a-z]+://', '', server)
    host, _, port = server.rpartition(':')
    try:
        return (host or '127.0.0.1', int(port))
    except ValueError:
        return None
DEFAULT_PORT = 10808

# The script's own default, and its ceiling.
DEFAULT_MAX_IPS = 4
MAX_IPS_CEILING = 32

# One DoH request per distinct hostname, and one TCP probe per file written.
# Both are a second or two on a working line; this is only ever used to say
# "about a minute", so it is deliberately coarse.
SECONDS_EACH = 1.6

# The script's own lines, as they arrive down the pipe. The [ ok ] / [warn] /
# [fail] prefixes are the repo's, and the colour they are printed in does not
# survive redirection, which is convenient.
LINE_TOTAL = re.compile(r'^\s*Configs \((\d+)\)\s*$')
LINE_NOTHING = re.compile(r'^\s*Nothing to do yet\s*$')
LINE_WROTE = re.compile(r'^\s*\[(?: ok |warn)\]\s+(\S+\.ovpn)\s{2,}'
                        r'(\d{1,3}(?:\.\d{1,3}){3}):(\d+)\s*(.*?)\s*$')
LINE_SKIP = re.compile(r'^\s*\[(?:warn|fail)\]\s+(\S+\.ovpn):\s+(.+?)\s*$')
LINE_FORGED = re.compile(r'^\s*\[warn\]\s+(\S+):\s+threw away (.+?)'
                         r' - not a public address\s*$')
LINE_NAMED = re.compile(r'using the proxy you named:\s+(\S+)')
LINE_FOUND = re.compile(r'DoH will go through\s+(\S+)')
LINE_DIRECT = re.compile(r'DoH works directly')
LINE_FAIL = re.compile(r'^\s*\[fail\]\s+(.+?)\s*$')

# de-fra.prod.surfshark.com_tcp_1.2.3.4.ovpn -> the file it was made from.
# Several addresses for one hostname means several files, and they are one
# config's worth of progress between them, not four.
FROM_NAME = re.compile(r'_\d{1,3}(?:\.\d{1,3}){3}\.ovpn$')


def source_dir():
    """The inbox: where the files you downloaded from the provider go.

    The same folder the script uses when nobody tells it otherwise, so a run
    from the window and a run from a terminal read the same pile.
    """
    return os.path.join(paths.DATA_DIR, 'configs')


def out_dir():
    """And where the pinned copies land - also the script's own default, and
    one of the three folders the app looks in for servers to connect to."""
    return os.path.join(paths.DATA_DIR, 'pinned')


# The script's own list of ports to try, in its order, for when nobody has
# said which. Copied rather than parsed out of the .ps1 - it is one line, and
# a proxy that is not on it can still be named by hand.
PROXY_PORTS = (10808, 10809, 7890, 7891, 2080, 2081, 1080, 1081, 8889, 8080,
               20171, 12334)


def proxy_answer(port, host='127.0.0.1', timeout=5.0):
    """What a CONNECT to the DoH host through that port gets back.

    'none' nothing is listening; 'ok' it opened the tunnel; 'auth' it wants a
    password (407), which is a proxy that is there and will refuse every
    lookup; 'refused' any other answer, including a SOCKS-only port closing
    on an HTTP request; 'slow' no answer in time, which a proxy on a slow
    tunnel can be and is not held against it.

    The question Test-HttpProxy in the script asks, asked here too, because
    listening is not the same as carrying: Happ listens on 10808 and answers
    407 to everything, and a run through it was 142 "could not resolve"s.
    """
    try:
        sock = socket.create_connection((host, int(port)), 1.0)
    except (OSError, ValueError, OverflowError):
        return 'none'
    try:
        sock.settimeout(timeout)
        sock.sendall(b'CONNECT cloudflare-dns.com:443 HTTP/1.1\r\n'
                     b'Host: cloudflare-dns.com:443\r\n\r\n')
        head = sock.recv(256)
    except socket.timeout:
        return 'slow'
    except OSError:
        return 'refused'
    finally:
        sock.close()
    m = re.match(rb'HTTP/1\.[01] (\d{3})', head)
    if not m:
        return 'refused'
    code = int(m.group(1))
    return 'ok' if code == 200 else 'auth' if code == 407 else 'refused'


def find_port(first=DEFAULT_PORT):
    """The first local port that really carries a lookup, or None."""
    for port in (first, *(p for p in PROXY_PORTS if p != first)):
        if proxy_answer(port) == 'ok':
            return port
    return None


# One name, asked of Cloudflare's resolver with no proxy, to tell whether a
# lookup can go straight out from this line at all.
DOH_PROBE = 'https://cloudflare-dns.com/dns-query?name=example.com&type=A'


def direct_doh(timeout=10.0, tries=2):
    """Whether DNS-over-HTTPS answers with no proxy at all.

    Asked twice before the answer is no: on the line this app is for a
    single attempt can fail where the next one passes, and one failure is
    not the same as a blocked resolver. A forged answer cannot get here -
    the certificate is checked - so any A record back means the route works.
    """
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(
        DOH_PROBE, headers={'Accept': 'application/dns-json',
                            'User-Agent': 'ovpn-pin'})
    for _ in range(max(1, tries)):
        try:
            with opener.open(request, timeout=timeout) as response:
                body = json.loads(response.read().decode('utf-8', 'replace'))
        except (OSError, ValueError):
            # URLError, timeouts and TLS failures are all OSErrors.
            continue
        if isinstance(body, dict) and any(
                isinstance(a, dict) and a.get('type') == 1
                for a in body.get('Answer') or []):
            return True
    return False


def auto_route(port_hint=DEFAULT_PORT):
    """('direct', None), ('proxy', port), or (None, None) when neither works.

    Direct first: it needs nothing else running, and a lookup that works
    without a proxy keeps working when that proxy is closed. Then whatever
    local proxy (v2rayN, Clash, Nekoray, Hiddify...) really carries one."""
    if direct_doh():
        return 'direct', None
    found = find_port(clean_port(port_hint))
    if found:
        return 'proxy', found
    return None, None


def clean_port(value, fallback=DEFAULT_PORT):
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return fallback
    return port if 1 <= port <= 65535 else fallback


def clean_max_ips(value, fallback=DEFAULT_MAX_IPS):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(1, min(MAX_IPS_CEILING, n))


def estimate_minutes(count, max_ips):
    """Long enough to be worth saying, short enough that nobody leaves the
    room. One hostname is one lookup however many files come out of it, so
    this leans on the file count rather than multiplying by max_ips."""
    if not count:
        return 0
    return max(1, math.ceil(count * SECONDS_EACH * (1 + max_ips / 8) / 60))


def outcome_of(note):
    """What the note on the end of a written line means.

    'reachable', 'NOT reachable', '(udp - not testable)', or nothing at all
    when the reachability check was turned off.
    """
    said = (note or '').strip().lower()
    if said.startswith('not reachable'):
        return 'unreachable'
    if said.startswith('reachable'):
        return 'reachable'
    if said.startswith('(udp'):
        return 'udp'
    return 'written'


class Pin:
    """One pinning run at a time, and always able to say what it is doing."""

    def __init__(self):
        self.lock = threading.Lock()
        self.thread = None
        self.proc = None
        self.state = 'idle'          # idle | running | done
        self.results = []
        self.error = None
        self.route = None            # what the script said it was using
        self.out = None
        self.total = 0
        self.seen = set()
        self.stopping = False

    # -- before it starts --------------------------------------------------

    def blockers(self, folder, out, route, port, quick=False):
        """Everything that would make a run fail or lie, asked before the
        person presses anything.

        quick leaves out the one check that touches a socket - whether the
        proxy they named is actually there. Right when the sheet opens and
        right before Start; wrong on every keystroke in the port field.
        """
        said = []
        if os.name != 'nt':
            said.append({'kind': 'windows',
                         'say': 'Pinning runs the PowerShell resolver, so it '
                                'only works on Windows.'})
            return said
        if not os.path.isfile(sweep.library_path()):
            said.append({'kind': 'no-script',
                         'say': f'{sweep.LIBRARY} is not beside the app, so '
                                f'there is nothing to resolve with.'})
        if not sweep.configs_in(folder):
            said.append({'kind': 'no-configs',
                         'say': 'No .ovpn files in that folder. Put the ones '
                                'you downloaded from your provider in it '
                                'first.'})
        # Writing the copies back into the folder they came from means the
        # next run reads its own output and pins an address that is already
        # an address. The script has -InPlace for people who really want
        # that; this is not it.
        if folder and out and os.path.normcase(os.path.abspath(folder)) \
                == os.path.normcase(os.path.abspath(out)):
            said.append({'kind': 'same-folder',
                         'say': 'The pinned copies would land on top of the '
                                'originals, and the next run would pin its '
                                'own output. Choose a different folder for '
                                'them.'})
        if route == 'system':
            sp = system_proxy()
            if sp and not quick:
                answer = proxy_answer(sp[1], sp[0])
                where = f'{sp[0]}:{sp[1]}'
                if answer == 'none':
                    said.append({'kind': 'no-proxy', 'where': where,
                                 'answer': answer,
                                 'say': f'Windows is set to the proxy {where}, but '
                                        f'nothing is listening there. Pick Direct, '
                                        f'or start that proxy.'})
                elif answer == 'auth':
                    said.append({'kind': 'no-proxy', 'where': where,
                                 'answer': answer,
                                 'say': f'Windows\' proxy {where} asks for a '
                                        f'password, so every lookup through it '
                                        f'is refused. Pick Proxy and give an HTTP '
                                        f'port, or Direct.'})
                elif answer == 'refused':
                    said.append({'kind': 'no-proxy', 'where': where,
                                 'answer': answer,
                                 'say': f'Windows\' proxy {where} will not carry '
                                        f'a lookup. Pick Proxy or Direct.'})
            return said
        answer = proxy_answer(port) if route == 'proxy' and not quick else None
        if answer == 'none':
            said.append({'kind': 'no-proxy', 'where': f'127.0.0.1:{port}',
                         'answer': 'none',
                         'say': f'Nothing is listening on 127.0.0.1:{port}. '
                                f'Start your proxy - v2rayN, Clash, Nekoray, '
                                f'sing-box, Hiddify - or resolve directly.'})
        elif answer == 'auth':
            said.append({'kind': 'no-proxy', 'where': f'127.0.0.1:{port}',
                         'answer': 'auth',
                         'say': f'127.0.0.1:{port} asks for a password, so '
                                f'every lookup through it is refused. Use '
                                f'your proxy\'s HTTP port - often the next '
                                f'number up - or resolve directly.'})
        elif answer == 'refused':
            said.append({'kind': 'no-proxy', 'where': f'127.0.0.1:{port}',
                         'answer': 'refused',
                         'say': f'127.0.0.1:{port} answers but will not '
                                f'carry a lookup. Use your proxy\'s HTTP '
                                f'port, or resolve directly.'})
        return said

    def plan(self, folder=None, out=None, route='system', port=DEFAULT_PORT,
             max_ips=DEFAULT_MAX_IPS, quick=False):
        folder = folder or source_dir()
        out = out or out_dir()
        route = route if route in ROUTES else 'system'
        sp = system_proxy() if route == 'system' else None
        port = clean_port(port)
        max_ips = clean_max_ips(max_ips)
        total = len(sweep.configs_in(folder))
        return {'folder': folder,
                'out': out,
                'total': total,
                # What is already there. A folder with four hundred files in
                # it from a run last month is the difference between "this
                # wrote nothing" and "this had nothing to do".
                'existing': len(sweep.configs_in(out)),
                'route': route,
                'port': port,
                # What "System" means right now: Windows' proxy, or none.
                'systemProxy': f'{sp[0]}:{sp[1]}' if sp else None,
                'maxIps': max_ips,
                # The ceiling, not a promise: most hostnames answer with
                # fewer addresses than the cap allows.
                'most': total * max_ips,
                'minutes': estimate_minutes(total, max_ips),
                # Whether the proxy was really asked. A quick plan skips the
                # socket, so the page must not paint a stale answer as a
                # fresh one - a port that was answering before somebody
                # changed the number is not an answer about the new number.
                'checked': not quick,
                'blockers': self.blockers(folder, out, route, port, quick),
                'state': self.state}

    # -- running it --------------------------------------------------------

    def start(self, folder, out, emit, route='system', port=DEFAULT_PORT,
              max_ips=DEFAULT_MAX_IPS, test=True):
        with self.lock:
            if self.state == 'running':
                return {'ok': False, 'error': 'A run is already going.'}
            folder = folder or source_dir()
            out = out or out_dir()
            route = route if route in ROUTES else 'system'
            port = clean_port(port)
            max_ips = clean_max_ips(max_ips)

            blockers = self.blockers(folder, out, route, port)
            if blockers:
                return {'ok': False, 'error': blockers[0]['say'],
                        'kind': blockers[0]['kind'],
                        'where': blockers[0].get('where', ''),
                        'blockers': blockers}

            total = len(sweep.configs_in(folder))
            self.state = 'running'
            self.stopping = False
            self.results = []
            self.error = None
            self.route = None
            self.out = out
            self.total = total
            self.seen = set()
            self.thread = threading.Thread(
                target=self._run,
                args=(folder, out, route, port, max_ips, test, emit),
                daemon=True)
            self.thread.start()
        return {'ok': True, 'total': total, 'out': out,
                'minutes': estimate_minutes(total, max_ips)}

    def cancel(self):
        """Kill it. Nothing is elevated and nothing else was started, so this
        is the whole of stopping - the files already written stay written,
        which is the point of writing one per config rather than a batch at
        the end."""
        if self.state != 'running':
            return {'ok': False}
        self.stopping = True
        proc = self.proc
        if proc:
            try:
                proc.kill()
            except OSError:
                pass
        return {'ok': True}

    # -- the work ----------------------------------------------------------

    def _argv(self, folder, out, route, port, max_ips, test):
        argv = ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                '-File', sweep.library_path(),
                '-Path', folder,
                '-OutDir', out,
                '-StateDir', paths.STATE_DIR,
                '-MaxIps', str(max_ips)]
        # Always one or the other, never the script's own default. Left to
        # itself it would try direct and then go looking for a proxy, which
        # is a third answer to a question the window asked as two.
        if route == 'system':
            sp = system_proxy()
            argv += (['-Proxy', f'http://{sp[0]}:{sp[1]}'] if sp else ['-NoProxy'])
        elif route == 'proxy':
            argv += ['-Proxy', f'http://127.0.0.1:{port}']
        else:
            argv += ['-NoProxy']
        if not test:
            argv += ['-NoTest']
        return argv

    def _run(self, folder, out, route, port, max_ips, test, emit):
        try:
            os.makedirs(out, exist_ok=True)
        except OSError as e:
            self._finish(emit, error=f'Could not make {out}: {e}')
            return

        emit({'phase': 'starting', 'total': self.total, 'out': out,
              'route': route, 'port': port})

        try:
            self.proc = subprocess.Popen(
                self._argv(folder, out, route, port, max_ips, test),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=sweep.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        except (OSError, subprocess.SubprocessError) as e:
            self._finish(emit, error=f'Could not start the resolver: {e}')
            return

        # Bytes rather than text=True on purpose: PowerShell writes whatever
        # the console encoding is once redirected, and a config named in a
        # language this machine is not set to would otherwise raise a decode
        # error in the middle of a run that was going fine.
        last_fail = None
        for raw in self.proc.stdout:
            line = raw.decode('utf-8', 'replace').rstrip('\r\n')
            said = self._saw(line, emit)
            if said:
                last_fail = said
        code = self.proc.wait()
        self.proc = None

        if self.stopping:
            self._finish(emit, cancelled=True)
        elif code != 0:
            # The script's own last words, which are more use than its exit
            # code - it prints the reason and then exits 1.
            self._finish(emit, error=last_fail
                         or f'The resolver stopped with code {code}.')
        else:
            self._finish(emit)

    def _saw(self, line, emit):
        """One line of the script's output. Returns the text of a [fail] line
        so the caller can keep the last one as the reason."""
        m = LINE_TOTAL.search(line)
        if m:
            # What the script found in the folder, which beats what this side
            # counted: it is the one doing the reading.
            self.total = int(m.group(1))
            emit({'phase': 'resolving', 'done': 0, 'total': self.total,
                  'route': self.route})
            return None

        if LINE_NOTHING.search(line):
            self.total = 0
            return None

        m = LINE_NAMED.search(line) or LINE_FOUND.search(line)
        if m:
            self.route = m.group(1)
            emit({'phase': 'route', 'via': self.route})
            return None
        if LINE_DIRECT.search(line):
            self.route = 'direct'
            emit({'phase': 'route', 'via': 'direct'})
            return None

        m = LINE_WROTE.search(line)
        if m:
            name, ip, port, note = m.groups()
            self._result(emit, FROM_NAME.sub('.ovpn', name), name,
                         outcome_of(note), ip=ip, port=int(port))
            return None

        m = LINE_FORGED.search(line)
        if m:
            # Not a result of its own - it is the censor being caught, and it
            # belongs to whichever config is being read right now.
            emit({'phase': 'forged', 'host': m.group(1),
                  'addresses': m.group(2)})
            return None

        m = LINE_SKIP.search(line)
        if m:
            self._result(emit, m.group(1), None, 'skipped', detail=m.group(2))
            return None

        m = LINE_FAIL.search(line)
        if m:
            return m.group(1)
        return None

    def _result(self, emit, source, written, outcome, ip=None, port=None,
                detail=None):
        self.seen.add(source)
        row = {'source': source, 'name': written or source, 'outcome': outcome,
               'ip': ip, 'port': port, 'detail': detail}
        self.results.append(row)
        emit({'phase': 'result', 'done': len(self.seen), 'total': self.total,
              **row})

    def _finish(self, emit, error=None, cancelled=False):
        self.state = 'done'
        self.error = error
        written = [r for r in self.results if r['outcome'] != 'skipped']
        emit({'phase': 'finished',
              'read': len(self.seen),
              'total': self.total,
              'written': len(written),
              'reachable': len([r for r in written
                                if r['outcome'] == 'reachable']),
              'unreachable': len([r for r in written
                                  if r['outcome'] == 'unreachable']),
              'skipped': len([r for r in self.results
                              if r['outcome'] == 'skipped']),
              'out': self.out,
              # Re-read from disk rather than counted from what went past: a
              # cancelled run leaves what earlier runs wrote standing, and
              # that is what the folder is worth now.
              'inFolder': len(sweep.configs_in(self.out or '')),
              'route': self.route,
              'cancelled': cancelled,
              'error': error})
