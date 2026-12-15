"""The whole machine through the connection, not just the programs that ask.

The proxy setting is a request. Browsers honour it, and so does most of what
Windows ships, but a game, a command-line tool or a messenger with network
code of its own goes straight past it. This is the other way to route
Windows: a virtual network adapter that every program's traffic falls into
whether it knows about proxies or not, handed to the same worker on the same
port. Everything from the worker on is unchanged - the exit, the meter, the
host list.

Relay does not drive an adapter itself. It runs sing-box, which creates one
with wintun (carried inside sing-box.exe, there is no driver to install),
points the routes at it, keeps Windows from asking the other adapters' DNS
servers, and turns each TCP connection it catches into a SOCKS5 request to
127.0.0.1:<port>.

Three things the worker cannot carry, and what happens to them instead:

  UDP   The provider's proxy is HTTP CONNECT, which is TCP and nothing else.
        UDP is refused on the spot rather than dropped, so a browser gives up
        on QUIC at once and falls back to TCP instead of waiting it out. Calls
        and games that need UDP do not work while this is on.
  DNS   Answered by sing-box, which asks 1.1.1.1 over HTTPS through the exit.
        The forged answers on this line never get a say.
  IPv6  Given no address, so it is unreachable rather than leaking around
        the adapter, and answers come back IPv4 only so nothing tries it.

What must not fall into the adapter is what carries it: the worker's own
connection to the exit, left out by address, and gost's to the server when
the way out is a tunnel of your own, left out by process. This app is left
out too, so a reachability test still measures this line and not the exit's.
Running from source that means every python.exe, which is the price of the
worker being an ordinary interpreter there.

Split tunnelling (split.py) is decided here too when the adapter is up:
sing-box sees each connection's program, address and - by sniffing its
first packet - its name, which is more than the worker is ever told. What
goes around the exit leaves by the direct outbound, UDP included, and a
listed name is looked up from this line's own resolver rather than through
the exit, so it is answered as seen from here.

Creating an adapter takes administrator rights, so sing-box is started by a
small elevated PowerShell script: one UAC prompt per connect, none if Relay
is already elevated. An unelevated window cannot stop an elevated process,
so it asks - the same way the sweep is asked. It drops a stop file, and the
script ends sing-box and says so in a done file. The script also watches the
worker. With the kill switch off, if that goes it takes the adapter down with
it, rather than leave every program on the machine pointed at a port nobody
answers. With it on (the default) leaving them pointed there is the point:
the adapter stays and traffic fails until the window reconnects or is told
to disconnect - see WRAPPER.

All of that is about a connection that was up. The lock - "internet only
through Relay", off unless turned on - is about the rest of the time: from
Windows starting until the first connect, after Disconnect, after quitting.
It is the kill switch's firewall hold kept in place for as long as the lock
is on, so being held is how the machine rests and a connection is the one
thing that gets through. See KILL_PS for how, and for what it cannot hold.
"""

import ctypes
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
import time

import hold
import paths
from sweep import CREATE_NO_WINDOW, _ps_array, _ps_string, discard, elevated

# The adapter's name in Network Connections, and what the script waits for.
ADAPTER = 'RelayTun'
# Not one of the private ranges below: those are routed around the adapter,
# and the adapter's own subnet must not be one of the things routed around.
# sing-box answers DNS on the next address, 198.18.0.2.
ADDRESS = '198.18.0.1/30'
DOH = '1.1.1.1'

# Never into the adapter. The LAN, link-local, multicast and broadcast stay
# where they are - a printer or a router's page reached through an exit in
# another country is not reached at all.
LOCAL_NETS = ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16',
              '169.254.0.0/16', '224.0.0.0/4', '255.255.255.255/32')

# How long the adapter gets to appear once sing-box is running. The UAC
# prompt is not counted: that waits for a person, for as long as it takes.
STARTUP_SECONDS = 25
STOP_SECONDS = 8

KINDS = ('proxy', 'tun')


def available():
    return paths.singbox_exe() is not None


def is_admin():
    if os.name != 'nt':
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _path_rx(path):
    """A process path as sing-box matches it, ignoring case.

    sing-box reports a Win32 path, and Windows does not care whether it is
    C:\\ or c:\\ - so neither may the rule. Go's regexp takes an escaped
    punctuation character as itself, which is all re.escape produces.
    """
    return '(?i)^' + re.escape(os.path.normpath(path)) + '$'


def line_dns():
    """This line's own resolver: the first IPv4 DNS server Windows has, or
    None. Asked before the adapter is up - once it is, the adapter's own
    address is among them, which is the one answer that is no use here.
    """
    if os.name != 'nt':
        return None
    try:
        from ctypes import wintypes

        class IP_ADDR_STRING(ctypes.Structure):
            pass
        IP_ADDR_STRING._fields_ = [
            ('Next', ctypes.POINTER(IP_ADDR_STRING)),
            ('IpAddress', ctypes.c_char * 16),
            ('IpMask', ctypes.c_char * 16),
            ('Context', wintypes.DWORD)]

        class FIXED_INFO(ctypes.Structure):
            _fields_ = [
                ('HostName', ctypes.c_char * 132),
                ('DomainName', ctypes.c_char * 132),
                ('CurrentDnsServer', ctypes.POINTER(IP_ADDR_STRING)),
                ('DnsServerList', IP_ADDR_STRING),
                ('NodeType', wintypes.UINT),
                ('ScopeId', ctypes.c_char * 260),
                ('EnableRouting', wintypes.UINT),
                ('EnableProxy', wintypes.UINT),
                ('EnableDns', wintypes.UINT)]

        size = wintypes.ULONG(0)
        get = ctypes.windll.iphlpapi.GetNetworkParams
        get(None, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value or 1024)
        if get(buf, ctypes.byref(size)) != 0:
            return None
        info = ctypes.cast(buf, ctypes.POINTER(FIXED_INFO)).contents
        node = info.DnsServerList
        adapter_net = ipaddress.ip_network('198.18.0.0/15')
        while True:
            text = node.IpAddress.split(b'\0', 1)[0].decode('ascii', 'replace')
            try:
                addr = ipaddress.IPv4Address(text.strip())
            except ValueError:
                addr = None
            if (addr is not None and not addr.is_loopback
                    and not addr.is_unspecified and addr not in adapter_net):
                return str(addr)
            if not node.Next:
                return None
            node = node.Next.contents
    except Exception:
        return None


# Kept in step with split.DNS_PROXIES; tun does not import split.
DNS_PROXIES = frozenset((
    '178.22.122.100', '185.51.200.2', '185.51.200.1',
    '10.202.10.202', '10.202.10.102', '10.202.10.10', '10.202.10.11',
    '185.55.226.26', '185.55.225.25', '185.55.225.26',
    '78.157.42.100', '78.157.42.101',
))


def line_answers(resolver, timeout=1.5):
    """Whether this resolver answers at all, by one plain query. sing-box
    gives a server that never answers ten seconds per name before it moves
    on, so a silent line resolver is better not asked."""
    import random
    import socket
    import struct
    if not resolver:
        return False
    qid = random.randrange(1 << 16)
    name = b''.join(bytes([len(p)]) + p for p in (b'www', b'aparat', b'com'))
    query = struct.pack('>HHHHHH', qid, 0x0100, 1, 0, 0, 0) + name + b'\0' \
        + struct.pack('>HH', 1, 1)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(timeout)
            s.sendto(query, (str(resolver), 53))
            data = s.recv(512)
        return len(data) >= 12 and struct.unpack('>H', data[:2])[0] == qid
    except OSError:
        return False


def line_dns_checked():
    """line_dns(), when it answers; None otherwise. Never with the lock on:
    its hold blocks DNS on every address but the adapter's (KILL_PS), this
    app's and sing-box's own lookups included, so the line's resolver cannot
    be asked and waiting to find that out is a second and a half per
    connect. Listed names are then looked up through the exit."""
    if lock_on():
        return None
    resolver = line_dns()
    return resolver if resolver and line_answers(resolver) else None


def smart_dns(r, line_resolver):
    """With the Iran switch on: every other name is asked of this line's
    resolver first, and that answer is kept only when it is an Iranian
    address - sing-box's address filter: an answer outside `ip_cidr` skips
    the rule, and the name goes on to the exit's resolver. Kept, it brings
    the connection to an Iranian address, which the route sends straight.
    Iran's filtering address (10.10.34.x) is not in the ranges, so a
    filtered name always falls through to the exit."""
    if not (r and r.get('smart') and r.get('iranNets') and line_resolver):
        return []
    if line_resolver in DNS_PROXIES:
        return []
    return [{'ip_cidr': list(r['iranNets']), 'action': 'route',
             'server': 'dns-line'}]


def _split_rules(r, line_resolver):
    """Route and DNS rules for split tunnelling, from split.rules().

    Programs and destinations are separate rules because sing-box ANDs the
    two kinds of condition within one rule, and these are meant as either.
    In "only", a listed UDP flow is refused rather than sent through: the
    exit is TCP and nothing else, and refusing at once is what makes QUIC
    fall back to TCP straight away.
    """
    route, dns = [], []
    apps = list(r.get('apps') or ())
    dest = {}
    if r.get('names'):
        dest['domain_suffix'] = list(r['names'])
    if r.get('nets'):
        dest['ip_cidr'] = list(r['nets'])

    if r['mode'] == 'bypass':
        if apps:
            route.append({'process_name': apps, 'action': 'route',
                          'outbound': 'direct'})
        if dest:
            route.append(dict(dest, action='route', outbound='direct'))
        if r.get('names') and line_resolver:
            dns.append({'domain_suffix': list(r['names']), 'action': 'route',
                        'server': 'dns-line'})
        dns.extend(smart_dns(r, line_resolver))
    else:
        conds = ([{'process_name': apps}] if apps else []) + ([dest] if dest else [])
        for cond in conds:
            route.append(dict(cond, network='udp', action='reject'))
            route.append(dict(cond, action='route', outbound='proxy'))
    return route, dns


