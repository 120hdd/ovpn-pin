#!/usr/bin/env python3
"""Read the sing-box configuration tunnel mode would run, without running it.

    python app/tun-test.py

The adapter itself needs administrator rights and a real connection, so it
is not something a test can bring up. What can be held still is the part
that decides whether the machine survives it: that the exit and the tunnel
client are routed around the adapter rather than into it, that UDP is
refused, that DNS goes where it should, and that the script handed to an
elevated PowerShell quotes what it is given.
"""
import inspect
import ipaddress
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hold                                                  # noqa: E402
import tun                                                   # noqa: E402


def rule_with(rules, key):
    return [r for r in rules if key in r]


def test_exit_is_routed_around_the_adapter():
    cfg = tun.build_config(8877, keep=['62.197.149.105', '127.0.0.1:9091',
                                       '10.1.2.3', 'not an address', None])
    excluded = cfg['inbounds'][0]['route_exclude_address']
    assert '62.197.149.105/32' in excluded, excluded
    # A tunnel's local end, a private address and junk are not routes.
    assert not [x for x in excluded if x.startswith('127.')], excluded
    assert '10.1.2.3/32' not in excluded, excluded
    for net in tun.LOCAL_NETS:
        assert net in excluded, net
    # The adapter's own subnet must not be among the things routed around.
    own = ipaddress.ip_network(tun.ADDRESS, strict=False)
    assert not any(own.overlaps(ipaddress.ip_network(n)) for n in excluded)


def test_traffic_goes_to_the_worker():
    cfg = tun.build_config(9050)
    proxy = [o for o in cfg['outbounds'] if o['tag'] == 'proxy'][0]
    assert proxy['type'] == 'socks' and proxy['server'] == '127.0.0.1'
    assert proxy['server_port'] == 9050
    assert cfg['route']['final'] == 'proxy'
    assert cfg['route']['auto_detect_interface'] is True
    tun_in = cfg['inbounds'][0]
    assert tun_in['auto_route'] and tun_in['strict_route']
    assert tun_in['interface_name'] == tun.ADAPTER


def test_udp_refused_after_dns():
    rules = tun.build_config(8877)['route']['rules']
    dns = rules.index([r for r in rules if r.get('action') == 'hijack-dns'][0])
    udp = rules.index([r for r in rules if r.get('network') == 'udp'][0])
    assert rules[udp]['action'] == 'reject'
    assert dns < udp, 'DNS has to be answered before UDP is refused'


def test_own_and_carriers_go_straight_out():
    me = r'C:\Program Files\Relay\Relay.exe'
    gost = r'C:\Program Files\Relay\gost.exe'
    cfg = tun.build_config(8877, own=[me], carriers=[gost, None])
    rules = cfg['route']['rules']
    straight = rule_with(rules, 'process_path_regex')
    assert len(straight) == 1 and straight[0]['outbound'] == 'direct'
    patterns = straight[0]['process_path_regex']
    assert len(patterns) == 2
    # Before UDP is refused, so this app's own UDP is not.
    assert rules.index(straight[0]) < rules.index(
        [r for r in rules if r.get('network') == 'udp'][0])
    # Case-insensitive, and anchored: Relay.exe.bak is somebody else.
    rx = re.compile(patterns[0].replace('(?i)', ''), re.I)
    assert rx.match(me.lower())
    assert not rx.match(me + '.bak')
    # gost's DNS is asked directly, or it would wait on itself.
    dns_rules = cfg['dns']['rules']
    assert len(dns_rules) == 1 and dns_rules[0]['server'] == 'dns-direct'
    assert len(dns_rules[0]['process_path_regex']) == 1
    assert cfg['dns']['final'] == 'dns-remote'
    remote = [s for s in cfg['dns']['servers'] if s['tag'] == 'dns-remote'][0]
    assert remote['detour'] == 'proxy'
    assert cfg['dns']['strategy'] == 'ipv4_only'


def test_no_carriers_no_dns_rule():
    cfg = tun.build_config(8877)
    assert cfg['dns']['rules'] == []
    assert not rule_with(cfg['route']['rules'], 'process_path_regex')


def test_wrapper_quotes_what_it_is_given():
    config = json.dumps(tun.build_config(8877, own=[r"C:\Users\O’Brien\x.exe"]))
    text = tun.WRAPPER.format(
        exe=tun._ps_string(r"C:\Users\O'Brien\Relay\sing-box.exe"),
        ui=99, out="'o'", err="'e'", pidf="'p'", ready="'r'", failed="'f'",
        stop="'s'", done="'d'", howf="'x'", nic="'RelayTun'", watch=1234, startup=25,
        holdf="'h'", held="'hd'", watchf="'w'",
        allow=tun._ps_list([r"C:\Users\O'Brien\Relay\Relay.exe"]),
        deep=tun._ps_string(tun.deep_plan(
            [r"C:\Users\O'Brien\Relay\Relay.exe"])),
        config=tun._ps_string(config))
    assert r"$allow  = @('C:\Users\O''Brien\Relay\Relay.exe')" in text
    # The hold below the firewall travels the same way: a plan in a quoted
    # string, with the same program in it.
    assert "$deep   = 'block\t" in text
    assert r"|app|C:\Users\O''Brien\Relay\Relay.exe" in text
    assert "O''Brien" in text
    # The configuration travels inside the (hash-checked) script, and the
    # elevated side writes it - BOM-less, admin-only, CreateNew - where an
    # ordinary user cannot swap it before sing-box reads it.
    assert 'UTF8Encoding $false' in text
    assert '[IO.FileMode]::CreateNew' in text
    assert "SetAccessRuleProtection($true, $false)" in text
    assert '$ui     = 99' in text
    # ensure_ascii: the configuration is pure ASCII on sing-box's stdin.
    assert r'O\u2019Brien' in text
    assert '$watch  = 1234' in text
    # Every brace that PowerShell needs survived str.format.
    assert text.count('{') == text.count('}')


