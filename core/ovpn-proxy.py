#!/usr/bin/env python3
"""
Reach the web through a Surfshark exit's HTTPS proxy instead of its tunnel.

The same machines that answer OpenVPN on 1443 also run an HTTPS proxy on
443, and on a line that throttles OpenVPN the difference is not small: the
tunnel measured 0.3 Mbit here, the proxy 99. Same server, same exit address,
same credentials. Nothing about the exit is faster - the line simply cannot
tell this apart from any other HTTPS connection, and can tell OpenVPN apart
immediately.

Two things have to stay off the wire for that to hold:

  the address   resolved over DoH and pinned into the config already, so no
                resolver gets to answer for where the exit is. This reads
                the address back out of the pinned file rather than looking
                anything up again.

  the name      not sent as SNI. A handshake that names *.prod.surfshark.com
                in the clear gets killed on the way out - which is worth
                knowing, because it is the same inspection that makes the
                tunnel unusable, just at a different layer.

Dropping SNI would normally cost you authentication, so the certificate is
checked by hand instead: the chain still has to verify against the system
CAs, and the name still has to match what the certificate says it serves.
The name is proved, it is just never announced.

What the browser sees is an ordinary proxy on 127.0.0.1 - no certificate to
approve, no password prompt, nothing to explain to it.

    core/ovpn-proxy.py uk-man              # enough of a pinned config's name
    core/ovpn-proxy.py 139.28.176.165 --host uk-man.prod.surfshark.com
    core/ovpn-proxy.py uk-man --port 8080

This carries HTTP, HTTPS and SOCKS5, all on the one port - the first byte a
client sends decides which, so 0x05 is SOCKS5 and a letter is HTTP. All three
leave as the same CONNECT at the exit.

SOCKS5 is there for clients that will not tunnel over an HTTP proxy. Telegram
is the one that matters: told its proxy is HTTP it sets useTcp false and stops
tunnelling entirely, turning every MTProto packet into its own POST to port 80
in the clear. Pointed at SOCKS5 it keeps one connection instead.

It is not a tunnel: nothing else on the machine goes through it, and neither
does UDP, ICMP, or anything that ignores the proxy setting it was given.
"""

import argparse
import base64
import bisect
import collections
import concurrent.futures as cf
import difflib
import glob
import ipaddress
import json
import os
import re
import select
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

# This file lives in core/, and every path built from here is one of the
# reader's own things - the credentials, the pinned configs, .state - which
# sit one level up beside the platform folders rather than inside either of
# them. So it is the parent that is wanted, not the folder this file is in.
#
# Frozen into the app none of that holds: the file is unpacked into
# _internal and the data is beside the exe. paths.point_proxy_module_at_data
# sets ROOT again for that case, which is why the name is worth having.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUTH_DEFAULT = os.path.join(ROOT, '.ovpn-auth')

# A scripted user agent gets challenged on its own merits, and would frame a
# clean exit as a dirty one. Same reasoning, same string, as the tunnel sweep.
UA_BROWSER = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')

# The line the pinner leaves behind, which is the only place the config still
# remembers what name the address was resolved from:
#     #   uk-man.prod.surfshark.com -> 139.28.176.165
PIN_COMMENT = re.compile(r'^#\s+(\S+)\s+->\s+(\d{1,3}(?:\.\d{1,3}){3})\s*$')
REMOTE_LINE = re.compile(r'^\s*remote\s+(\S+)', re.MULTILINE)
IS_IPV4 = re.compile(r'^\d{1,3}(?:\.\d{1,3}){3}$')

# How many exits one sweep will ask about unless told otherwise. See do_sweep.
SWEEP_CAP = 40


#-------------------------------------------------------------------- output

# 37m for the asides, matching what the shell scripts here settled on. Not
# 90m: that is "bright black", and on a black terminal it is very nearly
# nothing at all - which is the worst possible fate for the lines that
# explain what just went wrong.
def _colours(stream=None):
    stream = stream or sys.stdout
    # There may be no stdout at all. A --noconsole build has none, and this
    # runs at import time - so the app, which imports this file for its
    # protocol code rather than to print anything, died on an AttributeError
    # here before its window could open. Nowhere to write is not a terminal,
    # which is the answer the plain-text branch below already wants.
    if (os.environ.get('NO_COLOR') or stream is None
            or not stream.isatty()):
        return {k: '' for k in
                ('off', 'head', 'ok', 'warn', 'fail', 'dim', 'bold')}
    if os.name == 'nt':
        # Windows 10+ needs the terminal put into ANSI mode before it will
        # interpret any of this; without it the codes print as text.
        try:
            import ctypes
            k = ctypes.windll.kernel32
            k.SetConsoleMode(k.GetStdHandle(-11), 7)
        except Exception:
            return {k: '' for k in
                    ('off', 'head', 'ok', 'warn', 'fail', 'dim', 'bold')}
    return {'off': '\033[0m', 'head': '\033[36m', 'ok': '\033[32m',
            'warn': '\033[33m', 'fail': '\033[31m', 'dim': '\033[37m',
            'bold': '\033[1m'}


C = _colours()
LOG_PATH = os.path.join(ROOT, '.state', 'proxy.log')

# Where the lines meant for a person go. stdout everywhere except `env`,
# whose stdout belongs to a shell that is about to eval it - a stray "folder:
# pinned" in among the exports would be run as a command. See do_env.
OUT = sys.stdout


# What to tell someone to type. Every message in this file is written as
# `ovpn proxy ...`, because that is what it is called on the machine it was
# written for - but `ovpn` is a bash script, and on Windows there is nothing
# by that name. Printing it there sends someone off to type a command that
# cannot exist, which is a worse failure than being wordy.
#
# The dispatcher says so itself rather than being guessed at, so a Linux box
# where the script is called directly gets the honest form too.
CMD = ('ovpn proxy' if os.environ.get('OVPN_DISPATCHER')
       else ('python core/ovpn-proxy.py' if os.name == 'nt'
             else 'python3 core/ovpn-proxy.py'))

# px comes from ovpn-shell.sh, so it exists in bash and zsh and nowhere else.
# No sense offering it to a PowerShell prompt.
HAS_PX = os.name != 'nt'


def phrase(s):
    """Say the command's name the way this machine would.

    Done here, where everything is printed, rather than at the forty-odd
    places that mention it.
    """
    return s if CMD == 'ovpn proxy' else s.replace('ovpn proxy', CMD)


def point_hint(port, host='127.0.0.1'):
    """The shortest true thing to type to send a terminal through it."""
    if HAS_PX:
        return f'px {port}'
    return f"$env:http_proxy='http://{host}:{port}'"


def talk_on(stream):
    """Send the human-facing half of the output somewhere else, and decide
    colour by that stream rather than by stdout - otherwise a run whose
    stdout is a pipe comes out plain even when the person is watching a
    terminal."""
    global OUT, C
    OUT = stream
    C = _colours(stream)


def log(level, msg):
    """Every warning and failure also goes to .state/proxy.log, because the
    interesting ones happen while a browser is using this and the terminal
    has scrolled. Best effort - a proxy that cannot write its log should
    still proxy."""
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        stamp = time.strftime('%Y-%m-%d %H:%M:%S')
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(f'{stamp}  {level:<5} {msg}\n')
    except OSError:
        pass


def head(msg):
    print(phrase(f'\n  {C["head"]}{C["bold"]}{msg}{C["off"]}'), file=OUT)


def field(label, value):
    print(phrase(f'  {C["head"]}{label:<12}{C["off"]}{value}'), file=OUT)


def ok(msg):
    print(phrase(f'  {C["ok"]}[ ok ]{C["off"]} {msg}'), file=OUT)


def warn(msg, detail=''):
    # Flushed, because the failure that usually follows goes to stderr, and
    # unflushed stdout would let it print first and read as the cause.
    sys.stdout.flush()
    print(phrase(f'  {C["warn"]}[warn]{C["off"]} {msg}'), file=OUT, flush=True)
    # Every line indented, not just the first - an unindented second line
    # reads as a separate message rather than as part of this one.
    for line in detail.splitlines():
        print(phrase(f'         {C["dim"]}{line}{C["off"]}'), file=OUT,
              flush=True)
    log('WARN', msg + (f' - {detail.replace(chr(10), " ")}' if detail else ''))


def note(msg):
    print(phrase(f'  {C["dim"]}{msg}{C["off"]}'), file=OUT)


def die(msg, detail=''):
    print(phrase(f'\n  {C["fail"]}{C["bold"]}[fail]{C["off"]} {msg}'),
          file=sys.stderr)
    for line in detail.splitlines():
        print(phrase(f'         {C["dim"]}{line}{C["off"]}'), file=sys.stderr)
    print(file=sys.stderr)
    log('FAIL', msg + (f' - {detail.replace(chr(10), " ")}' if detail else ''))
    raise SystemExit(1)


#--------------------------------------------------------------- the config

def read_config(path):
    """The address the config is pinned to, and the name it was pinned from."""
    with open(path, encoding='utf-8', errors='replace') as f:
        head = f.read(4096)

    name = None
    for line in head.splitlines():
        m = PIN_COMMENT.match(line)
        if m:
            name, _ = m.groups()
            break

    m = REMOTE_LINE.search(head)
    if not m:
        die(f'{os.path.basename(path)} has no remote line')
    addr = m.group(1)
    if not IS_IPV4.match(addr):
        die(f'{os.path.basename(path)} is not pinned',
            f'Its remote is still the name {addr!r}, which is the thing your\n'
            f'resolver lies about. Pin it first:  ovpn pin')
    return addr, name


def find_config(fragment, folder):
    """A pinned config by enough of its filename. Ambiguous is refused."""
    if not os.path.isdir(folder):
        die(f'no such folder: {folder}')
    hits = [f for f in sorted(os.listdir(folder))
            if f.endswith('.ovpn') and fragment.lower() in f.lower()]
    if not hits:
        # A plain word that matched no config is as likely to have been meant
        # as a command as a place - `ovpn proxy foo` reaches here rather than
        # read_verb, which only refuses the words near enough to a command to
        # name one. Said only on the miss: while it matches a config, `ovpn
        # proxy uk` is a config name and nothing needs explaining.
        commands = (f'\nOr one of the commands: '
                    f'{", ".join(v for v, _ in VERB_LINE)}'
                    if fragment.isalpha() else '')
        die(f'nothing in {folder} matches {fragment!r}',
            'Check the spelling, or list what is there:  ls '
            + folder + commands)
    if len(hits) > 1:
        # One address per exit name is the usual case, and picking between
        # two addresses for the same exit is not a decision worth stopping
        # for - but two different exits is, so say which.
        exits = {h.split('_')[0] for h in hits}
        if len(exits) > 1:
            shown = '\n  '.join(hits[:8])
            more = f'\n  ... and {len(hits) - 8} more' if len(hits) > 8 else ''
            die(f'{fragment!r} is ambiguous - {len(hits)} configs across '
                f'{len(exits)} exits',
                f'{shown}{more}\nSay enough of the name to pick one of them.')
    return os.path.join(folder, hits[0])


def read_auth(path):
    try:
        with open(path, encoding='utf-8') as f:
            lines = [l.strip() for l in f.read().splitlines() if l.strip()]
    except OSError as e:
        die(f'cannot read credentials from {path}', f'{e}\n'
            'Two lines: the Surfshark *service* username, then its password.\n'
            'Not your login email - https://my.surfshark.com/vpn/manual-setup')
    if len(lines) < 2:
        die(f'{path} does not look like a credentials file',
            'It should hold the service username on one line and the password\n'
            'on the next. Nothing else.')
    return lines[0], lines[1]


#------------------------------------------------------------------- upstream

# A proxy of the person's own that every exit is reached through, as
# (host, port), or None to dial exits straight from this line.
#
# For a line that blocks the exits' addresses outright but leaves a tool
# like v2rayN working: this one then asks that one to open the road, and
# everything above it - the TLS to the exit, the certificate check, the
# CONNECT with the account - travels inside, end to end, exactly as it does
# without it. The proxy in between sees a TCP stream to an address and
# nothing more.
#
# HTTP CONNECT only, because that is the port every one of those tools
# serves without a password and the one the window's port check asks.
VIA = None


def dial(ip, port, timeout=20, bind=None):
    """A TCP connection to ip:port - straight, or through VIA when it is set.

    Through VIA it is the proxy's own socket, past its `200`, which from here
    on is a byte pipe to the exit: wrapped in TLS by the caller as if it had
    been dialled directly.
    """
    if not VIA:
        return socket.create_connection(
            (ip, port), timeout=timeout,
            source_address=(bind, 0) if bind else None)
    where = f'{VIA[0]}:{VIA[1]}'
    try:
        sock = socket.create_connection(VIA, timeout=timeout)
    except OSError as e:
        raise OSError(f'the proxy {where} is not answering ({e})') from None
    try:
        sock.settimeout(timeout)
        sock.sendall(f'CONNECT {ip}:{port} HTTP/1.1\r\n'
                     f'Host: {ip}:{port}\r\n\r\n'.encode())
        head = b''
        while b'\r\n\r\n' not in head:
            chunk = sock.recv(1)       # one byte: nothing past the head is ours
            if not chunk:
                raise OSError(f'the proxy {where} hung up on CONNECT')
            head += chunk
            if len(head) > 16384:
                raise OSError(f'the proxy {where} answered CONNECT with '
                              f'nothing usable')
        line = head.split(b'\r\n', 1)[0].decode('latin-1', 'replace')
        code = line.split(' ')[1] if ' ' in line else '?'
        if code == '407':
            raise OSError(f'the proxy {where} wants a password')
        if not code.startswith('2'):
            raise OSError(f'the proxy {where} would not open the way: '
                          f'{line.strip()}')
        return sock
    except OSError:
        sock.close()
        raise


def name_matches(cert, host):
    """Hostname verification, done here because OpenSSL was not given the
    name to do it with. Same rule it would have applied: a wildcard covers
    one label and no more."""
    host = host.lower().rstrip('.')
    for kind, value in cert.get('subjectAltName', ()):
        if kind != 'DNS':
            continue
        value = value.lower().rstrip('.')
        if value.startswith('*.'):
            if host.count('.') == value.count('.') and host.endswith(value[1:]):
                return True
        elif value == host:
            return True
    return False


# How many connections to the exit are opened before anyone asks for one.
#
# Every accepted connection used to pay TCP, TLS and CONNECT to another
# country before a byte moved - measured here at 516 ms, and 1024 ms when six
# start together. That second number is the one that mattered: Telegram
# rebuilds any connection that takes longer than a second to establish, so a
# burst put the proxy the wrong side of its own client's patience. With two
# held ready the same burst measured 797-851 ms, none of them over the line.
#
# Two rather than eight, deliberately. The win is concentrated in serial
# short-lived connections - a chat client reconnecting, the first request of
# a page - where the refill finishes long before the next one arrives.
# Chasing a parallel burst would mean six or eight per exit, which is exactly
# the connection rate note.md records an account being locked for.
WARM_DEFAULT = 2
WARM_MAX = 4
# A connection held longer than this is dropped rather than offered. Measured
# on these exits: an idle one was still good after 240 s, so this is well
# inside what they tolerate.
WARM_TTL = 120
# Outbound handshakes in flight at once, pool fills included. Six tabs
# opening together must not become six simultaneous dials at the exit.
OUT_MAX = 8


# Mozilla's Firefox VPN proxies (app/firefox.py) are served under a chain that
# ended at the Sectigo E46 root, and from December 2026 ends at GlobalSign
# Root E46 (SHA-256 CB:B9:C4:4D:...:9F:50:58) - both are carried, so either
# chain verifies. Windows did not carry the first, and
# Python does not fetch what the system store lacks, so the handshake failed
# with "self-signed certificate in certificate chain" on a certificate that
# was perfectly good. It is a public root, so it is carried here and trusted
# for these hosts only - nothing else is checked against it.
FASTLY_SUFFIX = '.fastly-masque.net'
FASTLY_ROOT = (
    '-----BEGIN CERTIFICATE-----\n'
    'MIICOjCCAcGgAwIBAgIQQvLM2htpN0RfFf51KBC49DAKBggqhkjOPQQDAzBfMQsw\n'
    'CQYDVQQGEwJHQjEYMBYGA1UEChMPU2VjdGlnbyBMaW1pdGVkMTYwNAYDVQQDEy1T\n'
    'ZWN0aWdvIFB1YmxpYyBTZXJ2ZXIgQXV0aGVudGljYXRpb24gUm9vdCBFNDYwHhcN\n'
    'MjEwMzIyMDAwMDAwWhcNNDYwMzIxMjM1OTU5WjBfMQswCQYDVQQGEwJHQjEYMBYG\n'
    'A1UEChMPU2VjdGlnbyBMaW1pdGVkMTYwNAYDVQQDEy1TZWN0aWdvIFB1YmxpYyBT\n'
    'ZXJ2ZXIgQXV0aGVudGljYXRpb24gUm9vdCBFNDYwdjAQBgcqhkjOPQIBBgUrgQQA\n'
    'IgNiAAR2+pmpbiDt+dd34wc7qNs9Xzjoq1WmVk/WSOrsfy2qw7LFeeyZYX8QeccC\n'
    'WvkEN/U0NSt3zn8gj1KjAIns1aeibVvjS5KToID1AZTc8GgHHs3u/iVStSBDHBv+\n'
    '6xnOQ6OjQjBAMB0GA1UdDgQWBBTRItpMWfFLXyY4qp3W7usNw/upYTAOBgNVHQ8B\n'
    'Af8EBAMCAYYwDwYDVR0TAQH/BAUwAwEB/zAKBggqhkjOPQQDAwNnADBkAjAn7qRa\n'
    'qCG76UeXlImldCBteU/IvZNeWBj7LRoAasm4PdCkT0RHlAFWovgzJQxC36oCMB3q\n'
    '4S6ILuH5px0CMk7yn2xVdOOurvulGu7t0vzCAxHrRVxgED1cf5kDW21USAGKcw==\n'
    '-----END CERTIFICATE-----\n'
    # GlobalSign Root E46: Fastly's chain from December 2026.
    '-----BEGIN CERTIFICATE-----\n'
    'MIICCzCCAZGgAwIBAgISEdK7ujNu1LzmJGjFDYQdmOhDMAoGCCqGSM49BAMDMEYxCzAJBgNVBAYT\n'
    'AkJFMRkwFwYDVQQKExBHbG9iYWxTaWduIG52LXNhMRwwGgYDVQQDExNHbG9iYWxTaWduIFJvb3Qg\n'
    'RTQ2MB4XDTE5MDMyMDAwMDAwMFoXDTQ2MDMyMDAwMDAwMFowRjELMAkGA1UEBhMCQkUxGTAXBgNV\n'
    'BAoTEEdsb2JhbFNpZ24gbnYtc2ExHDAaBgNVBAMTE0dsb2JhbFNpZ24gUm9vdCBFNDYwdjAQBgcq\n'
    'hkjOPQIBBgUrgQQAIgNiAAScDrHPt+ieUnd1NPqlRqetMhkytAepJ8qUuwzSChDH2omwlwxwEwkB\n'
    'jtjqR+q+soArzfwoDdusvKSGN+1wCAB16pMLey5SnCNoIwZD7JIvU4Tb+0cUB+hflGddyXqBPCCj\n'
    'QjBAMA4GA1UdDwEB/wQEAwIBhjAPBgNVHRMBAf8EBTADAQH/MB0GA1UdDgQWBBQxCpCPtsad0kRL\n'
    'gLWi5h+xEk8blTAKBggqhkjOPQQDAwNoADBlAjEA31SQ7Zvvi5QCkxeCmb6zniz2C5GMn0oUsfZk\n'
    'vLtoURMMA/cVi4RguYv/Uo7njLwcAjA8+RHUjE7AwWHCFUyqqx0LMV87HOIAl0Qx5v5zli/altP+\n'
    'CAezNIm8BZ/3Hobui3A=\n'
    '-----END CERTIFICATE-----\n')

# What Exit takes as its "user" to mean the password is a bearer pass.
BEARER_USER = 'bearer'


class Exit:
    def __init__(self, ip, port, host, user, password, bind=None, warm=0):
        self.ip, self.port, self.host, self.bind = ip, port, host, bind
        # Surfshark, Windscribe and NordVPN take a username and a password.
        # Firefox VPN takes a pass that Mozilla re-issues every ten minutes,
        # sent as `Bearer`, and read again from `follow` as it is replaced.
        self.scheme = 'Basic'
        self.follow = None
        self._seen = None
        self._asked = 0.0
        if user == BEARER_USER:
            self.scheme, self.auth = 'Bearer', password
        else:
            self.auth = base64.b64encode(f'{user}:{password}'.encode()).decode()
        # The proxies behind Fastly pick the certificate by name and speak
        # h2 unless told otherwise, so these two - and only these - send the
        # name and ask for HTTP/1.1.
        self.sni = (host or '').lower().endswith(FASTLY_SUFFIX)
        # And they take CONNECT and nothing else: a plain request handed on
        # as it is ("GET http://example.com/") is answered 405 method not
        # allowed. Measured 2026-12-16 on muc139; CONNECT example.com:80 to
        # the same exit served the page. With the Windows proxy set, every
        # http:// page and Windows' own connectivity check arrive that way,
        # so the machine said "No internet" while Tunnel mode, which CONNECTs
        # everything, went on working. See serve_plain_via_connect.
        self.connect_only = self.sni
        self.ctx = ssl.create_default_context()
        if self.sni:
            self.ctx.load_verify_locations(cadata=FASTLY_ROOT)
            self.ctx.set_alpn_protocols(['http/1.1'])
        # The chain is still verified - only the name check is taken over
        # below, because doing it in OpenSSL would mean sending the name.
        self.ctx.check_hostname = False
        # Off unless a caller asks. Everything that sweeps builds one of
        # these per exit, and pre-opening connections there would multiply
        # a 500-config run by the pool size - straight into the rate limit
        # that note.md spent a week failing to characterise.
        self.warm = max(0, min(warm, WARM_MAX))
        self._pool = collections.deque()
        self._plock = threading.Lock()
        self._gate = threading.Semaphore(OUT_MAX)
        self.tally = collections.Counter()

    def authz(self):
        """The Proxy-Authorization value, or '' where there is none.

        A bearer pass is replaced by the app every few minutes in the file it
        came from, so it is looked for again here - at most once a second,
        and only when the file's time has moved.
        """
        if self.follow and time.monotonic() - self._asked >= 1.0:
            self._asked = time.monotonic()
            try:
                stamp = os.stat(self.follow).st_mtime_ns
                if stamp != self._seen:
                    with open(self.follow, encoding='utf-8') as f:
                        lines = [l.strip() for l in f if l.strip()]
                    if len(lines) >= 2:
                        self.auth, self._seen = lines[1], stamp
            except OSError:
                pass
        return f'{self.scheme} {self.auth}' if self.auth else ''

    def connect(self, timeout=20):
        raw = dial(self.ip, self.port, timeout, self.bind)
        raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            # No server_hostname - no SNI - except where Fastly needs it.
            tls = self.ctx.wrap_socket(
                raw, server_hostname=self.host if self.sni else None)
        except (socket.timeout, TimeoutError):
            # A third thing, and worth telling apart from the other two: the
            # TCP handshake completes at the normal round trip and then the
            # TLS handshake is answered by nobody. The server is not down -
            # reached through another exit, the same address completes TLS
            # immediately. Something between here and it takes the SYN and
            # then swallows the payload, so this address is filtered on this
            # line and no amount of retrying will change it. Re-pin the exit
            # and take a different address for it.
            raw.close()
            raise OSError('filtered here - TCP answers, TLS gets nothing back')
        except OSError:
            raw.close()
            raise
        if not name_matches(tls.getpeercert(), self.host):
            tls.close()
            raise ssl.SSLCertVerificationError(
                f'the certificate at {self.ip} does not serve {self.host}')
        return tls

    # ---- connections opened before anyone asked ----------------------------
    #
    # connect() above is left exactly as it was on purpose: it is the method
    # the tests stub out, and all of this is built on top of it rather than
    # inside it, so the suite keeps covering the part that reaches the exit.
    #
    # A CONNECT tunnel consumes its connection. Once the exit answers 200
    # there is no framing to go back to, so nothing can ever be handed back
    # and reused - "pooling" here means connections already opened and not
    # yet spoken on, which is a different thing and worth saying plainly.

    def _dial(self):
        """connect(), but never more than OUT_MAX at once."""
        self._gate.acquire()
        try:
            return self.connect()
        finally:
            self._gate.release()

    @staticmethod
    def _spent(tls):
        """Has the exit hung up on one that was sitting idle?

        Nothing has been asked of it, so it should have nothing to say:
        anything readable is EOF or noise and either way it is no longer
        worth offering. MSG_PEEK is not allowed on an SSLSocket, so this is
        select() and nothing finer - which catches an orderly close and
        misses an abortive one. That is why taking one still licenses a
        retry rather than being treated as proof of life.
        """
        try:
            if tls.pending():
                return True
            readable, _, failed = select.select([tls], [], [tls], 0)
        except (OSError, ValueError):
            return True
        return bool(readable or failed)

    def take(self):
        """A connection to the exit, warm if one is ready.

        Returns (tls, was_warm). was_warm is the caller's licence to try once
        more: an idle connection can have died without saying so, and at this
        point nothing has been sent and nothing has reached the client.
        """
        now = time.monotonic()
        while True:
            with self._plock:
                if not self._pool:
                    break
                tls, born = self._pool.popleft()
            if now - born > WARM_TTL or self._spent(tls):
                self.tally['stale'] += 1
                try:
                    tls.close()
                except OSError:
                    pass
                continue
            self.tally['warm'] += 1
            threading.Thread(target=self._fill, daemon=True).start()
            return tls, True
        self.tally['cold'] += 1
        return self._dial(), False

    def _fill(self):
        """Top up by one, if there is room and the exit is not already being
        dialled as hard as we allow. Never waits for the gate: under load,
        one more connection nobody asked for is the last thing it needs."""
        with self._plock:
            if len(self._pool) >= self.warm:
                return
        if not self._gate.acquire(blocking=False):
            return
        try:
            tls = self.connect()
        except (OSError, ssl.SSLError) as e:
            log('WARN', f'could not open one ahead of time: {e}')
            return
        finally:
            self._gate.release()
        with self._plock:
            if len(self._pool) < self.warm:
                self._pool.append((tls, time.monotonic()))
                return
        try:
            tls.close()                     # raced with another fill
        except OSError:
            pass

    def prewarm(self):
        for _ in range(self.warm):
            threading.Thread(target=self._fill, daemon=True).start()

    def drain(self):
        with self._plock:
            pool, self._pool = list(self._pool), collections.deque()
        for tls, _ in pool:
            try:
                tls.close()
            except OSError:
                pass