def build_config(port, keep=(), own=(), carriers=(), log_path=None,
                 split_rules=None, line_resolver=None):
    """The whole sing-box configuration, as a dict.

    A plain function of its arguments so the test can read what would be
    run without running it.

    keep      addresses that must reach the internet around the adapter -
              the exit the worker is connected to. Anything that is not a
              public IPv4 address is skipped: a tunnel's local end is
              127.0.0.1:9091 and has no business in a route table.
    own       programs whose connections go straight out: this app.
    carriers  programs that carry the tunnel itself: gost. Their DNS is
              asked directly too - asked through the exit, it would wait on
              the very connection it was trying to bring back.
    split_rules    split.rules(), or None for everything through the exit.
    line_resolver  this line's own DNS server, for names going around.
    """
    kept = []
    for value in keep or ():
        try:
            addr = ipaddress.ip_address(str(value).strip())
        except ValueError:
            continue
        if addr.version == 4 and addr.is_global:
            kept.append(f'{addr}/32')

    straight = [_path_rx(p) for p in list(own or ()) + list(carriers or ())
                if p]
    carried = [_path_rx(p) for p in carriers or () if p]

    split_route, split_dns = (_split_rules(split_rules, line_resolver)
                              if split_rules else ([], []))
    only = bool(split_rules) and split_rules.get('mode') == 'only'

    rules = []
    if split_rules and split_rules.get('names'):
        # A name is only known if it is read off the connection: the TLS
        # ClientHello, the HTTP Host, QUIC's Initial. Only when names are
        # listed, because sniffing holds every new connection for a moment.
        # Only where a name can be read (TLS, HTTP, QUIC on 80/443): a
        # server that speaks first would otherwise wait out the timeout.
        rules.append({'port': [80, 443], 'action': 'sniff'})
    rules.append({'port': 53, 'action': 'hijack-dns'})
    if straight:
        rules.append({'process_path_regex': straight,
                      'action': 'route', 'outbound': 'direct'})
    # WebRTC leak protection (guard.py): browsers' UDP is refused even where
    # the split sends their traffic straight out, or a STUN server reached
    # that way answers with this line's address. Not for a browser put on
    # "except these" by name - that is somebody sending it around on purpose.
    guard = list((split_rules or {}).get('guardUdp') or ())
    if guard and split_rules.get('mode') == 'bypass':
        chosen = {a.lower() for a in split_rules.get('apps') or ()}
        guard = [b for b in guard if b.lower() not in chosen]
    if guard:
        rules.append({'process_name': guard, 'network': 'udp',
                      'action': 'reject'})
    rules.extend(split_route)
    if not only:
        rules.append({'network': 'udp', 'action': 'reject'})

    dns_rules = []
    if carried:
        dns_rules.append({'process_path_regex': carried,
                          'action': 'route', 'server': 'dns-direct'})
    dns_rules.extend(split_dns)

    dns_servers = [
        {'type': 'https', 'tag': 'dns-remote', 'server': DOH,
         'detour': 'proxy'},
        {'type': 'https', 'tag': 'dns-direct', 'server': DOH},
    ]
    if split_dns:
        dns_servers.append({'type': 'udp', 'tag': 'dns-line',
                            'server': line_resolver})

    log = {'level': 'warn', 'timestamp': True}
    if log_path:
        log['output'] = log_path

    return {
        'log': log,
        'dns': {
            'servers': dns_servers,
            'rules': dns_rules,
            'final': 'dns-remote',
            'strategy': 'ipv4_only',
        },
        'inbounds': [{
            'type': 'tun',
            'tag': 'tun-in',
            'interface_name': ADAPTER,
            'address': [ADDRESS],
            'mtu': 9000,
            # Every connection is taken apart inside sing-box rather than by
            # Windows. The default ("mixed") hands TCP to the system stack,
            # which works by redirecting each connection to a listener on the
            # adapter's address - and a firewall that is not Windows' own
            # (Avast, on 2026-12-05) blocks that listener on an adapter it
            # files as Public. DNS, being in-process, kept working; every
            # program's connection sat in SYN_SENT and nothing reached the
            # worker. gvisor has no listener for anything to block.
            'stack': 'gvisor',
            'auto_route': True,
            # On Windows this is what stops DNS leaking out of the other
            # adapters, and what makes IPv6 unreachable instead of a way round.
            'strict_route': True,
            'route_exclude_address': list(LOCAL_NETS) + kept,
        }],
        'outbounds': [
            {'type': 'socks', 'tag': 'proxy', 'server': '127.0.0.1',
             'server_port': int(port), 'version': '5', 'network': 'tcp'},
            {'type': 'direct', 'tag': 'direct'},
        ],
        'route': {
            'rules': rules,
            # In "only", what is not listed goes straight out - UDP and all.
            'final': 'direct' if only else 'proxy',
            # Without it, sing-box's own connections - the direct ones, and
            # its DNS - would be routed into its own adapter.
            'auto_detect_interface': True,
            'default_domain_resolver': 'dns-direct',
        },
    }