def test_sing_box_is_asked_to_leave_before_it_is_ended():
    # Stopped with a console break, which it answers by closing its adapter,
    # routes and filters itself; ended by force only when it does not. The
    # break is Ctrl-Break, not Ctrl-C: Ctrl-C was measured doing nothing for
    # a process whose parent had it switched off.
    s, w = tun.STOP_PS, tun.WRAPPER
    assert 'GenerateConsoleCtrlEvent(1, 0)' in s and 'CTRL_BREAK' in s
    assert 'GenerateConsoleCtrlEvent(0' not in s
    # The sender must swallow the signal itself or it would end with sing-box.
    assert 'SetConsoleCtrlHandler(swallow, true)' in s
    assert "Stop-Process -Id $box.Id -Force" in s and "return 'forced'" in s
    # It is the wrapper's way of stopping, and says how it went.
    assert 'Stop-RelayBox $box 3000' in w and 'stopped-how' not in w
    assert "Set-Content -LiteralPath $howf -Value $how" in w
    # Compiled while sing-box is starting, not when somebody has pressed
    # Disconnect.
    assert w.index('Initialize-RelayCtrl') < w.index('$up = $false')
    # The stop file is looked for five times a second, not once.
    assert 'for ($i = 0; $i -lt 5 -and -not (Test-Path -LiteralPath $stop); $i++)' in w
    assert 'Start-Sleep -Milliseconds 1000' not in w
    # STOP_PS is raw text (C# braces): it must not be put through format.
    assert '{0}' not in s


def test_a_disconnect_leaves_a_line_in_stop_log():
    with tempfile.TemporaryDirectory() as d:
        t = tun.Tun(lambda pid: False)
        t.dir = d
        with open(os.path.join(d, 'stopped-how'), 'w') as f:
            f.write('asked\n')
        t._log_stop(0.4, False)
        t._log_stop(8.2, True)
        lines = open(os.path.join(d, 'stop.log'), encoding='utf-8').read().splitlines()
        assert len(lines) == 2, lines
        assert lines[0].endswith('0.4s  asked') and lines[1].endswith('8.2s  killed'), lines
        for i in range(80):
            t._log_stop(1.0, False)
        assert len(open(os.path.join(d, 'stop.log'), encoding='utf-8').read().splitlines()) == 50


def test_the_kill_switch_is_a_file_the_script_reads():
    # With the hold file there, the worker dying leaves the adapter up and
    # says so in `held`; a pid in `watch` is the next worker to watch.
    w = tun.WRAPPER
    hold_at = w.index('Test-Path -LiteralPath $holdf')
    assert w.index('Set-Content -LiteralPath $held') > hold_at
    assert 'Test-Path -LiteralPath $watchf' in w
    # The window going does not end the hold any more - it is only said.
    assert 'went away while holding traffic' not in w
    assert 'stays held until Relay opens again' in w
    gone = w.index('$watch -eq 0 -and $uiGone')
    assert 'break' not in w[gone:w.index('if (-not $up)', gone)]
    # sing-box going by itself, with the hold on, hands the hold to the
    # firewall - and only once the adapter had been up.
    exited = w.index('if ($box.HasExited)')
    assert w.index('$up -and (Test-Path -LiteralPath $holdf)', exited) \
        < w.index('Block-RelayOutbound -Programs $allow -Deep $deep', exited)
    # A leftover firewall hold is lifted only once the new adapter is up.
    assert w.index('Unblock-RelayOutbound') > w.index('if ($seen)')
    assert w.index('Unblock-RelayOutbound') < w.index("-Value 'up'")
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        t = tun.Tun(lambda pid: False)
        t.dir = d
        assert t.set_hold(True) and os.path.exists(os.path.join(d, 'hold'))
        assert t.set_hold(True)
        t.set_hold(False)
        assert not os.path.exists(os.path.join(d, 'hold'))
        with open(os.path.join(d, 'state.json'), 'w') as f:
            json.dump({'port': 8877, 'watch': 1,
                       'fingerprint': tun.Tun.fingerprint(8877, own=['a'])}, f)
        assert t.same_config(8877, own=['a'], keep=['8.8.8.8'])
        assert not t.same_config(8877, own=['b'])
        assert not t.same_config(9000, own=['a'])
        t.rewatch(4321)
        with open(os.path.join(d, 'watch')) as f:
            assert f.read() == '4321'
        assert t.record()['watch'] == 4321