#-------------------------------------------------------------------- probing

class InnerTLS:
    """A TLS session running on top of another one.

    Past a proxy's `200`, the outer connection is a plain byte pipe and the
    real request has to raise its own TLS inside it. Python will not wrap an
    SSLSocket in a second SSLSocket - it fails with UNEXPECTED_MESSAGE, which
    reads like a network fault and is not one - so the inner handshake is
    driven through memory buffers and the ciphertext carried by hand.

    The name here does go out as SNI, and should: it is the name of the site
    being asked for, and it travels inside the outer session where the line
    cannot read it.
    """

    def __init__(self, transport, host, timeout):
        self.t = transport
        self.t.settimeout(timeout)
        self.incoming, self.outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
        ctx = ssl.create_default_context()
        self.obj = ctx.wrap_bio(self.incoming, self.outgoing, server_hostname=host)
        while True:
            try:
                self.obj.do_handshake()
                self._flush()
                return
            except ssl.SSLWantReadError:
                self._flush()
                self._fill()

    def _flush(self):
        data = self.outgoing.read()
        if data:
            self.t.sendall(data)

    def _fill(self):
        chunk = self.t.recv(65536)
        if not chunk:
            self.incoming.write_eof()
        else:
            self.incoming.write(chunk)

    def sendall(self, data):
        self.obj.write(data)
        self._flush()

    def recv(self, size=65536):
        while True:
            try:
                return self.obj.read(size)
            except ssl.SSLWantReadError:
                self._flush()
                try:
                    self._fill()
                except OSError:
                    return b''
            except (ssl.SSLZeroReturnError, ssl.SSLSyscallError):
                return b''


class LocalExit(Exit):
    """The upstream is a proxy on this machine, not an exit abroad.

    The tunnel modes put a local proxy in front - gost, holding a multiplexed
    WebSocket to the user's own server - and everything above this line is
    left alone: the same CONNECT, the same relay(), the same meter, the same
    host list. What goes away is only what was there because the exit was
    reached across the open internet. There is no TLS to wrap, because this
    hop is a loopback socket; no certificate to check, for the same reason;
    and no credentials to send, because a password between two processes on
    one machine protects nothing the machine does not already have.

    Subclassed rather than written beside Exit so take(), the warm pool and
    the tally keep working unchanged - the one method that reaches the
    upstream is the only thing that differs.
    """

    def __init__(self, ip, port, warm=0):
        super().__init__(ip, port, ip, '', '', None, warm)
        self.auth = None

    def connect(self):
        raw = socket.create_connection((self.ip, self.port), timeout=20)
        raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return raw


def proxy_auth(exit_):
    """The credentials line, where there are credentials.

    A tunnel's local end has none - it is a socket on this machine, and a
    password between two processes protects nothing the machine does not
    already have. Sent anyway it becomes the literal string `Basic None`,
    which is a header that says what went wrong and is still wrong.
    """
    return f'Proxy-Authorization: {exit_.authz()}\r\n' if exit_.auth else ''


def fetch(exit_, host, path='/', timeout=20, cap=65536):
    """One HTTPS request through the exit. Returns status, headers, the first
    of the body, and how long until that first byte arrived."""
    started = time.monotonic()
    outer = exit_.connect()
    try:
        outer.settimeout(timeout)
        outer.sendall((
            f'CONNECT {host}:443 HTTP/1.1\r\n'
            f'Host: {host}:443\r\n'
            + proxy_auth(exit_) + '\r\n').encode())
        head = b''
        while b'\r\n\r\n' not in head:
            chunk = outer.recv(4096)
            if not chunk:
                raise OSError('the exit closed the connection on CONNECT')
            head += chunk
            if len(head) > 32768:
                raise OSError('the exit answered CONNECT with nothing usable')
        status_line = head.split(b'\r\n', 1)[0].decode('latin-1', 'replace')
        code = status_line.split(' ')[1] if ' ' in status_line else '?'
        # Most of the fleet answers 407 to credentials that other exits accept
        # in the same second, and goes on doing it however slowly you ask - so
        # it is not a wrong password and not a rate limit. It means this exit
        # does not run a proxy for this account, which is worth saying in
        # those words rather than as a status line.
        if code == '407':
            raise OSError('no proxy for this account')
        if not code.startswith('2'):
            raise OSError(f'CONNECT refused: {status_line.strip()}')

        inner = InnerTLS(outer, host, timeout)
        inner.sendall(
            f'GET {path} HTTP/1.1\r\n'
            f'Host: {host}\r\n'
            f'User-Agent: {UA_BROWSER}\r\n'
            f'Accept: text/html,application/xhtml+xml,*/*\r\n'
            f'Accept-Encoding: identity\r\n'
            f'Connection: close\r\n'
            f'\r\n'.encode())

        body = b''
        ttfb = None
        while len(body) < cap:
            chunk = inner.recv(16384)
            if not chunk:
                break
            if ttfb is None:
                ttfb = time.monotonic() - started
            body += chunk

        raw_head, _, rest = body.partition(b'\r\n\r\n')
        lines = raw_head.split(b'\r\n')
        first = lines[0].decode('latin-1', 'replace') if lines else ''
        status = first.split(' ')[1] if first.count(' ') >= 1 else '000'
        headers = {}
        for line in lines[1:]:
            k, _, v = line.decode('latin-1', 'replace').partition(':')
            headers[k.strip().lower()] = v.strip()
        return status, headers, rest, (ttfb if ttfb is not None else timeout)
    finally:
        try:
            outer.close()
        except OSError:
            pass


# The same words the tunnel sweep uses, decided the same way, so that a
# verdict means one thing across both. Cloudflare's block and challenge pages
# carry their own error numbers - 1020 is a WAF rule, 1015 rate limiting - and
# the interstitials say so in the title.
CHALLENGE_MARKERS = re.compile(
    rb'Just a moment|Attention Required|Checking your browser|cf-challenge|'
    rb'__cf_chl|Error 10(20|15|09)')


def verdict_of(status, headers, body):
    if headers.get('cf-mitigated') == 'challenge' or CHALLENGE_MARKERS.search(body):
        return 'challenged'
    if status == '403':
        return 'blocked'
    if status.isdigit() and 200 <= int(status) < 400:
        return 'ok'
    return f'http {status}'


#--------------------------------------------------------------------- sweep

def fmt_tenths(seconds):
    """The prefix the tunnel sweep puts on names in success/, so that sorting
    a folder by name sorts it by how quick the exit was."""
    tenths = int(seconds * 10 + 0.5)
    return f'{tenths // 10:02d}.{tenths % 10:01d}s'


def one_per_exit(names):
    """One address per exit name. The tunnel sweep needs narrowing because
    each config costs it half a minute; this one runs them at once, so this
    is a convenience rather than the difference between an afternoon and a
    minute."""
    seen, kept = set(), []
    for n in names:
        key = n.split('_')[0]
        if key not in seen:
            seen.add(key)
            kept.append(n)
    return kept


def carry_rate(exit_, timeout=6, size=128 << 10, host='speed.cloudflare.com'):
    """How fast this exit carries an upload, in bytes a second; 0 when the
    whole of it is not through within timeout.

    The question a handshake cannot answer. From the relay server in Iran
    some exits complete TLS and answer small requests at a normal round trip
    and then carry nothing bulk at all - 149.88.19.84 topped the Frankfurt
    list at 186 ms and moved 0 bytes of a 10 MB download (2026-12-22) - so
    the time on a row said nothing about whether connecting would work.

    Timed to Cloudflare's answer, which only comes once every byte has
    arrived, so buffers on the way cannot flatter a slow exit. Raises what
    the exit itself says (407, a refusal) the way fetch does.
    """
    started = time.monotonic()
    outer = exit_.connect()
    try:
        outer.settimeout(timeout)
        outer.sendall((
            f'CONNECT {host}:443 HTTP/1.1\r\n'
            f'Host: {host}:443\r\n'
            + proxy_auth(exit_) + '\r\n').encode())
        head = b''
        while b'\r\n\r\n' not in head:
            chunk = outer.recv(4096)
            if not chunk:
                raise OSError('the exit closed the connection on CONNECT')
            head += chunk
            if len(head) > 32768:
                raise OSError('the exit answered CONNECT with nothing usable')
        line = head.split(b'\r\n', 1)[0].decode('latin-1', 'replace')
        code = line.split(' ')[1] if ' ' in line else '?'
        if code == '407':
            raise OSError('no proxy for this account')
        if not code.startswith('2'):
            raise OSError(f'CONNECT refused: {line.strip()}')
        left = timeout - (time.monotonic() - started)
        if left <= 0:
            return 0
        try:
            inner = InnerTLS(outer, host, left)
            sent = time.monotonic()
            inner.sendall((
                f'POST /__up HTTP/1.1\r\n'
                f'Host: {host}\r\n'
                f'User-Agent: {UA_BROWSER}\r\n'
                f'Content-Type: application/octet-stream\r\n'
                f'Content-Length: {size}\r\n'
                f'Connection: close\r\n\r\n').encode())
            block = os.urandom(16384)
            for at in range(0, size, len(block)):
                inner.sendall(block[:size - at])
            answer = inner.recv(4096)
        except (socket.timeout, TimeoutError):
            return 0
        took = time.monotonic() - sent
        if not answer.startswith(b'HTTP/') or took >= timeout:
            return 0
        return size / max(took, 1e-3)
    finally:
        try:
            outer.close()
        except OSError:
            pass


def can_connect(exit_, timeout):
    """Whether the exit runs a proxy that takes these credentials, and how
    long it took to say so. Stops at the `200` - nothing is fetched, so this
    answers only that one question, which is the question that separates the
    exits worth trying from the rest."""
    started = time.monotonic()
    outer = exit_.connect()
    try:
        outer.settimeout(timeout)
        outer.sendall((
            f'CONNECT www.cloudflare.com:443 HTTP/1.1\r\n'
            f'Host: www.cloudflare.com:443\r\n'
            + proxy_auth(exit_) + '\r\n').encode())
        head = b''
        while b'\r\n\r\n' not in head:
            chunk = outer.recv(4096)
            if not chunk:
                raise OSError('the exit closed the connection on CONNECT')
            head += chunk
            if len(head) > 32768:
                raise OSError('the exit answered CONNECT with nothing usable')
        line = head.split(b'\r\n', 1)[0].decode('latin-1', 'replace')
        code = line.split(' ')[1] if ' ' in line else '?'
        if code == '407':
            raise OSError('no proxy for this account')
        if not code.startswith('2'):
            raise OSError(f'CONNECT refused: {line.strip()}')
        return time.monotonic() - started
    finally:
        try:
            outer.close()
        except OSError:
            pass


# The three ways a sweep can reach an exit, in the words the window uses for
# them. They are not the same measurement wearing different clothes: dialled
# from here, an exit is being asked whether it answers *this* line, and since
# the traffic started leaving through the server that is the wrong leg to be
# timing. Same account, same exit, measured both ways within a minute: six
# uploads straight at it were refused with `Proxy CONNECT aborted` while
# every one through the server went at 1.2-1.8 MB/s.
SWEEP_ROUTES = ('provider', 'server', 'server+exit')
ROUTE_SAYS = {
    'provider':    'dialled straight at each exit from this line',
    'server':      'through your own server, which is one address and one row',
    'server+exit': 'through your server, then out at each exit in turn',
}


def sweep_one(path, auth, sites, timeout, connect_only=False, bind=None,
              through='provider', saved=None):
    """One row of the table: what this exit is worth by the chosen route.

    The route changes what is being asked, not how it is asked. Everything
    below the first few lines - the CONNECT, the trace, the per-site fetches,
    the verdict - is the same code either way, because a number measured two
    different ways is not two numbers.
    """
    if through == 'server':
        # Nothing to iterate: the server is one address and it is the same
        # address for every config in the folder. So this route makes one row
        # and says what it is, rather than five hundred copies of it.
        row = {'name': 'your server', 'ip': '127.0.0.1', 'exit': '',
               'ttfb': None, 'sites': {}}
        return sweep_measured(LocalExit('127.0.0.1', TUNNEL_PORTS['single']),
                              row, sites, timeout, connect_only)

    name = os.path.basename(path)
    try:
        ip, host = read_config(path)
    except SystemExit:
        return {'name': name, 'verdict': 'not pinned', 'exit': '', 'ttfb': None, 'sites': {}}
    if not host:
        return {'name': name, 'verdict': 'no pin comment', 'exit': '', 'ttfb': None, 'sites': {}}

    row = {'name': name, 'ip': ip, 'exit': '', 'ttfb': None, 'sites': {}}
    if through == 'server+exit':
        # The server holds one exit chain, so this is a setting and not an
        # argument: it has to be changed before each measurement and the
        # measurements cannot overlap. do_sweep is what keeps them from it.
        try:
            tunnel_set_exit(saved, ip, auth[0], auth[1],
                            name=base_of(name) or 'sweep', host=host)
        except RuntimeError as e:
            row['verdict'] = str(e)[:60]
            return row
        exit_ = LocalExit('127.0.0.1', TUNNEL_PORTS['multi'])
    else:
        exit_ = Exit(ip, 443, host, auth[0], auth[1], bind)
    return sweep_measured(exit_, row, sites, timeout, connect_only)


def base_of(name):
    """`de-fra` out of `de-fra.prod.surfshark.com_tcp_1.2.3.4.ovpn`, for the
    label the server files the exit under. Cosmetic - it shows up in
    `tunnel status` - but a chain named `sweep` for an hour after a sweep is
    a small lie that costs somebody ten minutes later."""
    return name.split('.', 1)[0]


def sweep_measured(exit_, row, sites, timeout, connect_only=False):
    """The measurement itself, once something has decided what to measure
    through. Kept apart from that decision so all three routes are timed by
    the same code and can be compared with each other."""
    if connect_only:
        try:
            row['ttfb'] = can_connect(exit_, timeout)
            row['verdict'] = 'ok'
        except (OSError, ssl.SSLError) as e:
            row['verdict'] = str(e).strip() or e.__class__.__name__
        return row

    try:
        status, headers, body, ttfb = fetch(exit_, 'www.cloudflare.com',
                                            '/cdn-cgi/trace', timeout)
    except (OSError, ssl.SSLError) as e:
        row['verdict'] = str(e).strip() or e.__class__.__name__
        return row

    row['ttfb'] = ttfb
    row['verdict'] = verdict_of(status, headers, body)
    seen_ip = re.search(rb'^ip=(\S+)', body, re.M)
    seen_loc = re.search(rb'^loc=(\S+)', body, re.M)
    if seen_ip:
        row['exit'] = seen_ip.group(1).decode()
        if seen_loc:
            row['exit'] += ' ' + seen_loc.group(1).decode()

    if row['verdict'] == 'ok':
        for site in sites:
            try:
                s, h, b, _ = fetch(exit_, site, '/', timeout)
                row['sites'][site] = verdict_of(s, h, b)
            except (OSError, ssl.SSLError) as e:
                row['sites'][site] = str(e).strip()[:40] or 'unreachable'
    return row


def do_sweep(folder, out_dir, sites, timeout, jobs, first, one_per,
             state_dir, auth_file, connect_only=False, bind=None,
             through='provider'):
    saved = None
    if through not in SWEEP_ROUTES:
        die(f'no such route: {through}', 'They are: ' + ', '.join(SWEEP_ROUTES))
    if through != 'provider':
        saved = tunnel_settings()
        mode = 'single' if through == 'server' else 'multi'
        if not tunnel_listening(mode):
            die('the tunnel client is not running',
                'This route measures what happens on the far side of your\n'
                'own server, so the client has to be up to measure through.\n\n'
                '    ovpn proxy tunnel cdn      brings it up and stays\n'
                '    ovpn proxy tunnel status   says whether it is up')
        # One exit chain on the server means one measurement at a time. Told
        # rather than silently corrected: a sweep that was asked for eight at
        # a time and quietly does one takes eight times as long as the person
        # waiting for it expects.
        if through == 'server+exit' and jobs != 1:
            print(f'\n  one at a time, not {jobs}: the server holds a single '
                  f'exit chain\n  and two measurements would overwrite each '
                  f'other mid-flight.')
            jobs = 1

    if through == 'server':
        # No folder to walk. The route has one address in it.
        row = sweep_one(None, read_auth(auth_file), sites, timeout,
                        connect_only, bind, through, saved)
        head('Your server')
        field('answers as', row['exit'] or row['verdict'])
        field('first byte', f"{row['ttfb']:.2f}s" if row['ttfb'] else '-')
        for site, verdict in row['sites'].items():
            # Under one label rather than one each: a hostname is longer
            # than the label column and printing it there runs the two words
            # together, which is how `www.reddit.comblocked` happens.
            field('serves', f'{site}  {verdict}')
        raise SystemExit(0 if row['verdict'] == 'ok' else 1)

    if not os.path.isdir(folder):
        die(f'no such folder: {folder}')
    names = sorted(f for f in os.listdir(folder) if f.endswith('.ovpn'))
    if one_per:
        names = one_per_exit(names)
    # A big sweep does not measure what it looks like it measures. The same
    # 17 configs, the same command, minutes apart, have come back 16/17 and
    # then 3/17 - the difference being only how much sweeping came before.
    # Whatever the mechanism at Surfshark's end, past a few dozen exits the
    # refusals stop being about the exits, so the answer to a 528-config sweep
    # is not a truer version of the answer to a 40-config one. It is a wrong
    # one that took longer.
    if first:
        names = names[:first]
    elif len(names) > SWEEP_CAP:
        print(f'\n  {len(names)} configs here, asking the first {SWEEP_CAP}.')
        print('  Sweeping much more than that stops measuring the exits and')
        print('  starts measuring how hard you have been sweeping - the same')
        print('  configs come back 16/17 rested and 3/17 after a long run.')
        print(f'  --first {len(names)} overrides this if you want it anyway.')
        names = names[:SWEEP_CAP]
    if not names:
        die(f'no .ovpn files in {folder}',
            'Point --dir somewhere else, or pin some configs first:  ovpn pin')

    auth = read_auth(auth_file)
    print(f'\n  {len(names)} configs from {folder}')
    print(f'  {ROUTE_SAYS[through]}')
    if sites:
        print(f'  also asking each exit for: {", ".join(sites)}')
    print(f'  {jobs} at a time - nothing is connected, so they do not queue '
          f'behind each other\n', flush=True)

    rows = []
    done = 0
    with cf.ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {pool.submit(sweep_one, os.path.join(folder, n),
                               auth, sites, timeout, connect_only, bind,
                               through, saved): n
                   for n in names}
        for fut in cf.as_completed(list(futures)):
            done += 1
            row = fut.result()
            rows.append(row)
            mark = ' ok ' if row['verdict'] == 'ok' else 'fail'
            bad = [s for s, v in row['sites'].items() if v != 'ok']
            if row['verdict'] == 'ok' and bad:
                mark = 'part'
            timing = f"{row['ttfb']:.2f}s" if row['ttfb'] else '     '
            detail = row['verdict'] if row['verdict'] != 'ok' else row['exit']
            if bad:
                detail += '  refused by ' + ','.join(bad)
            print(f'  [{mark}] {done:>4}/{len(names)}  {timing:>6}  '
                  f'{row["name"][:44]:<44}  {detail[:44]}', flush=True)

    keepers = [r for r in rows
               if r['verdict'] == 'ok'
               and all(v == 'ok' for v in r['sites'].values())]
    keepers.sort(key=lambda r: r['ttfb'])

    if not connect_only:
        os.makedirs(out_dir, exist_ok=True)
        for stale in os.listdir(out_dir):
            if stale.endswith('.ovpn'):
                os.remove(os.path.join(out_dir, stale))
        for r in keepers:
            target = os.path.join(out_dir, f"{fmt_tenths(r['ttfb'])}-{r['name']}")
            shutil.copyfile(os.path.join(folder, r['name']), target)

    os.makedirs(state_dir, exist_ok=True)
    tsv = os.path.join(state_dir,
                       'proxy-connect.tsv' if connect_only else 'proxy-exits.tsv')
    with open(tsv, 'w', encoding='utf-8', newline='') as f:
        f.write('config\taddress\tverdict\tttfb\texit\t' + '\t'.join(sites) + '\n')
        for r in sorted(rows, key=lambda r: (r['ttfb'] is None, r['ttfb'] or 0)):
            ttfb = f"{r['ttfb']:.3f}" if r['ttfb'] else ''
            f.write('\t'.join([r['name'], r.get('ip', ''), r['verdict'], ttfb,
                               r['exit']] + [r['sites'].get(s, '') for s in sites]) + '\n')

    if connect_only:
        print(f'\n  {len(keepers)} of {len(names)} would take the credentials '
              f'just now')
        print(f'  nothing was copied - this asked a smaller question than '
              f'{os.path.basename(out_dir)}/ is named for')
    else:
        print(f'\n  {len(keepers)} of {len(names)} served everything asked of them')
        print(f'  copied into {out_dir}, quickest first by name')
    print(f'  every result, including the failures, in {tsv}\n')
    if keepers:
        print('  the three quickest:')
        for r in keepers[:3]:
            print(f"      {fmt_tenths(r['ttfb'])}  {r['name']}  ->  {r['exit']}")
        # Naming one is a coin toss by the time you type it - which exits are
        # willing moves - so point at the form that finds a live one instead.
        print('\n  ovpn proxy\n')


#---------------------------------------------------------------- the meter

# How much has gone each way since this proxy came up, in bytes.
#
# Counted here rather than read off a network adapter, because this process
# is the only thing on the path that sees both directions and can tell them
# apart. An adapter counter would fold in every other program on the machine,
# and the exit's own numbers - if it published any - would be the sum of
# everyone using it.
#
# "Up" is what left this machine towards the exit and "down" is what came
# back. The credentials this proxy adds to every plain-HTTP request are
# counted up with the request they ride on: they did cross the wire, and the
# honest number here is what was actually sent, not what the browser handed
# us to send.
METER = {'up': 0, 'down': 0}

# A lock on a hot path is worth a word. It is taken once per 64KB chunk -
# a few hundred times a second on a fast line - and += on a dict value is
# a read and a write with a bytecode boundary in between, so two relay
# threads finishing at once really can lose a chunk. A meter that quietly
# undercounts is worse than one that costs a lock.
METER_LOCK = threading.Lock()


def meter(direction, n):
    if n:
        with METER_LOCK:
            METER[direction] += n


#--------------------------------------------------------------- the ledger

# The same bytes, split by where they went and who asked for them.
#
# METER above answers "how much"; this answers "what is using it". They are
# counted at the same moment and under the same lock, so the two can never
# disagree about a chunk - a ledger that summed to a different number than
# the meter beside it would be worse than no ledger.
#
# Keyed by destination and program together, not by one or the other. Grouped
# only by host, a browser and a backup client both talking to the same CDN
# become one line and the question "what is using my connection" has no
# answer. Grouped only by program, "where did the requests go" has none.
# Keeping the pair lets the window group it either way, which is what it does.