# The kill switch's last line, for when the adapter itself is gone.
#
# While sing-box runs, holding traffic is the adapter's job: every program's
# packets fall into it and go nowhere. When sing-box is gone - it crashed, an
# antivirus took it - there is no adapter to fall into, and the routes go
# with it, so every program is back on the bare line. Then the only thing
# left that can stop them is Windows Firewall:
#
#   Outbound is blocked by default on every profile, and allowed only for
#   the programs that carry a reconnect (this app's exe or interpreter,
#   sing-box, gost) and for the local network - the same addresses the
#   adapter routes around. DNS is blocked even there: a lookup sent to the
#   router is a list of the sites being opened, handed to the line.
#
#   What the profiles said before is kept under HKLM, which only an
#   administrator can write, and put back exactly when the block is lifted:
#   by the next adapter once it is up, by Disconnect or quitting, and when
#   Relay opens again. It survives a restart of Windows on purpose - that is
#   what "until Relay opens again" means - and README says how to lift it by
#   hand if Relay is gone for good.
#
#   There is one key and one group of rules, and no "legacy" pair. The copy
#   this came from had been renamed and kept a second pair for the hold its
#   old name left. Carried over here, both pairs named the same key, and
#   "remove the old key" removed the hold's own: the lock could never be
#   placed, and a block was left with nothing on record to put back.
#
# The lock - "internet only through Relay" - is the same hold made the
# resting state of the machine instead of an emergency measure:
#
#   It is placed when the lock is turned on and lifted only when the lock is
#   turned off. Nothing else lifts it: not the next adapter, not Disconnect,
#   not quitting, not Relay opening again (Tun.release_firewall refuses).
#
#   It is not lifted for a connection either. A hold that is taken away
#   while the adapter is up has to be put back by a script when the adapter
#   goes, and the times that matter are the ones where no script gets to
#   run: Windows restarting with a connection up, the script ended from Task
#   Manager. So the block stays, and what the adapter carries is let through
#   it by one more rule - outbound from the adapter's own address, which a
#   connection has only while it is routed into the adapter. No adapter, no
#   such connection: the rule matches nothing, and everything is held again
#   the instant the adapter is gone, with nothing having to notice.
#
#   DNS stays blocked on every address but the adapter's, so a lookup into
#   the adapter (answered by sing-box) passes and one to the router does not.
#
#   With the proxy setting instead of the adapter, the hold simply stays:
#   the worker is one of the programs it allows, so what uses the proxy gets
#   out through it and a program that ignores the proxy gets nowhere.
#
#   What it does not hold, and the window has to say (lock_leaks): a program
#   with an allow rule of its own. Windows Firewall asks the profile's
#   default only when no rule matches, so "block by default" stops nothing
#   that somebody has already allowed by name - Store apps (Windows makes
#   their rules itself), parts of Windows, and on a machine kept on a list
#   of allowed programs, every program on the list. A block rule would beat
#   those, but a block rule cannot say "except Relay". Holding them takes
#   filters below the firewall's own, and that is hold.py: every block made
#   here asks for those too (-Deep), and the word that they are in place is
#   kept in a key of their own (hold.MARK_KEY) - not in this hold's, which
#   every older copy of Relay removes when it lifts. Where they could not
#   be placed - a PowerShell that may not compile, a machine that refuses
#   them - this hold is all there is, and what it leaves out is said as
#   before.
#
#   That the hold is the lock's is one more value, `Lock`, in the same key -
#   so the lock cannot be on with nothing held: the key is made by the block
#   and removed by whatever undoes it. `Programs` beside it is what the hold
#   lets out, for the window to compare with what it runs as now.
#
# Plain text, not a str.format template: it is put in front of WRAPPER, and
# run on its own by Tun.release_firewall and Tun.set_lock.
KILL_GROUP = 'Relay kill switch'
KILL_KEY = r'SOFTWARE\Relay\KillSwitch'
LOCK_VALUE = 'Lock'
LOCK_PROGRAMS = 'Programs'
KILL_PS = hold.HOLD_PS + r'''
$RelayKillGroup = 'Relay kill switch'
$RelayKillKey = 'HKLM:\SOFTWARE\Relay\KillSwitch'
# The adapter's own address (tun.ADDRESS), and every address a connection
# can leave from that is not in the adapter's subnet, 198.18.0.0/30.
$RelayTunAddress = '198.18.0.1'
$RelayOffAdapter = @('1.0.0.0-198.17.255.255', '198.18.0.4-223.255.255.255', 'fe80::/10', 'fc00::/7', '2000::/3')

function Test-RelayLock {
    # Whether the hold in place is the lock's: only turning the lock off
    # lifts that one.
    $k = Get-ItemProperty -LiteralPath $RelayKillKey -ErrorAction SilentlyContinue
    return [bool]($k -and ([string]$k.Lock -eq '1'))
}

function Remove-RelayKillKey {
    Remove-Item -LiteralPath $RelayKillKey -Recurse -Force -ErrorAction SilentlyContinue
    # Its parent, HKLM\SOFTWARE\Relay, is made for Relay's keys alone, and
    # goes once none of them is left in it.
    $parent = Split-Path -Parent $RelayKillKey
    $left = Get-Item -LiteralPath $parent -ErrorAction SilentlyContinue
    if ($left -and $left.SubKeyCount -eq 0 -and $left.ValueCount -eq 0) {
        Remove-Item -LiteralPath $parent -Force -ErrorAction SilentlyContinue
    }
}

function Block-RelayOutbound {
    param([string[]] $Programs, [switch] $Lock, [string] $Deep)
    # A block made while the lock is on is the lock's block, whoever asks for
    # it: made without the adapter's rule, the next connection would come up
    # under a hold that lets nothing of it through. The hold below the
    # firewall is then left exactly as the lock placed it: the plan in $Deep
    # is somebody else's, with no way through for the adapter.
    $asLock = [bool]$Lock
    if (-not $Lock -and (Test-RelayLock)) { $Lock = $true }
    try {
        $profiles = @(Get-NetFirewallProfile -PolicyStore PersistentStore -ErrorAction Stop)
    } catch {
        return "Windows Firewall could not be read ($($_.Exception.Message)), so nothing is holding traffic"
    }
    try {
        # Only the first block saves what the profiles said: a second one
        # would save the block itself as the thing to put back.
        if (-not (Test-Path -LiteralPath $RelayKillKey)) {
            New-Item -Path $RelayKillKey -Force -ErrorAction Stop | Out-Null
            foreach ($p in $profiles) {
                $name = [string]$p.Name
                New-ItemProperty -LiteralPath $RelayKillKey -Name $name -Value ([string]$p.DefaultOutboundAction) -PropertyType String -Force -ErrorAction Stop | Out-Null
            }
        }
        Remove-NetFirewallRule -Group $RelayKillGroup -ErrorAction SilentlyContinue
        foreach ($prog in $Programs) {
            if ($prog -and (Test-Path -LiteralPath $prog -PathType Leaf)) {
                New-NetFirewallRule -DisplayName ("$RelayKillGroup - " + [IO.Path]::GetFileName($prog)) -Group $RelayKillGroup -Direction Outbound -Action Allow -Program $prog -ErrorAction Stop | Out-Null
            }
        }
        New-NetFirewallRule -DisplayName "$RelayKillGroup - local network" -Group $RelayKillGroup -Direction Outbound -Action Allow -RemoteAddress @('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '224.0.0.0/4', '255.255.255.255', 'fe80::/10', 'ff00::/8') -ErrorAction Stop | Out-Null
        if ($Lock) {
            # The lock stays through a connection, so the adapter's traffic
            # has to pass it: whatever leaves from the adapter's own address
            # is going into the adapter. Only on the profiles that allowed
            # outbound before the hold: a machine that already blocked it by
            # default is run on a list of allowed programs, and a rule that
            # lets any program out through the adapter would open that list.
            # Its allowed programs pass by their own rules, as they always did.
            $saved = Get-ItemProperty -LiteralPath $RelayKillKey -ErrorAction SilentlyContinue
            $open = @('Domain', 'Private', 'Public' | Where-Object { [string]$saved.$_ -ne 'Block' })
            if ($open.Count) {
                New-NetFirewallRule -DisplayName "$RelayKillGroup - through the adapter" -Group $RelayKillGroup -Direction Outbound -Action Allow -LocalAddress $RelayTunAddress -Profile $open -ErrorAction Stop | Out-Null
            }
            # And the DNS block leaves that address out - a block rule beats
            # an allow rule, and a lookup into the adapter is the one that
            # must get through.
            New-NetFirewallRule -DisplayName "$RelayKillGroup - no DNS (UDP)" -Group $RelayKillGroup -Direction Outbound -Action Block -Protocol UDP -RemotePort 53 -LocalAddress $RelayOffAdapter -ErrorAction Stop | Out-Null
            New-NetFirewallRule -DisplayName "$RelayKillGroup - no DNS (TCP)" -Group $RelayKillGroup -Direction Outbound -Action Block -Protocol TCP -RemotePort 53 -LocalAddress $RelayOffAdapter -ErrorAction Stop | Out-Null
        } else {
            New-NetFirewallRule -DisplayName "$RelayKillGroup - no DNS (UDP)" -Group $RelayKillGroup -Direction Outbound -Action Block -Protocol UDP -RemotePort 53 -ErrorAction Stop | Out-Null
            New-NetFirewallRule -DisplayName "$RelayKillGroup - no DNS (TCP)" -Group $RelayKillGroup -Direction Outbound -Action Block -Protocol TCP -RemotePort 53 -ErrorAction Stop | Out-Null
        }
        Set-NetFirewallProfile -Profile Domain, Private, Public -DefaultOutboundAction Block -ErrorAction Stop
        if ($Lock) {
            # Last, so the key says "lock" only once everything it promises
            # is in place.
            New-ItemProperty -LiteralPath $RelayKillKey -Name Programs -Value (@($Programs | Where-Object { $_ }) -join '|') -PropertyType String -Force -ErrorAction Stop | Out-Null
            New-ItemProperty -LiteralPath $RelayKillKey -Name Lock -Value '1' -PropertyType String -Force -ErrorAction Stop | Out-Null
        }
    } catch {
        $why = $_.Exception.Message
        # Half a block is no block, and the key is what Relay reads as "held"
        # (tun.firewall_held): left behind, the window would say traffic is
        # held while it goes out on the bare line. So everything this did is
        # undone - profiles put back, rules and key removed - and the failure
        # is said as what it is.
        $left = Unblock-RelayOutbound
        if ($left) { return "Windows Firewall would not hold traffic ($why). $left" }
        return "Windows Firewall would not hold traffic ($why), so nothing is holding it"
    }
    # And under it, the hold that the firewall's own rules cannot open
    # (hold.py, which also keeps the word of it: 'placing' from before
    # anything is asked of Windows, and '1' only once Windows has been asked
    # and the filters are there).
    $deepWhy = $null
    if ($Deep -and ($asLock -or -not $Lock)) {
        $deepWhy = Enter-RelayDeepHold $Deep
    }
    $deepThere = ((Get-RelayHoldMark) -eq '1')
    $said = @()
    if (-not $deepThere) {
        # With the deeper hold in place a profile's firewall being off
        # changes nothing: those filters do not belong to it.
        $off = @($profiles | Where-Object { -not $_.Enabled } | ForEach-Object { [string]$_.Name })
        if ($off.Count) {
            $said += ('Windows Firewall is turned off for the ' + ($off -join ', ') + ' profile, so traffic is not held there')
        }
    }
    if ($deepWhy -and $deepThere) {
        $said += "the hold below Windows Firewall could not be placed again ($deepWhy), so the one from before is still what holds"
    } elseif ($deepWhy) {
        $said += "the hold below Windows Firewall could not be placed ($deepWhy), so programs with firewall rules of their own are not held"
    }
    if ($said.Count) { return ($said -join '; ') }
    return $null
}

function Unblock-RelayOutbound {
    # Answers with nothing once nothing is held, and with the reason when
    # something still is.
    # The hold below the firewall goes first, on any word of it - placed, or
    # only begun - and whether or not a key of the firewall's own hold is
    # left (an older copy of Relay removes that one and knows nothing of
    # this). If it will not go, nothing else does: its word stays, so the
    # window goes on saying "held" - which is true - instead of
    # "disconnected" over a machine that cannot get out.
    $why = Exit-RelayDeepHold
    if ($why) {
        return "the hold below Windows Firewall could not be lifted ($why), so traffic is still held"
    }
    if (Test-Path -LiteralPath $RelayKillKey) {
        $saved = Get-ItemProperty -LiteralPath $RelayKillKey -ErrorAction SilentlyContinue
        foreach ($name in 'Domain', 'Private', 'Public') {
            $was = if ($saved) { [string]$saved.$name } else { '' }
            if ($was -notin 'Allow', 'Block', 'NotConfigured') { $was = 'NotConfigured' }
            Set-NetFirewallProfile -Profile $name -DefaultOutboundAction $was -ErrorAction SilentlyContinue
        }
        Remove-RelayKillKey
    }
    Remove-NetFirewallRule -Group $RelayKillGroup -ErrorAction SilentlyContinue
}
'''