def test_the_firewall_hold_puts_back_what_it_found():
    # (Past hold.py's part, which comes first and is read in its own test.)
    k = tun.KILL_PS[len(hold.HOLD_PS):]
    # What the profiles said is saved once, before anything is changed, and
    # under HKLM - not in a folder this user can write.
    assert "HKLM:\\SOFTWARE\\Relay\\KillSwitch" in k
    save = k.index('New-ItemProperty')
    assert save < k.index('-DefaultOutboundAction Block')
    assert k.index('if (-not (Test-Path -LiteralPath $RelayKillKey))') < save
    # Outbound blocked on every profile; only the reconnect's programs and
    # the local network allowed; DNS blocked even to the local network.
    assert 'Set-NetFirewallProfile -Profile Domain, Private, Public ' \
           '-DefaultOutboundAction Block' in k
    assert '-Action Allow -Program $prog' in k
    assert "'192.168.0.0/16'" in k
    # Two for the kill switch's hold and two for the lock's, which leave the
    # adapter's address out (see the lock's test below).
    assert k.count('-RemotePort 53') == 4
    assert k.count('-RemotePort 53 -ErrorAction Stop') == 2
    # Put back: only a value the firewall knows, else NotConfigured, and
    # the rules go by their group.
    # A block that fails halfway is undone, key and all: the key is what
    # firewall_held() reads, and it must never say "held" when nothing is.
    block = k[k.index('function Block-RelayOutbound'):
              k.index('function Unblock-RelayOutbound')]
    failed = block[block.index('} catch {', block.index('New-Item -Path')):]
    assert failed.index('Unblock-RelayOutbound') < failed.index('return')
    unblock = k[k.index('function Unblock-RelayOutbound'):]
    assert "-notin 'Allow', 'Block', 'NotConfigured'" in unblock
    assert 'Remove-NetFirewallRule -Group $RelayKillGroup' in unblock
    assert tun.KILL_GROUP in k and tun.KILL_KEY in k.replace('HKLM:\\', '')
    assert tun.KILL_GROUP == 'Relay kill switch'
    assert tun.KILL_KEY == 'SOFTWARE\\Relay\\KillSwitch'
    # The key the block saves the profiles into is never removed by the
    # block itself. A "legacy" key with the same path once was: the lock's
    # Lock value then had no key to go into, the lock never came on, and
    # the profiles were left blocking with nothing on record to put back.
    assert not hasattr(tun, 'LEGACY_KILL_KEY')
    assert 'Legacy' not in k
    assert 'Remove-RelayKillKey' not in block
    assert 'Remove-Item' not in block
    assert 'Remove-RelayKillKey' in unblock
    assert unblock.index('Set-NetFirewallProfile') \
        < unblock.index('Remove-RelayKillKey')
    # Nothing of the copy this was taken from is left in the script.
    assert 'Mirage' not in k and 'mirage' not in k
    # The programs it lets out are this app and what carries a reconnect.
    allowed = [os.path.normcase(p) for p in tun.carriers_of_a_reconnect()]
    assert os.path.normcase(os.path.normpath(sys.executable)) in allowed


def _in_any(addr, ranges):
    """Whether an address falls in a list of firewall ranges or subnets."""
    a = ipaddress.ip_address(addr)
    for r in ranges:
        if '-' in r:
            lo, hi = (ipaddress.ip_address(x) for x in r.split('-'))
            if lo.version == a.version and lo <= a <= hi:
                return True
        elif a in ipaddress.ip_network(r):
            return True
    return False


def test_the_lock_is_the_hold_kept_in_place():
    k, w = tun.KILL_PS, tun.WRAPPER
    block = k[k.index('function Block-RelayOutbound'):
              k.index('function Unblock-RelayOutbound')]
    unblock = k[k.index('function Unblock-RelayOutbound'):]
    # The same block, asked for as the lock's - and a block made while the
    # lock is on is the lock's whoever asks, before anything else is done.
    assert 'param([string[]] $Programs, [switch] $Lock, [string] $Deep)' in block
    assert block.index('if (-not $Lock -and (Test-RelayLock)) '
                       '{ $Lock = $true }') < block.index('try {')
    # "Locked" is one value in the hold's own key, written last: after the
    # profiles are blocking, so it is never there with nothing held, and the
    # key - made by the block - goes with whatever undoes it.
    said = block.index("-Name Lock -Value '1'")
    assert said > block.index('-DefaultOutboundAction Block')
    assert said < block.index('} catch {', block.index('New-Item -Path'))
    assert '$RelayKillKey -Name Lock' in block.replace('-LiteralPath ', '')
    assert "[string]$k.Lock -eq '1'" in k
    assert 'Remove-RelayKillKey' in unblock
    assert 'Remove-Item -LiteralPath $RelayKillKey -Recurse' in k[
        k.index('function Remove-RelayKillKey'):
        k.index('function Block-RelayOutbound')]
    assert 'Test-RelayLock' not in unblock, 'lifting is lifting'
    assert tun.LOCK_VALUE == 'Lock' and tun.LOCK_PROGRAMS == 'Programs'
    assert '-Name Programs' in block

    # The hold is not lifted for a connection: what the adapter carries
    # passes it by the adapter's own address, which is tun.ADDRESS.
    addr = tun.ADDRESS.split('/')[0]
    assert f"$RelayTunAddress = '{addr}'" in k
    rule = block.index('-Action Allow -LocalAddress $RelayTunAddress')
    assert rule < block.index('-DefaultOutboundAction Block'), \
        'in place before the profiles change, not after'
    # Only where outbound was allowed before: a machine already kept on a
    # list of allowed programs is not opened to every program by it.
    assert "[string]$saved.$_ -ne 'Block'" in block
    assert '-LocalAddress $RelayTunAddress -Profile $open' in block
    assert block.index('if ($open.Count)') < rule

    # DNS stays blocked everywhere but on the adapter's subnet, so a lookup
    # into the adapter passes and one to the router does not.
    assert block.count('-RemotePort 53 -LocalAddress $RelayOffAdapter') == 2
    listed = k[k.index('$RelayOffAdapter = @(') + len('$RelayOffAdapter = @('):]
    ranges = [r.strip().strip("'") for r in listed[:listed.index(')')].split(',')]
    net = ipaddress.ip_network(tun.ADDRESS, strict=False)
    for inside in net:
        assert not _in_any(str(inside), ranges), inside
    for outside in ('192.168.1.5', '10.0.0.7', '172.20.1.1', '100.64.0.9',
                    '169.254.3.3', '8.8.8.8', '198.17.255.255', '198.18.0.4',
                    '198.19.0.1', '223.255.255.254', 'fe80::1', 'fd00::5',
                    '2a01:4f8::1'):
        assert _in_any(outside, ranges), outside

    # The script that runs the adapter leaves the lock's hold alone: it does
    # not lift it when the adapter comes up...
    seen = w.index('if ($seen)')
    guard = w.index('if (-not (Test-RelayLock)) {{', seen)
    assert guard < w.index('Unblock-RelayOutbound') < w.index("-Value 'up'")
    assert w.count('Unblock-RelayOutbound') == 1
    # ...and does not make it again when the adapter goes: a block that
    # failed halfway undoes itself, which must not be how a lock comes off.
    exited = w.index('if ($box.HasExited)')
    locked = w.index('if (Test-RelayLock) {{', exited)
    assert locked < w.index('}} elseif ($up -and (Test-Path -LiteralPath $holdf))',
                            exited) < w.index('Block-RelayOutbound -Programs $allow')
    assert w.count('Block-RelayOutbound') == 1
    assert 'the lock is turned off' in w[locked:w.index('}} elseif', locked)]

    # Placing it: the block's own words go to a file, and the paths are
    # quoted like everything else handed to an elevated PowerShell.
    text = tun.LOCK_ON.format(
        allow=tun._ps_list([r"C:\Users\O'Brien\Relay\Relay.exe"]),
        deep=tun._ps_string(tun.deep_plan(
            [r"C:\Users\O'Brien\Relay\Relay.exe"], lock=True)),
        said=tun._ps_string(r"C:\Users\O'Brien\state\lock.said"))
    assert ("Block-RelayOutbound -Programs "
            r"@('C:\Users\O''Brien\Relay\Relay.exe') -Lock -Deep 'block"
            ) in text
    assert r"-LiteralPath 'C:\Users\O''Brien\state\lock.said'" in text
    assert text.count('{') == text.count('}')