class Ledger:
    # Enough that nothing anyone actually runs hits it - a browser with fifty
    # tabs open touches a few hundred hosts in an hour - and small enough
    # that a machine talking to a different name every second cannot grow
    # this without limit. Over the line, the quietest and oldest rows go.
    LIMIT = 500

    def __init__(self):
        self.rows = {}

    def find(self, host, app, pid):
        """The row for this pair, opening one if it is new. Called under
        METER_LOCK by the caller, which is also what makes the counting in
        `Carried.moved` a single atomic step."""
        key = (host, app)
        row = self.rows.get(key)
        if row is None:
            if len(self.rows) >= self.LIMIT:
                self.prune()
            now = time.time()
            row = self.rows[key] = {'host': host, 'app': app, 'pid': pid,
                                    'up': 0, 'down': 0, 'hits': 0, 'live': 0,
                                    'first': now, 'last': now}
        return row

    def prune(self):
        """A quarter of the table, cheapest first: nothing open, least moved,
        longest ago. Dropping the single oldest row each time would spend the
        rest of the run doing this on every new host."""
        cold = sorted(self.rows.items(),
                      key=lambda kv: (kv[1]['live'] > 0,
                                      kv[1]['up'] + kv[1]['down'],
                                      kv[1]['last']))
        for key, _ in cold[:max(1, self.LIMIT // 4)]:
            del self.rows[key]

    def snapshot(self, top):
        """The busiest rows, newest reading of each, for whatever is drawing
        them. Copied under the lock - handing the live dicts out would let a
        writer mutate them halfway through being serialised."""
        with METER_LOCK:
            rows = [dict(r) for r in self.rows.values()]
            total = len(self.rows)
        rows.sort(key=lambda r: r['up'] + r['down'], reverse=True)
        return rows[:top], total


LEDGER = Ledger()


#--------------------------------------------------------- the exit's health

# Whether the exit is still there, as this process sees it.
#
# The window could already tell when this worker went, and when the adapter
# did. What it could not tell is the case that cost the most: both still up,
# and the exit behind them gone quiet. On 2026-12-15, from 21:19 to 21:27,
# every connection timed out at the exit - 1.1.1.1 and Telegram with the rest
# - while the window said Connected, until it was reconnected by hand.
#
# Two kinds of evidence, kept apart on purpose:
#
#   The exit answered. Any answer, a 502 or a 403 included: that is the exit
#   saying it could not or would not reach that one site, which is a fact
#   about the site. Most of the failures in that same log were one Iranian
#   server that turns foreign addresses away; counted as silence, they would
#   have switched a working exit away every few minutes.
#
#   The exit said nothing: the connection to it timed out, was refused, or
#   was closed before a word of an answer.
#
# How many different places went unanswered is kept beside how many times:
# one program retrying one dead address is one failure, however often it
# asks. This only says what was seen; what is enough to act on is the
# window's to decide (main.exit_stalled).

class ExitHealth:
    # Different places counted up to here. Past a handful the number stops
    # telling anything apart, and a set fed by every connection of a silent
    # exit should not grow for as long as the silence lasts.
    TARGETS_MAX = 32

    def __init__(self):
        self.lock = threading.Lock()
        # From the start, as though it had just answered: a worker that has
        # carried nothing yet has not been silent, it has not been asked.
        self.answered = time.monotonic()
        self.misses = 0
        self.targets = set()

    def answer(self):
        with self.lock:
            self.answered = time.monotonic()
            self.misses = 0
            self.targets.clear()

    def miss(self, target):
        with self.lock:
            self.misses += 1
            if len(self.targets) < self.TARGETS_MAX:
                self.targets.add(str(target or '').lower())

    def reading(self):
        """Seconds since the exit last answered, and what went unanswered
        since: {'quiet', 'misses', 'targets'}."""
        with self.lock:
            return {'quiet': round(time.monotonic() - self.answered, 1),
                    'misses': self.misses, 'targets': len(self.targets)}


EXIT_HEALTH = ExitHealth()


class Carried:
    """One client connection: who opened it, where it asked to go, and how
    much crossed it.

    A connection can change its mind about the destination - a kept-alive
    plain-HTTP connection carries requests to whatever host each one names -
    so the row is looked up again whenever the target changes rather than
    fixed when the connection was accepted.
    """

    __slots__ = ('app', 'pid', 'host', 'row', 'around')

    def __init__(self, app=None, pid=0):
        self.app, self.pid = app, pid
        self.host, self.row = None, None
        # Set once split tunnelling takes this connection around the exit.
        # Its bytes are then the line's, not the exit's: the host list still
        # shows them (on a row marked `direct`), the meter does not add them.
        self.around = False

    def going_to(self, target):
        """`example.com:443`, `[::1]:80`, or a bare host. The port is dropped:
        a list that says example.com twice because one request went to 80 and
        the next to 443 is a list nobody can read."""
        if not target:
            return
        host = target.rsplit(':', 1)[0] if ':' in target.rsplit(']', 1)[-1] \
            else target
        host = host.strip('[]').lower() or target.lower()
        if host == self.host:
            return
        self.leave()
        self.host = host
        # A kept-alive connection can go to another host next, and that one
        # is decided afresh: around the exit, or through it.
        self.around = False
        with METER_LOCK:
            self.row = LEDGER.find(host, self.app, self.pid)
            self.row['hits'] += 1
            self.row['live'] += 1
            self.row['last'] = time.time()

    def moved(self, direction, n):
        """The one place bytes are counted. Both totals move together under
        one lock, so the ledger always adds up to the meter - except for what
        went around the exit. Those bytes never crossed it, and a meter that
        counts them says how much of the exit's transfer is spent when it is
        not (a provider with a monthly cap, a server with a bill). They go on
        the row, which is marked `direct`, and nowhere else."""
        if not n:
            return
        with METER_LOCK:
            if not self.around:
                METER[direction] += n
            if self.row is not None:
                self.row[direction] += n
                self.row['last'] = time.time()

    def leave(self):
        """This connection is no longer on that host. `live` is what puts the
        dot beside a row in the window, and a count that is only ever
        incremented would light every row that had ever been used."""
        if self.row is None:
            return
        with METER_LOCK:
            self.row['live'] = max(0, self.row['live'] - 1)
            self.row['last'] = time.time()
        self.row = None


    def straight(self):
        """This connection went around the exit, by split tunnelling. Said on
        the row, so the list can show which destinations never touched it."""
        # The connection, before the row: a straight connection with no row
        # yet (no name to file it under) is still not the exit's traffic.
        self.around = True
        if self.row is None:
            return
        with METER_LOCK:
            self.row['direct'] = True


#------------------------------------------------------------ split tunnelling

class SplitRules:
    """Which connections go straight out instead of through the exit.

    Written by the window (app/split.py) as one JSON file and read again
    here whenever it changes, at most once a second - so a change in the
    window applies to the next connection, with no restart and nothing
    dropped. The window writes {"mode": "off"} when the network adapter is
    the one deciding, so nothing is decided twice.

        bypass  what is listed goes straight out, the rest through the exit
        only    what is listed goes through the exit, the rest straight out

    Listed means: the program that opened the connection, a name or any
    domain above it, or an address in a listed range.

    With the Iran switch on (`smart` in the file), a name the list does not
    know is also looked up on this line - here, with no adapter up, that is
    Windows' own resolver, the line's - and goes straight when the answer
    is an Iranian address. That is how an Iranian site on a foreign CDN is
    found: asked through the exit its answer is foreign, asked here it is
    Iran's. It hands the names of sites visited to the line's resolver,
    which the person chose knowingly; without the switch nothing is looked
    up. Answers are kept for five minutes, a lookup that takes longer than
    LOOKUP_WAIT goes through the exit, and Iran's filtering address
    (10.10.34.x) is private, so it never counts.
    """

    LOOKUP_WAIT = 1.5
    KEEP = 300.0          # an answer, either way
    KEEP_FAILED = 30.0    # no answer in time: asked again soon
    KEEP_MAX = 4096
    TRIP = 4              # timeouts in a row before the line is left alone
    TRIP_FOR = 60.0

    def __init__(self, path=None):
        self.path = path
        self.stamp = None
        self.checked = 0.0
        self.lock = threading.Lock()
        self.seen = collections.OrderedDict()   # name -> (iranian, until)
        self.asking = {}                        # name -> its lookup in flight
        self.pool = None
        self.misses = 0                          # timeouts in a row
        self.quiet_until = 0.0                   # the breaker, while tripped
        self._set({'mode': 'off'})

    def _set(self, data):
        mode = data.get('mode')
        spans = []
        for text in data.get('nets') or ():
            try:
                net = ipaddress.IPv4Network(text, strict=False)
            except ValueError:
                continue
            spans.append((int(net.network_address), int(net.broadcast_address)))
        spans.sort()
        self.mode = mode if mode in ('bypass', 'only') else 'off'
        self.smart = bool(data.get('smart')) and self.mode == 'bypass'
        # New rules (and so, often, a new network): nothing the line said
        # before is taken on trust.
        self.seen.clear()
        self.misses = 0
        self.quiet_until = 0.0
        iran = []
        for text in data.get('iranNets') or ():
            try:
                net = ipaddress.IPv4Network(text, strict=False)
            except ValueError:
                continue
            iran.append((int(net.network_address), int(net.broadcast_address)))
        iran.sort()
        self.iran_lo = [a for a, _ in iran]
        self.iran_hi = [b for _, b in iran]
        self.names = frozenset(n.lower() for n in data.get('names') or ())
        self.apps = frozenset(a.lower() for a in data.get('apps') or ())
        self.lo = [a for a, _ in spans]
        self.hi = [b for _, b in spans]

    def _fresh(self):
        if not self.path:
            return
        now = time.monotonic()
        if now - self.checked < 1.0:
            return
        with self.lock:
            if now - self.checked < 1.0:
                return
            self.checked = now
            try:
                st = os.stat(self.path)
                stamp = (st.st_mtime_ns, st.st_size)
            except OSError:
                stamp = None
            if stamp == self.stamp:
                return
            self.stamp = stamp
            data = {'mode': 'off'}
            if stamp is not None:
                try:
                    with open(self.path, encoding='utf-8') as f:
                        data = json.load(f)
                except (OSError, ValueError) as e:
                    # Half-written, or not ours. Keep carrying everything
                    # through the exit rather than guess, and say so once.
                    log('WARN', f'split rules not read: {e}')
                    data = {'mode': 'off'}
            self._set(data if isinstance(data, dict) else {'mode': 'off'})

    def listed(self, host, app=None):
        if app and app.lower() in self.apps:
            return True
        host = (host or '').strip('[]').rstrip('.').lower()
        try:
            v = int(ipaddress.IPv4Address(host))
        except ValueError:
            v = None
        if v is not None:
            i = bisect.bisect_right(self.lo, v)
            return i > 0 and self.hi[i - 1] >= v
        while host:
            if host in self.names:
                return True
            host = host.partition('.')[2]
        return False

    def _iranian(self, value):
        try:
            ip = ipaddress.IPv4Address(value)
        except ValueError:
            return False
        if not ip.is_global:
            return False
        v = int(ip)
        i = bisect.bisect_right(self.iran_lo, v)
        return i > 0 and self.iran_hi[i - 1] >= v

    def _remember(self, name, verdict, keep):
        with self.lock:
            self.seen[name] = (verdict, time.monotonic() + keep)
            self.seen.move_to_end(name)
            while len(self.seen) > self.KEEP_MAX:
                self.seen.popitem(last=False)

    def _line_says_iran(self, host):
        """Whether this line's resolver answers `host` with an Iranian
        address. One lookup per name however many connections ask at once;
        an answer that comes after LOOKUP_WAIT is still kept for the next.
        After TRIP timeouts in a row the line is not asked for TRIP_FOR
        seconds, so a resolver that has gone quiet costs nothing."""
        name = host.strip('[]').rstrip('.').lower()
        if not name or not self.iran_lo:
            return False
        try:
            ipaddress.ip_address(name)
            return False                     # an address, judged by the list
        except ValueError:
            pass
        now = time.monotonic()
        with self.lock:
            hit = self.seen.get(name)
            if hit and hit[1] > now:
                return hit[0]
            if now < self.quiet_until:
                return False
            if self.pool is None:
                self.pool = cf.ThreadPoolExecutor(
                    max_workers=8, thread_name_prefix='line-dns')
            future = self.asking.get(name)
            fresh = future is None
            if fresh:
                future = self.pool.submit(
                    socket.getaddrinfo, name, None, socket.AF_INET,
                    socket.SOCK_STREAM)
                self.asking[name] = future
        if fresh:
            # Outside the lock: a lookup already done runs its callback
            # here, on this thread, and the callback takes the lock itself.
            def landed(f, name=name):
                with self.lock:
                    self.asking.pop(name, None)
                try:
                    infos = f.result()
                except Exception:
                    self._remember(name, False, self.KEEP_FAILED)
                    return
                self._remember(name, any(self._iranian(i[4][0])
                                         for i in infos), self.KEEP)
            future.add_done_callback(landed)
        try:
            infos = future.result(timeout=self.LOOKUP_WAIT)
        except cf.TimeoutError:
            with self.lock:
                self.misses += 1
                if self.misses >= self.TRIP:
                    self.quiet_until = time.monotonic() + self.TRIP_FOR
                    self.misses = 0
            return False
        except (OSError, UnicodeError, ValueError):
            return False
        with self.lock:
            self.misses = 0
        return any(self._iranian(info[4][0]) for info in infos)

    def straight(self, host, app=None):
        self._fresh()
        if self.mode == 'off':
            return False
        listed = self.listed(host, app)
        if self.mode == 'bypass':
            return listed or (self.smart and self._line_says_iran(host or ''))
        return not listed


SPLIT = SplitRules()


# Whether the connection being served came from another device (see "who may
# use it" above). Thread-local because each client has its own thread, and
# straight_to is called a long way below the place that knows.
_CALLER = threading.local()


def _reaches_this_machine(host):
    """Whether a name or address is this machine itself: loopback or the
    unspecified address, by literal or by what the name resolves to."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0].split('%')[0])
        except ValueError:
            continue
        if getattr(ip, 'ipv4_mapped', None):
            ip = ip.ipv4_mapped
        if ip.is_loopback or ip.is_unspecified:
            return True
    return False


def straight_to(host, port):
    """A connection on this machine's own line, for what goes around."""
    # A phone sharing this proxy is not at this keyboard. Going around the
    # exit for it must not mean reaching the services this machine keeps on
    # 127.0.0.1 - a database, a dev server, Relay's own window - that were
    # only ever meant for whoever is sitting at it.
    # Link-local and this PC's own LAN addresses count as well (see "who may
    # use it"): a service listening on the Wi-Fi address is this machine's
    # just as much as one on 127.0.0.1.
    if getattr(_CALLER, 'lan', False) and (
            _reaches_this_machine(host)
            or target_is_this_machine(host, resolve=True)):
        raise OSError('that is this machine, and you are not on it')
    sock = socket.create_connection((host, int(port)), timeout=15)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return sock


def split_target(target, default_port):
    """`host:port`, `[v6]:port` or a bare host, as (host, port)."""
    if target.startswith('['):
        host, _, rest = target[1:].partition(']')
        port = rest.lstrip(':')
    elif target.count(':') == 1:
        host, port = target.split(':')
    else:
        host, port = target, ''
    return host, int(port) if port.isdigit() else default_port


def origin_form(head):
    """A plain-HTTP request as it is sent to the site itself rather than to
    a proxy: the path instead of the whole URL, no Proxy- headers, and one
    request per connection - a kept-alive client may name another site in
    its next request, and this connection only reaches this one."""
    lines = head.split(b'\r\n')
    at = next((i for i, l in enumerate(lines) if l.strip()), 0)
    parts = lines[at].split(b' ')
    if len(parts) >= 2 and b'://' in parts[1]:
        rest = parts[1].split(b'://', 1)[1]
        parts[1] = b'/' + rest.split(b'/', 1)[1] if b'/' in rest else b'/'
        lines[at] = b' '.join(parts)
    kept = [l for i, l in enumerate(lines)
            if i <= at or not (l.lower().startswith(b'proxy-')
                               or l.lower().startswith(b'connection:'))]
    while kept and not kept[-1]:
        kept.pop()
    kept.append(b'Connection: close')
    return b'\r\n'.join(kept) + HEAD_END


#------------------------------------------------------------ who asked for it

# Which program opened the connection, on Windows, by looking its source port
# up in the machine's own TCP table.
#
# Worth the ctypes because it is the difference between "something on this
# machine sent 400MB to a CDN" and "your backup client did". Nothing else the
# proxy can see says which program it is talking to: everything arrives from
# 127.0.0.1 and the only thing telling one client apart from another is the
# port it came from.
#
# Best effort, everywhere. A connection can be gone from the table before it
# is asked about, the process can be one this one is not allowed to open, and
# on anything but Windows there is no table here at all - all of which end as
# a row with no program against it rather than as a failure.

_OWNERS = {'at': 0.0, 'ports': {}}
_NAMES = {}

# One reader at a time. A browser opening thirty connections at once puts
# thirty threads through opened_by() in the same millisecond, and without
# this every one of them finds the table stale and goes off to read it -
# thirty passes over the machine's whole TCP table to answer one question.
_OWNERS_LOCK = threading.Lock()

# How stale the table may be. A connection accepted within this of the last
# read is looked up in what is already in hand; anything older reads it
# again. Short enough that a program starting up is named correctly, long
# enough that a burst of fifty connections reads the table once.
OWNERS_FRESH = 0.7


def _read_tcp_table():
    """Every IPv4 TCP endpoint on the machine and the pid that owns it."""
    import ctypes
    from ctypes import wintypes

    class ROW(ctypes.Structure):
        _fields_ = [('state', wintypes.DWORD), ('local_addr', wintypes.DWORD),
                    ('local_port', wintypes.DWORD), ('remote_addr', wintypes.DWORD),
                    ('remote_port', wintypes.DWORD), ('pid', wintypes.DWORD)]

    size = wintypes.DWORD(0)
    iphlpapi = ctypes.windll.iphlpapi
    # AF_INET, TCP_TABLE_OWNER_PID_ALL. Asked once for the size it wants and
    # once for the table, which is the documented shape of this call.
    iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, 2, 5, 0)
    buf = ctypes.create_string_buffer(size.value)
    if iphlpapi.GetExtendedTcpTable(buf, ctypes.byref(size), False, 2, 5, 0) != 0:
        return {}
    count = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0]
    rows = ctypes.cast(ctypes.byref(buf, ctypes.sizeof(wintypes.DWORD)),
                       ctypes.POINTER(ROW))
    out = {}
    for i in range(count):
        r = rows[i]
        # The port sits in the low half in network order, which is the one
        # detail that makes this call look like it is returning nonsense.
        out[socket.ntohs(r.local_port & 0xFFFF)] = r.pid
    return out


def _process_name(pid):
    """chrome.exe, Telegram.exe. The full path is not wanted: it is long
    enough to push everything else off a 400px row and says nothing the
    filename does not."""
    if pid in _NAMES:
        return _NAMES[pid]
    name = None
    try:
        import ctypes
        from ctypes import wintypes
        # PROCESS_QUERY_LIMITED_INFORMATION: the one right that works against
        # a process running as somebody else without being an administrator.
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if h:
            try:
                buf = ctypes.create_unicode_buffer(512)
                n = wintypes.DWORD(512)
                if ctypes.windll.kernel32.QueryFullProcessImageNameW(
                        h, 0, buf, ctypes.byref(n)):
                    name = os.path.basename(buf.value)
            finally:
                ctypes.windll.kernel32.CloseHandle(h)
    except Exception:
        name = None
    if len(_NAMES) > 512:
        _NAMES.clear()
    _NAMES[pid] = name
    return name


def opened_by(source_port):
    """(program, pid) for whatever holds that local port, or (None, 0)."""
    if os.name != 'nt' or not source_port:
        return None, 0
    pid = _OWNERS['ports'].get(source_port)
    if pid is None:
        with _OWNERS_LOCK:
            # Asked again inside the lock: whoever held it may have been
            # reading the table this call was about to read.
            pid = _OWNERS['ports'].get(source_port)
            if pid is None and time.time() - _OWNERS['at'] > OWNERS_FRESH:
                try:
                    _OWNERS['ports'] = _read_tcp_table()
                except Exception:
                    _OWNERS['ports'] = {}
                _OWNERS['at'] = time.time()
                pid = _OWNERS['ports'].get(source_port)
    if not pid:
        return None, 0
    return _process_name(pid), pid


def relay(a, b, note=None):
    """Bytes both ways until either end is done. Past the proxy's 200 this
    connection is opaque - the browser's own TLS to the site it asked for
    runs inside it, and neither we nor the exit can read that."""
    ends = [a, b]
    note = note or Carried()
    try:
        while True:
            # Anything OpenSSL has already decrypted is invisible to
            # select(): it lives in the SSL buffer, not the kernel queue. Ask
            # first, or a short read anywhere upstream of here strands bytes
            # until the next record happens to arrive - and when both ends
            # are waiting on each other, that is never.
            readable = [s for s in ends if getattr(s, 'pending', lambda: 0)()]
            if not readable:
                readable, _, failed = select.select(ends, [], ends, IDLE)
                if failed:
                    log('WARN', 'tunnel reported failed by select')
                    return
                if not readable:
                    log('WARN', f'tunnel idle {IDLE}s - closing')
                    return
            for s in readable:
                chunk = s.recv(65536)
                if not chunk:
                    return
                (b if s is a else a).sendall(chunk)
                # a is the client, b is the exit: read from a is on its way
                # out, read from b is on its way back.
                note.moved('up' if s is a else 'down', len(chunk))
    except (OSError, ssl.SSLError) as e:
        log('WARN', f'tunnel ended: {e.__class__.__name__}: {e}')
    finally:
        note.leave()
        for s in ends:
            try:
                s.close()
            except OSError:
                pass


HEAD_END = b'\r\n\r\n'

# Longer than any request head has business being, and the point at which a
# client that is never going to send a blank line is dropped rather than read
# forever.
MAX_HEAD = 65536

# How long a kept-alive connection may sit with nothing on it before both ends
# are let go. The same 300 seconds relay() waits with, and it has to be set by
# hand on both sockets here: the one to the exit comes back from
# create_connection with a 20-second timeout, which is the right budget for
# reaching a server and much too short a leash for a connection that has been
# opened and is waiting for something to happen on it. relay() never noticed
# because select() does not consult the socket timeout; reading straight from
# the socket does, and a client long-polling - which is exactly what a chat
# client does between messages - would have been cut off every 20 seconds.
IDLE = 300

# body_size's third answer, told apart from a real length and from the None
# that means chunked. A sentinel object rather than -1, so that a caller who
# forgets to check it fails loudly instead of slicing by a negative number.
CANNOT_TELL = object()

# The methods a request may be sent twice with. A connection out of the warm
# pool can have died without saying so, and a request that died with it never
# reached the exit - but "never reached it" is a guess, not a fact: the bytes
# may have arrived and only the answer been lost. For GET that costs a second
# read of the same page. For POST it could be a second order, so POST and
# PATCH stay off this list however tempting it is. Same rule every HTTP client
# reuses a kept-alive connection under, and the one RFC 7230 6.3.1 states.
IDEMPOTENT = frozenset(('GET', 'HEAD', 'OPTIONS', 'TRACE', 'PUT', 'DELETE'))


def read_head(sock, buf=b'', who='client'):
    """Everything up to the blank line, plus whatever was read past it.

    Returns (head, rest), or (None, rest) when the connection ended before a
    head arrived or the head grew past MAX_HEAD.

    All three of those failures used to leave by the same silent return, so a
    reset, a timeout and a client that simply finished were indistinguishable
    to the caller and invisible afterwards. They are still one return - the
    caller has nothing different to do about them - but each says which it
    was on the way out. `who` is what to call this end in the log.
    """
    while HEAD_END not in buf:
        try:
            chunk = sock.recv(4096)
        except (OSError, ssl.SSLError) as e:
            log('WARN', f'{who}: {e.__class__.__name__}: {e}')
            return None, buf
        if not chunk:
            # An empty buffer means it finished between requests, which is
            # how keep-alive is supposed to end. Anything else is a head cut
            # in half.
            if buf:
                log('WARN', f'{who}: ended part-way through a request head')
            return None, buf
        buf += chunk
        if len(buf) > MAX_HEAD:
            log('WARN', f'{who}: head grew past {MAX_HEAD} bytes')
            return None, buf
    head, _, rest = buf.partition(HEAD_END)
    return head, rest


def with_our_auth(head, exit_):
    """Whatever the client had in mind for credentials, ours are the ones the
    exit will accept. Right after the request line, where a proxy looks."""
    lines = [l for l in head.split(b'\r\n')
             if not l.lower().startswith(b'proxy-authorization:')]
    # After the request line, wherever that turns out to be. A client is
    # allowed to send a blank line before it, and inserting at 1 regardless
    # would put the credentials where the request line should be.
    if exit_.auth:
        at = next((i for i, l in enumerate(lines) if l.strip()), 0) + 1
        lines.insert(at, b'Proxy-Authorization: ' + exit_.authz().encode())
    return b'\r\n'.join(lines) + HEAD_END


def body_size(head):
    """How many bytes of body follow this request head.

    None means chunked, which the caller forwards frame by frame. CANNOT_TELL
    means the framing does not parse and there is nothing safe to do but
    stop - two Content-Lengths that disagree are refused rather than guessed
    at, both because RFC 7230 says so and because guessing is what makes a
    proxy a request-smuggling primitive.
    """
    size, seen = 0, False
    for line in head.split(b'\r\n')[1:]:
        name, _, value = line.partition(b':')
        name, value = name.strip().lower(), value.strip().lower()
        if name == b'transfer-encoding' and value not in (b'', b'identity'):
            return None
        if name == b'content-length':
            try:
                got = int(value)
            except ValueError:
                return CANNOT_TELL
            if seen and got != size:
                return CANNOT_TELL
            size, seen = got, True
    return size


def head_host(head):
    """Where a plain-HTTP request is addressed.

    The request line first, because a request to a proxy carries the whole
    URL - `GET http://example.com/x HTTP/1.1` - and that is the one the exit
    will act on. The Host header second, for the rare client that sends a
    relative path anyway. Nothing is trusted from either beyond being written
    into a list: whatever a program puts in a header is that program's text,
    not ours.
    """
    try:
        line = head.split(b'\r\n', 1)[0].decode('latin-1', 'replace')
        target = line.split(' ')[1]
    except (IndexError, AttributeError):
        target = ''
    if '://' in target:
        rest = target.split('://', 1)[1]
        return rest.split('/', 1)[0]
    for raw in head.split(b'\r\n')[1:]:
        if raw[:5].lower() == b'host:':
            return raw[5:].decode('latin-1', 'replace').strip()
    return target.split('/', 1)[0] if target and not target.startswith('/') else ''


class Requests:
    """The client's half of a kept-alive plain-HTTP connection, framed as the
    bytes turn up rather than by blocking until they do.

    The same framing the two-thread version did, and for the same reason -
    every request on the connection needs credentials of its own, not only
    the first - but driven one buffer at a time, so that a single thread can
    carry both directions. carry_http says why that matters.

    feed() returns False when the connection cannot be carried any further,
    which is the caller's cue to close both ends.
    """

    def __init__(self, upstream, exit_, note):
        self.up, self.exit, self.note = upstream, exit_, note
        self.buf = b''
        self.state = 'head'
        self.left = 0           # bytes of body, or of chunk-and-its-CRLF
        self.last = False       # the zero chunk has gone past

    def _send(self, data):
        self.up.sendall(data)
        self.note.moved('up', len(data))

    def feed(self, data):
        self.buf += data
        while True:
            if self.state == 'head':
                if HEAD_END not in self.buf:
                    if len(self.buf) > MAX_HEAD:
                        log('WARN', f'client: head grew past {MAX_HEAD} bytes')
                        return False
                    return True
                head, _, self.buf = self.buf.partition(HEAD_END)
                # Each request names its own host on a kept-alive connection,
                # so where this is going is asked again rather than remembered.
                self.note.going_to(head_host(head))
                size = body_size(head)
                if size is CANNOT_TELL:
                    log('WARN', 'refusing a request whose framing does not parse')
                    return False
                self._send(with_our_auth(head, self.exit))
                if size is None:
                    self.state, self.last = 'chunk-line', False
                elif size:
                    self.state, self.left = 'body', size
                # A bodyless request stays in 'head', ready for the next one.

            elif self.state in ('body', 'chunk-data'):
                take, self.buf = self.buf[:self.left], self.buf[self.left:]
                if take:
                    self._send(take)
                    self.left -= len(take)
                if self.left:
                    return True
                # After the zero chunk, whatever follows is the next head,
                # which is how this has always read it: trailers are not
                # something any client here sends.
                self.state = ('head' if self.state == 'body' or self.last
                              else 'chunk-line')

            else:                                       # chunk-line
                if b'\r\n' not in self.buf:
                    return True
                line, _, self.buf = self.buf.partition(b'\r\n')
                self._send(line + b'\r\n')
                try:
                    n = int(line.split(b';')[0].strip(), 16)
                except ValueError:
                    log('WARN', f'chunk length {line[:32]!r} is not a number')
                    return False
                # The chunk, and then its CRLF.
                self.state, self.left, self.last = 'chunk-data', n + 2, n == 0