# Run elevated. Doubled braces are literal; single ones are filled in by
# str.format. Everything it says, it says in a file, because elevation
# leaves no pipe to say it down.
#
# Two things it does that are about trust rather than about sing-box:
#
#   The configuration is inside the script, not beside it. The elevated side
#   writes it, as raw UTF-8, to a file of its own in Windows' temp folder
#   that only SYSTEM and Administrators can change, and points sing-box at
#   that - so there is no config.json in a folder this user can write for
#   something else to swap between the UAC prompt and sing-box reading it
#   (an elevated sing-box with somebody else's configuration writes its log
#   wherever it is told). The script itself is checked by hash before it
#   runs (sweep.elevated).
#
#   The kill switch. With a `hold` file present, the worker it carries
#   traffic to going away no longer takes the adapter down: every program
#   keeps going into the adapter and from there to a port nobody answers, so
#   nothing reaches the internet on the bare line until the window says
#   otherwise - a stop file (Disconnect, quitting) or a new worker's pid in
#   `watch`, which it then watches instead. It says so in `held`. The window
#   going away does not end the hold either: a crashed window is no reason to
#   put every program back on the bare line, and Relay opening again is what
#   lets it go (Tun.tidy). And if sing-box itself goes, which takes the
#   adapter with it, the firewall takes over the hold (KILL_PS) until a new
#   adapter is up or Relay is told to let go.
#
#   With the lock on (KILL_PS, Test-RelayLock) the firewall's hold is not
#   this script's to touch at all: it does not lift it when the adapter comes
#   up - the hold lets the adapter's traffic through by itself - and has
#   nothing to put back when the adapter goes, however it goes.
# Ending sing-box the way it expects: a console break, which it answers by
# closing its adapter, its routes and its firewall filters itself and then
# exiting. (Ctrl-Break and not Ctrl-C: Ctrl-C is switched off for a process
# whose parent had it off, and was measured doing nothing; Ctrl-Break cannot
# be switched off, and took sing-box down in 0.3 s.)
#
# The wrapper used to Stop-Process -Force it. That works, and Windows then
# clears the adapter up after the process is gone - which is the slow part
# of a disconnect, and the cause of the odd state the network card is
# sometimes left in: an adapter that is half torn down, its connection
# profile still "Unidentified network", DNS and routes put back late. Forced
# is kept as the fallback, for a sing-box that does not answer in time.
#
# A console control event goes to whatever shares the sender's console, so
# the sender gives up its own, attaches to sing-box's (it has one: it is
# started with no window, not with no console), swallows the signal itself
# and sends it. Raw text, not formatted: C# is full of braces.
STOP_PS = r'''
function Initialize-RelayCtrl {
    if ('RelayCtrl' -as [type]) { return }
    Add-Type -ErrorAction SilentlyContinue -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class RelayCtrl {
    public delegate bool Handler(uint ev);
    static Handler swallow = delegate(uint ev) { return true; };
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool FreeConsole();
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool AttachConsole(uint pid);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool SetConsoleCtrlHandler(Handler h, bool add);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool GenerateConsoleCtrlEvent(uint ev, uint group);
    public static bool Interrupt(uint pid) {
        FreeConsole();
        if (!AttachConsole(pid)) return false;
        SetConsoleCtrlHandler(swallow, true);
        bool sent = GenerateConsoleCtrlEvent(1, 0);   // CTRL_BREAK_EVENT
        System.Threading.Thread.Sleep(150);
        SetConsoleCtrlHandler(swallow, false);
        FreeConsole();
        return sent;
    }
}
"@
}

# Returns how it ended: 'asked' (it left on its own), 'forced', or 'gone'.
function Stop-RelayBox($box, [int]$ms) {
    if ($box.HasExited) { return 'gone' }
    $sent = $false
    try { $sent = [RelayCtrl]::Interrupt([uint32]$box.Id) } catch { }
    if ($sent -and $box.WaitForExit($ms)) { return 'asked' }
    Stop-Process -Id $box.Id -Force -ErrorAction SilentlyContinue
    $box.WaitForExit(5000) | Out-Null
    return 'forced'
}
'''

WRAPPER = r'''
$ErrorActionPreference = 'Continue'
$exe    = {exe}
$out    = {out}
$err    = {err}
$pidf   = {pidf}
$ready  = {ready}
$failed = {failed}
$stop   = {stop}
$done   = {done}
$howf   = {howf}
$nic    = {nic}
$watch  = {watch}
$ui     = {ui}
$holdf  = {holdf}
$held   = {held}
$watchf = {watchf}
$allow  = {allow}
$deep   = {deep}
$config = {config}

Remove-Item -LiteralPath $done -Force -ErrorAction SilentlyContinue

# A sing-box left from an earlier run still holding the adapter: the window
# that ran it was ended by force (an update, Task Manager), its script went
# with it, and nothing recorded is left to stop. sing-box would then refuse
# with "Cannot create a file when that file already exists". Ours are told
# apart by the configuration file this script names (relay-sing-box-*), so
# any other sing-box - the Configs section's own in proxy mode, somebody
# else's - is left alone. Then a moment for Windows to take the adapter
# away, which it does after the process is gone, not with it.
$killedOld = 0
try {{
    Get-CimInstance Win32_Process -Filter "Name='sing-box.exe'" -ErrorAction Stop |
        Where-Object {{ $_.CommandLine -like '*relay-sing-box-*' }} |
        ForEach-Object {{
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
            $killedOld++
        }}
}} catch {{ }}
if ($killedOld -gt 0) {{
    # Its log is the one this run writes too, and what it said last is not
    # why this one fails, if it does.
    Start-Sleep -Milliseconds 300
    Remove-Item -LiteralPath (Join-Path (Split-Path -Parent $pidf) 'sing-box.log') -Force -ErrorAction SilentlyContinue
}}
if (Get-Command Get-NetAdapter -ErrorAction SilentlyContinue) {{
    $until = (Get-Date).AddSeconds(8)
    while ((Get-NetAdapter -Name $nic -IncludeHidden -ErrorAction SilentlyContinue) -and ((Get-Date) -lt $until)) {{
        Start-Sleep -Milliseconds 250
    }}
}}

$cfg = $null
try {{
    # The configuration goes to a file only SYSTEM and Administrators can
    # touch, created here (CreateNew, so a file somebody planted under the
    # same random name makes this fail rather than be used) in Windows' own
    # temp folder, where an ordinary user can add files but not change or
    # delete anyone else's. Raw UTF-8 bytes, no byte-order mark, which
    # sing-box's JSON reader would refuse.
    $cfg = Join-Path (Join-Path $env:SystemRoot 'Temp') ('relay-sing-box-' + [guid]::NewGuid().ToString('N') + '.json')
    $sec = New-Object System.Security.AccessControl.FileSecurity
    $sec.SetAccessRuleProtection($true, $false)
    foreach ($sid in 'S-1-5-18', 'S-1-5-32-544') {{
        $who = New-Object System.Security.Principal.SecurityIdentifier $sid
        $sec.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule $who, 'FullControl', 'Allow'))
    }}
    $fs = New-Object System.IO.FileStream $cfg, ([IO.FileMode]::CreateNew), ([System.Security.AccessControl.FileSystemRights]::FullControl), ([IO.FileShare]::Read), 4096, ([IO.FileOptions]::None), $sec
    $bytes = (New-Object System.Text.UTF8Encoding $false).GetBytes($config)
    $fs.Write($bytes, 0, $bytes.Length)
    $fs.Close()

    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $exe
    $psi.Arguments = 'run -c "' + $cfg + '" --disable-color'
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $box = [System.Diagnostics.Process]::Start($psi)
    # Read as they come, or a chatty sing-box would fill the pipe and stall.
    # What it logs while it runs goes to sing-box.log as well (the config's
    # log.output), which is what the window reads live.
    $outTask = $box.StandardOutput.ReadToEndAsync()
    $errTask = $box.StandardError.ReadToEndAsync()
    if ($killedOld -gt 0) {{
        # Just after a leftover was ended, Windows can still be taking its
        # adapter away and this one stops at once ("already exists"). It is
        # given one more go here, inside this script, so nobody is asked
        # for approval twice. Only then: a config that is simply wrong
        # fails the same way twice and is said once.
        $t0 = Get-Date
        while (-not $box.HasExited -and ((Get-Date) - $t0).TotalSeconds -lt 3) {{
            Start-Sleep -Milliseconds 200
        }}
        if ($box.HasExited) {{
            Start-Sleep -Seconds 3
            $box = [System.Diagnostics.Process]::Start($psi)
            $outTask = $box.StandardOutput.ReadToEndAsync()
            $errTask = $box.StandardError.ReadToEndAsync()
        }}
    }}
}} catch {{
    if ($cfg) {{ Remove-Item -LiteralPath $cfg -Force -ErrorAction SilentlyContinue }}
    Set-Content -LiteralPath $failed -Value "sing-box would not start: $_" -Encoding utf8
    Set-Content -LiteralPath $done -Value 'failed' -Encoding ascii
    exit 1
}}
Set-Content -LiteralPath $pidf -Value $box.Id -Encoding ascii
# Compiled now, while sing-box is still bringing the adapter up, so that
# stopping it later does not start with a second of waiting for the compiler.
Initialize-RelayCtrl

$up = $false
$saidGone = $false
$began = Get-Date
$deadline = $began.AddSeconds({startup})
# Where the NetAdapter module is missing, three seconds of sing-box not
# falling over is the nearest thing to an answer there is.
$canAsk = [bool](Get-Command Get-NetAdapter -ErrorAction SilentlyContinue)
while (-not $box.HasExited) {{
    if (Test-Path -LiteralPath $stop) {{ break }}
    if (Test-Path -LiteralPath $watchf) {{
        # A new worker on the same port: carry on, watching it instead.
        $next = 0
        try {{ $next = [int]((Get-Content -LiteralPath $watchf -Raw).Trim()) }} catch {{ $next = 0 }}
        Remove-Item -LiteralPath $watchf -Force -ErrorAction SilentlyContinue
        if ($next -gt 0) {{
            $watch = $next
            Remove-Item -LiteralPath $held -Force -ErrorAction SilentlyContinue
        }}
    }}
    # The window itself. With the kill switch on, a window that has gone (a
    # crash, a kill) does not end the hold: the adapter stays, and Relay
    # opening again is what lets it go. Only said, so the held note is true.
    $uiGone = ($ui -and -not (Get-Process -Id $ui -ErrorAction SilentlyContinue))
    if ($watch -and -not (Get-Process -Id $watch -ErrorAction SilentlyContinue)) {{
        if (Test-Path -LiteralPath $holdf) {{
            Set-Content -LiteralPath $held -Value 'the proxy it was carrying traffic to has stopped; traffic is held' -Encoding utf8
            $watch = 0
        }} else {{
            Set-Content -LiteralPath $failed -Value 'the proxy it was carrying traffic to has stopped' -Encoding utf8
            break
        }}
    }}
    if ($watch -eq 0 -and $uiGone -and -not $saidGone) {{
        Set-Content -LiteralPath $held -Value 'Relay closed while holding traffic; it stays held until Relay opens again' -Encoding utf8
        $saidGone = $true
    }}
    if (-not $up) {{
        if ($canAsk) {{
            $a = Get-NetAdapter -Name $nic -ErrorAction SilentlyContinue
            $seen = [bool]($a -and $a.Status -eq 'Up')
        }} else {{
            $seen = ((Get-Date) - $began).TotalSeconds -ge 3
        }}
        if ($seen) {{
            $up = $true
            # A firewall hold left by the last adapter (see KILL_PS) is let
            # go only now, with this one carrying traffic: lifted before,
            # the seconds in between would be on the bare line. The lock's
            # hold is never let go here: it stays, and passes this adapter's
            # traffic by its address.
            if (-not (Test-RelayLock)) {{
                $left = Unblock-RelayOutbound
                if ($left) {{
                    # Up, and nothing can use it. Said as the failure it is,
                    # with the hold where it was.
                    Set-Content -LiteralPath $failed -Value $left -Encoding utf8
                    break
                }}
            }}
            Set-Content -LiteralPath $ready -Value 'up' -Encoding ascii
        }} elseif ((Get-Date) -gt $deadline) {{
            Set-Content -LiteralPath $failed -Value 'the network adapter did not come up' -Encoding utf8
            break
        }}
        Start-Sleep -Milliseconds 300
    }} else {{
        # A second between looks at the processes, but the stop file is looked
        # for five times in it: a disconnect used to wait out the rest of the
        # second before it was even noticed.
        for ($i = 0; $i -lt 5 -and -not (Test-Path -LiteralPath $stop); $i++) {{
            Start-Sleep -Milliseconds 200
        }}
    }}
}}

if ($box.HasExited) {{
    if (-not (Test-Path -LiteralPath $failed) -and -not (Test-Path -LiteralPath $stop)) {{
        $why = "sing-box stopped by itself (exit " + $box.ExitCode + ")"
        # The adapter went with it, so every program is on the bare line
        # again - unless the lock is on, whose hold was there all along and
        # is not made again here (a block that failed halfway undoes itself,
        # and that must not be how a lock comes off) - or the kill switch is
        # on, and the firewall holds them from now.
        if (Test-RelayLock) {{
            $why += '; nothing reaches the internet until Relay reconnects or the lock is turned off'
        }} elseif ($up -and (Test-Path -LiteralPath $holdf)) {{
            $fw = Block-RelayOutbound -Programs $allow -Deep $deep
            if ($fw) {{
                $why += "; $fw"
            }} else {{
                $why += '; traffic is held by Windows Firewall until Relay reconnects or is told to disconnect'
            }}
        }}
        Set-Content -LiteralPath $failed -Value $why -Encoding utf8
    }}
}} else {{
    # The adapter, its routes and its firewall filters all belong to the
    # process, and go when it does.
    $how = Stop-RelayBox $box 3000
    Set-Content -LiteralPath $howf -Value $how -Encoding ascii
}}
try {{
    if ($outTask.Wait(2000)) {{ Set-Content -LiteralPath $out -Value $outTask.Result -Encoding utf8 }}
    if ($errTask.Wait(2000)) {{ Set-Content -LiteralPath $err -Value $errTask.Result -Encoding utf8 }}
}} catch {{ }}
Remove-Item -LiteralPath $cfg -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $pidf -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath $held -Force -ErrorAction SilentlyContinue
Set-Content -LiteralPath $done -Value 'done' -Encoding ascii
'''