def _machine(held=None, profiles=None, rules=(), mark=None):
    """A registry to read the lock off: the hold's key, the word of the
    filters under it, the three profiles and the firewall's rules, as
    tun._hklm would return them."""
    profiles = profiles or {}

    def values_of(path):
        if path == tun.KILL_KEY:
            return held
        if path == hold.MARK_KEY:
            return mark
        if path == tun.FW_RULES[0]:
            return {str(n): r for n, r in enumerate(rules)}
        for name, key in tun.FW_PROFILES:
            if path == tun.FW_POLICY + '\\' + key:
                return profiles.get(name, {'EnableFirewall': 1,
                                           'DefaultOutboundAction': 1})
        return None
    return values_of


def test_the_lock_is_read_off_the_machine():
    saved = {'Domain': 'NotConfigured', 'Private': 'NotConfigured',
             'Public': 'NotConfigured'}
    # No key: nothing held. A key without the value: the kill switch's hold,
    # which is not the lock. The value: the lock.
    assert not tun.lock_on(_machine(None))
    assert not tun.lock_on(_machine(dict(saved)))
    assert tun.lock_on(_machine(dict(saved, Lock='1')))
    assert not tun.lock_on(_machine(dict(saved, Lock='0')))

    # Whether it is holding is asked of the profiles, not remembered.
    assert tun.profile_gaps(_machine()) == []
    assert tun.profile_gaps(_machine(profiles={
        'Public': {'EnableFirewall': 0, 'DefaultOutboundAction': 1},
        'Private': {'EnableFirewall': 1, 'DefaultOutboundAction': 0},
        'Domain': {'EnableFirewall': 1},
    })) == [('Domain', 'open'), ('Private', 'open'), ('Public', 'off')]

    import tempfile
    with tempfile.TemporaryDirectory() as d:
        mine, other = os.path.join(d, 'Relay.exe'), os.path.join(d, 'python.exe')
        for p in (mine, other):
            open(p, 'w').close()
        hold = dict(saved, Lock='1', Programs=mine.upper() + '|C:\\gone.exe')
        # Placed for this copy, whatever the case of the path.
        assert tun.lock_stale(_machine(hold), [mine]) == []
        # Another copy is not let out, and a program that is not on disk is
        # not something to be let out.
        assert tun.lock_stale(_machine(hold), [mine, other,
                                               os.path.join(d, 'no.exe')]) \
            == [other]

        state = tun.lock_state(_machine(hold, profiles={
            'Public': {'EnableFirewall': 0}}), carriers=[mine, other])
        assert state['on'] is True
        assert len(state['problems']) == 2, state['problems']
        assert 'turned off for the Public profile' in state['problems'][0]
        assert 'python.exe' in state['problems'][1]
        # Off, there is nothing wrong with it - there is nothing.
        off = tun.lock_state(_machine(None, profiles={
            'Public': {'EnableFirewall': 0}}), carriers=[mine])
        assert off == {'on': False, 'problems': [], 'leaks': '',
                       'leakCount': 0, 'deep': False}

        # Nothing lets go of the lock's hold but the lock: the next
        # connection, Disconnect, quitting and Relay opening again all end
        # in release_firewall, and it refuses without asking for anything.
        t = tun.Tun(lambda pid: False)
        t.dir = d
        ran = []
        t._elevated_and_wait = lambda body, stem: ran.append((stem, body))
        real = tun.firewall_held, tun.lock_on
        try:
            tun.firewall_held, tun.lock_on = (lambda: True), (lambda: True)
            assert t.locked() and not t.held_by_kill_switch()
            assert t.release_firewall() is False and ran == []
            assert tun.line_dns_checked() is None
            # Turning the lock off is the one thing that does.
            ok, said = t.set_lock(False)
            assert [stem for stem, _ in ran] == ['unlock']
            assert 'Unblock-RelayOutbound' in ran[0][1]
            assert ok is False and 'still on' in said, 'read back, not assumed'
            assert 'approval' in said and t.release_said == ''

            # Run, and Windows would not take the filters under the firewall
            # away: that is said, not "you refused the prompt".
            def stuck(body, stem):
                ran.append((stem, body))
                with open(os.path.join(d, stem + '.said'), 'w') as f:
                    f.write('the hold below Windows Firewall could not be '
                            'lifted (x), so traffic is still held')
            t._elevated_and_wait = stuck
            ok, said = t.set_lock(False)
            assert ok is False and said == (
                'The hold below Windows Firewall could not be lifted (x), so '
                'traffic is still held.'), said
            assert 'approval' not in said
            assert not os.path.exists(os.path.join(d, 'unlock.said'))
            assert t.release_said.startswith('the hold below')
            del ran[1:]
            t._elevated_and_wait = lambda body, stem: ran.append((stem, body))
            # The kill switch's own hold is let go as it always was.
            tun.lock_on = lambda: False
            assert t.held_by_kill_switch()
            assert t.release_firewall() is False
            assert [stem for stem, _ in ran] == ['unlock', 'release']
            # Nothing said this time, so nothing left over from the last.
            assert t.release_said == ''
            assert '$said = Unblock-RelayOutbound' in ran[1][1]
            assert 'release.said' in ran[1][1]

            # Turning it on: on only if the machine says so afterwards, and
            # what the firewall said comes back with it.
            del ran[:]
            placed = {'on': False}
            tun.lock_on = lambda: placed['on']

            def refused(body, stem):
                ran.append(stem)
            t._elevated_and_wait = refused
            ok, said = t.set_lock(True, [mine])
            assert ok is False and 'approval' in said

            def works(body, stem):
                assert '-Lock' in body and 'Relay.exe' in body
                placed['on'] = True
                with open(os.path.join(d, 'lock.said'), 'w') as f:
                    f.write('ok')
            t._elevated_and_wait = works
            assert t.set_lock(True, [mine]) == (True, '')
            assert not os.path.exists(os.path.join(d, 'lock.said'))

            # Begun, and the script never said how it went: stopped partway.
            # On, since the machine says so - but not "fine".
            def stopped(body, stem):
                assert body.lstrip().startswith(
                    "Set-Content -LiteralPath") and "'begun'" in body
                placed['on'] = True
                with open(os.path.join(d, 'lock.said'), 'w') as f:
                    f.write('begun')
            t._elevated_and_wait = stopped
            ok, said = t.set_lock(True, [mine])
            assert ok is True and 'did not finish placing the lock' in said
            assert tun.LOCK_ON.index("-Value 'begun'") \
                < tun.LOCK_ON.index('Block-RelayOutbound')

            # Asked for again over a lock that is on, and the prompt
            # refused: nothing ran, so it is as it was - not "did not
            # finish".
            def declined(body, stem):
                pass
            t._elevated_and_wait = declined
            assert t.set_lock(True, [mine]) == (True, '')

            # Begun and stopped before the lock was there at all.
            def cut(body, stem):
                placed['on'] = False
                with open(os.path.join(d, 'lock.said'), 'w') as f:
                    f.write('begun')
            t._elevated_and_wait = cut
            ok, said = t.set_lock(True, [mine])
            assert ok is False and said == 'Windows did not place the lock.'
            placed['on'] = True

            def half(body, stem):
                with open(os.path.join(d, 'lock.said'), 'w') as f:
                    f.write('Windows Firewall is turned off for the Public '
                            'profile, so traffic is not held there')
            t._elevated_and_wait = half
            ok, said = t.set_lock(True, [mine])
            assert ok is True and 'Public profile' in said

            def failed(body, stem):
                placed['on'] = False
                with open(os.path.join(d, 'lock.said'), 'w') as f:
                    f.write('Windows Firewall would not hold traffic (x), so '
                            'nothing is holding it')
            t._elevated_and_wait = failed
            ok, said = t.set_lock(True, [mine])
            assert ok is False and 'nothing is holding it' in said
            # With nothing held there is nothing to lift, and nothing asked.
            tun.firewall_held = lambda: False
            del ran[:]
            t._elevated_and_wait = lambda body, stem: ran.append(stem)
            assert t.set_lock(False) == (True, '') and ran == []
        finally:
            tun.firewall_held, tun.lock_on = real