def carry_http(client, upstream, exit_, head, rest, note, quiet, verb):
    """Both directions of a plain-HTTP connection, on this thread alone.

    This used to be two threads - one pumping the exit's bytes down to the
    client while this one pushed requests up - and that is a read and a write
    running at the same moment on one ssl.SSLSocket. Python drops the GIL
    around the OpenSSL call, so both threads really are inside SSL_read and
    SSL_write on the same SSL* at once, which OpenSSL does not support. It
    did not corrupt anything loudly; it hung. Measured against one exit, on a
    connection dialled fresh, 8 of 12 plain-HTTP requests stalled until the
    client gave up, while HTTPS through the same proxy at the same moment was
    12 for 12 - because CONNECT is carried by relay(), which has always been
    one thread and a select().

    Worst on a cold connection, which is the tell: a fresh TLS 1.3 session
    has the server's NewSessionTicket arriving just as the first request is
    written, so the two sides of the socket are busy at the same instant.
    Once a pooled connection has been idle a while there is nothing left
    in flight and the collision mostly stops happening.

    So: same select() shape as relay(), with the per-request framing and
    credentials folded into the client-to-exit side.

    Returns (served, asked_again): whether any of the exit's answer reached
    the client, and whether anything past the first head was read from it.
    Both false means this connection carried nothing and left no trace, which
    is what makes the one retry in serve_http safe to take.
    """
    requests = Requests(upstream, exit_, note)
    tail = b''
    ends = [client, upstream]
    served = False              # some of the answer has reached the client
    asked_again = False         # the client has been read past the first head

    def watch(chunk):
        """407 in the response direction is the exit refusing us, not the
        client refusing anything, and is the one failure that must never
        leave looking like the connection simply closed."""
        nonlocal tail
        tail = (tail + chunk)[-2048:]
        for line in tail.split(b'\r\n'):
            if line.startswith(b'HTTP/1.') and b' 407 ' in line:
                log('WARN', 'the exit answered 407 mid-connection')
                tail = b''
                return

    try:
        # The head that was already read, put back in front of the stream.
        if not requests.feed(head + HEAD_END + rest):
            return served, asked_again
        while True:
            # Anything OpenSSL has already decrypted is invisible to
            # select(): it lives in the SSL buffer, not the kernel queue.
            readable = [s for s in ends if getattr(s, 'pending', lambda: 0)()]
            if not readable:
                readable, _, failed = select.select(ends, [], ends, IDLE)
                if failed:
                    log('WARN', 'connection reported failed by select')
                    return served, asked_again
                if not readable:
                    log('WARN', f'idle {IDLE}s - closing')
                    return served, asked_again
            for s in readable:
                chunk = s.recv(65536)
                if not chunk:
                    if s is upstream:
                        return served, asked_again   # nothing more can come back
                    # The client is done asking. The exit may still owe a
                    # reply - MTProto's HTTP transport parks a poll for up to
                    # 25 seconds - so stop reading this end and keep the
                    # other until it says it is finished.
                    #
                    # Nothing is shut down here. The two-thread version put a
                    # SHUT_WR on the client at this point, which closes the
                    # very direction the outstanding reply has to travel; it
                    # went unnoticed because a client that is waiting for an
                    # answer does not half-close, so the branch almost never
                    # ran.
                    ends.remove(client)
                    continue
                if s is client:
                    asked_again = True
                    if not requests.feed(chunk):
                        return served, asked_again
                else:
                    client.sendall(chunk)
                    served = True
                    note.moved('down', len(chunk))
                    watch(chunk)
    except (OSError, ssl.SSLError) as e:
        log('WARN', f'{verb}: {e.__class__.__name__}: {e}')
        if not quiet:
            print(f'  {verb:<8} {e}', file=sys.stderr, flush=True)
    return served, asked_again


def recv_exactly(sock, n):
    buf = b''
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError('the client went away part-way through SOCKS5')
        buf += chunk
    return buf


def socks_target(client, need_password=False):
    """The SOCKS5 greeting and request, as far as the address being asked for.

    No authentication is offered or wanted on the loopback: a password
    between a program and a proxy on the same machine protects nothing that
    the machine itself does not already. A client from the Wi-Fi
    (`need_password`) is another matter - see "who may use it".

    A name stays a name. Whatever the client sends goes into the CONNECT
    untouched and the exit resolves it - which is what the socks5h form of
    the scheme means, and is the only behaviour on offer here. Nothing is
    ever resolved locally, which is the whole point on a line whose resolver
    lies.
    """
    ver, nmethods = struct.unpack('!BB', recv_exactly(client, 2))
    if ver != 5:
        raise OSError(f'not SOCKS5 (version byte {ver:#04x})')
    methods = recv_exactly(client, nmethods)
    if need_password:
        # Shared on the Wi-Fi: username/password (RFC 1929) or nothing. A
        # client that offers only "no authentication" is told no method is
        # acceptable, which is how SOCKS5 says "this one needs a password".
        if 2 not in methods:
            client.sendall(b'\x05\xff')
            raise PermissionError('a shared client offered no password')
        client.sendall(b'\x05\x02')
        ver, ulen = struct.unpack('!BB', recv_exactly(client, 2))
        recv_exactly(client, ulen)
        plen = recv_exactly(client, 1)[0]
        given = recv_exactly(client, plen).decode('utf-8', 'replace')
        if ver != 1 or not lan_password_ok(given):
            client.sendall(b'\x01\x01')
            raise PermissionError('a shared client gave the wrong password')
        client.sendall(b'\x01\x00')
    else:
        client.sendall(b'\x05\x00')

    ver, cmd, _, atyp = struct.unpack('!BBBB', recv_exactly(client, 4))
    if ver != 5:
        raise OSError(f'bad request version {ver:#04x}')
    if cmd != 1:
        # BIND and UDP ASSOCIATE cannot be carried over a CONNECT, and
        # nothing that reaches this proxy asks for them.
        socks_refuse(client, 7)
        raise OSError(f'only CONNECT is supported, got command {cmd}')

    if atyp == 1:
        host = socket.inet_ntoa(recv_exactly(client, 4))
    elif atyp == 3:
        n = recv_exactly(client, 1)[0]
        host = recv_exactly(client, n).decode('idna')
    elif atyp == 4:
        host = '[' + socket.inet_ntop(socket.AF_INET6,
                                      recv_exactly(client, 16)) + ']'
    else:
        socks_refuse(client, 8)
        raise OSError(f'address type {atyp} is not supported')
    port = struct.unpack('!H', recv_exactly(client, 2))[0]
    return host, port


def socks_refuse(client, code=5):
    """A SOCKS5 failure reply. 5 is "connection refused", which is the
    honest answer for every way the exit can let us down."""
    try:
        client.sendall(bytes([5, code, 0, 1]) + b'\x00' * 6)
    except OSError:
        pass


def shut(*socks):
    for s in socks:
        try:
            s.close()
        except OSError:
            pass


def open_tunnel(exit_, target, head=None):
    """A tunnel to `target` through the exit, from the pool where one is warm.

    Returns (upstream, reply, spare). One retry, and only for a connection
    that came out of the pool: it may have died while it sat there, nothing
    has reached the client yet, and a CONNECT that was never answered left no
    state behind to confuse. That is the same idempotent-retry rule keep-alive
    has always relied on.

    And one more for a 407, on a new connection. This exit took the account
    to be connected at all, so a refusal now is the exit having a moment
    rather than the account being wrong: on 2026-11-12 two Windscribe exits
    each turned away a handful of CONNECTs minutes into a session that went
    on working. Asked again, the next one usually goes through - and a
    refusal that is not a moment comes back the second time as well.
    """
    if head is None:
        # A tunnel's local end needs no credentials, and sending them to
        # it would only put them somewhere they are not read.
        credentials = (f'Proxy-Authorization: {exit_.authz()}\r\n'
                       if exit_.auth else '')
        head = (f'CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n'
                f'{credentials}\r\n').encode()

    upstream, warm = exit_.take()
    again = True
    while True:
        try:
            upstream.sendall(head)
            reply, spare = read_head(upstream, who='exit')
            if reply is None:
                raise OSError('the exit closed the connection on CONNECT')
        except (OSError, ssl.SSLError) as e:
            shut(upstream)
            if not warm:
                raise
            log('WARN', f'a connection held ready had died ({e}) - dialling')
            upstream, warm = exit_._dial(), False
            continue
        if again and status_of(reply) == '407':
            again = False
            shut(upstream)
            log('WARN', f'the exit refused {target} with 407 mid-session'
                        ' - asking once more on a new connection')
            upstream, warm = exit_._dial(), False
            continue
        return upstream, reply, spare


def status_of(reply):
    """The status code of a response head, as text: '200', '407', or '?'."""
    line = reply.split(b'\r\n', 1)[0].decode('latin-1', 'replace')
    return (line.split(' ') + ['?', '?'])[1]


def serve_socks(client, exit_, quiet, note):
    """SOCKS5 in, CONNECT out.

    Here because of what Telegram does with the alternative. tdesktop sets
    useTcp = (proxyType != Type::Http), so choosing HTTP in its settings
    turns the TCP transport off altogether and every MTProto packet becomes
    its own POST to port 80 in the clear. Choosing SOCKS5 leaves MTProto over
    TCP intact, which is one long-lived connection instead of a request per
    message - and the exit still only ever sees a CONNECT.
    """
    shared = bool(getattr(_CALLER, 'lan', False))
    try:
        host, port = socks_target(client, need_password=shared)
    except (OSError, ValueError, UnicodeError) as e:
        log('FAIL', f'socks5 handshake: {e}')
        if not quiet:
            print(f'  socks5   {e}', file=sys.stderr, flush=True)
        client.close()
        return

    target = f'{host}:{port}'
    if shared and target_is_this_machine(host):
        log('SHARE', f'refused socks5 {target}: that is this machine')
        socks_refuse(client, 2)
        client.close()
        return
    note.going_to(target)

    if SPLIT.straight(host, note.app):
        try:
            upstream = straight_to(host, port)
        except OSError as e:
            log('FAIL', f'socks5 {target} (straight): {e}')
            socks_refuse(client)
            client.close()
            return
        note.straight()
        client.sendall(b'\x05\x00\x00\x01' + b'\x00' * 6)
        relay(client, upstream, note)
        return

    try:
        upstream, reply, spare = open_tunnel(exit_, target)
    except (OSError, ssl.SSLError) as e:
        EXIT_HEALTH.miss(target)
        log('FAIL', f'socks5 {target}: {e}')
        if not quiet:
            print(f'  socks5   {target}  {e}', file=sys.stderr, flush=True)
        socks_refuse(client)
        client.close()
        return
    EXIT_HEALTH.answer()

    said = reply.split(b'\r\n', 1)[0].decode('latin-1', 'replace')
    if not (said.split(' ') + [''])[1].startswith('2'):
        log('FAIL', f'socks5 {target}: the exit said {said}')
        if not quiet:
            print(f'  socks5   {target}  the exit said {said}',
                  file=sys.stderr, flush=True)
        socks_refuse(client)
        shut(client, upstream)
        return

    # The bound address in the reply is a formality - nothing reads it.
    client.sendall(b'\x05\x00\x00\x01' + b'\x00' * 6)
    if spare:
        # Anything the exit pipelined behind its 200 is tunnel content.
        client.sendall(spare)
    relay(client, upstream, note)


def serve_http(client, exit_, quiet, first, note):
    head, rest = read_head(client, first)
    if head is None:
        client.close()
        return
    verb = head.split(b'\r\n', 1)[0].decode('latin-1', 'replace').split(' ')[0].upper()

    shared = bool(getattr(_CALLER, 'lan', False))
    if shared and not lan_password_ok(basic_password(head)):
        # 407 with a challenge is what makes a phone's proxy screen ask for
        # the password it has not been given - or say it was the wrong one.
        log('SHARE', f'asked {verb} for the share password')
        try:
            client.sendall(b'HTTP/1.1 407 Proxy Authentication Required\r\n'
                           b'Proxy-Authenticate: Basic realm="'
                           + LAN_REALM.encode() + b'"\r\n'
                           b'Connection: close\r\nContent-Length: 0\r\n\r\n')
        except OSError:
            pass
        client.close()
        return

    if verb == 'CONNECT':
        try:
            target = head.split(b'\r\n', 1)[0].decode('latin-1', 'replace').split(' ')[1]
        except IndexError:
            client.close()
            return
        host, port = split_target(target, 443)
        if shared and target_is_this_machine(host):
            log('SHARE', f'refused CONNECT {target}: that is this machine')
            try:
                client.sendall(b'HTTP/1.1 403 Forbidden\r\n'
                               b'Connection: close\r\nContent-Length: 0\r\n\r\n')
            except OSError:
                pass
            client.close()
            return
        note.going_to(target)
        if SPLIT.straight(host, note.app):
            serve_straight(client, note, host, port, quiet, target,
                           b'HTTP/1.1 200 Connection established\r\n\r\n',
                           rest)
            return
        # The exit's answer is read here rather than relayed blind, because
        # anything the client pipelined behind its CONNECT belongs inside the
        # tunnel and not to the proxy. Sent before the 200 arrives, a refusal
        # would leave those bytes in front of the exit's parser to be read as
        # a second request.
        #
        # And the exit is asked in a CONNECT of our own, not the client's
        # with our credentials put in: the request line, a Host with its
        # port, the credentials, nothing else - what SOCKS5 has always sent
        # every exit. Measured 2026-12-16, Firefox VPN's exits answer 400 to
        # a CONNECT carrying "Content-Length: 0" (which Windows' own HTTP
        # stacks add - Office, and everything else that follows the system
        # proxy), a Host without its port, or HTTP/1.0 (Telegram). Tunnel
        # mode never showed it: sing-box sends the plain form. Nothing else
        # in a client's CONNECT head means anything to the exit.
        target = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
        try:
            upstream, reply, spare = open_tunnel(exit_, target)
        except (OSError, ssl.SSLError) as e:
            EXIT_HEALTH.miss(target)
            log('FAIL', f'CONNECT {target}: {e}')
            if not quiet:
                print(f'  CONNECT  {e}', file=sys.stderr, flush=True)
            try:
                client.sendall(b'HTTP/1.1 502 Bad Gateway\r\n'
                               b'Connection: close\r\n'
                               b'Content-Length: 0\r\n\r\n')
            except OSError:
                pass
            client.close()
            return
        EXIT_HEALTH.answer()
        said = reply.split(b'\r\n', 1)[0].decode('latin-1', 'replace')
        if status_of(reply) == '407':
            # Never handed on as it is. A 407 to a browser is a request for
            # the proxy's password, and it asks for one - a sign-in box for
            # Relay, which has no password and would not know what to do
            # with one. The exit refused twice; to the browser that is a
            # gateway that failed, which is what it is.
            log('FAIL', f'CONNECT {target}: the exit said {said}')
            if not quiet:
                print(f'  CONNECT  the exit said {said}',
                      file=sys.stderr, flush=True)
            try:
                client.sendall(b'HTTP/1.1 502 Bad Gateway\r\n'
                               b'Connection: close\r\n'
                               b'Content-Length: 0\r\n\r\n')
            except OSError:
                pass
            shut(client, upstream)
            return
        try:
            client.sendall(reply + HEAD_END + spare)
            if not (said.split(' ') + [''])[1].startswith('2'):
                log('FAIL', f'CONNECT {target}: the exit said {said}')
                if not quiet:
                    print(f'  CONNECT  the exit said {said}',
                          file=sys.stderr, flush=True)
                shut(client, upstream)
                return
            if rest:
                upstream.sendall(rest)
                note.moved('up', len(rest))
        except (OSError, ssl.SSLError) as e:
            log('FAIL', f'CONNECT {target}: {e}')
            if not quiet:
                print(f'  CONNECT  {e}', file=sys.stderr, flush=True)
            shut(client, upstream)
            return
        relay(client, upstream, note)
        return

    host, port = split_target(head_host(head), 80)
    if shared and target_is_this_machine(host):
        log('SHARE', f'refused {verb} {host}: that is this machine')
        try:
            client.sendall(b'HTTP/1.1 403 Forbidden\r\n'
                           b'Connection: close\r\nContent-Length: 0\r\n\r\n')
        except OSError:
            pass
        client.close()
        return
    if host and SPLIT.straight(host, note.app):
        note.going_to(host)
        serve_straight(client, note, host, port, quiet, f'{verb} {host}',
                       origin_form(head), rest, to_site=True)
        return
    if host and getattr(exit_, 'connect_only', False):
        serve_plain_via_connect(client, exit_, note, host, port, quiet, verb,
                                head, rest)
        return

    try:
        upstream, warm = exit_.take()
    except (OSError, ssl.SSLError) as e:
        # No answer is counted on this path: take() can hand out a connection
        # held ready without the exit saying anything new. CONNECT, which is
        # nearly everything, and the window's own check carry the answers.
        EXIT_HEALTH.miss(f'{host}:{port}')
        log('FAIL', f'{verb}: {e}')
        if not quiet:
            print(f'  {verb:<8} {e}', file=sys.stderr, flush=True)
        try:
            client.sendall(b'HTTP/1.1 502 Bad Gateway\r\n'
                           b'Connection: close\r\n'
                           b'Content-Length: 0\r\n\r\n')
        except OSError:
            pass
        client.close()
        return

    # The retry take() has been handing out a licence for all along, and that
    # open_tunnel takes for CONNECT. _spent() drops the pooled connections
    # that closed politely; this is for the ones that did not, which look
    # alive right up until the answer never comes.
    #
    # Narrower than open_tunnel's, and it has to be: a CONNECT that went
    # unanswered left nothing behind at the far end, while a plain request
    # may have been forwarded before the connection died. So it is taken only
    # when the method is one that may be repeated, nothing of the answer has
    # reached the client, and the client has not been read past the head we
    # still have in hand to send again.
    for attempt in (1, 2):
        for sock in (client, upstream):
            try:
                sock.settimeout(IDLE)
            except OSError:
                pass

        served, asked_again = carry_http(client, upstream, exit_, head, rest,
                                         note, quiet, verb)

        if served or asked_again or not warm or attempt == 2:
            break
        if verb not in IDEMPOTENT:
            break
        log('WARN', f'a connection held ready carried no {verb} - dialling')
        shut(upstream)
        try:
            upstream, warm = exit_._dial(), False
        except (OSError, ssl.SSLError) as e:
            log('WARN', f'{verb}: nothing to replace it with: {e}')
            break

    note.leave()
    shut(client, upstream)


def serve_plain_via_connect(client, exit_, note, host, port, quiet, verb,
                            head, rest):
    """A plain-HTTP request through an exit that only tunnels (Exit.
    connect_only): a CONNECT to the site's port, and the request sent inside
    it the way it would go to the site itself - origin_form, one request per
    connection, as serve_straight sends it on this machine's own line.

    The same one connection to the exit as forwarding would have taken, from
    the same pool, so nothing is slower for it.
    """
    target = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
    what = f'{verb} {target}'
    note.going_to(target)

    def refuse(said):
        log('FAIL', f'{what}: {said}')
        if not quiet:
            print(f'  {verb:<8} {said}', file=sys.stderr, flush=True)
        try:
            client.sendall(b'HTTP/1.1 502 Bad Gateway\r\n'
                           b'Connection: close\r\n'
                           b'Content-Length: 0\r\n\r\n')
        except OSError:
            pass

    try:
        upstream, reply, spare = open_tunnel(exit_, target)
    except (OSError, ssl.SSLError) as e:
        EXIT_HEALTH.miss(target)
        refuse(e)
        client.close()
        return
    EXIT_HEALTH.answer()
    if not status_of(reply).startswith('2'):
        # A 407 included: to the browser that is a gateway that failed, not
        # a request for a password Relay does not have (see serve_http).
        refuse('the exit said '
               + reply.split(b'\r\n', 1)[0].decode('latin-1', 'replace'))
        shut(client, upstream)
        return
    try:
        said = origin_form(head)
        upstream.sendall(said)
        note.moved('up', len(said))
        if rest:
            upstream.sendall(rest)
            note.moved('up', len(rest))
        if spare:
            # Pipelined behind the exit's 200: already the site's answer.
            client.sendall(spare)
            note.moved('down', len(spare))
    except (OSError, ssl.SSLError) as e:
        log('FAIL', f'{what}: {e}')
        shut(client, upstream)
        return
    relay(client, upstream, note)


def serve_straight(client, note, host, port, quiet, what, said, rest,
                   to_site=False):
    """Carry one client connection on this machine's own line.

    For CONNECT, `said` is the 200 the client waits for and `rest` is what
    it pipelined behind its request, which belongs to the site. For a plain
    request, `said` is the request itself, rewritten for the site.
    """
    try:
        upstream = straight_to(host, port)
    except OSError as e:
        log('FAIL', f'{what} (straight): {e}')
        if not quiet:
            print(f'  straight {what}  {e}', file=sys.stderr, flush=True)
        try:
            client.sendall(b'HTTP/1.1 502 Bad Gateway\r\n'
                           b'Connection: close\r\n'
                           b'Content-Length: 0\r\n\r\n')
        except OSError:
            pass
        client.close()
        return
    note.straight()
    try:
        if to_site:
            upstream.sendall(said)
            note.moved('up', len(said))
        else:
            client.sendall(said)
        if rest:
            upstream.sendall(rest)
            note.moved('up', len(rest))
    except OSError as e:
        log('FAIL', f'{what} (straight): {e}')
        shut(client, upstream)
        return
    relay(client, upstream, note)


class Pushback:
    """A socket with one byte put back in front of it.

    Reading one byte is how the protocol is decided, and whichever parser
    wins then wants that byte. MSG_PEEK would avoid the wrapper but is not
    allowed on every socket this may be handed, so the byte is simply
    returned by the first read and the wrapper is transparent after that.
    """

    def __init__(self, sock, head):
        self._sock, self._head = sock, head

    def recv(self, n, *a, **kw):
        if self._head:
            out, self._head = self._head[:n], self._head[n:]
            return out
        return self._sock.recv(n, *a, **kw)

    def __getattr__(self, name):
        return getattr(self._sock, name)


def serve_one(client, exit_, quiet, source_port=0, from_lan=False):
    _CALLER.lan = from_lan
    # Asked once, here, and never again for this connection. The machine's
    # TCP table still has the row while the connection is being set up; by
    # the time it closes the row may be gone, and a program that is named at
    # the end of a download is named too late to have been worth asking.
    note = Carried(*opened_by(source_port))
    client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    # Before the first read, not after it. This used to be set only on the
    # plain-HTTP path, below the branch that returns, so a client that
    # connected and then said nothing held a thread for as long as the proxy
    # ran - not for IDLE, but forever.
    try:
        client.settimeout(IDLE)
    except OSError:
        pass

    # One byte decides which protocol this is. SOCKS5 opens with its version,
    # 0x05; every HTTP verb opens with a letter. So both fit on one port and
    # a client can be pointed at either without anything being reconfigured.
    try:
        first = client.recv(1)
    except (OSError, ssl.SSLError) as e:
        log('WARN', f'client: {e.__class__.__name__}: {e}')
        client.close()
        return
    if not first:
        client.close()
        return

    try:
        if first[0] == 5:
            serve_socks(Pushback(client, first), exit_, quiet, note)
        else:
            serve_http(client, exit_, quiet, first, note)
    finally:
        # Whatever happened, this connection is no longer on that host. Left
        # undone by any path out of here, the row keeps its dot for the rest
        # of the run and the window shows a connection that closed hours ago
        # as live.
        note.leave()


#--------------------------------------------------------------- what is up

# One line of plain text per proxy rather than a pid file and a lock: this
# changes only when a proxy starts or stops, and being able to read it with
# cat is worth more here than being able to parse it.
#
# Several lines, because several at once is the ordinary case rather than an
# edge: one exit a browser points at and you change whenever you like, and a
# second on its own port that a terminal and a chat client have settled on
# and that nothing should disturb. Keyed by port, since a port is what a
# client is actually pointed at - the pid is bookkeeping, the port is the
# address someone typed into a settings box.
STATE_PATH = os.path.join(ROOT, '.state', 'proxy.state')


def read_states():
    """Every proxy the file claims, minus the ones no longer there.

    A record left behind by something that was killed is worse than no
    record, so each is checked against the process table rather than
    trusted. Sorted by port, so two readings agree on the order.
    """
    out = []
    try:
        with open(STATE_PATH, encoding='utf-8') as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split('\t')
        if len(parts) < 6 or not parts[0].isdigit() or not alive(int(parts[0])):
            continue
        out.append({'pid': int(parts[0]), 'host': parts[1], 'port': parts[2],
                    'ip': parts[3], 'name': parts[4], 'since': parts[5]})
    out.sort(key=lambda r: int(r['port']) if r['port'].isdigit() else 0)
    return out


def read_state(port=None):
    """The proxy on a given port - or, with no port named, the only one
    running. Deliberately nothing when there are several: every caller of
    this wants a proxy it can name, and picking one of two for them is how
    you end up stopping the wrong one."""
    live = read_states()
    if port is not None:
        return next((r for r in live if str(r['port']) == str(port)), None)
    return live[0] if len(live) == 1 else None


def put_states(records):
    """Write the file whole, to one side and then moved into place, so that
    a reader never catches it half-written. Two proxies starting in the same
    second is unlikely; a truncated file would outlast the second."""
    try:
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        if not records:
            try:
                os.remove(STATE_PATH)
            except OSError:
                pass
            return
        tmp = f'{STATE_PATH}.{os.getpid()}'
        with open(tmp, 'w', encoding='utf-8') as f:
            for r in records:
                f.write('\t'.join([str(r['pid']), r['host'], str(r['port']),
                                   r['ip'], r['name'], r['since']]) + '\n')
        os.replace(tmp, STATE_PATH)
    except OSError as e:
        warn('could not record what is running', f'{STATE_PATH}: {e}')


def write_state(listen_host, listen_port, exit_):
    keep = [r for r in read_states() if str(r['port']) != str(listen_port)]
    keep.append({'pid': os.getpid(), 'host': listen_host,
                 'port': str(listen_port), 'ip': exit_.ip, 'name': exit_.host,
                 'since': time.strftime('%Y-%m-%d %H:%M:%S')})
    put_states(keep)


def clear_state(port=None):
    """Take out one line and leave the rest. A proxy shutting down used to
    delete the whole file, which with a second one running meant the
    survivor disappeared from `status` while it was still serving."""
    me = os.getpid()
    put_states([r for r in read_states()
                if r['pid'] != me
                and (port is None or str(r['port']) != str(port))])


# -- and how much has gone through it -----------------------------------

# Beside the state file rather than in it. The state file changes twice in a
# proxy's life, when it starts and when it stops, and is read by a person
# with `cat`; this changes every second and is read by a program. Putting a
# number that moves into a file that does not would mean rewriting every
# proxy's line once a second to keep one of them current.
#
# One file per port, keyed the same way as the state lines, so two proxies
# running at once each have their own and neither has to parse past the
# other's.


def traffic_path(port):
    return os.path.join(os.path.dirname(STATE_PATH), f'traffic-{port}.json')