# Placing the lock, run elevated after KILL_PS (Tun.set_lock). What the
# block said goes to a file, because elevation leaves no pipe to say it
# down: 'ok', or the reason it is not holding. 'begun' first, so that a
# script stopped partway is told from one that was never let run.
LOCK_ON = r'''
Set-Content -LiteralPath {said} -Value 'begun' -Encoding utf8
$said = Block-RelayOutbound -Programs {allow} -Lock -Deep {deep}
if (-not $said) {{ $said = 'ok' }}
Set-Content -LiteralPath {said} -Value $said -Encoding utf8
'''

# Lifting a hold - the lock's when it is turned off, the kill switch's when
# it is let go (Tun.set_lock, Tun.release_firewall). The same file, for the
# same reason: 'ok', or why something is still held.
LIFT = r'''
$said = Unblock-RelayOutbound
if (-not $said) {{ $said = 'ok' }}
Set-Content -LiteralPath {said} -Value $said -Encoding utf8
'''


# Settings → Reset network, for when the kill switch's hold and something
# else on the machine (an antivirus's own firewall, most often) have left
# the internet off and Relay cannot put it back by itself. Not the careful
# lift above, which restores the profiles exactly as they were saved: this
# is the README's way out (hold.MANUAL_LIFT, every filter by its key) and
# then outbound put back to Windows' default on every profile, the kill
# switch's rules and its mark removed. Run alone, without KILL_PS, so a
# machine where that will not load is still one it can fix.
#
# What it says goes to a file: 'ok' or 'fail' on the first line, then a
# line for each part. 'begun' first, so one stopped partway is told from
# one that never ran (a refused prompt leaves nothing at all).
RESET_PS = r'''
$said = @SAID@
Set-Content -LiteralPath $said -Value 'begun' -Encoding utf8
$lines = @()
$bad = $false
try {
    $lines += @(& {
@MANUAL@
    })
} catch {
    $lines += "Filters: $($_.Exception.Message)"
    $bad = $true
}
try {
    Set-NetFirewallProfile -Profile Domain,Private,Public -DefaultOutboundAction NotConfigured -ErrorAction Stop
} catch {
    $lines += "Firewall: $($_.Exception.Message)"
    $bad = $true
}
Remove-NetFirewallRule -Group @GROUP@ -ErrorAction SilentlyContinue
Remove-Item -LiteralPath 'HKLM:\@KEY@' -Recurse -ErrorAction SilentlyContinue
$now = @(Get-NetFirewallProfile | ForEach-Object { "$($_.Name) $($_.DefaultOutboundAction)" }) -join ', '
$lines += "Outbound: $now"
$head = 'ok'
if ($bad) { $head = 'fail' }
Set-Content -LiteralPath $said -Value (@($head) + $lines) -Encoding utf8
'''


def reset_script(said_path):
    return (RESET_PS.replace('@MANUAL@', hold.MANUAL_LIFT)
            .replace('@SAID@', _ps_string(said_path))
            .replace('@GROUP@', _ps_string(KILL_GROUP))
            .replace('@KEY@', KILL_KEY))


def _ps_list(values):
    """A PowerShell array literal of single-quoted strings."""
    return '@(' + ','.join(_ps_string(v) for v in values) + ')'


def carriers_of_a_reconnect():
    """The programs a firewall hold still lets out (KILL_PS): whatever this
    app runs as - the frozen exe, or the interpreter running it from source,
    both window and worker - and sing-box and gost, without which a
    reconnect has no way to come up."""
    out = []
    exe = os.path.normpath(sys.executable) if sys.executable else ''
    if exe:
        out.append(exe)
        # From source the window may be pythonw.exe and the worker python.exe.
        folder, name = os.path.split(exe)
        for other in ('python.exe', 'pythonw.exe'):
            if name.lower() in ('python.exe', 'pythonw.exe') \
                    and name.lower() != other:
                out.append(os.path.join(folder, other))
    # gost and Xray only where this copy has them (it ships sing-box alone).
    for found in (paths.singbox_exe(),
                  *(getattr(paths, n)() for n in ('gost_exe', 'xray_exe')
                    if hasattr(paths, n))):
        if found:
            out.append(os.path.normpath(found))
    return out


def deep_plan(programs, lock=False):
    """The hold below Windows Firewall (hold.py) as the text handed to the
    elevated side, for a block that lets `programs` out - or '' when there
    is no saying it (too many programs, a path it cannot name), and the
    block is then the firewall's own alone. Never a reason not to connect."""
    try:
        return hold.text(programs, lock=lock,
                         adapter=ADDRESS.split('/')[0] if lock else None)
    except (ValueError, KeyError, TypeError):
        return ''