def test_what_the_lock_does_not_hold_is_said():
    relay = r'C:\Programs\Relay\Relay.exe'

    def rule(**f):
        f = dict({'Action': 'Allow', 'Active': 'TRUE', 'Dir': 'Out'}, **f)
        return 'v2.31|' + '|'.join(f'{k}={v}' for k, v in f.items()) + '|'

    rules = [
        rule(App=r'C:\Program Files\Google\Chrome\chrome.exe', Name='a'),
        rule(App=r'C:\Program Files\Google\Chrome\CHROME.EXE', Protocol=6),
        rule(App=r'C:\Apps\Telegram\Telegram.exe', Protocol=17),
        rule(App=r'%SystemRoot%\system32\svchost.exe', Svc='wuauserv'),
        rule(Svc='DiagTrack'),
        rule(App='System', Protocol=6, RPort=445),
        # A Store app: no program, a package - Windows made the rule itself.
        rule(Name='@{Some.App}', AppPkgId='S-1-15-2-1', LUOwn='S-1-5-21-1'),
        # None of these gets anything to the internet past the hold:
        rule(App=relay),                                    # let out on purpose
        rule(App=r'C:\x\lan.exe', RA4='LocalSubnet', RA6='LocalSubnet'),
        rule(App=r'C:\x\nas.exe', RA4='192.168.0.0-192.168.255.255'),
        rule(App=r'C:\x\dns.exe', Protocol=17, RPort=53),    # the DNS block wins
        rule(App=r'C:\x\ping.exe', Protocol=1),
        rule(App=r'C:\x\in.exe', Dir='In'),
        rule(App=r'C:\x\off.exe', Active='FALSE'),
        rule(App=r'C:\x\no.exe', Action='Block'),
        rule(App=r'C:\x\old.exe', EmbedCtxt=tun.KILL_GROUP),
    ]
    found = tun.lock_leaks(rules, carriers=[relay])
    assert found == {'programs': ['chrome.exe', 'svchost.exe', 'system',
                                  'telegram.exe'], 'packaged': 1}, found
    # A rule that names a public address beside a local one still leaks.
    assert tun.lock_leaks([rule(App=r'C:\x\mix.exe', RA4='LocalSubnet',
                                RA42='8.8.8.8')], carriers=[]) \
        == {'programs': ['mix.exe'], 'packaged': 0}
    assert tun.parse_rule(rules[0])['App'] == [
        r'C:\Program Files\Google\Chrome\chrome.exe']

    # Said in the window of a lock that is on with nothing under the
    # firewall's own hold, with who it is.
    held = {'Lock': '1', 'Programs': relay}
    state = tun.lock_state(_machine(held, rules=rules), carriers=[relay])
    assert state['on'] is True and state['leakCount'] == 4
    assert state['problems'] == [] and state['deep'] is False
    assert state['leaks'].startswith(
        'Not held: chrome.exe, svchost.exe, system and 1 more, plus 1 '
        'Store app rule.'), state['leaks']
    clean = tun.lock_state(_machine(held), carriers=[])
    assert clean == {'on': True, 'problems': [], 'leaks': '', 'leakCount': 0,
                     'deep': False}
    # Not of a lock that is off: whether the filters under the firewall
    # will take on this machine is not known until it is turned on, and a
    # list of programs it "would not hold" would be wrong wherever they do.
    off = tun.lock_state(_machine(None, rules=rules), carriers=[relay])
    assert off == {'on': False, 'problems': [], 'leaks': '', 'leakCount': 0,
                   'deep': False}

    # With those filters in place (the block says so, in a key of their
    # own) the same rules let nothing out, and a profile's firewall being
    # off or set back to Allow opens nothing: neither is said.
    placed = {'Deep': '1'}
    assert tun.deep_held(_machine(held, mark=placed))
    assert not tun.deep_held(_machine(held))
    assert not tun.deep_held(_machine(held, mark={}))
    # The word is not kept in the firewall hold's own key: every older copy
    # of Relay removes that key, and would take the word and leave the
    # filters.
    assert not tun.deep_held(_machine(dict(held, Deep='1')))
    assert not hold.MARK_KEY.startswith(tun.KILL_KEY)
    state = tun.lock_state(_machine(held, rules=rules, mark=placed, profiles={
        'Public': {'EnableFirewall': 0},
        'Private': {'EnableFirewall': 1, 'DefaultOutboundAction': 0}}),
        carriers=[relay])
    assert state == {'on': True, 'problems': [], 'leaks': '', 'leakCount': 0,
                     'deep': True}, state
    # "Being placed" is what a script that died halfway leaves. Nobody asked
    # Windows whether they are there, so it is not read as holding: the
    # rules' programs are named as before.
    begun = {'Deep': 'placing'}
    assert tun.deep_mark(_machine(held, mark=begun)) == 'placing'
    assert not tun.deep_held(_machine(held, mark=begun))
    state = tun.lock_state(_machine(held, rules=rules, mark=begun),
                           carriers=[relay])
    assert state['deep'] is False and state['leakCount'] == 4
    # But either word, with or without the firewall hold's key, is a hold
    # as far as lifting goes: an older copy that lifted "the firewall hold"
    # left the filters, and this is how they are found and taken away.
    assert tun.firewall_held(_machine(None, mark=placed))
    assert tun.firewall_held(_machine(None, mark=begun))
    assert tun.firewall_held(_machine({}))
    assert not tun.firewall_held(_machine(None))
    assert not tun.firewall_held(_machine(None, mark={}))
    # A hold placed for another copy of Relay is still a problem: these
    # filters let out the programs they were placed for, like the rules.
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        mine, other = os.path.join(d, 'Relay.exe'), os.path.join(d, 'python.exe')
        for p in (mine, other):
            open(p, 'w').close()
        state = tun.lock_state(_machine({'Lock': '1', 'Programs': mine},
                                        mark=placed), carriers=[mine, other])
        assert state['deep'] and len(state['problems']) == 1
        assert 'python.exe' in state['problems'][0]
    # The word means nothing without the lock: the kill switch's own hold
    # has it too, and that is not this row's to describe.
    assert tun.lock_state(_machine({}, mark=placed), carriers=[])['deep'] is False