def read_traffic(port):
    """What the proxy on that port has moved, or nothing if it is not saying.

    The reading carries the time it was taken, deliberately. A proxy that has
    been killed leaves its last file behind, and a caller that trusts it
    blindly paints a number that has stopped moving as if it were live - so
    the caller is given `at` and is expected to decide how old is too old.
    """
    try:
        with open(traffic_path(port), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_traffic(port, up, down, up_bps, down_bps, since, exit_health=None):
    """To one side and then moved into place, like the state file - a reader
    that catches this half-written gets a JSON error rather than a number.

    The exit's health (ExitHealth.reading) rides in the same file: the window
    already reads it once a second, and a second file would be a second
    thing to keep in step with this one."""
    path = traffic_path(port)
    tmp = f'{path}.{os.getpid()}'
    reading = {'pid': os.getpid(), 'port': int(port),
               'up': up, 'down': down,
               'up_bps': round(up_bps, 1),
               'down_bps': round(down_bps, 1),
               'since': since, 'at': time.time()}
    if exit_health is not None:
        reading['exit'] = exit_health
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(reading, f)
        os.replace(tmp, path)
    except (OSError, ValueError):
        try:
            os.remove(tmp)
        except OSError:
            pass


def clear_traffic(port):
    try:
        os.remove(traffic_path(port))
    except OSError:
        pass


# How many rows the file carries. The window shows a list somebody scrolls,
# not a database - past a hundred lines nobody is reading, they are searching,
# and the busiest hundred is what a search would have found anyway.
LEDGER_ROWS = 100

# Rewritten every other second rather than every second. It is twenty times
# the size of the meter file and it is only read while a window has the log
# open, so half the writes for the same answer.
LEDGER_EVERY = 2.0


def hosts_path(port):
    return os.path.join(os.path.dirname(STATE_PATH), f'hosts-{port}.json')


def read_hosts(port):
    try:
        with open(hosts_path(port), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_hosts(port, rows, total, since):
    path = hosts_path(port)
    tmp = f'{path}.{os.getpid()}'
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'pid': os.getpid(), 'port': int(port), 'rows': rows,
                       'total': total, 'since': since, 'at': time.time()},
                      f, ensure_ascii=False)
        os.replace(tmp, path)
    except (OSError, ValueError):
        try:
            os.remove(tmp)
        except OSError:
            pass


def clear_hosts(port):
    try:
        os.remove(hosts_path(port))
    except OSError:
        pass


def meter_writer(port, stop):
    """A reading a second, on disk, for whatever wants to draw it.

    A file rather than a socket or a pipe, because the reader is a separate
    process that comes and goes. The window can be closed and reopened while
    this carries on serving, and when it comes back it should find the
    numbers where it left them rather than have to arrange a handshake for
    them - and `--detach` means there is often no parent left to pipe to at
    all.

    Both the running totals and the rate over the last second are written.
    The rate could be worked out by a reader differencing two readings, but
    only if it reads on a reliable clock; this thread already has one, and a
    window that polls when it feels like it should not have to own the
    arithmetic that decides whether the line looks smooth.
    """
    since = time.time()
    was_up = was_down = 0
    was_at = since
    listed = 0.0
    write_traffic(port, 0, 0, 0, 0, since, EXIT_HEALTH.reading())
    write_hosts(port, [], 0, since)
    while not stop.wait(1.0):
        now = time.time()
        with METER_LOCK:
            up, down = METER['up'], METER['down']
        span = max(now - was_at, 1e-3)
        write_traffic(port, up, down,
                      (up - was_up) / span, (down - was_down) / span, since,
                      EXIT_HEALTH.reading())
        was_up, was_down, was_at = up, down, now
        if now - listed >= LEDGER_EVERY:
            listed = now
            rows, total = LEDGER.snapshot(LEDGER_ROWS)
            write_hosts(port, rows, total, since)


def alive(pid):
    """Whether that process is still running - not merely still referred to.

    Opening a handle is not the question, and answering it that way is a bug
    that cost an evening. On Windows a process object outlives the process
    itself for as long as anybody holds a handle to it, and the app holds one
    on every proxy it starts, in the Popen it keeps. So after the proxy was
    force-killed, OpenProcess still succeeded, `alive` still said yes, the
    dead proxy's record survived read_states(), and the next worker refused
    to start with "a proxy is already up on port 8877" - naming a pid that
    had not existed for half an hour. Connecting worked exactly once per run
    of the app.

    WaitForSingleObject asks the question that was meant: a process object is
    signalled when the process ends, so WAIT_TIMEOUT - it is not signalled,
    nothing to wait for yet - is the only answer that means running. Checking
    the exit code instead would work too, except that a process is allowed to
    exit with 259 and that is the value that means "still active".
    """
    if not pid:
        return False
    if os.name == 'nt':
        try:
            import ctypes
            SYNCHRONIZE = 0x00100000
            QUERY_LIMITED = 0x1000
            WAIT_TIMEOUT = 0x102
            k = ctypes.windll.kernel32
            h = k.OpenProcess(SYNCHRONIZE | QUERY_LIMITED, False, pid)
            if not h:
                return False
            try:
                return k.WaitForSingleObject(h, 0) == WAIT_TIMEOUT
            finally:
                k.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def strays():
    """Any copy of this script running that no record accounts for.

    Recorded ones are left out deliberately: they are not strays, they are
    the proxies `status` already lists by port. Including them made the
    "cannot listen" message name a proxy that was serving a different port
    perfectly well, under a sentence saying these were unrecorded.

    The state file only knows about proxies this version started. One left
    over from an older copy, or from a shell that was closed, holds its port
    just as firmly and appears in no record - and then `stop` says there is
    nothing to stop while `connect` says the address is in use, which is a
    maddening pair of answers to get. So: ask the process table instead.

    Matched on the shape of the command line, not on the filename appearing
    anywhere in it: a shell running a script that merely mentions this file -
    a grep, an editor, the very command that asked the question - would
    otherwise be reported as a proxy, and `stop` would then kill it.

    Returns (pid, command line) pairs, never raising - not being able to look
    is a reason to say less, not to fail.
    """

    def is_ours(argv):
        if len(argv) < 2:
            return False
        if not os.path.basename(argv[0]).lower().startswith('python'):
            return False
        return any(a.replace('\\', '/').endswith('/ovpn-proxy.py')
                   or a == 'ovpn-proxy.py' for a in argv[1:])

    # Our own parent is excluded along with ourselves. The only thing that
    # ever starts one of these from another is --detach, and that parent
    # never binds anything - so listing it under "cannot listen" would name
    # an innocent process as the suspect, and the obvious next move would be
    # to stop a working proxy to free a port it was never holding. Any other
    # parent is a shell, which does not match is_ours anyway.
    me, parent = os.getpid(), os.getppid()
    known = {r['pid'] for r in read_states()}
    found = []
    if os.name == 'nt':
        try:
            import subprocess
            out = subprocess.run(
                # Same reason as kill(): a console conjured for a child that
                # writes nothing to it is a window nobody asked for.
                ['powershell', '-NoProfile', '-Command',
                 "Get-CimInstance Win32_Process | Where-Object "
                 "{ $_.CommandLine -like '*ovpn-proxy.py*' } | "
                 "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }"],
                capture_output=True, text=True, timeout=15,
                creationflags=0x08000000)
            for line in out.stdout.splitlines():
                pid, _, cmd = line.partition('\t')
                cmd = cmd.strip()
                if not (pid.strip().isdigit()
                        and int(pid) not in known
                        and int(pid) not in (me, parent)):
                    continue
                # Windows hands back one string; splitting on spaces is
                # crude but the pieces we test never contain any.
                if is_ours(cmd.replace('"', '').split()):
                    found.append((int(pid), cmd))
        except Exception:
            pass
        return found

    try:
        for entry in os.listdir('/proc'):
            if (not entry.isdigit() or int(entry) in (me, parent)
                    or int(entry) in known):
                continue
            try:
                with open(f'/proc/{entry}/cmdline', 'rb') as f:
                    raw = f.read()
            except OSError:
                continue
            argv = [a.decode('utf-8', 'replace')
                    for a in raw.split(b'\0') if a]
            if is_ours(argv):
                found.append((int(entry), ' '.join(argv)))
    except OSError:
        pass
    return found


def do_status():
    live = read_states()
    head('Proxy')
    if not live:
        loose = strays()
        if loose:
            warn(f'no record of a proxy, but {len(loose)} copy of this is '
                 f'running' if len(loose) == 1 else
                 f'no record of a proxy, but {len(loose)} copies of this are '
                 f'running')
            for pid, cmd in loose:
                note(f'    pid {pid}  {cmd[:90]}')
            note('Started by an older copy, or by a shell since closed.')
            note('    ovpn proxy stop   will end them')
            print()
            return 0
        note('nothing running.')
        note('    ovpn proxy connect          pick a live exit and serve it')
        note('    ovpn proxy connect uk-lon   or name one')
        print()
        return 0
    for st in live:
        ok(f'{C["bold"]}http://{st["host"]}:{st["port"]}{C["off"]}')
        field('exit', f'{st["ip"]}   {st["name"]}')
        field('pid', st['pid'])
        field('since', st['since'])
        print()
    # Asked for even when there are records, now that strays() reports only
    # what no record accounts for. It used to be consulted only when there
    # were none at all, so a forgotten copy sat there holding a port while
    # `status` listed the others and never mentioned it - which is the pair
    # of answers this was supposed to have put an end to.
    loose = strays()
    if loose:
        warn(f'and {len(loose)} copy running that no record accounts for'
             if len(loose) == 1 else
             f'and {len(loose)} copies running that no record accounts for')
        for pid, cmd in loose:
            note(f'    pid {pid}  {cmd[:90]}')
        note('Started by an older copy, or by a shell since closed.')
        note('    ovpn proxy stop --all   ends those too')
        print()
    if len(live) == 1 and not loose:
        note('ovpn proxy stop   ends it')
    else:
        note('ovpn proxy stop --port N   ends that one')
        note('ovpn proxy stop --all      ends all of them')
    print()
    return 0


def kill(pid):
    if os.name == 'nt':
        import subprocess
        # CREATE_NO_WINDOW, because this runs behind a window with no console
        # of its own - and without it taskkill is given a brand new one,
        # which appears on screen as a black rectangle and vanishes again.
        # Every disconnect flashed one.
        subprocess.run(['taskkill', '/PID', str(pid), '/F'],
                       capture_output=True, check=True,
                       creationflags=0x08000000)
    else:
        import signal
        os.kill(pid, signal.SIGTERM)


def do_stop(port=None, every=False):
    live = read_states()
    head('Proxy')

    if port is not None:
        wanted = [r for r in live if str(r['port']) == str(port)]
        if not wanted:
            note(f'nothing of ours on port {port} - nothing to stop.')
            for r in live:
                note(f'    port {r["port"]}  {r["name"]}  pid {r["pid"]}')
            print()
            return 0
        live = wanted

    if len(live) > 1 and not every:
        # Refuse rather than guess. The browser's proxy and the one a chat
        # client has been sitting on for a week are one keystroke apart, and
        # only one of the two is easy to notice the loss of.
        warn(f'{len(live)} proxies are running - say which one')
        for r in live:
            note(f'    port {r["port"]}  {r["name"]}  pid {r["pid"]}  '
                 f'since {r["since"]}')
        note('    ovpn proxy stop --port N   ends that one')
        note('    ovpn proxy stop --all      ends all of them')
        print()
        return 1

    if not live:
        # No record does not mean nothing is there. Look for ourselves before
        # claiming otherwise, or `stop` and `connect` end up contradicting
        # each other over the same port.
        loose = strays()
        if not loose:
            note('nothing running - nothing to stop.')
            print()
            return 0
        warn(f'no record of a proxy, but {len(loose)} other copy of this is '
             f'running' if len(loose) == 1 else
             f'no record of a proxy, but {len(loose)} other copies of this '
             f'are running')
        stopped = 0
        for pid, cmd in loose:
            try:
                kill(pid)
                stopped += 1
                ok(f'stopped pid {pid}   {cmd[:74]}')
            except Exception as e:
                warn(f'could not stop pid {pid}', str(e))
        clear_state()
        print()
        return 0 if stopped else 1

    # Read before anything is killed. Afterwards the ones just stopped would
    # be mid-death and briefly indistinguishable from a stray.
    loose = strays() if (every and port is None) else []

    # One that will not die is not a reason to leave the others running, so
    # this reports and carries on rather than stopping at the first failure.
    stopped = 0
    for st in live:
        try:
            kill(st['pid'])
        except Exception as e:
            warn(f'could not stop pid {st["pid"]}', f'{e}\n'
                 'It may have gone already. Clear the record by hand if it '
                 f'sticks:\n    rm {STATE_PATH}')
            continue
        clear_state(st['port'])
        stopped += 1
        ok(f'stopped - {st["name"]} on port {st["port"]} (pid {st["pid"]})')

    # --all has to mean all, or a forgotten copy survives the one command
    # whose whole promise is that nothing is left behind.
    for pid, cmd in loose:
        try:
            kill(pid)
        except Exception as e:
            warn(f'could not stop pid {pid}', str(e))
            continue
        stopped += 1
        ok(f'stopped pid {pid} - no record of it   {cmd[:56]}')

    print()
    return 0 if stopped else 1


#------------------------------------------------------- pointing a terminal

# The lower-case pair is what curl, git, pip and npm read. The upper-case
# pair is for the ones that only read those - curl deliberately ignores an
# upper-case HTTP_PROXY, because a CGI script's environment can be poisoned
# through it, so the lower-case one does the work and the other is manners.
#
# no_proxy earns its place: without it a request to something listening on
# this machine gets sent abroad and back, if it arrives at all.
PROXY_VARS = ('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY',
              'no_proxy', 'NO_PROXY', 'OVPN_PROXY')
NEVER_PROXY = ('localhost', '127.0.0.1', '::1')

# What may appear in a no_proxy entry. Theirs is merged with ours rather than
# replaced, and theirs is not ours to trust: it is about to be pasted into a
# shell command. Anything with a character that could end the quoting is
# dropped rather than escaped, because no legitimate entry needs one.
SAFE_HOST = re.compile(r'^[A-Za-z0-9_.:*/\[\]-]+$')


def env_lines(rec, powershell=False):
    """The exports, in the dialect of whichever shell is going to eval them.

    Two dialects rather than one, because the alternative on Windows was
    printing `export` lines at a PowerShell prompt, which are not wrong so
    much as meaningless there.
    """
    url = f'http://{rec["host"]}:{rec["port"]}'
    skip = []
    for part in re.split(r'[,\s]+', os.environ.get('no_proxy', '')):
        if part and SAFE_HOST.match(part) and part not in skip:
            skip.append(part)
    for part in NEVER_PROXY:
        if part not in skip:
            skip.append(part)
    skip = ','.join(skip)

    # A marker on the end, so that `px status` can tell a proxy this set
    # from one that was already in the environment when the shell started.
    values = [(v, url) for v in
              ('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY')]
    values += [('no_proxy', skip), ('NO_PROXY', skip),
               ('OVPN_PROXY', f'{rec["host"]}:{rec["port"]}')]

    if powershell:
        return [f"$env:{v} = '{val}'" for v, val in values]
    return [f"export {v}='{val}'" for v, val in values]


def env_port_in(url):
    """The port out of an http_proxy value, or None if it is not one of ours
    to reason about."""
    m = re.search(r':(\d+)/?$', url or '')
    return m.group(1) if m else None


def do_env(port=None, off=False, show=False, powershell=None):
    """Shell lines that point a terminal at a running proxy.

    Printed rather than applied. A child process cannot change its parent's
    environment, which is the whole reason this is a subcommand here and a
    function in the shell rather than one thing: this says what to do, the
    shell does it.

    So stdout carries the exports and nothing else, ever, and every word
    meant for a person goes to stderr - `eval` of the output has to get
    either the exports or nothing at all. A sentence in among them would be
    run as a command.
    """
    # PowerShell unless told otherwise on Windows, sh unless told otherwise
    # anywhere else. Git Bash on Windows is the case that needs --sh.
    ps = powershell if powershell is not None else (os.name == 'nt')

    if off:
        for v in PROXY_VARS:
            print(f'Remove-Item -ErrorAction SilentlyContinue Env:\\{v}'
                  if ps else f'unset {v}')
        head('Terminal')
        ok('direct again - no proxy set for this shell')
        note(f'    {"px" if HAS_PX else "the env line above"}'
             '      to send it back through one')
        print(file=OUT)
        return 0

    if show:
        return do_env_show()

    live = read_states()
    if port is None:
        # Set once in the rc file by someone who keeps a proxy on a fixed
        # port for exactly this. Without it, a single running proxy is
        # unambiguous and several are not.
        port = os.environ.get('OVPN_PROXY_PORT') or None

    if port is not None:
        rec = read_state(port)
        if not rec:
            die(f'no proxy of ours is listening on port {port}',
                (f'These are:\n' +
                 '\n'.join(f'    port {r["port"]}  {r["name"]}' for r in live)
                 if live else 'Nothing is running at all.') + '\n'
                f'    ovpn proxy connect --port {port}   starts one there')
    elif len(live) == 1:
        rec = live[0]
    elif not live:
        die('no proxy is running, so there is nothing to point the terminal at',
            'ovpn proxy connect --port 8899   starts one\n'
            'px                               then sends this shell through it')
    else:
        die(f'{len(live)} proxies are running - say which one',
            '\n'.join(f'    px {r["port"]}   {r["name"]}' for r in live) + '\n'
            'Or put the one you always want in your rc file:\n'
            "    export OVPN_PROXY_PORT=8899")

    for line in env_lines(rec, ps):
        print(line)

    head('Terminal')
    ok(f'{C["bold"]}http://{rec["host"]}:{rec["port"]}{C["off"]}')
    field('exit', f'{rec["ip"]}   {rec["name"]}')
    note('    curl, git, npm, pip and wget read this. The name you ask for is')
    note('    resolved at the exit, so no local resolver is given a chance.')
    note(f'    {"px off" if HAS_PX else "ovpn proxy env --off | iex"}'
         '    to stop')
    print(file=OUT)
    return 0


def do_detach(args, exit_):
    """Start the proxy in a process of its own and come straight back.

    Everything that can fail slowly has already failed by the time this
    runs, here, where there is someone to tell: the config has been read,
    the address resolved, and the exit has answered. So the child is handed
    a bare address and does no choosing. What is left can only fail at the
    bind, which takes no time at all.

    Which is why this waits for the child to record itself rather than
    assuming it did, and reads its output when it does not. A detached
    process that dies quietly is worse than no detaching: `stop` would find
    nothing, `connect` would find the port taken, and the pair of answers
    would make no sense together.
    """
    import subprocess

    out_path = os.path.join(ROOT, '.state', f'proxy-{args.port}.out')
    try:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        out = open(out_path, 'w', encoding='utf-8')
    except OSError as e:
        die('nowhere to put the detached proxy\'s output', f'{out_path}: {e}')

    if exit_.auth is None:          # a tunnel: the address is the whole story
        argv = [sys.executable, os.path.abspath(__file__),
                '--tunnel', f'{exit_.ip}:{exit_.port}',
                '--port', str(args.port), '--listen', args.listen]
    else:
        argv = [sys.executable, os.path.abspath(__file__), exit_.ip,
                '--host', exit_.host, '--port', str(args.port),
                '--exit-port', str(exit_.port), '--listen', args.listen,
                '--auth', args.auth, '--warm', str(exit_.warm)]
    if exit_.bind:
        argv += ['--bind', exit_.bind]
    if getattr(args, 'via', None):
        argv += ['--via', args.via]
    if args.quiet:
        argv.append('--quiet')

    kw = {}
    if os.name == 'nt':
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP: no console of ours for
        # it to inherit, and no Ctrl-C in this one reaching it.
        kw['creationflags'] = 0x00000008 | 0x00000200
    else:
        # Its own session, so closing the terminal hangs up on this shell's
        # process group without it being in that group.
        kw['start_new_session'] = True

    try:
        with out:
            child = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                                     stdout=out, stderr=subprocess.STDOUT,
                                     **kw)
    except OSError as e:
        die('could not start a proxy of its own', str(e))

    # Binding a socket is instant; thirty seconds is generous only so that a
    # loaded machine cannot turn into a false alarm.
    for _ in range(60):
        rec = read_state(args.port)
        if rec and rec['pid'] == child.pid:
            head('Detached')
            ok(f'{C["bold"]}http://{args.listen}:{args.port}{C["off"]}')
            field('exit', f'{exit_.ip}   {exit_.host}')
            field('pid', child.pid)
            field('output', out_path)
            print(file=OUT)
            note('It has no terminal of its own, so closing this one - or')
            note('logging out altogether - leaves it running.')
            note(f'    {point_hint(args.port, args.listen)}'
                 '   point a terminal at it')
            note(f'    ovpn proxy stop --port {args.port}   end it')
            print(file=OUT)
            return 0
        if child.poll() is not None:
            break
        time.sleep(0.5)

    try:
        with open(out_path, encoding='utf-8') as f:
            said = f.read().strip()
    except OSError:
        said = ''

    if child.poll() is None:
        # Alive, but it never recorded itself, so nothing can find it while
        # it goes on holding the port. That is the exact pair of answers
        # this repo has already been bitten by once.
        try:
            kill(child.pid)
            said += '\n\nIt was still running without having recorded itself, '
            said += 'so it was stopped.'
        except Exception:
            said += f'\n\nIt is still running as pid {child.pid} and could '
            said += 'not be stopped. End it by hand.'

    die('the detached proxy did not come up',
        (said or 'It printed nothing at all.') + f'\n\nIn full: {out_path}')


def do_env_show():
    url = os.environ.get('http_proxy') or os.environ.get('HTTP_PROXY') or ''
    head('Terminal')
    if not url:
        note('nothing set - this shell goes out directly.')
        live = read_states()
        for r in live:
            note(f'    {point_hint(r["port"], r["host"])}   through {r["name"]}')
        if not live:
            note('    ovpn proxy connect --port 8899   starts one to use')
        print(file=OUT)
        return 0

    port = env_port_in(url)
    rec = read_state(port) if port else None
    if rec:
        ok(f'{C["bold"]}{url}{C["off"]}')
        field('exit', f'{rec["ip"]}   {rec["name"]}')
        field('since', rec['since'])
    else:
        # The expensive mistake this whole subcommand exists to prevent: the
        # variables outlive the proxy, so every request fails at once and
        # nothing says why. Worth being blunt about.
        warn(f'set to {url}, but nothing of ours is listening there',
             'Every request from this shell will fail until that is one or\n'
             'the other. The proxy was probably stopped after it was set.')
        live = read_states()
        for r in live:
            note(f'    px {r["port"]}   through {r["name"]}, which is up')
        note('    px off      go back to direct')
    if not os.environ.get('OVPN_PROXY'):
        note('Set by something other than px - it left no marker.')
    print(file=OUT)
    return 0


def pick_live(folder, auth, jobs, timeout, bind=None, limit=140):
    """The quickest exit in the folder that will take the credentials now.

    Which exits do is not a property of the exit - it moves. A server that
    served 130 Mbit this afternoon answers 407 twenty times out of twenty this
    evening, and one that refused all day answers twenty out of twenty. About
    one in twenty is willing at any moment, so naming one in advance is a
    coin toss and asking a hundred at once is not.
    """
    names = [f for f in sorted(os.listdir(folder)) if f.endswith('.ovpn')]
    names = one_per_exit(names)[:limit]
    if not names:
        die(f'no .ovpn files in {folder}',
            'Point --dir somewhere else, or pin some configs first:  ovpn pin')
    head('Finding an exit')
    note(f'asking {len(names)} of them which will take the credentials now,')
    note('and taking the first that answers. A good many will not.')

    def probe(name):
        ip, host = read_config(os.path.join(folder, name))
        if not host:
            raise OSError('no pin comment')
        return can_connect(Exit(ip, 443, host, auth[0], auth[1], bind), timeout), name, ip, host

    winners = []
    with cf.ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = [pool.submit(probe, n) for n in names]
        for fut in cf.as_completed(futures):
            try:
                winners.append(fut.result())
            except Exception:
                pass
            # Two is enough to pick a quickest from without waiting out the
            # long tail of refusals, which is most of what is being waited on.
            if len(winners) >= 2:
                for f in futures:
                    f.cancel()
                break

    if not winners:
        die(f'none of the {len(names)} exits asked would take the credentials',
            'A good many refuse at any one time, and asking harder makes that\n'
            'worse rather than better - wait a minute or two and try again.\n'
            'If it keeps up, check you are leaving from the line you think:\n'
            "    curl -s https://www.cloudflare.com/cdn-cgi/trace | grep '^ip='")
    winners.sort()
    took, name, ip, host = winners[0]
    ok(f'{name}  answered in {took:.2f}s')
    return ip, host, name


# -- who may use it, when it is shared -------------------------------------
#
# Listening on 127.0.0.1 is its own access control: only this machine can
# reach the port, so the proxy never had to ask who was calling. Sharing it on
# the Wi-Fi (--listen 0.0.0.0) takes that away, and an open proxy on a network
# is a thing other people find and use - on a hotel's or a university's Wi-Fi,
# in particular, where "same network" means hundreds of strangers and the
# bandwidth is somebody's Surfshark account. So the second line of defence,
# behind the firewall rule the window adds, is here, in three parts.
#
#   Who. A client is let in only from inside the subnet of one of this
#   machine's own network adapters, and only where that subnet is one of the
#   private ranges - the Wi-Fi the phone and this PC actually share. Not
#   "any private address": 10/8 is also what a corporate WAN or the far side
#   of a VPN is made of. And no longer carrier-grade NAT (100.64/10) or
#   link-local (169.254/16): the first is a provider's network or a mesh VPN
#   full of other people's machines, the second is what an adapter gives
#   itself when there is no network at all, and neither is a LAN somebody
#   chose to share with.
#
#   Whether they know the password. Sharing cannot be turned on without one
#   (the window asks for it, and main() refuses to listen beyond the loopback
#   with none). HTTP clients send it as Proxy-Authorization: Basic, SOCKS5
#   clients through username/password authentication (RFC 1929). The user
#   name is not checked - phones' proxy screens disagree about whether it may
#   be empty - only the password is.
#
#   Where to. A shared client is not at this keyboard, so it may not use the
#   proxy to reach this machine: loopback, link-local, the unspecified address
#   and this PC's own addresses are refused as targets, whether named
#   literally or, on the path that goes around the exit, by what a name
#   resolves to.
#
# The loopback is always allowed and never asked for a password: it is this
# machine, and the window itself checks the connection through it.