# Whether the kill switch's firewall hold also gets the filters below the
# firewall. Not yet. They have been placed for real on a test runner only,
# never under a connection that dropped on somebody's desktop, and the kill
# switch is on by default: turning them on here turns them on for everyone.
# So for now its hold is Windows Firewall's alone, as it was before there
# were any, and the lock - which is asked for by name - is what places them.
# Set to 1 in the environment Relay is started from, this turns them on for
# trying out. Lifting does not look at it: filters that are there are lifted.
DEEP_KILL_SWITCH = 'RELAY_DEEP_KILL_SWITCH'


def kill_switch_plan(programs):
    """deep_plan() for the kill switch's own hold - or '' while that hold
    is the firewall's alone (DEEP_KILL_SWITCH), which the block reads as
    "no filters asked for"."""
    if os.environ.get(DEEP_KILL_SWITCH) != '1':
        return ''
    return deep_plan(programs)


def firewall_held(values_of=None):
    """Whether a firewall hold from KILL_PS is in place. Read from the key
    only an administrator can write, so this needs no elevation to ask.

    And so does a word of the filters below the firewall with no key beside
    it (deep_mark): an older copy of Relay lifted the firewall's part and
    left those, or a script died while placing them. The machine may be
    held, and lifting is what finds out."""
    values_of = values_of or _hklm
    if values_of(KILL_KEY) is not None:
        return True
    return bool(deep_mark(values_of))


def _hklm(path):
    """Every value of a key under HKLM as {name: data}, or None when there
    is no such key. Reading needs no elevation, which is the point: the
    window asks these on its own, as often as it likes."""
    if os.name != 'nt':
        return None
    import winreg
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0,
                             winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
    except OSError:
        return None
    out = {}
    try:
        n = 0
        while True:
            try:
                name, data, _ = winreg.EnumValue(key, n)
            except OSError:
                break
            out[name] = data
            n += 1
    finally:
        winreg.CloseKey(key)
    return out


def lock_on(values_of=_hklm):
    """Whether the hold in place is the lock's - "internet only through
    Relay" (KILL_PS). One value in the hold's own key, so it cannot say
    "locked" with nothing held: the key is made by the block and goes with
    whatever undoes it."""
    got = values_of(KILL_KEY) or {}
    return str(got.get(LOCK_VALUE) or '') == '1'


def deep_mark(values_of=_hklm):
    """The word of the filters below Windows Firewall (hold.py), from the
    key the block keeps it in: '' for none, hold.PLACING from before they
    are asked of Windows, hold.PLACED once they are there. Windows itself
    cannot be asked from an unelevated window - its record of filters is
    closed to one."""
    got = values_of(hold.MARK_KEY) or {}
    return str(got.get(hold.MARK_VALUE) or '')


def deep_held(values_of=_hklm):
    """Whether those filters are under the hold: only on the word the block
    writes after asking Windows whether they are there. "Being placed" is
    not that - a script that died while placing left it - and is read as
    not held."""
    return deep_mark(values_of) == hold.PLACED


def lock_programs(values_of=_hklm):
    """The programs the lock's hold lets out, as it was placed."""
    got = values_of(KILL_KEY) or {}
    return [p for p in str(got.get(LOCK_PROGRAMS) or '').split('|') if p]


def lock_stale(values_of=_hklm, now=None):
    """What this copy runs as that the lock was not placed for: the lock
    outlives the copy of Relay that placed it (an installed one, then one
    run from source), and a worker the hold does not let out cannot reach an
    exit to connect through."""
    had = {os.path.normcase(os.path.normpath(p))
           for p in lock_programs(values_of)}
    want = carriers_of_a_reconnect() if now is None else now
    return [p for p in want
            if os.path.normcase(os.path.normpath(p)) not in had
            and os.path.isfile(p)]


# Where Windows keeps what each profile is set to, and its rules - the local
# settings Block-RelayOutbound changes. 1 is "block" for the default action.
FW_POLICY = r'SYSTEM\CurrentControlSet\Services\SharedAccess\Parameters\FirewallPolicy'
FW_PROFILES = (('Domain', 'DomainProfile'), ('Private', 'StandardProfile'),
               ('Public', 'PublicProfile'))
FW_RULES = (FW_POLICY + r'\FirewallRules',
            r'SOFTWARE\Policies\Microsoft\WindowsFirewall\FirewallRules')


def profile_gaps(values_of=_hklm):
    """Profiles on which Windows Firewall is not blocking outbound by default
    right now, as (name, 'off' | 'open'): the firewall turned off there, or
    its setting put back to Allow by something that is not Relay. Asked of
    the machine rather than remembered from when the hold was placed - a
    lock that stopped holding last week must not go on saying it holds."""
    gaps = []
    for name, key in FW_PROFILES:
        got = values_of(FW_POLICY + '\\' + key)
        if got is None:
            continue
        if got.get('EnableFirewall') == 0:
            gaps.append((name, 'off'))
        elif got.get('DefaultOutboundAction') != 1:
            gaps.append((name, 'open'))
    return gaps


def parse_rule(text):
    """One firewall rule as Windows keeps it -
    'v2.31|Action=Allow|Active=TRUE|Dir=Out|App=C:\\x.exe|RA4=LocalSubnet|' -
    as {field: [values]}; a field can come more than once."""
    out = {}
    for part in str(text).split('|'):
        name, eq, value = part.partition('=')
        if eq:
            out.setdefault(name, []).append(value)
    return out


# Remote addresses a rule can name that are not the internet.
_LOCAL_WORDS = frozenset(('localsubnet', 'defaultgateway', 'dhcp', 'wins',
                          'dns'))


def _stays_local(value):
    text = str(value).strip().lower()
    if text in _LOCAL_WORDS:
        return True
    ends = text.split('-', 1) if '-' in text else [text.split('/', 1)[0]]
    try:
        addrs = [ipaddress.ip_address(e.strip()) for e in ends]
    except ValueError:
        return False
    return all(a.is_private or a.is_link_local or a.is_multicast
               or a.is_loopback for a in addrs)


def lock_leaks(rules=None, carriers=None, values_of=_hklm):
    """Who the hold does not hold: programs with an outbound allow rule of
    their own that reaches the internet. Windows Firewall asks a profile's
    default only when no rule matches, so these go out as they did before.

    Returns {'programs': [exe names, the most-allowed first], 'packaged': n}
    - `packaged` being Store apps, whose rules Windows makes by itself.
    `rules` is the rule strings; left out, they are read from the machine.

    Left out of the count: Relay's own rules and the programs the hold lets
    out on purpose, rules that reach only the local network, rules for DNS
    alone (the hold's own block beats them), and ICMP and the like.
    """
    if rules is None:
        rules = []
        for path in FW_RULES:
            rules.extend((values_of(path) or {}).values())
    ours = {os.path.normcase(os.path.normpath(p))
            for p in (carriers_of_a_reconnect() if carriers is None
                      else carriers)}
    counts, packaged = {}, 0
    for text in rules:
        f = parse_rule(text)
        if (_first(f, 'Dir') != 'Out' or _first(f, 'Action') != 'Allow'
                or _first(f, 'Active').upper() != 'TRUE'):
            continue
        if _first(f, 'EmbedCtxt') == KILL_GROUP:
            continue
        if _first(f, 'Protocol') not in ('', '6', '17'):
            continue
        ports = f.get('RPort') or []
        if ports and all(p == '53' for p in ports) and not f.get('RPort2_10'):
            continue
        remote = [v for name in ('RA4', 'RA6', 'RA42', 'RA62')
                  for v in f.get(name) or ()]
        if remote and all(_stays_local(v) for v in remote):
            continue
        app = _first(f, 'App')
        if not app and not f.get('Svc'):
            # No program named: a Store app's rule (by package), or a rule
            # for every program, which is the same leak under no name.
            packaged += 1
            continue
        # A rule for a service alone is a rule for the svchost.exe it runs in.
        path = os.path.normcase(os.path.normpath(os.path.expandvars(
            app or 'svchost.exe')))
        if path in ours:
            continue
        name = os.path.basename(path) or path
        counts[name] = counts.get(name, 0) + 1
    programs = sorted(counts, key=lambda n: (-counts[n], n))
    return {'programs': programs, 'packaged': packaged}


def _first(fields, name):
    return (fields.get(name) or [''])[0]


def _listed(names):
    return (', '.join(names[:-1]) + ' and ' + names[-1]
            if len(names) > 1 else ''.join(names))


