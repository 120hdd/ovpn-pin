"""Export a handful of servers as a sing-box config for a phone.

The window's "Export for phones": the person ticks up to twelve servers,
names the file, and gets one .json that sing-box, Hiddify, NekoBox and the
other sing-box clients import as a whole profile - the same shape
core/ovpn-mobile.py writes from the command line (its build(), without the
tunnel), so a file made either way behaves the same on the phone.

Twelve, not more, on purpose. The file's urltest group asks every server in
it whether it answers, on a timer, with the account's password - and a
provider counts each of those as a login. Surfshark locks an account that
opens too many in an hour, and a phone left running a forty-server file is
exactly how that happens. The window enforces the limit; so does this.

Each server keeps its own provider's credential: a Windscribe exit opened
with the Surfshark password comes up and refuses everything, which on a
phone is a node that never connects and no client that says why.

The file holds those credentials in the clear - that is what a client needs
to use it. Whoever gets the file can use the account, which the window says
before it writes one.
"""

import json
import os
import re

MAX_SERVERS = 12

# What a phone shows as the profile's name and the file is called. Letters,
# digits, spaces, dots, dashes and underscores - and nothing that Windows or
# Android refuses in a file name.
NAME_OK = re.compile(r'^[\w .\-]{1,60}$', re.UNICODE)
RESERVED = {'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(1, 10)),
            *(f'lpt{i}' for i in range(1, 10))}


class Invalid(ValueError):
    """Said to the person as it is."""


def clean_name(name):
    """The file name without its extension, or Invalid."""
    name = str(name or '').strip()
    if name.lower().endswith('.json'):
        name = name[:-5].rstrip()
    if not name:
        raise Invalid('Give the file a name.')
    if not NAME_OK.match(name) or name.startswith('.') or name.endswith('.'):
        raise Invalid('Use letters, digits, spaces, dots, dashes and '
                      'underscores only, up to 60 characters.')
    if name.lower() in RESERVED:
        raise Invalid('Windows keeps that name for itself. Choose another.')
    return name


def tag_for(name, ip):
    """de-fra.prod.surfshark.com + 138.199.19.157 -> de-fra-138.199.19.157,
    as core/ovpn-mobile.py tags them: the address is in it because two
    addresses for one exit are two different verdicts."""
    return name.split('.')[0] + '-' + ip


def build(exits, interval='30m'):
    """The config. `exits` is a list of dicts with ip, name (the exit's host
    name, which its certificate is checked against) and user/password: the
    phone dials each exit itself.

    The same file core/ovpn-mobile.py's build() writes without a tunnel: an
    http-over-TLS outbound per exit with the name verified and never sent
    (disable_sni), a urltest group over them, DoH to an address detoured
    through the group, a tun inbound, and UDP refused so QUIC falls back to
    TCP at once instead of timing out. See that file for why each is there.
    """
    if not exits:
        raise Invalid('Choose at least one server.')
    if len(exits) > MAX_SERVERS:
        raise Invalid(f'At most {MAX_SERVERS} servers in one file.')
    outs, tags = [], []
    for e in exits:
        tag = tag_for(e['name'], e['ip'])
        if tag in tags:
            continue
        tags.append(tag)
        outs.append({
            'type': 'http',
            'tag': tag,
            'server': e['ip'],
            'server_port': int(e.get('port') or 443),
            'username': e['user'],
            'password': e['password'],
            'tls': {'enabled': True, 'server_name': e['name'],
                    'disable_sni': True},
        })
    return _profile(outs, tags, interval)


def build_slots(slots, interval='30m'):
    """The config through the person's own relay server. `slots` is a list
    of dicts with tag, server, port, method and password: each one a
    Shadowsocks port on the server that leaves by one exit (see
    tunnel.Tunnel.set_slot).

    One plain Shadowsocks node per exit and nothing else. Not the exit with
    a `detour` to a relay node beside it, which is what this was: a client
    that imports a profile as a list of nodes - most of them - drops the
    detour, so each exit was dialled straight from the phone with its upload
    throttled as before, and the relay sat in the list as a node of its own
    that leaves in Iran. No provider login is in this file either: the
    server holds those.
    """
    if not slots:
        raise Invalid('Choose at least one server.')
    if len(slots) > MAX_SERVERS:
        raise Invalid(f'At most {MAX_SERVERS} servers in one file.')
    outs, tags = [], []
    for sl in slots:
        if sl['tag'] in tags:
            continue
        tags.append(sl['tag'])
        outs.append({
            'type': 'shadowsocks',
            'tag': sl['tag'],
            'server': sl['server'],
            'server_port': int(sl['port']),
            'method': sl['method'],
            'password': sl['password'],
        })
    return _profile(outs, tags, interval)


def _profile(outs, tags, interval):
    outs = list(outs) + [{
        'type': 'urltest',
        'tag': 'exit',
        'outbounds': tags,
        # An address, not a name: the DNS server is detoured through this
        # group, so a test that needed a name resolved could never start.
        'url': 'https://1.1.1.1/cdn-cgi/trace',
        'interval': interval,
        'tolerance': 100,
    }]
    return {
        'log': {'level': 'warn'},
        'dns': {
            'servers': [{'type': 'https', 'tag': 'doh', 'server': '1.1.1.1',
                         'detour': 'exit'}],
            'strategy': 'ipv4_only',
        },
        'inbounds': [{
            'type': 'tun', 'tag': 'tun-in', 'address': ['172.19.0.1/30'],
            'mtu': 9000, 'auto_route': True,
        }],
        'outbounds': outs,
        'route': {
            'final': 'exit',
            'auto_detect_interface': True,
            'rules': [
                {'action': 'sniff'},
                {'protocol': 'dns', 'action': 'hijack-dns'},
                {'network': 'udp', 'action': 'reject'},
            ],
        },
    }


def write(path, config):
    """Written whole or not at all: a phone handed half a file says only
    that it is not JSON."""
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(config, f, indent=2, ensure_ascii=False)
        f.write('\n')
    os.replace(tmp, path)