LAN_PRIVATE = tuple(ipaddress.ip_network(n) for n in (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
LOOPBACK_NET = ipaddress.ip_network('127.0.0.0/8')

# The password a shared proxy asks for, from the environment rather than the
# command line: a command line is printed by `stop`, listed by the process
# table and copied into logs, and an environment block is none of those.
LAN_PASSWORD_ENV = 'OVPN_LAN_PASSWORD'
LAN_PASSWORD = None
LAN_REALM = 'Relay'

# How long a reading of this machine's adapters is trusted. A laptop moves
# between networks; a phone on the new one should not be refused for long.
_SUBNETS = {'at': 0.0, 'nets': ()}
SUBNETS_FRESH = 30.0


def _parse_ip(addr):
    """An address as ipaddress has it, IPv4-in-IPv6 unwrapped, or None."""
    try:
        ip = ipaddress.ip_address(str(addr).split('%')[0])
    except ValueError:
        return None
    if getattr(ip, 'ipv4_mapped', None):
        ip = ip.ipv4_mapped
    return ip


def _windows_subnets():
    """(address, prefix) for every IPv4 unicast address Windows has, from
    GetAdaptersAddresses - the one place the prefix length is kept."""
    import ctypes
    from ctypes import wintypes

    class SOCKADDR(ctypes.Structure):
        # Bytes, not c_char: a c_char array reads as a string that ends at
        # the first NUL, and an address with a zero in it (10.0.0.5, or the
        # port bytes in front of it) came back short.
        _fields_ = [('family', ctypes.c_ushort), ('data', ctypes.c_ubyte * 14)]

    class SOCKET_ADDRESS(ctypes.Structure):
        _fields_ = [('lpSockaddr', ctypes.POINTER(SOCKADDR)),
                    ('iSockaddrLength', ctypes.c_int)]

    class UNICAST(ctypes.Structure):
        pass
    UNICAST._fields_ = [
        ('Length', wintypes.ULONG), ('Flags', wintypes.DWORD),
        ('Next', ctypes.POINTER(UNICAST)), ('Address', SOCKET_ADDRESS),
        ('PrefixOrigin', ctypes.c_int), ('SuffixOrigin', ctypes.c_int),
        ('DadState', ctypes.c_int), ('ValidLifetime', wintypes.ULONG),
        ('PreferredLifetime', wintypes.ULONG),
        ('LeaseLifetime', wintypes.ULONG),
        ('OnLinkPrefixLength', ctypes.c_ubyte)]

    class ADAPTER(ctypes.Structure):
        pass
    ADAPTER._fields_ = [
        ('Length', wintypes.ULONG), ('IfIndex', wintypes.DWORD),
        ('Next', ctypes.POINTER(ADAPTER)), ('AdapterName', ctypes.c_char_p),
        ('FirstUnicastAddress', ctypes.POINTER(UNICAST))]

    size = wintypes.ULONG(16 * 1024)
    get = ctypes.windll.iphlpapi.GetAdaptersAddresses
    for _ in range(3):
        buf = ctypes.create_string_buffer(size.value)
        # AF_INET, and skip the anycast/multicast/DNS lists nobody reads here.
        got = get(2, 0x2 | 0x4 | 0x8, None, buf, ctypes.byref(size))
        if got == 0:
            break
        if got != 111:                       # ERROR_BUFFER_OVERFLOW
            return []
    else:
        return []
    out = []
    node = ctypes.cast(buf, ctypes.POINTER(ADAPTER))
    while node:
        uni = node.contents.FirstUnicastAddress
        while uni:
            sa = uni.contents.Address.lpSockaddr
            if sa and sa.contents.family == 2:
                raw = bytes(sa.contents.data)[2:6]
                out.append((socket.inet_ntoa(raw),
                            int(uni.contents.OnLinkPrefixLength)))
            uni = uni.contents.Next
        node = node.contents.Next
    return out


def _posix_subnets():
    """The same, on Linux, by asking each interface for its netmask."""
    import fcntl
    out = []
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        for _, name in socket.if_nameindex():
            req = struct.pack('256s', name.encode()[:15])
            try:
                addr = fcntl.ioctl(probe.fileno(), 0x8915, req)[20:24]
                mask = fcntl.ioctl(probe.fileno(), 0x891b, req)[20:24]
            except OSError:
                continue
            prefix = bin(int.from_bytes(mask, 'big')).count('1')
            out.append((socket.inet_ntoa(addr), prefix))
    finally:
        probe.close()
    return out


def own_addresses():
    """This machine's IPv4 addresses, however they can be learnt."""
    found = set()
    try:
        for a, _ in local_subnets(raw=True):
            found.add(a)
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None,
                                       socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    return found


def local_subnets(raw=False, fresh=False):
    """The private networks this machine's adapters sit on - the only places
    a shared client may come from. `raw` gives every (address, prefix) seen,
    before the private-range filter. Read again every SUBNETS_FRESH seconds."""
    now = time.time()
    if not raw and not fresh and now - _SUBNETS['at'] < SUBNETS_FRESH:
        return _SUBNETS['nets']
    try:
        pairs = _windows_subnets() if os.name == 'nt' else _posix_subnets()
    except Exception:
        pairs = []
    if raw:
        return pairs
    nets = []
    for addr, prefix in pairs:
        try:
            net = ipaddress.ip_network(f'{addr}/{prefix}', strict=False)
        except ValueError:
            continue
        # A /0 or /1 "subnet" is a misreading or a VPN's catch-all, never a
        # Wi-Fi; nothing wider than a /8 is let through.
        if net.prefixlen < 8:
            continue
        if any(net.subnet_of(p) for p in LAN_PRIVATE) and net not in nets:
            nets.append(net)
    _SUBNETS.update(at=now, nets=tuple(nets))
    return _SUBNETS['nets']


def client_allowed(addr, subnets=None):
    """Whether a connection from that address may use a shared proxy.

    The loopback always may. Anything else has to be inside one of the
    private subnets this machine's own adapters are on (`subnets`, read from
    the system when not given). Anything that does not parse is refused, and
    an IPv4 address that arrived wrapped in IPv6 (::ffff:192.168.1.5, which a
    dual-stack socket reports) is unwrapped first.
    """
    ip = _parse_ip(addr)
    if ip is None or ip.version != 4:
        return False
    if ip in LOOPBACK_NET:
        return True
    nets = local_subnets() if subnets is None else subnets
    if not any(ip in n for n in nets) and subnets is None:
        # The adapters may have changed since they were last read - a laptop
        # that has just joined a different Wi-Fi. Asked once more, now.
        nets = local_subnets(fresh=True)
    return any(ip in n for n in nets)


def target_is_this_machine(host, resolve=False, own=None):
    """Whether a shared client is asking to be taken to this PC itself:
    loopback, link-local, unspecified or one of this machine's addresses.

    By literal always, and - with `resolve`, for the path that goes around
    the exit on this machine's own line - by what the name resolves to.
    Through the exit a name is resolved over there, where it cannot reach
    here, so only the literal and the obvious names are checked for it.
    """
    host = str(host or '').strip().strip('[]').rstrip('.').lower()
    if not host:
        return True
    if host == 'localhost' or host.endswith('.localhost'):
        return True
    own = own_addresses() if own is None else set(own)

    def bad(ip):
        return (ip.is_loopback or ip.is_link_local or ip.is_unspecified
                or ip.is_multicast or str(ip) in own)

    ip = _parse_ip(host)
    if ip is not None:
        return bad(ip)
    if not resolve:
        return False
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False
    for info in infos:
        ip = _parse_ip(info[4][0])
        if ip is not None and bad(ip):
            return True
    return False


def lan_password_valid(text):
    """The rule a share password has to meet - the window's rule too
    (engine.lan_password_ok), and the phone's (Go and Android): 8 to 128
    characters of printable ASCII, 0x20-0x7E. ASCII so that a password set
    on one device can be typed into any other's proxy screen."""
    return (isinstance(text, str) and 8 <= len(text) <= 128
            and all(0x20 <= ord(c) <= 0x7e for c in text))


def lan_password_ok(given):
    """Constant-time, and never true when no password is set."""
    import hmac
    want = LAN_PASSWORD
    if not want or given is None:
        return False
    return hmac.compare_digest(str(given).encode('utf-8'),
                               want.encode('utf-8'))


def basic_password(head):
    """The password half of a Proxy-Authorization: Basic header, or None."""
    for line in head.split(b'\r\n')[1:]:
        name, _, value = line.partition(b':')
        if name.strip().lower() != b'proxy-authorization':
            continue
        kind, _, token = value.strip().partition(b' ')
        if kind.lower() != b'basic':
            return None
        try:
            pair = base64.b64decode(token.strip(), validate=True).decode(
                'utf-8', 'replace')
        except (ValueError, TypeError):
            return None
        return pair.partition(':')[2]
    return None


def is_loopback_host(host):
    """Whether a --listen value keeps the proxy on this machine."""
    try:
        return ipaddress.ip_address(str(host).strip()).is_loopback
    except ValueError:
        return str(host).strip().lower() == 'localhost'


# Who has been using a shared proxy, for the window to count. The worker is a
# separate process, so it is a file: source address -> when it last connected.
CLIENTS = {}
CLIENTS_LOCK = threading.Lock()
CLIENTS_WRITE_EVERY = 2.0
_CLIENTS_WROTE = [0.0]
_REFUSED_SAID = set()


def clients_path(port):
    return os.path.join(os.path.dirname(STATE_PATH), f'clients-{port}.json')


def read_clients(port, within=300):
    """Distinct non-loopback addresses seen in the last `within` seconds."""
    try:
        with open(clients_path(port), encoding='utf-8') as f:
            seen = json.load(f).get('seen', {})
    except (OSError, ValueError, AttributeError):
        return []
    now = time.time()
    return sorted(ip for ip, at in seen.items()
                  if isinstance(at, (int, float)) and now - at <= within)


def note_client(port, ip, force=False):
    """Remember that `ip` connected, and say so on disk - at most every couple
    of seconds, because a browser opening thirty connections should not be
    thirty file writes. A first sighting is written at once."""
    now = time.time()
    with CLIENTS_LOCK:
        fresh = ip not in CLIENTS
        CLIENTS[ip] = now
        if len(CLIENTS) > 256:
            for old in sorted(CLIENTS, key=CLIENTS.get)[:64]:
                del CLIENTS[old]
        if not (fresh or force
                or now - _CLIENTS_WROTE[0] >= CLIENTS_WRITE_EVERY):
            return
        _CLIENTS_WROTE[0] = now
        snapshot = dict(CLIENTS)
    path = clients_path(port)
    tmp = f'{path}.{os.getpid()}'
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'pid': os.getpid(), 'port': int(port),
                       'seen': snapshot}, f)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass


def clear_clients(port):
    try:
        os.remove(clients_path(port))
    except OSError:
        pass


def serve(listen_host, listen_port, exit_, quiet):
    global LAN_PASSWORD
    # Before anything binds. A proxy open to the network with no password
    # would be the open proxy "who may use it" exists to prevent, so it does
    # not start at all - whatever asked for it, the window or a terminal.
    if not is_loopback_host(listen_host):
        LAN_PASSWORD = os.environ.get(LAN_PASSWORD_ENV) or None
        if not lan_password_valid(LAN_PASSWORD):
            LAN_PASSWORD = None
            die(f'will not listen on {listen_host} without a password',
                f'Sharing beyond this machine needs a password of 8 to 128 '
                f'printable ASCII characters in ${LAN_PASSWORD_ENV}. Devices then '
                'give it as the proxy password.')
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    # Not on Windows. There SO_REUSEADDR does not mean "reuse the port I just
    # stopped listening on" - it means "bind it even though someone else is
    # already listening", and both processes then get some of the connections.
    # A second one started by mistake would look like it worked and answer
    # every other request from the wrong exit.
    if os.name != 'nt':
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind((listen_host, listen_port))
    except OSError as e:
        # Naming what holds it, because "address already in use" plus a
        # `stop` that reports nothing running is a pair of answers that
        # cannot both be acted on.
        mine = read_state(listen_port)
        if mine:
            die(f'cannot listen on {listen_host}:{listen_port}', f'{e}\n'
                f'{mine["name"]} has had that port since {mine["since"]} '
                f'(pid {mine["pid"]}).\n'
                f'ovpn proxy stop --port {listen_port}  ends it, or --port '
                f'gives this one somewhere else to sit.')
        held = '\n'.join(f'    pid {pid}  {cmd[:80]}' for pid, cmd in strays())
        die(f'cannot listen on {listen_host}:{listen_port}', f'{e}\n' +
            ('Nothing of ours is recorded on that port. These are running\n'
             f'with no record at all, so it may be one of them:\n{held}\n'
             if held else 'Every proxy of ours is accounted for and none has '
                          'that port, so\nwhatever holds it is something '
                          'else.\n') +
            'ovpn proxy stop  ends ours, or --port picks a different one.')
    srv.listen(128)

    head('Up')
    ok(f'{C["bold"]}http://{listen_host}:{listen_port}{C["off"]}')
    if exit_.auth is None:
        # A tunnel has no exit of its own to name and no certificate of its
        # own to check - saying otherwise would send someone looking for a
        # hostname and a pin that are not there.
        field('through', f'tunnel at {exit_.ip}:{exit_.port}')
        field('exit', 'whatever the far end of the tunnel uses')
    else:
        field('exit', f'{exit_.ip}:{exit_.port}   {exit_.host}')
        field('certificate',
              f'checked against {exit_.host}, and the name is not sent')
    if exit_.bind:
        field('leaving via', exit_.bind)
    # Said plainly, because the whole point of a second port is that the
    # first one carries on undisturbed - and "undisturbed" is easier to
    # believe when you can see it listed.
    for r in read_states():
        if str(r['port']) != str(listen_port):
            field('also up', f'port {r["port"]}   {r["name"]}   left alone')
    if exit_.warm:
        field('held ready', f'{exit_.warm} connection'
                            f'{"" if exit_.warm == 1 else "s"} to the exit, '
                            f'opened before they are asked for')
    print()
    print(f'  {C["head"]}In the browser, set BOTH the HTTP and the HTTPS '
          f'proxy to{C["off"]}')
    print(f'      {C["bold"]}{listen_host}{C["off"]}   port '
          f'{C["bold"]}{listen_port}{C["off"]}')
    print()
    # Worth its own line rather than a footnote. Telegram over an HTTP proxy
    # does not tunnel at all - it turns every message into its own request to
    # port 80 - and the only way to tell it not to is to offer it SOCKS5.
    print(f'  {C["head"]}In Telegram, choose SOCKS5 rather than HTTP{C["off"]}')
    print(f'      {C["bold"]}{listen_host}{C["off"]}   port '
          f'{C["bold"]}{listen_port}{C["off"]}   '
          + ('any username, the share password' if LAN_PASSWORD
             else 'no username, no password'))
    print(f'      {C["dim"]}Same port. On HTTP it sends a request per message;'
          f'{C["off"]}')
    print(f'      {C["dim"]}on SOCKS5 it keeps one connection and is quicker.'
          f'{C["off"]}')
    print()
    note('Ctrl-C ends it. Nothing on this machine is changed while it runs -')
    note('no routes, no DNS, no system proxy setting, nothing to put back.')
    note(f'Failures while it runs are logged to {LOG_PATH}')
    print(flush=True)

    write_state(listen_host, listen_port, exit_)
    log('START', f'{listen_host}:{listen_port} -> {exit_.ip} ({exit_.host})')
    exit_.prewarm()

    # Started before the first connection is accepted, so the file exists
    # from the moment the proxy is up. A window that connects and then finds
    # nothing to read has to guess whether the meter is broken or the line
    # is simply quiet, and those two should never look alike.
    metering = threading.Event()
    threading.Thread(target=meter_writer, args=(listen_port, metering),
                     daemon=True).start()

    # `ovpn proxy stop` sends a TERM, which would otherwise take the process
    # down without running any of the tidying below - no line in the log, and
    # a state file left claiming a proxy that is gone. Turning it into the
    # same interrupt Ctrl-C raises means one exit path instead of two.
    if os.name != 'nt':
        import signal
        signal.signal(signal.SIGTERM,
                      lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))

    served = 0
    # Only a proxy that is open to the network needs to ask who is calling.
    shared = not is_loopback_host(listen_host)
    if shared:
        log('SHARE', f'open to the local network on {listen_host}:{listen_port}'
                     ' - clients on this PC\'s own private subnets only, '
                     'with the share password')
    try:
        while True:
            try:
                client, who = srv.accept()
            except KeyboardInterrupt:
                raise
            except OSError as e:
                # One bad accept is not a reason to take the proxy down while
                # a browser is pointed at it.
                warn('could not accept a connection', str(e))
                continue
            source_port = who[1]
            from_lan = False
            if shared:
                if not client_allowed(who[0]):
                    # Closed before a byte is read. Said once per address: a
                    # scanner retrying forever should not fill the log.
                    if who[0] not in _REFUSED_SAID and len(_REFUSED_SAID) < 64:
                        _REFUSED_SAID.add(who[0])
                        log('SHARE', f'refused {who[0]}: not on a private '
                                     'subnet this PC is on')
                    try:
                        client.close()
                    except OSError:
                        pass
                    continue
                if not is_loopback_host(who[0]):
                    note_client(listen_port, who[0])
                    # The machine's TCP table is looked up by local port, and
                    # a phone's ephemeral port means nothing there - it could
                    # even match some unrelated local program's, and the
                    # activity list would name the wrong one.
                    source_port = 0
                    from_lan = True
            served += 1
            threading.Thread(target=serve_one,
                             args=(client, exit_, quiet, source_port, from_lan),
                             daemon=True).start()
    except KeyboardInterrupt:
        print()
        ok(f'stopped after {served} connection{"" if served == 1 else "s"}')
        print()
    finally:
        t = exit_.tally
        log('STOP', f'after {served} connections; {t["warm"]} started from one '
                    f'held ready, {t["cold"]} dialled, {t["stale"]} discarded')
        log('MOVED', f'{METER["up"]} bytes out, {METER["down"]} bytes back')
        exit_.drain()
        # The file goes with the proxy. Leaving the last reading behind is
        # how a window comes back up and paints a meter for a connection
        # that ended hours ago.
        metering.set()
        clear_traffic(listen_port)
        clear_hosts(listen_port)
        clear_clients(listen_port)
        clear_state()
        try:
            srv.close()
        except OSError:
            pass


#----------------------------------------------------------------------- main

# connect / sweep / status / stop, read off the front of the command line and
# turned into the flags the parser already knows. A verb rather than a flag
# because that is how the rest of the repo is typed - `ovpn connect`, `ovpn
# stop` - and `ovpn proxy connect uk-lon` should not be the odd one out.
#------------------------------------------------------------ the tunnel

# A server of your own, reached through a CDN, standing where the exit used
# to. install-server.sh puts the far end up; this is the near one.
#
# The client is gost, which speaks the multiplexed WebSocket this needs and
# has been measured doing it. What lives here is only what has to be agreed
# on by both ends and by the window - the ports, the paths and the file that
# is written from them - so that there is one copy of it and not three.

TUNNEL_PORTS = {'single': 9090, 'multi': 9091, 'bulk': 9092}
TUNNEL_PATHS = {'single': '/gw', 'multi': '/ex', 'bulk': '/gwb'}

# Destinations that skip the tunnel. Iranian traffic arrives faster on the
# direct line, and sending it abroad and back spends the server's transfer
# allowance to make it slower. Domain rules only match domains - gost does
# not resolve a name to see whether its address falls in a range - so the
# Iranian services that are not on .ir have to be named.
TUNNEL_BYPASS = [
    '127.0.0.1', 'localhost',
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16',
    '*.ir', '.ir',
    '*.digikala.com', '*.aparat.com', '*.filimo.com',
    '*.varzesh3.com', '*.telewebion.com', '*.blogfa.com',
]

TUNNEL_SETTINGS = os.path.join(ROOT, '.state', 'tunnel.json')
TUNNEL_STATE = os.path.join(ROOT, '.state', 'tunnel')


# The way in, when the way in is the thing that broke.
#
# Everything above assumes the domain resolves to an address this line can
# reach. For a while it did. Then both Cloudflare addresses behind the
# domain went dark on 443 from Iran - the SYN simply unanswered - while port
# 80 to the same addresses still connected, which rules out the server, the
# certificate and SNI filtering in one measurement. What was blocked was the
# address, and the address is the one part of this that nothing on the
# server can change.
#
# It is recoverable from here because Cloudflare is anycast: any edge
# address that carries the zone answers for it, given the name in the SNI
# and in the Host header. On the day it broke, 22 of 40 addresses spread
# across their ranges answered while the two DNS was handing out did not.
# So the repair is to stop letting DNS choose.
#
# The name is not dropped, only the dialling. It stays in the SNI, where the
# certificate is checked against it, and in the Host header, without which
# Cloudflare answers 1034 and serves nobody.

# One or two addresses per block rather than a sweep of the ranges. The
# blocking is done by prefix, not by single address - 104.21.10.10 answered
# on a day when 104.21.2.20 and 104.21.32.20 did not - so a wide, thin
# spread finds a live prefix faster than a deep scan of a dead one.
CF_EDGE_BLOCKS = (
    '104.16', '104.17', '104.18', '104.19', '104.20', '104.21',
    '104.22', '104.23', '104.24', '104.25', '104.26', '104.27',
    '172.64', '172.65', '172.66', '172.67', '172.68', '172.69',
    '172.70', '172.71',
    '188.114.96', '188.114.97', '188.114.98', '188.114.99',
    '162.159.135', '162.159.140', '108.162.192', '141.101.90',
)
CF_EDGE_HOSTS = ('10.10', '60.60')

# How many go into the configuration. More than one because the first can
# die mid-session and gost should step over it rather than stop; not many
# more because every extra one is another address to step over on the way
# to a live one, at about half a second each.
EDGE_KEEP = 6


def edge_candidates():
    """The addresses worth asking, as whole addresses."""
    out = []
    for block in CF_EDGE_BLOCKS:
        for host in CF_EDGE_HOSTS:
            tail = host if block.count('.') == 1 else host.split('.')[0]
            out.append(f'{block}.{tail}')
    return list(dict.fromkeys(out))


def edge_probe(domain, ip, timeout=3.0):
    """What one edge address is worth, asked without a password.

    `/api/config` answers 401 to a request carrying no credentials, and that
    401 is the whole test: it says the address is reachable, that the name
    on the certificate matches, that Cloudflare recognises the zone, and
    that what stands behind it is our nginx and our gost rather than
    somebody else's site. Nothing secret is sent to find that out, which is
    what makes it safe to fire at several dozen strangers' addresses at once.

    Returns (verdict, seconds), where the verdict is what to do about it:

        ok        use it
        blocked   never answered - the case this whole section exists for
        foreign   reachable, but not carrying this zone
        origin    the edge is fine and the server behind it is not
        odd       answered with something none of the above describes
    """
    started = time.time()
    ctx = ssl.create_default_context()
    try:
        raw = socket.create_connection((ip, 443), timeout=timeout)
    except OSError:
        return 'blocked', time.time() - started
    try:
        raw.settimeout(timeout)
        with ctx.wrap_socket(raw, server_hostname=domain) as sock:
            sock.sendall(
                f'GET /api/config HTTP/1.1\r\n'
                f'Host: {domain}\r\n'
                f'User-Agent: Relay (ovpn-pin)\r\n'
                f'Connection: close\r\n\r\n'.encode())
            said = sock.recv(4096).decode('latin-1', 'replace')
    except (OSError, ssl.SSLError, ValueError):
        return 'blocked', time.time() - started
    finally:
        try:
            raw.close()
        except OSError:
            pass
    took = time.time() - started
    try:
        code = int(said.split(' ', 2)[1])
    except (IndexError, ValueError):
        return 'odd', took
    if code in (200, 401):
        return 'ok', took
    # Cloudflare's own numbers for a server it cannot reach. They arrive
    # through a perfectly good edge address, which is exactly why they are
    # worth telling apart from one that is blocked: scanning for another
    # address would never end, and would never have been the problem.
    if code in (502, 520, 521, 522, 523, 524, 525, 526):
        return 'origin', took
    return ('foreign' if 400 <= code < 500 else 'odd'), took


def edge_scan(domain, timeout=2.5, workers=28, candidates=None):
    """Which addresses will carry this zone from this line, fastest first.

    Everything is asked rather than stopping at the first that answers. The
    whole set costs a few seconds at this width - the blocked ones are what
    it waits for, and they are the majority on a bad day, which is why the
    cutoff here is shorter than the one a single address gets: a live edge
    answers in about a third of a second even with twenty-seven others
    handshaking beside it. The tally is what
    tells a filtered line apart from a dead server, and the times are what
    make the choice a choice rather than whichever thread won.
    """
    pool = list(candidates or edge_candidates())
    live, tally = [], collections.Counter()
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        asked = ex.map(lambda ip: (ip,) + edge_probe(domain, ip, timeout), pool)
        for ip, verdict, took in asked:
            tally[verdict] += 1
            if verdict == 'ok':
                live.append((took, ip))
    live.sort()
    return [ip for _, ip in live], tally


def edge_cache(state_dir):
    return os.path.join(state_dir, 'edges.json')


def edge_cache_load(state_dir, domain):
    """What was found last time, if it was found for this domain.

    Keyed by domain because the addresses only mean anything alongside the
    name that is sent with them: pointed at a different server, a kept list
    would dial strangers with the wrong Host header and be told 1034 by
    every one of them.
    """
    try:
        with open(edge_cache(state_dir), encoding='utf-8') as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return []
    if saved.get('domain') != domain:
        return []
    return [ip for ip in saved.get('edges', []) if isinstance(ip, str)]


def edge_cache_save(state_dir, domain, edges):
    os.makedirs(state_dir, exist_ok=True)
    with open(edge_cache(state_dir), 'w', encoding='utf-8') as f:
        json.dump({'domain': domain, 'edges': list(edges),
                   'checked': int(time.time())}, f, indent=2)


