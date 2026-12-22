"""Pinning in seconds: a provider's names looked up here, all at once.

NordVPN's list carries each server's address, so its configs arrive pinned.
Surfshark's and Windscribe's carry only names, and until this file every one
of those names went through Resolve-OvpnRemote.ps1 - a PowerShell run, one
config at a time, the better part of a minute for a folder. The lookup itself
is not what costs: measured 2026-12-22, all 142 Surfshark names over
Cloudflare's DoH, 24 at once, in 2.1 s.

So this does the lookup and writes the pinned copies itself, in the shape the
script writes them - `<source stem>_<ip>.ovpn` in the pinned folder, a header
naming the host and the address, the remote line swapped for the address -
so nothing downstream can tell the two apart. The script stays: it is still
the way to pin a folder of somebody's own downloads, and the way round when
these lookups cannot get out.

More addresses than one answer gives
------------------------------------
A Surfshark name answers two addresses, but which two depends on who asks:
Cloudflare, Google, and Google asked on behalf of a network in Iran, Germany,
the US or Japan each gave a different pair (de-fra: 12 distinct across six
asks, nl-ams 10, tr-ist 6). Asking more of them is how "more per server" is
had, without touching a single exit: these are questions to two resolvers,
not logins, so the account's limit on logins at once never comes into it.

A Windscribe name is one machine with one address, the same from everywhere
asked, so for it the number is 1 and the extra asks are not made.

Every answer is DoH over TLS, so a forged LAN address is the only lie the
line can tell, and it is dropped (is_global). A wrong public address costs
nothing either: connecting checks the exit's certificate against the name.
"""

import concurrent.futures
import ipaddress
import json
import os
import re
import time
import urllib.parse
import urllib.request

import upstream

CLOUDFLARE = 'https://cloudflare-dns.com/dns-query'
GOOGLE = 'https://dns.google/resolve'

# Asked in this order, each only for the names still short of the number
# wanted. The subnets are only "a network in that country", for Google's
# EDNS client-subnet; nothing is sent from them.
SOURCES = (
    ('cloudflare', CLOUDFLARE, None),
    ('google', GOOGLE, None),
    ('google/ir', GOOGLE, '5.160.0.0/16'),
    ('google/de', GOOGLE, '46.4.0.0/16'),
    ('google/us', GOOGLE, '8.8.8.0/24'),
    ('google/jp', GOOGLE, '126.0.0.0/16'),
    ('google/sg', GOOGLE, '101.100.0.0/16'),
    ('google/br', GOOGLE, '177.0.0.0/16'),
)

# Addresses per server, for the names that have more than one.
PER_HOST = 2
PER_HOST_MAX = 10

# How many at once, per resolver. Cloudflare took 142 at 48 wide in 2 s;
# Google throttles a burst - at 48 wide a third came back empty, and even 24
# took 13 s once - so it is asked more gently.
WIDTH = {'cloudflare': 32}
WIDTH_DEFAULT = 12
TIMEOUT = 8
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'

REMOTE = re.compile(r'^([ \t]*remote[ \t]+)(\S+)(.*)$', re.MULTILINE)
IS_IPV4 = re.compile(r'^\d{1,3}(?:\.\d{1,3}){3}$')
# A timed copy ("02.0s-de-fra...") is the same file with a measured time on
# the front - see windscribe.STEM_HEAD.
TIMED = re.compile(r'^\d+\.\d+s-')


class NoAnswer(RuntimeError):
    """Not one name could be looked up - the resolvers are out of reach."""