def lock_state(values_of=_hklm, rules=None, carriers=None):
    """What the window shows for the lock, asked of the machine each time.

      on        the hold in place is the lock's
      problems  sentences for what keeps a lock that is on from holding as
                placed: the firewall off or set back to Allow on a profile,
                or a hold placed for another copy of Relay
      leaks     a sentence for what a lock that is on is not holding on
                this machine - programs with allow rules of their own - or
                ''.
      leakCount how many programs that is, Store apps apart
      deep      the filters below Windows Firewall are under the hold
                (hold.py). They hold what the firewall's own rules let out
                and do not care whether a profile's firewall is on - so with
                them in place neither of those is a problem or a leak, and
                neither is said.

    Never "holding" on the strength of a setting: with either list
    non-empty the window has to say so wherever it says the lock is on.
    """
    on = lock_on(values_of)
    deep = on and deep_held(values_of)
    problems = []
    if on:
        for name, what in ([] if deep else profile_gaps(values_of)):
            problems.append(
                f'Windows Firewall is turned off for the {name} profile, so '
                'nothing is held there.' if what == 'off' else
                f'The {name} profile was set back to allow outbound traffic '
                'by something other than Relay, so nothing is held there.')
        stale = lock_stale(values_of, carriers)
        if stale:
            problems.append(
                'The lock was placed for another copy of Relay, and it does '
                'not let ' + _listed([os.path.basename(p) for p in stale[:3]])
                + ' out - so this copy may not be able to connect. Turn the '
                'lock off and on again.')
    # Only of a lock that is on without them: before it is turned on there
    # is no telling whether the deeper filters will take, and a list of
    # programs it "would not hold" would be wrong on every machine they do.
    found = (lock_leaks(rules, carriers, values_of) if on and not deep
             else {'programs': [], 'packaged': 0})
    names, packaged = found['programs'], found['packaged']
    said = ''
    if names or packaged:
        who = []
        if names:
            more = len(names) - 3
            who.append(_listed(names[:3] + ([f'{more} more'] if more > 0
                                            else [])))
        if packaged:
            who.append(f'{packaged} Store app rule'
                       + ('' if packaged == 1 else 's'))
        said = ('Not held: ' + ', plus '.join(who) + '. These have allow '
                'rules of their own in Windows Firewall, which this lock '
                'does not override - they reach the internet directly.')
    return {'on': on, 'problems': problems, 'leaks': said,
            'leakCount': len(names), 'deep': deep}


def explain(error):
    """One sentence for a failure this module raised, or None."""
    text = str(error)
    kind, _, detail = text.partition(':')
    detail = detail.strip()
    if kind == 'tun-missing':
        return ('sing-box.exe is not beside Relay, so there is no adapter to '
                'bring up. Use the proxy setting instead.')
    if kind == 'tun-refused':
        return ('Windows was not given administrator approval, so the adapter '
                'was not brought up.')
    if kind == 'tun-failed':
        return ('The network adapter did not come up'
                + (f': {detail[:200]}' if detail else '.'))
    return None