def domain_addresses(domain):
    """What DNS says, which is what a client with no list of its own dials."""
    try:
        got = socket.getaddrinfo(domain, 443, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return []
    return list(dict.fromkeys(a[4][0] for a in got))


def line_is_up(timeout=3.0):
    """Whether this machine has any internet at all.

    Asked of domestic addresses that are in the bypass list anyway, so the
    answer cannot depend on the thing being diagnosed. Two of them, because
    one site being down is not the same as the line being down.
    """
    for host in ('www.digikala.com', 'www.aparat.com'):
        try:
            socket.create_connection((host, 443), timeout=timeout).close()
            return True
        except OSError:
            continue
    return False


def tunnel_diagnose(domain, edges=(), timeout=3.0):
    """Which of the several failures that all look like 503 this one is.

    From inside the tunnel every one of them is the same event: gost cannot
    reach the far end, so it answers 503 and the window says the tunnel is
    down. They want opposite things done about them, though - one is fixed
    by finding another address and the rest are only made worse by looking,
    because a scan that cannot succeed still takes the time and still ends
    by blaming the wrong thing.

    Returns (verdict, what it means), the verdict being one of:

        edges-fine     the way in is open; the fault is further along
        server-down    the edge answers, your server behind it does not
        wrong-zone     the addresses answer, but for somebody else
        no-internet    this line has nothing at all
        edges-blocked  the addresses are filtered - the one a scan repairs
    """
    addrs = list(edges) or domain_addresses(domain)
    if not addrs:
        return ('no-internet' if not line_is_up() else 'edges-blocked',
                f'{domain} does not resolve from here')
    with cf.ThreadPoolExecutor(max_workers=min(8, len(addrs))) as ex:
        seen = dict(zip(addrs, ex.map(
            lambda ip: edge_probe(domain, ip, timeout)[0], addrs)))
    if 'ok' in seen.values():
        alive = [ip for ip, v in seen.items() if v == 'ok']
        return 'edges-fine', 'the way in is open through ' + ', '.join(alive[:3])
    if 'origin' in seen.values():
        return 'server-down', ('the CDN reached your server and it did not '
                               'answer - that is the server, not the way in')
    if 'foreign' in seen.values():
        return 'wrong-zone', ('the addresses answer, but not for '
                              f'{domain} any more')
    if not line_is_up():
        return 'no-internet', 'this line cannot reach anything'
    return 'edges-blocked', (f'every address {domain} is dialled by is '
                             'filtered on this line')


def tunnel_edges(state_dir, domain, rescan=False, quiet=False):
    """The addresses to write into the configuration.

    Kept on purpose. A scan before every start would put seconds onto the
    common case - the one where nothing is wrong - to save them in the rare
    one, and the rare one is already asking somebody to wait.
    """
    # A server reached by its address is not behind Cloudflare: there are no
    # edges to find, and the address goes in as itself.
    if is_address(domain):
        return []
    if not rescan:
        cached = edge_cache_load(state_dir, domain)
        if cached:
            return cached
    found, tally = edge_scan(domain)
    if not found:
        # Nothing to write is worse than something stale: the old list at
        # least dials addresses that worked once, and gost will tell us so.
        # Said out loud, because the file that comes out of this is a working
        # file with the old problem in it, and silence would make that look
        # like success. It happens - the filtering comes and goes, and a scan
        # that lands in a bad minute finds nothing where one a minute later
        # finds twenty-eight.
        if not quiet:
            warn(f'no address answered for {domain} just now',
                 'The name goes in as itself, which is what it did before. '
                 'Worth running again in a minute.')
        return edge_cache_load(state_dir, domain)
    found = found[:EDGE_KEEP]
    edge_cache_save(state_dir, domain, found)
    if not quiet:
        field('way in', f'{found[0]} - {tally["ok"]} of '
                        f'{sum(tally.values())} addresses answered')
    return found


def is_address(host):
    """Whether the server is named by an IPv4 address rather than a domain."""
    try:
        ipaddress.IPv4Address((host or '').strip())
        return True
    except ValueError:
        return False


def _yaml_quoted(text):
    """A YAML single-quoted scalar, which escapes one character."""
    return "'" + str(text).replace("'", "''") + "'"


def tunnel_config_text(domain, password, edges=None, ca_file=None, ss=None,
                       port=443):
    """The gost client's configuration, as gost wants it.

    Written rather than shipped: the domain and the password are the only
    things that vary, and a file the tool owns cannot drift out of step with
    the server it was installed against.

    `port` is where the server's TLS answers - 443 unless its installer was
    told otherwise, because something else already held 443 there. Edges are
    dialled on the same port: Cloudflare proxies a handful besides 443.

    Given `edges`, the addresses are dialled and the name moves to the two
    places it is still needed. They go in as several nodes under one
    selector rather than as a single best choice, so an address that goes
    dark mid-session costs a retry instead of the tunnel: measured at 1.8s
    for a request that had to step over two blocked addresses to reach a
    live one, against 0.9s for the ones after it.

    Given `ss` - the server's Shadowsocks settings, as its key carries them -
    the same three local ports dial the server's address directly instead,
    with no WebSocket, no Cloudflare and no edges. Single and bulk go to the
    port that exits at the server, multi to the one after it, which exits
    through the server's exit-chain like /ex does. The window cannot tell the
    difference, which is the point: it still talks HTTP to 127.0.0.1.
    """
    services, chains = [], []
    for mode, local in TUNNEL_PORTS.items():
        services.append(
            f'  - name: {mode}\n'
            f'    addr: "127.0.0.1:{local}"\n'
            f'    handler: {{type: http, chain: ch-{mode}}}\n'
            f'    listener: {{type: tcp}}\n')
        if ss:
            to = ss['exitPort'] if mode == 'multi' else ss['port']
            # nodelay: the address goes out with the first packet rather than
            # waiting for the client to speak, so a protocol where the server
            # speaks first - SMTP, SSH banners, FTP - is not left hanging.
            nodes = (
                f'          - name: ss\n'
                f'            addr: {domain}:{int(to)}\n'
                f'            connector:\n'
                f'              type: ss\n'
                f'              auth: {{username: {ss["method"]}, '
                f'password: {_yaml_quoted(ss["password"])}}}\n'
                f'              metadata: {{nodelay: true}}\n'
                f'            dialer:\n'
                f'              type: tcp\n')
            chains.append(
                f'  - name: ch-{mode}\n'
                f'    hops:\n'
                f'      - name: t\n'
                f'        bypass: go-direct\n'
                + '        nodes:\n' + nodes)
            continue
        # Only the bulk path goes unmultiplexed, so one heavy transfer cannot
        # stall everything sharing the session with it.
        dialer = 'wss' if mode == 'bulk' else 'mwss'
        nodes = ''
        for n, addr in enumerate(edges or [domain], 1):
            nodes += (
                f'          - name: {f"edge-{n}" if edges else "server"}\n'
                f'            addr: {addr}:{int(port)}\n'
                f'            connector:\n'
                f'              type: http\n'
                f'              auth: {{username: relay, password: {password}}}\n'
                f'            dialer:\n'
                f'              type: {dialer}\n')
            if edges:
                nodes += f'              tls: {{serverName: {domain}}}\n'
            elif ca_file:
                # A server by address has its own certificate, kept the first
                # time it was seen: that one is trusted, and nothing else.
                ca = ca_file.replace('\\', '/')
                nodes += (f'              tls: {{secure: true, serverName: {domain}, '
                          f"caFile: '{ca}'}}\n")
            nodes += (
                f'              metadata: {{path: {TUNNEL_PATHS[mode]}, '
                + (f'host: {domain}, dial.timeout: 4s, ' if edges else '')
                + 'mux.keepaliveInterval: 10s}\n')
        chains.append(
            f'  - name: ch-{mode}\n'
            f'    hops:\n'
            f'      - name: t\n'
            f'        bypass: go-direct\n'
            # fifo rather than round: the list is in the order they were
            # timed, so the first is the fastest and the rest are what to
            # fall back to. Spreading across them would be paying for the
            # slow ones on every connection.
            + ('        selector: {strategy: fifo, maxFails: 1, '
               'failTimeout: 60s}\n' if edges else '')
            + '        nodes:\n' + nodes)
    matchers = ', '.join(m if not m.startswith('*') else f"'{m}'"
                         for m in TUNNEL_BYPASS)
    return ('services:\n' + ''.join(services) +
            'chains:\n' + ''.join(chains) +
            'bypasses:\n  - name: go-direct\n'
            f'    matchers: [{matchers}]\n'
            'log:\n  level: info\n')


def tunnel_extra_clients():
    """Other folders holding a copy of this client, from the settings file.

    There is usually more than one gost on a machine that has had one for a
    while - the one this repo starts, and the one somebody put in Startup
    months ago and forgot. They read their own file and nothing tells them
    the addresses have moved, so the forgotten one quietly goes on dialling
    what stopped answering. Listing it here means one scan fixes both.

    Read softly on purpose: no settings file, no list, no complaint. This is
    a convenience, and a missing convenience is not an error.
    """
    try:
        with open(TUNNEL_SETTINGS, encoding='utf-8') as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return []
    return [d for d in saved.get('clients', []) if isinstance(d, str)]


def tunnel_mirror(text, quiet=True):
    """Put the same configuration in the other client folders.

    The first time one is written over, what was there is kept beside it.
    Not for undo - the file is generated and can be generated again - but
    because the copy somebody hand-edited is the only record of what they
    hand-edited, and finding that out afterwards is expensive.
    """
    done = []
    for folder in tunnel_extra_clients():
        target = os.path.join(folder, 'config.yaml')
        if not os.path.isdir(folder):
            continue
        keep = target + '.before-pinning'
        if os.path.isfile(target) and not os.path.isfile(keep):
            try:
                shutil.copyfile(target, keep)
            except OSError:
                pass
        try:
            with open(target, 'w', encoding='utf-8') as f:
                f.write(text)
        except OSError as e:
            warn(f'could not write {target}', str(e))
            continue
        done.append(target)
        if not quiet:
            field('also', target)
    return done


def tunnel_settings():
    """What the installer printed, as this machine has it.

    Missing is the common case the first time, so it is answered with the
    whole of what to do rather than with the name of a file.
    """
    try:
        with open(TUNNEL_SETTINGS, encoding='utf-8') as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    missing = [k for k in ('domain', 'password') if not saved.get(k)]
    if missing:
        die('this machine has not been told where your tunnel is',
            f'Put it in {TUNNEL_SETTINGS}:\n\n'
            '    {\n'
            '      "domain": "yourdomain.com",\n'
            '      "password": "the tunnel password",\n'
            '      "apiPassword": "the api password"\n'
            '    }\n\n'
            'All three are printed by install-server.sh when it finishes. If\n'
            'the server is already set up and you have lost them, they are on\n'
            'it in /etc/gost/tunnel.pw and /etc/gost/api.pw.\n\n'
            'No server yet?  tunnel/install-server.sh <domain> - run it there,\n'
            'once, against a domain pointed at it through Cloudflare.')
    return saved


def tunnel_client():
    """gost, wherever this copy keeps it."""
    name = 'gost.exe' if os.name == 'nt' else 'gost'
    here = os.path.join(ROOT, 'tunnel', name)
    if os.path.isfile(here):
        return here
    for folder in os.environ.get('PATH', '').split(os.pathsep):
        path = os.path.join(folder.strip('"'), name)
        if os.path.isfile(path):
            return path
    die('the tunnel client is not installed',
        'gost carries the tunnel; this only points a proxy at it.\n\n'
        f'Put the binary in {os.path.join(ROOT, "tunnel")} or on your PATH.\n'
        'It is one file, from github.com/go-gost/gost/releases.')


def tunnel_listening(mode='single'):
    sock = socket.socket()
    sock.settimeout(0.4)
    try:
        return sock.connect_ex(('127.0.0.1', TUNNEL_PORTS[mode])) == 0
    finally:
        sock.close()


def tunnel_owner_pid(port):
    """Whatever holds that port, by port rather than by name.

    The client is often somebody else's - left running by the window, or by
    the shortcut in Startup - and killing every gost on the machine to be
    rid of one would take theirs with it.
    """
    try:
        if os.name == 'nt':
            out = subprocess.run(['netstat', '-ano'], capture_output=True,
                                 text=True, timeout=10).stdout
            for line in out.splitlines():
                bits = line.split()
                if (len(bits) >= 5 and bits[0] == 'TCP'
                        and bits[1].endswith(f':{port}')
                        and bits[3] == 'LISTENING'):
                    return int(bits[4])
        else:
            out = subprocess.run(['ss', '-lntp'], capture_output=True,
                                 text=True, timeout=10).stdout
            for line in out.splitlines():
                if f':{port} ' in line and 'pid=' in line:
                    return int(line.split('pid=')[1].split(',')[0])
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def tunnel_down():
    """Stop the client, whoever started it."""
    pid = tunnel_owner_pid(TUNNEL_PORTS['single'])
    if not pid:
        return False
    try:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(pid), '/F'],
                           capture_output=True, timeout=10)
        else:
            os.kill(pid, 15)
    except (OSError, subprocess.SubprocessError):
        return False
    for _ in range(20):
        if not tunnel_listening():
            return True
        time.sleep(0.25)
    return True


def tunnel_write_config(saved, edges=None, quiet=True):
    os.makedirs(TUNNEL_STATE, exist_ok=True)
    if edges is None:
        edges = tunnel_edges(TUNNEL_STATE, saved['domain'], quiet=quiet)
    text = tunnel_config_text(saved['domain'], saved['password'], edges,
                              port=saved.get('port') or 443)
    config = os.path.join(TUNNEL_STATE, 'config.yaml')
    with open(config, 'w', encoding='utf-8') as f:
        f.write(text)
    tunnel_mirror(text, quiet)
    return config


def tunnel_up(saved, quiet=False):
    """Bring the client up if it is not already, and say nothing if it was.

    Nothing here waits on the far end. gost listens at once and dials when
    the first connection arrives, so a server that is down shows up as a
    failed request rather than as a client that will not start - the first
    is something you can act on and the second is not.
    """
    if tunnel_listening():
        return False
    exe = tunnel_client()
    config = tunnel_write_config(saved, quiet=quiet)
    out = open(os.path.join(TUNNEL_STATE, 'gost.out'), 'w', encoding='utf-8')
    kw = {'creationflags': 0x08 | 0x200} if os.name == 'nt' \
        else {'start_new_session': True}
    subprocess.Popen([exe, '-C', config], cwd=TUNNEL_STATE,
                     stdin=subprocess.DEVNULL, stdout=out,
                     stderr=subprocess.STDOUT, **kw)
    for _ in range(40):
        if tunnel_listening():
            if not quiet:
                field('client', f'started, listening on {TUNNEL_PORTS["single"]}'
                                f'-{TUNNEL_PORTS["bulk"]}')
            return True
        time.sleep(0.25)
    try:
        with open(os.path.join(TUNNEL_STATE, 'gost.out'), encoding='utf-8') as f:
            said = f.read().strip()[-400:]
    except OSError:
        said = ''
    die('the tunnel client did not come up', said or 'It printed nothing.')


def tunnel_way_in(saved, force=False, quiet=False):
    """Make sure there is a way in, and find another one if there is not.

    The cheap question is asked first and is nearly always the only one:
    does the address currently being dialled still answer? That costs about
    a third of a second, which is why it can sit in front of every connect
    without being noticed. Only when it fails does the rest of this run -
    and even then a scan is not automatic, because most of the ways this
    can fail are not fixed by another address and would be hidden by
    pretending they were.

    Returns the verdict, having already repaired the one it can repair.
    """
    domain = saved['domain']
    edges = edge_cache_load(TUNNEL_STATE, domain)
    if not force:
        if edges and edge_probe(domain, edges[0])[0] == 'ok':
            return 'edges-fine'
        verdict, why = tunnel_diagnose(domain, edges)
        if verdict not in ('edges-blocked', 'wrong-zone'):
            if verdict != 'edges-fine':
                warn(why)
            return verdict
        warn(why, 'Looking for one that is not.')
    found, tally = edge_scan(domain)
    if not found:
        warn(f'no way in to {domain} from this line',
             f'{sum(tally.values())} addresses tried, none of them answered. '
             'If this line reaches the rest of the internet, the domain is '
             'the thing being filtered rather than the address, and another '
             'address will not help.')
        return 'no-way-in'
    found = found[:EDGE_KEEP]
    edge_cache_save(TUNNEL_STATE, domain, found)
    if not quiet:
        field('way in', f'{found[0]}   {tally["ok"]} of {sum(tally.values())} '
                        'addresses answered')
    if tunnel_listening():
        # The running client is holding the old list. Nothing short of a
        # restart makes it read the new one: the API rewrites the server's
        # own chains, not the client's.
        tunnel_write_config(saved, found)
        tunnel_down()
        tunnel_up(saved, quiet=quiet)
    else:
        tunnel_write_config(saved, found)
    return 'repaired'


# The exit hop's TLS, from the user's server to the provider's proxy.
#
# The opposite call from everywhere else in this file, and only for these
# names. From this PC an exit is dialled with no SNI and its name proved by
# hand (see the top of the file): a handshake that names *.prod.surfshark.com
# or *.proxy.nordvpn.com is killed on the user's line - measured 2026-12-18,
# Nord de1154 with no SNI 2.9 MB/s down, with its name cut in 90 ms.
#
# From the server in Iran it is the other way round for Windscribe. Measured
# 2026-12-18 on 46.29.34.53, de-045 and de-047: with no SNI, 6-7 KB/s down
# and a 256 KB upload never answered - the relay "Connected" and Claude would
# not load through it; with the real .totallyacdn.com name, ~930 KB/s down
# and ~330 KB/s up. secure: true was just as fast, and it is the part worth
# having anyway: without it the server sends the account's password to
# whoever answers at that address. (Nord fails from that server either way,
# and Surfshark keeps the no-name dial it has always used there.)
SNI_FROM_SERVER = ('.totallyacdn.com',)


def exit_chain_tls(host):
    """The `tls` block of an exit-chain node, for an exit whose certificate
    serves `host`: the name sent and the certificate checked where that is
    what carries, nothing announced everywhere else."""
    host = (host or '').strip().lower().rstrip('.')
    if host.endswith(SNI_FROM_SERVER):
        return {'secure': True, 'serverName': host}
    return {'secure': False}


def tunnel_set_exit(saved, ip, user, password, name='current', host=''):
    """Point the server's exit chain at one address, live.

    One request, and it takes effect on the next connection through the
    multi-IP mode - nothing restarts at either end, and connections already
    open keep the exit they were made through. Written once here because
    three callers want it now: the country verb, the window, and the sweep
    that measures each exit from the far side of the tunnel.

    host is the name the exit's certificate serves (exit_chain_tls).

    Soft, because the sweep asks this once per config and a server that
    refuses one of them is a row in the table rather than the end of the run.
    """
    tunnel_api(saved, 'config/chains/exit-chain', method='PUT', soft=True,
               payload={
                   'name': 'exit-chain',
                   'hops': [{'name': 'exit', 'nodes': [{
                       'name': name, 'addr': f'{ip}:443',
                       'connector': {'type': 'http',
                                     'auth': {'username': user,
                                              'password': password}},
                       'dialer': {'type': 'tls', 'tls': exit_chain_tls(host)},
                   }]}],
               })
    return True


def tunnel_api(saved, path, payload=None, method='GET', soft=False):
    """The server's own configuration, over the same domain.

    Named user agent because the default is not: a CDN in front answers 403
    to `Python-urllib/3.x` before the request reaches the server, which reads
    exactly like the API refusing the password and is not.

    soft turns every one of the endings below into a RuntimeError instead of
    the end of the program. A command asking one question should stop when
    the answer is no; a sweep asking five hundred should write the no down
    and go on to the next.
    """
    def wrong(msg, detail=''):
        if soft:
            raise RuntimeError(': '.join(x for x in (msg, detail) if x))
        die(msg, detail)

    if not saved.get('apiPassword'):
        wrong('no api password for this tunnel',
              'Changing the exit goes through the server\'s own API, and that\n'
              f'needs the second password. Add "apiPassword" to {TUNNEL_SETTINGS}.')
    url = f'https://{saved["domain"]}/api/{path}'
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    token = base64.b64encode(f'relay:{saved["apiPassword"]}'.encode()).decode()
    req.add_header('Authorization', f'Basic {token}')
    req.add_header('User-Agent', 'ovpn-pin')
    if data:
        req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            body = r.read()
        return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        if e.code == 401:
            wrong('the server would not take the api password',
                  f'Check "apiPassword" in {TUNNEL_SETTINGS} against '
                  '/etc/gost/api.pw on the server.')
        wrong(f'the server answered {e.code}', f'{method} {path}')
    except urllib.error.URLError as e:
        wrong(f'{saved["domain"]} could not be reached', f'{e.reason}')


TUNNEL_LINE = (
    ('connect', 'through your server, then out at a provider exit'),
    ('cdn',     'out at your server itself - one address, quickest'),
    ('country', 'change which exit connect leaves by, live'),
    ('status',  'what is set up, what is running, where it leaves'),
    ('scan',    'find another way in when the CDN address is filtered'),
)


def tunnel_help():
    h, d, b, o = C['head'], C['dim'], C['bold'], C['off']
    listing = '\n'.join(f'    {b}ovpn proxy tunnel {v:<9}{o}{d}{w}{o}'
                         for v, w in TUNNEL_LINE)
    print(phrase(f"""
  {h}{b}ovpn proxy tunnel{o} - serve the proxy through a server of your own
  rather than straight at an exit.

{listing}

    {d}connect and cdn are the two ways out. Both go through your server;
    they differ in where they come back out - at a provider exit with its
    country, or at the server's own address, which is quicker and steadier
    and always the same place.{o}

    {b}ovpn proxy tunnel country de{o}   {d}germany, from now on{o}
    {b}ovpn proxy tunnel connect --port 8899{o}

    {d}scan is for the day the tunnel stops and nothing on the server is
    wrong. The domain is reached through a CDN, and the addresses it hands
    out get filtered; any other address of theirs that carries the zone
    will do instead. connect and cdn check this on their own and only scan
    when they have to - the verb is here for when you want to force it.{o}

    Set up once with {b}tunnel/install-server.sh{o} on the server, and put what
    it prints in {b}.state/tunnel.json{o}.
"""))
    return 0


def do_tunnel(argv):
    """The tunnel verbs. Returns the flags `connect` should run with, or
    raises SystemExit for the ones that are complete in themselves."""
    word = argv[0] if argv else 'status'
    known = [v for v, _ in TUNNEL_LINE]
    if word in ('-h', '--help', 'help'):
        raise SystemExit(tunnel_help())
    if word not in known:
        die(f'no such tunnel command: {word}',
            'They are: ' + ', '.join(known))

    saved = tunnel_settings()

    if word == 'status':
        head('Tunnel')
        field('domain', saved['domain'])
        edges = edge_cache_load(TUNNEL_STATE, saved['domain'])
        verdict, why = tunnel_diagnose(saved['domain'], edges)
        field('way in', ', '.join(edges[:3]) if edges
              else 'whatever DNS answers with')
        field('checked', why)
        field('client', 'running' if tunnel_listening() else 'not running')
        if saved.get('apiPassword') and tunnel_listening():
            chain = tunnel_api(saved, 'config/chains/exit-chain').get('data') or {}
            try:
                field('leaves by', chain['hops'][0]['nodes'][0]['addr'])
            except (KeyError, IndexError):
                pass
        for rec in read_states():
            field('serving', f'127.0.0.1:{rec["port"]}   {rec["name"]}')
        raise SystemExit(0)

    if word == 'scan':
        head('Tunnel')
        field('domain', saved['domain'])
        was_running = tunnel_listening()
        if tunnel_way_in(saved, force=True) == 'repaired':
            ok('Kept, and written into the client configuration.'
               + (' The client was restarted onto it.' if was_running else ''))
        raise SystemExit(0)

    if word == 'country':
        if len(argv) < 2:
            die('which country?', 'ovpn proxy tunnel country de')
        want = argv[1].lower()
        ip, name = pick_country(want)
        user, password = read_auth(os.path.join(ROOT, '.ovpn-auth'))
        tunnel_set_exit(saved, ip, user, password, name=want, host=name)
        head('Tunnel')
        field('country', f'{want} - {name}')
        field('exit', ip)
        ok('Set on the server. Connections from now on leave by it; ones '
           'already open keep the exit they were made through.')
        raise SystemExit(0)

    # connect and cdn: bring the client up, then let main() serve as usual
    mode = 'multi' if word == 'connect' else 'single'
    head('Tunnel')
    field('domain', saved['domain'])
    field('through', 'a provider exit' if mode == 'multi'
          else 'your server itself')
    tunnel_up(saved)
    tunnel_way_in(saved)
    # Everything after the word is still meant for connect - --port, --listen,
    # --quiet. Dropping it made `tunnel connect --port 8899` come up on 8888
    # and say so, which is the kind of wrong that looks right.
    return ['--tunnel', f'127.0.0.1:{TUNNEL_PORTS[mode]}'] + argv[1:]


def pick_country(code):
    """One address for that country, out of whatever is pinned.

    Not probed from here on purpose. The connection is made from the tunnel
    server, so a probe from this machine measures the wrong leg entirely -
    and fails on exits that are only blocked on this line.
    """
    folder = os.path.join(ROOT, 'pinned')
    hits = sorted(glob.glob(os.path.join(folder, f'{code}-*.ovpn')))
    if not hits:
        die(f'nothing pinned for {code}',
            f'Looked in {folder}. Pin some first:  ovpn pin')
    ip, name = read_config(hits[0])
    return ip, name


VERBS = {'connect': [], 'sweep': ['--sweep'], 'env': ['--env'],
         'status': ['--status'], 'stop': ['--stop'], 'help': ['--usage']}

# Its own word rather than a flag on connect, because it has commands of
# its own underneath it and a flag cannot have those.
TUNNEL_VERB = 'tunnel'

# One line each, in the order they are usually typed rather than
# alphabetically. The help page lists these, and so does the message for a
# word that was meant to be one of them.
VERB_LINE = (
    ('connect', 'serve a proxy through an exit'),
    ('status',  'what is running, and through which exit'),
    ('stop',    'end one of them, or all of them'),
    ('tunnel',  'serve through a server of your own instead of an exit'),
    ('sweep',   'ask a folder of exits what they serve, and rank them'),
    ('env',     'print the exports that send a terminal through it'),
    ('help',    'this page, or one command on its own'),
)

# `ovpn` has verbs of its own and the two sets are not the same, so one of
# them typed after `proxy` is a wrong guess rather than a config name. It
# used to be neither: `ovpn proxy switch` went looking for a config called
# "switch" and complained about the folder, which says nothing about the
# actual mistake.
OVPN_ONLY = {
    'switch':    'ovpn switch <name>  moves the tunnel. A proxy moves by\n'
                 'connecting again:  ovpn proxy connect <name>',
    'unlock':    'ovpn unlock  takes the kill switch off. A proxy sets none.',
    'dns-check': 'ovpn dns-check  is about the tunnel\'s resolver. A proxy\n'
                 'resolves nothing here - the exit does it.',
    'pin':       'ovpn pin', 'sync': 'ovpn sync', 'who': 'ovpn who',
    'check':     'ovpn check', 'service': 'ovpn service',
    'install':   'ovpn install', 'uninstall': 'ovpn uninstall',
    'where':     'ovpn where', 'version': 'ovpn version', 'menu': 'ovpn',
}