def clean_per_host(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return PER_HOST
    return max(1, min(PER_HOST_MAX, n))


def _url(base, name, subnet):
    query = {'name': name, 'type': 'A'}
    if subnet:
        query['edns_client_subnet'] = subnet
    return f'{base}?{urllib.parse.urlencode(query)}'


def lookup(name, source, timeout=TIMEOUT, routes=None):
    """Public A records for one name from one source. [] when the source
    answered and there are none - the name is gone (NXDOMAIN) or has no
    address - and None when it did not answer at all, which a busy Google
    does. Tried by every way out Settings allows, best first."""
    _label, base, subnet = source
    request = urllib.request.Request(
        _url(base, name, subnet),
        headers={'Accept': 'application/dns-json', 'User-Agent': UA})
    body = None
    for _way, opener in (routes or upstream.openers()):
        try:
            with opener(request, timeout=timeout) as response:
                body = json.loads(response.read().decode('utf-8', 'replace'))
            break
        except (OSError, ValueError):
            continue
    if not isinstance(body, dict) or body.get('Status') not in (0, 3):
        return None
    out = []
    for answer in body.get('Answer') or []:
        if answer.get('type') != 1:
            continue
        try:
            address = ipaddress.ip_address(str(answer.get('data')))
        except ValueError:
            continue
        if address.version == 4 and address.is_global:
            out.append(str(address))
    return out


def resolve(names, per_host=PER_HOST, timeout=TIMEOUT, sources=SOURCES,
            ask=lookup):
    """{name: [addresses]} with up to per_host each, and which sources gave
    them: {name: {address: label}}.

    One source at a time, all its names at once; a later source is asked
    only for the names still short. A name a source says has no address is
    not asked of the others: 20 of Windscribe's 389 names are gone, and
    asking each of eight sources about them took half a minute. A name no
    source answers maps to [].
    """
    names = sorted(set(names))
    found = {n: [] for n in names}
    by = {n: {} for n in names}
    gone = set()
    routes = upstream.openers()
    for source in sources:
        short = [n for n in names
                 if len(found[n]) < per_host and n not in gone]
        if not short:
            break
        width = WIDTH.get(source[0], WIDTH_DEFAULT)
        with concurrent.futures.ThreadPoolExecutor(max_workers=width) as pool:
            answers = list(pool.map(
                lambda n: ask(n, source, timeout, routes), short))
            for name, ips in zip(short, answers):
                if ips == [] and not found[name]:
                    gone.add(name)
                for ip in ips or ():
                    if ip not in found[name] and len(found[name]) < per_host:
                        found[name].append(ip)
                        by[name][ip] = source[0]
    return found, by


def _host_of(text):
    m = REMOTE.search(text)
    return m.group(2) if m else None


def pinned_text(text, host, ip, label, when=None):
    """The source config pinned to one address, headed the way
    Resolve-OvpnRemote heads it, so read_config finds the name."""
    when = when or time.strftime('%Y-%m-%d %H:%M')
    body = REMOTE.sub(lambda m: f'{m.group(1)}{ip}{m.group(3)}', text, count=1)
    return (f'# pinned by Relay on {when} - {label} over DoH\n'
            f'#   {host} -> {ip}\n' + body)


def pin_folder(source, out, per_host=PER_HOST, keep=None, **kw):
    """Pin every config in `source` into `out`: up to per_host addresses per
    name, one file each. Additive - a file already in `out` for that name
    and address, timed or not, is left as it is.

    keep, when given, says which source filenames are this provider's.
    """
    try:
        files = sorted(f for f in os.listdir(source) if f.endswith('.ovpn'))
    except OSError as e:
        raise NoAnswer(f'Could not read {source}: {e}')
    if keep:
        files = [f for f in files if keep(f)]

    configs = {}
    for name in files:
        try:
            with open(os.path.join(source, name), encoding='utf-8',
                      errors='replace') as f:
                text = f.read()
        except OSError:
            continue
        host = _host_of(text)
        if host and not IS_IPV4.match(host):
            configs[name] = (host, text)
    if not configs:
        return {'read': 0, 'written': 0, 'kept': 0, 'unresolved': [],
                'out': out}

    found, by = resolve({h for h, _t in configs.values()}, per_host, **kw)
    if not any(found.values()):
        raise NoAnswer('Neither Cloudflare nor Google could be asked over '
                       'DoH from here, so nothing was looked up.')

    os.makedirs(out, exist_ok=True)
    try:
        there = {TIMED.sub('', f) for f in os.listdir(out)}
    except OSError:
        there = set()
    written = kept = failed = 0
    unresolved = []
    when = time.strftime('%Y-%m-%d %H:%M')
    for name, (host, text) in configs.items():
        ips = found.get(host) or []
        if not ips:
            unresolved.append(host)
            continue
        stem = name[:-len('.ovpn')]
        for ip in ips:
            target = f'{stem}_{ip}.ovpn'
            if target in there:
                kept += 1
                continue
            try:
                with open(os.path.join(out, target), 'w', encoding='utf-8',
                          newline='\n') as f:
                    f.write(pinned_text(text, host, ip, by[host][ip], when))
                written += 1
            except OSError:
                failed += 1
    return {'read': len(configs), 'written': written, 'kept': kept,
            'failed': failed, 'unresolved': sorted(set(unresolved)),
            'out': out}