class Tun:
    """One adapter at a time, and always able to say whether it is up."""

    def __init__(self, alive):
        # The worker's own liveness check, passed in rather than imported:
        # it is the one that knows a dead process from a held handle.
        self.alive = alive
        self.dir = os.path.join(paths.STATE_DIR, 'tun')
        # What the last lifting said when it left something held (_lift).
        self.release_said = ''

    def _path(self, name):
        return os.path.join(self.dir, name)

    def _remove(self, *names):
        for name in names:
            try:
                os.remove(self._path(name))
            except OSError:
                pass

    def _read(self, name):
        try:
            with open(self._path(name), encoding='utf-8-sig',
                      errors='replace') as f:
                return f.read().strip()
        except OSError:
            return ''

    def _pid(self):
        try:
            return int(self._read('sing-box.pid') or 0)
        except ValueError:
            return 0

    def record(self):
        """What was started, and for which port - or None."""
        try:
            with open(self._path('state.json'), encoding='utf-8') as f:
                rec = json.load(f)
            return rec if isinstance(rec, dict) else None
        except (OSError, ValueError):
            return None

    def running(self):
        rec = self.record()
        if not rec:
            return None
        if os.path.exists(self._path('done')):
            return None
        return rec if self.alive(self._pid()) else None

    def engaged_for(self, port):
        """Up, and carrying traffic to this port. Another copy's adapter, on
        another port, is somebody's live connection and not ours to touch."""
        rec = self.running()
        return bool(rec and rec.get('port') == port)

    # -- up ------------------------------------------------------------------

    @staticmethod
    def fingerprint(port, own=(), carriers=(), split_rules=None, **_):
        """What decides whether a running adapter is the one a connection
        wants: everything in its configuration except the exit address it
        routes around, which changes with every exit and is covered by the
        process rule anyway (see Engine._engage)."""
        cfg = build_config(port, (), own, carriers, None,
                           split_rules=split_rules, line_resolver=None)
        text = json.dumps(cfg, sort_keys=True)
        return hashlib.sha256(text.encode('utf-8')).hexdigest()

    def same_config(self, port, **want):
        rec = self.record() or {}
        return rec.get('fingerprint') == self.fingerprint(port, **want)

    def rewatch(self, pid):
        """A new worker on the same port: the running script watches it
        from now on, and stops saying traffic is held."""
        try:
            with open(self._path('watch'), 'w', encoding='ascii') as f:
                f.write(str(int(pid or 0)))
        except OSError:
            return False
        rec = self.record() or {}
        rec['watch'] = pid
        try:
            with open(self._path('state.json'), 'w', encoding='utf-8') as f:
                json.dump(rec, f)
        except OSError:
            pass
        return True

    def set_hold(self, on):
        """The kill switch, as the running script reads it: with the `hold`
        file there, the worker going away leaves the adapter up."""
        if on:
            try:
                os.makedirs(self.dir, exist_ok=True)
                with open(self._path('hold'), 'w', encoding='ascii') as f:
                    f.write('hold')
            except OSError:
                return False
        else:
            self._remove('hold')
        return True

    def held(self):
        """Whether the script has said the worker went and it is holding."""
        return os.path.exists(self._path('held'))

    def start(self, port, keep=(), watch=None, own=(), carriers=(),
              split_rules=None, hold=False, config=None):
        """Bring the adapter up, carrying traffic to the worker on `port`.

        Or, given `config`, with that whole sing-box configuration instead:
        the Configs section's, whose own outbounds carry the traffic and
        whose mixed inbound is on `port`. Everything else - the elevation,
        the watch, the kill switch's hold - is the same either way.
        """
        exe = paths.singbox_exe()
        if not exe:
            raise RuntimeError('tun-missing: sing-box.exe was not found')
        self.stop()
        os.makedirs(self.dir, exist_ok=True)
        self._remove('ready', 'failed', 'stop', 'done', 'sing-box.pid',
                     'sing-box.out', 'sing-box.err', 'sing-box.log',
                     'held', 'watch', 'config.json', 'run.ps1', 'stopped-how')
        self.set_hold(hold)

        # ensure_ascii, so the text is the same bytes whatever PowerShell 5.1
        # makes of the script's encoding - a path with a Persian user name in
        # it comes out the other side unchanged.
        if config is not None:
            built = dict(config)
            built['log'] = dict(built.get('log') or {},
                                output=self._path('sing-box.log'))
            fingerprint = 'configs:' + hashlib.sha256(json.dumps(
                built, sort_keys=True).encode('utf-8')).hexdigest()
        else:
            built = build_config(port, keep, own, carriers,
                                 self._path('sing-box.log'),
                                 split_rules=split_rules,
                                 line_resolver=line_dns_checked()
                                 if split_rules else None)
            fingerprint = self.fingerprint(port, own=own, carriers=carriers,
                                           split_rules=split_rules)
        config = json.dumps(built, ensure_ascii=True)

        wrapper = KILL_PS + STOP_PS + WRAPPER.format(
            exe=_ps_string(exe),
            allow=_ps_list(carriers_of_a_reconnect()),
            deep=_ps_string(kill_switch_plan(carriers_of_a_reconnect())),
            ui=int(os.getpid()),
            out=_ps_string(self._path('sing-box.out')),
            err=_ps_string(self._path('sing-box.err')),
            pidf=_ps_string(self._path('sing-box.pid')),
            ready=_ps_string(self._path('ready')),
            failed=_ps_string(self._path('failed')),
            stop=_ps_string(self._path('stop')),
            done=_ps_string(self._path('done')),
            howf=_ps_string(self._path('stopped-how')),
            nic=_ps_string(ADAPTER),
            watch=int(watch or 0),
            holdf=_ps_string(self._path('hold')),
            held=_ps_string(self._path('held')),
            watchf=_ps_string(self._path('watch')),
            config=_ps_string(config),
            startup=STARTUP_SECONDS)

        with open(self._path('state.json'), 'w', encoding='utf-8') as f:
            json.dump({'port': port, 'watch': watch, 'since': time.time(),
                       'fingerprint': fingerprint}, f)

        # Hash-checked by the elevated side before it runs (sweep.elevated).
        script, script_path = elevated(wrapper, self.dir, 'run')
        if is_admin():
            # Already elevated: no prompt to wait for. Its own process group
            # and no console, so it outlives this window when the setting
            # says the connection should.
            subprocess.Popen(
                ['powershell'] + script, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW | 0x200)
        else:
            raise_it = ('Start-Process powershell -Verb RunAs '
                        '-WindowStyle Hidden -ArgumentList ' + _ps_array(script))
            try:
                done = subprocess.run(
                    ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                     '-Command', raise_it],
                    capture_output=True, text=True, timeout=300,
                    creationflags=CREATE_NO_WINDOW)
            except (OSError, subprocess.SubprocessError) as e:
                discard(script_path)
                self._remove('state.json')
                raise RuntimeError(f'tun-failed: could not ask for elevation: {e}')
            if done.returncode != 0:
                # The one that actually happens: the UAC prompt was dismissed.
                discard(script_path)
                self._remove('state.json')
                raise RuntimeError('tun-refused: administrator rights were refused')

        deadline = time.time() + STARTUP_SECONDS + 10
        while time.time() < deadline:
            if os.path.exists(self._path('ready')):
                return self.record()
            if os.path.exists(self._path('done')):
                break
            time.sleep(0.25)
        said = self._why()
        self.stop()
        raise RuntimeError(f'tun-failed: {said or "it did not come up in time"}')

    def _why(self):
        """What went wrong, from whichever of the three files has it."""
        said = self._read('failed')
        for name in ('sing-box.err', 'sing-box.log'):
            tail = self._read(name)
            if tail:
                last = [line for line in tail.splitlines() if line.strip()][-1:]
                if last:
                    said = f'{said} - {last[0]}' if said else last[0]
                    break
        return said[:300]

    # -- down ----------------------------------------------------------------

    def stop(self, wait=STOP_SECONDS):
        """Take the adapter down if it is up, and forget it either way.

        Says whether it was up, which is not the same as whether there were
        files to forget: a script that ended by itself leaves its record
        behind with nothing running."""
        pid = self._pid()
        was_up = bool(pid and self.alive(pid))
        if was_up and not os.path.exists(self._path('done')):
            began = time.time()
            try:
                with open(self._path('stop'), 'w', encoding='ascii') as f:
                    f.write('stop')
            except OSError:
                pass
            deadline = time.time() + wait
            while time.time() < deadline:
                if os.path.exists(self._path('done')) or not self.alive(pid):
                    break
                time.sleep(0.1)
            killed = False
            if self.alive(pid):
                # The script is gone and sing-box is not. Left like that, the
                # whole machine stays pointed at a worker that may be about to
                # stop - so it is ended directly, which needs the same rights
                # it was started with.
                killed = True
                self._kill(pid)
            self._log_stop(time.time() - began, killed)
        self._remove('state.json', 'stop', 'ready', 'sing-box.pid', 'hold',
                     'held', 'watch')
        return was_up

    def _log_stop(self, seconds, killed):
        """One line per disconnect in stop.log: how long it took and how
        sing-box left (the script writes `asked` when it went on Ctrl-C,
        `forced` when it had to be ended, and this adds `killed` when even the
        script could not). A disconnect that feels slow is then a number to
        read rather than a feeling. Kept short; never allowed to fail."""
        try:
            how = 'killed' if killed else (self._read('stopped-how') or '?').strip()
            path = self._path('stop.log')
            try:
                with open(path, encoding='utf-8') as f:
                    lines = f.read().splitlines()[-49:]
            except OSError:
                lines = []
            lines.append(f'{time.strftime("%Y-%m-%d %H:%M:%S")}  '
                         f'{seconds:.1f}s  {how}')
            with open(path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(lines) + '\n')
        except Exception:
            pass

    def _kill(self, pid):
        argv = ['/F', '/PID', str(int(pid))]
        try:
            if is_admin():
                subprocess.run(['taskkill'] + argv, capture_output=True,
                               timeout=15, creationflags=CREATE_NO_WINDOW)
            else:
                subprocess.run(
                    ['powershell', '-NoProfile', '-Command',
                     'Start-Process taskkill -Verb RunAs -WindowStyle Hidden '
                     '-ArgumentList ' + _ps_array(argv)],
                    capture_output=True, timeout=300,
                    creationflags=CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass

    def held_by_firewall(self):
        return firewall_held()

    def locked(self):
        return lock_on()

    def held_by_kill_switch(self):
        """A firewall hold that is the kill switch's - left when sing-box
        went by itself, and let go by the next connection, Disconnect or
        Relay opening again. The lock's hold is none of those things'."""
        return firewall_held() and not lock_on()

    def ended_by_itself(self):
        """The script finished without being asked: a record still here, its
        done file written, and no stop file of ours. stop() writes the stop
        file first and removes the record last, so a stop in progress is
        never mistaken for this."""
        return bool(self.record()
                    and os.path.exists(self._path('done'))
                    and not os.path.exists(self._path('stop')))

    def _elevated_and_wait(self, body, stem, prelude=None):
        """Run KILL_PS and `body` elevated, and wait for it to finish: one
        UAC prompt from an unelevated window. Refused, nothing ran."""
        script, script_path = elevated((KILL_PS if prelude is None else prelude)
                                       + body, self.dir, stem)
        try:
            if is_admin():
                subprocess.run(['powershell'] + script, capture_output=True,
                               timeout=120, creationflags=CREATE_NO_WINDOW)
            else:
                # -Wait, unlike the adapter's start: the answer to "is it
                # lifted" is only true once the elevated side has finished.
                subprocess.run(
                    ['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                     '-Command',
                     'Start-Process powershell -Verb RunAs -Wait '
                     '-WindowStyle Hidden -ArgumentList ' + _ps_array(script)],
                    capture_output=True, text=True, timeout=300,
                    creationflags=CREATE_NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass
        discard(script_path)

    def release_firewall(self, force=False):
        """Lift a firewall hold (KILL_PS) and put the profiles back as they
        were. Needs administrator rights, so from an unelevated window it is
        one UAC prompt. True when nothing is held any more - False when the
        prompt was refused, and the machine stays as it was.

        And False, with nothing asked and nothing changed, when the hold is
        the lock's: every caller but set_lock is something that used to mean
        "let go" - the next connection, Disconnect, quitting, Relay opening
        again - and none of them lets go of the lock. Refused here rather
        than at each of them, so one that is added later cannot forget."""
        if not firewall_held():
            return True
        if lock_on() and not force:
            return False
        self._lift('release')
        return not firewall_held()

    def reset_network(self):
        """Settings → Reset network (RESET_PS). (ok, said): said is what
        to tell the person - 'cancelled' when the prompt was refused, else
        the script's own lines. ok is read back from the machine: nothing of
        Relay's still held."""
        os.makedirs(self.dir, exist_ok=True)
        name = 'reset.said'
        self._remove(name)
        self._elevated_and_wait(reset_script(self._path(name)), 'reset',
                                prelude='')
        lines = [x.strip() for x in self._read(name).splitlines() if x.strip()]
        self._remove(name)
        if not lines:
            return False, 'cancelled'
        if lines[0] == 'begun':
            return False, 'It stopped partway. Try it again.'
        rest = '\n'.join(lines[1:])
        if lines[0] != 'ok':
            return False, rest or 'Windows would not do it.'
        if firewall_held():
            return False, (rest + '\n' if rest else '') + 'Something of the hold is still there.'
        return True, rest

    def _lift(self, stem):
        """Run the lifting elevated and wait. What it said when something
        is still held - the hold below the firewall would not go - or ''.
        Kept in release_said too, for whoever asked through
        release_firewall and has only a yes or no back."""
        os.makedirs(self.dir, exist_ok=True)
        name = stem + '.said'
        self._remove(name)
        self._elevated_and_wait(
            LIFT.format(said=_ps_string(self._path(name))), stem)
        said = self._read(name)
        self._remove(name)
        self.release_said = '' if said in ('ok', '') else said
        return self.release_said

    def set_lock(self, on, programs=None):
        """Turn "internet only through Relay" on or off. (ok, said).

        On: the hold is placed now, as the lock's (KILL_PS, -Lock), letting
        out `programs` (carriers_of_a_reconnect() unless given) and whatever
        goes through the adapter. Placed again over a lock that is already
        on, it is made afresh for the programs this copy runs as. `said` is
        what the elevated side reported: '' when it holds, the reason when
        the firewall would not hold or is turned off for a profile - and ok
        is whether the lock is on afterwards, read back from the machine,
        not whether the script was run.

        Off: the hold is lifted and the profiles are put back exactly as
        they were saved. ok is whether nothing is held any more.

        One UAC prompt either way from an unelevated window; refused,
        nothing changed and said says so.
        """
        if not on:
            said = ''
            if firewall_held():
                said = self._lift('unlock')
            if firewall_held():
                # Run and refused by Windows is not the same news as never
                # having been let run.
                return False, (said[:1].upper() + said[1:] + '.' if said else
                               'Windows was not given administrator approval, '
                               'so the lock is still on.')
            return True, ''
        os.makedirs(self.dir, exist_ok=True)
        self._remove('lock.said')
        allow = carriers_of_a_reconnect() if programs is None else programs
        self._elevated_and_wait(LOCK_ON.format(
            allow=_ps_list(allow),
            deep=_ps_string(deep_plan(allow, lock=True)),
            said=_ps_string(self._path('lock.said'))), 'lock')
        said = self._read('lock.said')
        self._remove('lock.said')
        # '' is a script that never ran (the prompt was refused), 'begun'
        # one that started and never said how it went, 'ok' one with
        # nothing to say; anything else is what it found.
        if not lock_on():
            if not said:
                return False, ('Windows was not given administrator approval, '
                               'so the lock was not placed.')
            if said in ('ok', 'begun'):
                return False, 'Windows did not place the lock.'
            return False, said
        if not said:
            # On already, and nothing was let run: it is as it was.
            return True, ''
        if said == 'begun':
            # Stopped partway. On, since the machine says so - but not
            # "placed, with nothing to say".
            return True, ('Windows did not finish placing the lock, so it '
                          'may not be holding everything. Turn it off and on '
                          'again.')
        return True, ('' if said == 'ok' else said)

    def tidy(self):
        """After a crash: an adapter whose worker is gone is wreckage.

        The script normally sees to this itself. This is for the case where
        the script was killed too, and its files are all that is left."""
        rec = self.record()
        if rec and not self.alive(rec.get('watch') or 0):
            return self.stop()
        return False