def _calls(text, name):
    """The lines of a script that call `name`: not its definition, and not
    the comments that speak of it."""
    out = []
    for line in text.splitlines():
        bare = line.strip()
        if re.search(r'(?<![\w-])' + name + r'\b', bare) \
                and not bare.startswith(('#', 'function ')):
            out.append(bare)
    return out


def test_the_hold_below_the_firewall_goes_with_the_firewalls():
    k, w = tun.KILL_PS, tun.WRAPPER
    assert k.startswith(hold.HOLD_PS), 'its functions come first'
    block = k[k.index('function Block-RelayOutbound'):
              k.index('function Unblock-RelayOutbound')]
    unblock = k[k.index('function Unblock-RelayOutbound'):]

    # Asked for by whoever blocks, and placed after the firewall's own hold
    # is whole - so there is never a moment with these filters and no key.
    undone = block.index('} catch {', block.index('New-Item -Path'))
    place = block.index('$deepWhy = Enter-RelayDeepHold $Deep')
    assert undone < place
    # The word of it is hold.py's to keep, and here it is only read - as
    # "held" only when it says placed. (hold-test.py runs the keeping of it
    # through every way it can go; this is the order it is written in.)
    assert "$deepThere = ((Get-RelayHoldMark) -eq '1')" in block[place:]
    h = hold.HOLD_PS
    enter = h[h.index('function Enter-RelayDeepHold'):
              h.index('function Exit-RelayDeepHold')]
    # What cannot be compiled is found out before any word is written; the
    # word is written before Windows is asked for anything; and "placed"
    # only after Windows was asked whether the filters are there.
    assert enter.index('$why = Open-RelayHold') \
        < enter.index('$was = Get-RelayHoldMark') \
        < enter.index("if (Set-RelayHoldMark 'placing') {") \
        < enter.index('$why = Set-RelayDeepHold $Plan') \
        < enter.index("$why = 'no word of it could be kept'") \
        < enter.index('$there = Test-RelayDeepHold') \
        < enter.index('if ($there -eq $true) {') \
        < enter.index("Set-RelayHoldMark '1'") \
        < enter.index('} elseif ($there -eq $false) {') \
        < enter.index('Remove-RelayHoldMark')
    assert enter.count("Set-RelayHoldMark '1'") == 1
    assert enter.count('Remove-RelayHoldMark') == 1
    assert "function Set-RelayHoldMark" in k
    assert "return ((Get-RelayHoldMark) -eq $Value)" in k
    # Why it did not is said, never swallowed - and not as "nothing holds".
    assert 'could not be placed ($deepWhy), so programs with firewall ' \
           'rules of their own are not held' in block
    assert "($said -join '; ')" in block
    # A block made by the kill switch while the lock is on leaves the lock's
    # filters alone: its plan has no way through for the adapter.
    asked = block.index('$asLock = [bool]$Lock')
    assert asked < block.index('if (-not $Lock -and (Test-RelayLock))')
    assert 'if ($Deep -and ($asLock -or -not $Lock)) {' in block
    # With them in place a profile's firewall being off is not a gap.
    assert block.index('if (-not $deepThere) {') \
        < block.index("'Windows Firewall is turned off for the '")

    # Lifting takes them away first. If they will not go, nothing else is
    # touched and the key stays: "held" goes on being what the window says.
    clear = unblock.index('$why = Exit-RelayDeepHold')
    assert clear < unblock.index('Set-NetFirewallProfile')
    assert clear < unblock.index('Remove-RelayKillKey')
    refused = unblock[clear:unblock.index('Set-NetFirewallProfile')]
    assert refused.index('if ($why) {') < refused.index(
        'return "the hold below Windows Firewall could not be lifted ($why), '
        'so traffic is still held"')
    # On any word of them - placed, or only begun - and before the firewall
    # hold's own key is even looked for: with that key gone (an older copy
    # of Relay lifted its part) the filters are still found and lifted.
    assert clear < unblock.index('if (Test-Path -LiteralPath $RelayKillKey)')
    assert '$key' not in unblock[:clear]
    leave = h[h.index('function Exit-RelayDeepHold'):]
    assert leave.index('if (-not (Get-RelayHoldMark)) { return }') \
        < leave.index('$why = Clear-RelayDeepHold') \
        < leave.index('if ($why) { return $why }') \
        < leave.index('Remove-RelayHoldMark')
    assert "$RelayHoldKey = 'HKLM:\\SOFTWARE\\Relay\\Hold'" in k
    assert hold.MARK_KEY == 'SOFTWARE\\Relay\\Hold'
    assert (hold.MARK_VALUE, hold.PLACING, hold.PLACED) \
        == ('Deep', 'placing', '1')
    # Nothing of the firewall hold's own lifting touches that key.
    assert 'Remove-Item -LiteralPath $RelayHoldKey' in k
    assert 'RelayHoldKey' not in unblock and 'RelayHoldKey' not in block

    # Both now answer, so nothing calls either without taking the answer:
    # a bare call would write it into whatever the script is printing.
    for text in (k, w, tun.LOCK_ON, tun.LIFT):
        for name in ('Unblock-RelayOutbound', 'Block-RelayOutbound'):
            for line in _calls(text, name):
                assert re.match(r'\$\w+ = ' + name + r'\b', line), line
    assert len(_calls(k, 'Unblock-RelayOutbound')) == 1     # the undo
    assert _calls(k, 'Block-RelayOutbound') == []
    assert _calls(tun.LIFT, 'Unblock-RelayOutbound') == [
        '$said = Unblock-RelayOutbound']

    # An adapter that came up under filters that would not go carries
    # nothing: the connection fails with the reason, the hold where it was.
    up = w.index('$left = Unblock-RelayOutbound')
    ready = w.index("-Value 'up'")
    stuck = w[up:ready]
    assert stuck.index('if ($left) {{') < stuck.index(
        'Set-Content -LiteralPath $failed -Value $left') < stuck.index('break')
    # The kill switch's own block has the place for a plan of its own.
    assert '$deep   = {deep}' in w
    assert '$fw = Block-RelayOutbound -Programs $allow -Deep $deep' in w

    # And for now it is handed none: its hold is the firewall's alone, as it
    # was before there were filters, until they have been tried under a
    # connection that really dropped. The kill switch is on by default, so
    # what it places it places for everyone. An empty plan is read by the
    # block as "none asked for", and it says nothing about filters then.
    mine = r'C:\Programs\Relay\Relay.exe'
    start = inspect.getsource(tun.Tun.start)
    assert 'deep=_ps_string(kill_switch_plan(carriers_of_a_reconnect()))' \
        in start
    assert 'deep_plan(' not in start.replace('kill_switch_plan(', '')
    was = os.environ.pop(tun.DEEP_KILL_SWITCH, None)
    try:
        assert tun.kill_switch_plan([mine]) == ''
        for other in ('0', 'true', 'yes', ''):
            os.environ[tun.DEEP_KILL_SWITCH] = other
            assert tun.kill_switch_plan([mine]) == '', other
        # Turned on by hand, for trying out: the plan it always had.
        os.environ[tun.DEEP_KILL_SWITCH] = '1'
        assert tun.kill_switch_plan([mine]) == tun.deep_plan([mine]) != ''
    finally:
        os.environ.pop(tun.DEEP_KILL_SWITCH, None)
        if was is not None:
            os.environ[tun.DEEP_KILL_SWITCH] = was
    assert tun._ps_string('') == "''"
    asked = block[block.index('if ($Deep -and ($asLock -or -not $Lock)) {'):]
    assert asked.index('$deepWhy = Enter-RelayDeepHold $Deep') \
        < asked.index('if ($deepWhy -and $deepThere) {')
    # Lifting does not look at any of that: filters that are there go.
    assert 'DEEP_KILL_SWITCH' not in inspect.getsource(tun.Tun._lift)
    assert '$Deep' not in unblock
    # The lock is asked for by name, and gets them as before.
    assert 'deep=_ps_string(deep_plan(allow, lock=True))' \
        in inspect.getsource(tun.Tun.set_lock)

    # The plan is hold.py's, for the programs a reconnect needs - with the
    # way through for the adapter only when it is the lock's.
    assert tun.deep_plan([mine]) == hold.text([mine])
    assert 'through the adapter' not in tun.deep_plan([mine])
    locked = tun.deep_plan([mine], lock=True)
    addr = tun.ADDRESS.split('/')[0]
    assert locked == hold.text([mine], lock=True, adapter=addr)
    assert f'|eq|v4|{addr}' in locked
    # No plan is not a reason to fail: the firewall's hold is made alone.
    many = [rf'C:\x\p{n}.exe' for n in range(hold.MAX_PROGRAMS + 1)]
    assert tun.deep_plan(many) == '' and tun.deep_plan(['a\tb.exe']) == ''