def do_help():
    h, d, b, o = C['head'], C['dim'], C['bold'], C['off']
    listing = '\n'.join(f'    {b}{v}{o}{" " * (9 - len(v))}{d}{line}{o}'
                        for v, line in VERB_LINE)
    print(phrase(f"""
  {h}{b}ovpn proxy{o} - reach the web through an exit's HTTPS proxy on 443,
  {d}instead of through an OpenVPN tunnel the line throttles.{o}

  {h}{b}The commands{o}

{listing}

    {d}Any one of them on its own:  {o}{b}ovpn proxy connect -h{o}

    {b}ovpn proxy{o}
        What is running, and through which exit. Starts nothing.

    {b}ovpn proxy connect{o} [name]
        Serve a proxy on 127.0.0.1:8888. {d}HTTP and SOCKS5 both, on the one
        port - the first byte a client sends decides which.{o}

        With no name it asks around 140 exits which will take the
        credentials and serves the quickest that will. {d}That is the way to
        use it: a good many refuse at any one time and nothing in the
        config says which.{o} Naming one works when you want a particular
        country - it asks before it listens, rather than coming up looking
        healthy and answering 502 to everything.

  {h}{b}Telegram wants SOCKS5, not HTTP{o}

    Told its proxy is HTTP, Telegram Desktop stops tunnelling altogether -
    {d}useTcp = (proxyType != Type::Http){o} in its own source - and turns
    every MTProto packet into its own POST to port 80 in the clear. No
    setting changes that. On SOCKS5 it keeps one connection instead, which
    is what the Windows system proxy was quietly doing all along.

        {d}Connection type - Custom - SOCKS5{o}
        {b}127.0.0.1{o}   the port this is on   {d}no username, no password{o}

    The exit sees none of it: a SOCKS5 request becomes the same CONNECT it
    was always sent. Names are forwarded rather than resolved here, so no
    local resolver is given the chance to answer for one.

    {b}ovpn proxy sweep{o}
        Ask a folder of exits what they serve, and rank them.
        {d}Forty at a time. Sweeping several hundred stops measuring the
        exits and starts measuring how hard you have been sweeping.{o}

    {b}ovpn proxy stop{o}
        Ends it, and says which one it ended. With more than one running it
        will not guess: {d}--port N{o} for one, {d}--all{o} for all of them.

  {h}{b}More than one at a time{o}

    Each proxy is a port and an exit, and they know nothing of each other.
    A second one is a second port:

        {b}ovpn proxy connect{o}                    {d}browser, port 8888{o}
        {b}ovpn proxy connect de-ber --port 8899 --detach{o}

    {b}--detach{o} is what makes the second one worth having: it comes back
    rather than holding the terminal, and having no terminal of its own it
    survives that one closing, and logging out. Without it the proxy lives
    exactly as long as the window you started it in.

    The exit is chosen, checked and proved before anything is detached, so
    a failure is reported here rather than disappearing into a log. What is
    left can only fail at the bind, and that is waited for too - a detached
    proxy that died quietly would leave `stop` finding nothing while
    `connect` found the port taken.

    Which is worth doing when something wants an exit that does not move
    under it - a terminal, a chat client - while the browser's keeps being
    changed. Starting, stopping or reconnecting one leaves the other alone;
    they share no routes, no DNS and no system setting, because there are
    none to share.

    For the terminal there is {b}px{o}, which does the exporting for you:

        {b}px{o}            send this shell through the proxy that is running
        {b}px 8899{o}       through the one on that port
        {b}px off{o}        stop
        {b}px status{o}     what this shell is set to, and whether it still works

    curl, git, npm, pip and wget read what it sets. The name you asked for
    is resolved at the exit, not here, so a poisoned resolver never sees it.

    {b}px{o} is a shell function, and has to be: it changes the shell you typed
    it in, and nothing run as a child can do that to its parent. {d}ovpn
    install{o} adds the line that defines it - or add it by hand:

        {b}. /path/to/ovpn-pin/linux/ovpn-shell.sh{o}

    With more than one proxy up, say which port, or name it once in the rc
    file and stop thinking about it:

        {b}export OVPN_PROXY_PORT=8899{o}

    {b}ovpn proxy env{o} is what {b}px{o} calls. It prints the exports rather than
    applying them, for the same reason - so its stdout is shell and nothing
    else, and everything for you to read goes to stderr.

  {h}{b}Flags{o}

    {b}--port{o} N          listen somewhere other than 8888 {d}(and, with stop,
                      which of several to end){o}
    {b}--detach{o}          leave it running and come back {d}(output goes to
                      .state/proxy-N.out){o}
    {b}--all{o}             with stop, end every proxy rather than naming one
    {b}--dir{o} DIR         which folder of configs to use {d}(pinned/){o}
    {b}--bind{o} ADDR       which address to leave from. {d}Needed when a tunnel
                      owns the default route, or this goes out through the
                      very thing it exists to avoid{o}
    {b}--host{o} NAME       the name the certificate must serve {d}(read from
                      the config's pin comment when you do not say){o}
    {b}--auth{o} FILE       credentials, one per line {d}(.ovpn-auth){o}
    {b}--warm{o} N          connections to the exit opened before they are
                      asked for {d}(2, at most 4, 0 turns it off). Takes two
                      round trips off every new connection: 343 ms down to
                      140 ms, one at a time. Every sweep runs at 0{o}
    {b}--quiet{o}           do not report failed connections

    {d}sweep only:{o}
    {b}--connect-only{o}    stop at the proxy, fetch nothing. {d}Fast, and says
                      only that an exit will talk to you{o}
    {b}--site{o} a.com,b.com  also ask each exit for those
    {b}--one-per{o}         one address per exit rather than all of them
    {b}--first{o} N         stop after N {d}(overrides the forty-at-a-time cap){o}
    {b}--jobs{o} N          how many at once {d}(12){o}

  {h}{b}What it does and does not carry{o}

    HTTP, HTTPS and SOCKS5, on the one port. {d}The first byte a client
    sends decides: 0x05 is SOCKS5, a letter is HTTP.{o} All three end up as
    the same CONNECT at the exit, and CONNECT carries whatever the two ends
    put in it, so anything speaking TCP travels the same way. Not UDP, not
    ICMP, and nothing that ignores the proxy setting it was given; for
    those you would still want a tunnel.

    SOCKS5 is here for one reason: a client that will not tunnel over an
    HTTP proxy. {d}Telegram is the one that matters - see above.{o} It is
    offered without authentication because it listens on the loopback, and
    a password between two programs on one machine protects nothing the
    machine does not already.

    Nothing else on the machine goes through it. That is the point rather
    than a shortcoming: it is why a second one on another port can serve a
    different exit without the first one noticing.

    It changes no routes, no DNS and no system proxy setting, so there is
    nothing to put back. Failures are logged to {d}.state/proxy.log{o}.

  {h}{b}Two things stay off the wire{o}

    The {b}address{o} is read out of the pinned config rather than looked up,
    so no resolver answers for where the exit is. The {b}name{o} is never sent
    as SNI - a handshake naming *.prod.surfshark.com in the clear is killed
    on the way out. The certificate is checked by hand instead, against the
    system CAs and against the name the config was pinned from, so the name
    is proved without being announced.
"""))
    return 0


def verb_help(verb):
    """One command on its own, with only the flags that reach it.

    The long page is the whole subject at once, which is the right shape for
    reading it through and the wrong one for `what does stop take again`.
    Both are written rather than generated, for the same reason: argparse
    prints thirty flags in one alphabet and says nothing about which of them
    the command you typed will even look at.
    """
    h, d, b, o = C['head'], C['dim'], C['bold'], C['off']

    pages = {

'connect': f"""
  {h}{b}ovpn proxy connect{o} [name] - serve a proxy on 127.0.0.1:8888 that
  reaches the web through one exit's HTTPS proxy on 443. {d}HTTP and SOCKS5
  both, on the one port - the first byte a client sends decides which.{o}

    With no name it asks around 140 exits which will take the credentials
    and serves the quickest that will. {d}That is the way to use it: a good
    many refuse at any one time and nothing in the config says which.{o}

    A name is a whole filename, enough of one to be unambiguous, or a bare
    address. {d}A bare address carries no name to check a certificate
    against, so that form needs --host.{o}

    It asks the exit before it listens, so a refusal lands here rather than
    coming up healthy and answering 502 to everything.

  {h}{b}Flags{o}

    {b}--port{o} N          listen somewhere other than 8888
    {b}--detach{o}          leave it running and come back {d}(output goes to
                      .state/proxy-N.out){o}
    {b}--host{o} NAME       the name the certificate must serve {d}(read from
                      the config's pin comment when you do not say){o}
    {b}--bind{o} ADDR       which address to leave from. {d}Needed when a tunnel
                      owns the default route, or this goes out through the
                      very thing it exists to avoid{o}
    {b}--listen{o} ADDR     which address to listen on {d}(127.0.0.1){o}
    {b}--warm{o} N          connections opened to the exit before they are
                      asked for {d}(2, at most 4, 0 off). Takes two round
                      trips off every new connection: 343 ms down to
                      140 ms, one at a time{o}
    {b}--auth{o} FILE       credentials, one per line {d}(.ovpn-auth){o}
    {b}--dir{o} DIR         which folder of configs to use {d}(pinned/){o}
    {b}--exit-port{o} N     the exit's proxy port {d}(443){o}
    {b}--timeout{o} N       seconds to wait on an exit {d}(20){o}
    {b}--jobs{o} N          how many to ask at once when no name is given {d}(12){o}
    {b}--quiet{o}           do not report failed connections

  {h}{b}A second one{o}

    {b}ovpn proxy connect{o}                              {d}browser, port 8888{o}
    {b}ovpn proxy connect de-ber --port 8899 --detach{o}

    Each proxy is a port and an exit, and they know nothing of each other -
    starting, stopping or reconnecting one leaves the other serving. {d}Worth
    doing when something wants an exit that does not move under it - a
    terminal, a chat client - while the browser's keeps being changed.{o}

    {b}--detach{o} is what makes the second one worth having: it comes back
    rather than holding the terminal, and having no terminal of its own it
    survives that one closing, and logging out. {d}The exit is proved before
    anything is detached, so a failure is reported here rather than
    disappearing into a log.{o}
""",

'sweep': f"""
  {h}{b}ovpn proxy sweep{o} - ask every config in a folder what its exit serves,
  and rank them by how quickly they answered. {d}Forty at a time. Sweeping
  several hundred stops measuring the exits and starts measuring how hard
  you have been sweeping.{o}

    It acts on a whole folder, so it takes no name. {d}Narrow it with
    --one-per or --first, or point --dir somewhere else.{o}

    What served is copied into proxy-ok/, named so that sorting the folder
    by name puts the quickest first. The numbers go to
    {d}.state/proxy-exits.tsv{o}.

  {h}{b}Flags{o}

    {b}--connect-only{o}    stop at the proxy, fetch nothing. {d}Fast, and says
                      only that an exit will talk to you{o}
    {b}--site{o} a.com,b.com  also ask each exit for those. {d}An exit has to
                      serve all of them to be kept{o}
    {b}--through{o} ROUTE   which way to reach each exit {d}(provider){o}
                      {d}provider{o}     dialled from this line, as it always was
                      {d}server+exit{o}  through your server, then out at the exit
                      {d}server{o}       your server itself - one row, not a sweep

    {d}The route is the measurement, not a detail of it. Since traffic
    started leaving through the server, a time taken from this line is a
    time for a leg nothing uses any more - and the two disagree: the same
    exit refused six uploads straight from here in the minute it carried
    them at 1.2-1.8 MB/s through the server. server+exit goes one at a
    time, because the server holds one exit chain.{o}

    {b}--one-per{o}         one address per exit rather than all of them
    {b}--first{o} N         stop after N {d}(overrides the forty-at-a-time cap){o}
    {b}--jobs{o} N          how many at once {d}(12){o}
    {b}--timeout{o} N       seconds to wait on an exit {d}(20){o}
    {b}--out{o} DIR         where what served gets copied {d}(proxy-ok/){o}
    {b}--dir{o} DIR         which folder to sweep {d}(pinned/){o}
    {b}--auth{o} FILE       credentials, one per line {d}(.ovpn-auth){o}
    {b}--bind{o} ADDR       which address to leave from
    {b}--quiet{o}           do not report failed connections

    {d}A sweep always runs at --warm 0. Warming is there to make one proxy
    quick to use, and a sweep is measuring exits rather than using them.{o}
""",

'status': f"""
  {h}{b}ovpn proxy status{o} - what is running, and through which exit. Starts
  nothing, and is what a bare {b}ovpn proxy{o} does.

    One block per proxy: the address to point something at, the exit's
    address and name, the pid, and when it came up.

    It also names any copy of itself that is running which no record
    accounts for - {d}started by an older copy, or by a shell since closed.{o}
    A forgotten one holds its port either way, so it is worth saying rather
    than leaving {b}connect{o} to discover it.

    Takes no flags.
""",

'stop': f"""
  {h}{b}ovpn proxy stop{o} - end a running proxy, and say which one it ended.

    With more than one up it will not guess.

  {h}{b}Flags{o}

    {b}--port{o} N          end the one on that port
    {b}--all{o}             end every one of them {d}(including any copy no
                      record accounts for){o}

    {d}There is nothing to put back: a proxy changes no routes, no DNS and
    no system proxy setting while it runs.{o}
""",

'env': f"""
  {h}{b}ovpn proxy env{o} - print the exports that send a terminal through a
  running proxy. {d}Meant to be eval-ed, not read.{o}

    This is what {b}px{o} calls. It prints them rather than applying them
    because nothing run as a child can change the shell that started it -
    which is also why {b}px{o} is a shell function and not a command.

  {h}{b}Flags{o}

    {b}--port{o} N          which proxy, when more than one is up
    {b}--off{o}             print the unsets instead
    {b}--show{o}            say what this shell is set to now
    {b}--powershell{o}      print $env: lines {d}(the default on Windows){o}
    {b}--sh{o}              print export lines {d}(needed for Git Bash on
                      Windows, where the default guesses PowerShell){o}

    Everything meant for you to read goes to stderr, so stdout is shell and
    nothing else. {d}A stray line of prose in among the exports would be run
    as a command.{o}
""",

'help': f"""
  {h}{b}ovpn proxy help{o} [command] - the written page, rather than the flags in
  one alphabet.

    {b}ovpn proxy help{o}            all of it
    {b}ovpn proxy help connect{o}    one command on its own
    {b}ovpn proxy connect -h{o}      the same thing

    {d}The commands are: {o}{', '.join(v for v, _ in VERB_LINE)}
""",
    }

    print(phrase(pages[verb]))
    return 0


def read_verb(argv):
    # Ahead of argparse, so that the written page is what people see rather
    # than a wall of generated flags.
    listing = ', '.join(v for v, _ in VERB_LINE)

    if argv and argv[0] in ('-h', '--help', 'help'):
        asked = argv[1] if len(argv) > 1 else ''
        if asked in VERBS:
            raise SystemExit(verb_help(asked))
        if asked:
            die(f'no help for  ovpn proxy {asked}',
                f'The commands are: {listing}')
        raise SystemExit(do_help())

    if argv and argv[0] == TUNNEL_VERB:
        return do_tunnel(argv[1:])

    if argv and argv[0] in VERBS:
        # `ovpn proxy connect -h` is the command asking about itself, which is
        # a different question from `ovpn proxy -h` - and used to be answered
        # by argparse, which knows neither. Caught anywhere after the verb,
        # because -h is what you reach for at the point you get stuck, and
        # that is rarely the next word.
        if any(a in ('-h', '--help') for a in argv[1:]):
            raise SystemExit(verb_help(argv[0]))
        return VERBS[argv[0]] + argv[1:]

    word = argv[0] if argv else ''

    # `ovpn` and `ovpn proxy` have different verbs, and one of the first
    # typed after the second is a wrong guess rather than a config name.
    # Left to fall through, `ovpn proxy switch` went looking for a config
    # called "switch" and complained about the folder - which is true, and
    # says nothing about the mistake.
    if word in OVPN_ONLY:
        die(f'ovpn proxy has no {word!r}',
            f'{OVPN_ONLY[word]}\nThe commands here are: {listing}')

    # A bare word that is nearly a verb is a typo worth catching, not a config
    # name to go hunting for.
    if word.isalpha() and len(word) > 3:
        near = (difflib.get_close_matches(word, VERBS, n=1, cutoff=0.6)
                or [v for v in VERBS if v.startswith(word[:3])])
        if near and word not in near:
            die(f'no such thing as  ovpn proxy {word}',
                f'Did you mean  ovpn proxy {near[0]} ?\n'
                f'The commands are: {listing}')
    return argv


def main():
    p = argparse.ArgumentParser(
        prog='ovpn-proxy.py', add_help=True,
        description='Serve a local proxy that reaches the web through a '
                    'pinned Surfshark exit, over HTTPS rather than OpenVPN.')
    p.add_argument('target', nargs='?', help='a pinned .ovpn file, enough of '
                                             'its name to be unambiguous, or a '
                                             'bare address. Not used by --sweep')
    p.add_argument('--sweep', action='store_true',
                   help='ask every config in the folder what its exit serves, '
                        'all at once, and rank them by how quickly it answered')
    p.add_argument('--out', default=os.path.join(ROOT, 'proxy-ok'),
                   help='where --sweep copies what served (proxy-ok/)')
    p.add_argument('--site', action='append', default=[],
                   help='also ask each exit for this host. Repeatable, or comma '
                        'separated. An exit has to serve all of them to be kept')
    p.add_argument('--through', default='provider', choices=SWEEP_ROUTES,
                   metavar='ROUTE',
                   help='which way --sweep reaches each exit: provider dials '
                        'it from here, server+exit goes through your own '
                        'server first and out at the exit, server measures '
                        'the server itself. provider is the default and is '
                        'what this always did')
    p.add_argument('--jobs', type=int, default=12,
                   help='how many exits to ask at once during --sweep (12)')
    p.add_argument('--first', type=int, help='stop --sweep after this many')
    p.add_argument('--connect-only', action='store_true',
                   help='--sweep only far enough to see whether the exit runs '
                        'a proxy at all. Fetches nothing')
    p.add_argument('--one-per', action='store_true',
                   help='--sweep one address per exit rather than all of them')
    p.add_argument('--timeout', type=int, default=20,
                   help='seconds to wait on an exit during --sweep (20)')
    # No default here on purpose: `stop` has to be able to tell "port 8888"
    # from "you did not say a port", and it cannot if the parser has already
    # filled one in. The 8888 goes on further down, where it means listening.
    p.add_argument('--port', type=int, help='listen port (8888). With stop, '
                                            'which of several to end')
    p.add_argument('--host', help='name the certificate must serve. Read from '
                                  'the config when not given')
    p.add_argument('--exit-port', type=int, default=443,
                   help="the exit's proxy port (443)")
    p.add_argument('--tunnel', metavar='HOST:PORT',
                   help='carry the traffic through a proxy already running on this\n'
                        'machine - the local end of a tunnel to your own server -\n'
                        'instead of dialling an exit. No certificate check and no\n'
                        'credentials: that hop does not leave the machine.')
    p.add_argument('--via', metavar='HOST:PORT',
                   help='reach the exit through an HTTP proxy of your own - '
                        'v2rayN, Clash, Nekoray - for a line that blocks the '
                        "exits' addresses. TLS to the exit stays end to end")
    p.add_argument('--auth', default=os.path.join(ROOT, '.ovpn-auth'),
                   help='file holding username and password, one per line')
    # OVPN_OUT_DIR is how the rest of the repo is told which folder to act on
    # - ovpn-connect.sh and resolve-ovpn-remote.sh both read it, falling back
    # to pinned/. This script did not, which made it the odd one out anywhere
    # the dispatcher was not there to translate: on Windows there is no
    # dispatcher, so setting it had no effect at all.
    #
    # What it still will not do is look at the folder you are standing in.
    # That convenience lives in the `ovpn` wrapper on purpose - a script that
    # quietly acts on wherever you happen to be is a bad script, and this one
    # is also what the wrapper calls.
    p.add_argument('--dir',
                   default=os.environ.get('OVPN_OUT_DIR')
                   or os.path.join(ROOT, 'pinned'),
                   help='where to look for configs by name. Defaults to '
                        '$OVPN_OUT_DIR, or pinned/')
    p.add_argument('--bind', help='source address for the connection out. Only '
                                  'needed when a tunnel owns the default route '
                                  'and this would otherwise go through it')
    p.add_argument('--listen', default='127.0.0.1',
                   help='address to listen on (127.0.0.1)')
    p.add_argument('--split', help='split-tunnelling rules, as the window '
                   'writes them (JSON). Read again whenever the file changes.')
    p.add_argument('--warm', type=int, default=WARM_DEFAULT,
                   help=f'connections to the exit opened before they are '
                        f'asked for ({WARM_DEFAULT}, at most {WARM_MAX}). '
                        f'0 turns it off, which is what every sweep uses')
    p.add_argument('--quiet', action='store_true', help='do not report failed connections')
    p.add_argument('--status', action='store_true',
                   help='say whether a proxy is running, and through what')
    p.add_argument('--stop', action='store_true', help='stop the running proxy')
    p.add_argument('--all', action='store_true',
                   help='with stop, end every proxy rather than naming one')
    p.add_argument('--detach', action='store_true',
                   help='leave it running in a process of its own and come '
                        'back, rather than holding this terminal')
    p.add_argument('--env', action='store_true',
                   help='print the exports that send a terminal through a '
                        'running proxy. Meant to be eval-ed, not read')
    p.add_argument('--off', action='store_true',
                   help='with env, print the unsets instead')
    p.add_argument('--show', action='store_true',
                   help='with env, say what this shell is set to now')
    p.add_argument('--powershell', action='store_true',
                   help='with env, print $env: lines (the default on Windows)')
    p.add_argument('--sh', action='store_true',
                   help='with env, print export lines. Needed for Git Bash '
                        'on Windows, where the default guesses PowerShell')
    p.add_argument('--usage', action='store_true',
                   help='the commands and flags, in full')
    args = p.parse_args(read_verb(sys.argv[1:]))

    if args.usage:
        raise SystemExit(do_help())
    if args.status:
        raise SystemExit(do_status())
    if args.stop:
        raise SystemExit(do_stop(args.port, args.all))
    if args.env:
        # Everything a person reads moves to stderr for the rest of this run,
        # so that stdout is the shell's alone.
        talk_on(sys.stderr)
        raise SystemExit(do_env(args.port, args.off, args.show,
                                True if args.powershell else
                                False if args.sh else None))

    # Everything past here is about listening, so the default belongs here
    # rather than in the parser, where it would have blunted `stop --port`.
    if args.port is None:
        args.port = 8888

    # Both forms take --site the same way the other scripts do: a comma or a
    # space separated list, or the flag more than once.
    sites = [h for chunk in args.site for h in re.split(r'[,\s]+', chunk) if h]

    if args.sweep:
        if args.target:
            die(f'sweep acts on a whole folder, so {args.target!r} means '
                f'nothing to it',
                'Narrow it with --one-per or --first, or point --dir elsewhere.')
        if sites and args.connect_only:
            die('--connect-only fetches nothing, so it cannot ask an exit '
                'for a site',
                'Drop one of the two: --connect-only for speed, --site for the\n'
                'question of whether that exit is served the page.')
        do_sweep(args.dir, args.out, sites, args.timeout, args.jobs,
                 args.first, args.one_per, os.path.join(ROOT, '.state'),
                 args.auth, args.connect_only, args.bind, args.through)
        return

    # Said before the work rather than after the port clash, because the fix
    # is usually "you already have one" and not "pick another port".
    running = read_state(args.port)
    if running:
        die(f'a proxy is already up on port {args.port}',
            f'{running["name"]} since {running["since"]}, pid '
            f'{running["pid"]}.\n'
            f'    ovpn proxy stop --port {args.port}   ends it\n'
            f'    ovpn proxy connect --port 8899  puts this one beside it')

    SPLIT.path = args.split

    if args.via:
        global VIA
        vhost, _, vport = args.via.rpartition(':')
        if not vport.isdigit():
            die(f'{args.via!r} is not a host and port',
                'It looks like  --via 127.0.0.1:10809  - the HTTP port of '
                'your own proxy.')
        VIA = (vhost or '127.0.0.1', int(vport))

    # A tunnel is already up and already abroad; there is no exit to choose,
    # no certificate to pin and no account to authenticate. Everything the
    # rest of main() does is about reaching one, so none of it applies.
    if args.tunnel:
        where, _, tport = args.tunnel.rpartition(':')
        if not tport.isdigit():
            die(f'{args.tunnel!r} is not a host and port',
                'It looks like  --tunnel 127.0.0.1:9090  - the address the '
                'local\nend of your tunnel listens on.')
        exit_ = LocalExit(where or '127.0.0.1', int(tport))
        head('Exit')
        field('through', f'tunnel at {exit_.ip}:{exit_.port}')
        try:
            exit_.connect().close()
        except OSError as e:
            die(f'nothing is listening at {exit_.ip}:{exit_.port}', f'{e}\n'
                'Start the tunnel client first - without it this proxy would '
                'come\nup healthy and answer 502 to everything.')
        if args.detach:
            raise SystemExit(do_detach(args, exit_))
        serve(args.listen, args.port, exit_, args.quiet)
        return

    user, password = read_auth(args.auth)

    if not args.target:
        ip, name, chosen = pick_live(args.dir, (user, password), args.jobs,
                                     args.timeout, args.bind)
        field('config', chosen)
    elif IS_IPV4.match(args.target):
        ip, name = args.target, None
    else:
        path = args.target if os.path.isfile(args.target) else find_config(args.target, args.dir)
        ip, name = read_config(path)
        head('Exit')
        field('config', os.path.basename(path))

    host = args.host or name
    if not host:
        die('no name to check the certificate against',
            'A pinned config carries one in its pin comment; a bare address\n'
            'does not. Pass --host uk-man.prod.surfshark.com or similar.')

    exit_ = Exit(ip, args.exit_port, host, user, password, args.bind,
                 warm=args.warm)
    if user == BEARER_USER:
        exit_.follow = args.auth

    # Ask once before listening. Without this the proxy comes up looking
    # healthy and answers 502 to everything, which sends you hunting through
    # browser settings for a fault that is at the other end.
    if args.target:
        try:
            can_connect(exit_, args.timeout)
        except (OSError, ssl.SSLError) as e:
            die(f'{host} will not take the credentials just now', f'{e}\n'
                'A good many exits refuse at any one time. Either try one of\n'
                'its other addresses, or let it choose:  ovpn proxy connect')

    # Below this line the exit is known good, which is the point to hand it
    # to a process that will outlive this one.
    if args.detach:
        raise SystemExit(do_detach(args, exit_))

    serve(args.listen, args.port, exit_, args.quiet)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\n  stopped')