def test_explain():
    assert 'sing-box.exe' in tun.explain('tun-missing: x')
    assert 'administrator' in tun.explain(RuntimeError('tun-refused: no'))
    assert 'boom' in tun.explain(RuntimeError('tun-failed: boom'))
    assert tun.explain(RuntimeError('all-refused')) is None


def test_reset_network_is_the_readme_way_out_and_says_what_happened():
    s = tun.reset_script(r'C:\x\reset.said')
    # The README's lift, whole, then the firewall back to Windows' default.
    assert hold.MANUAL_LIFT in s
    assert '-DefaultOutboundAction NotConfigured' in s
    assert "Remove-NetFirewallRule -Group 'Relay kill switch'" in s
    assert "'HKLM:\\SOFTWARE\\Relay\\KillSwitch'" in s
    assert s.index("'begun'") < s.index('Add-Type')
    for left in ('@MANUAL@', '@SAID@', '@GROUP@', '@KEY@'):
        assert left not in s, left

    import tempfile
    with tempfile.TemporaryDirectory() as d:
        t = tun.Tun(lambda pid: False)
        t.dir = d
        ran = []

        def answer(text):
            def run(body, stem, prelude=None):
                ran.append((stem, prelude))
                if text is not None:
                    with open(os.path.join(d, 'reset.said'), 'w', encoding='utf-8') as f:
                        f.write(text)
            t._elevated_and_wait = run
        held = [False]
        real = tun.firewall_held
        tun.firewall_held = lambda *a, **k: held[0]
        try:
            answer(None)
            assert t.reset_network() == (False, 'cancelled')
            assert ran[-1] == ('reset', ''), ran   # alone, without KILL_PS
            answer('begun')
            assert not t.reset_network()[0]
            answer("fail\nFirewall: Access is denied.\nOutbound: Domain Block")
            ok, said = t.reset_network()
            assert not ok and 'Access is denied' in said, said
            answer("ok\nRemoved 3 of Relay's filters.\nOutbound: Domain NotConfigured")
            ok, said = t.reset_network()
            assert ok and 'Removed 3' in said, said
            held[0] = True
            assert not t.reset_network()[0]
            assert not os.path.exists(os.path.join(d, 'reset.said'))
        finally:
            tun.firewall_held = real


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_') and callable(fn):
            fn()
            print('ok', name)
