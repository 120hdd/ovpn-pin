#!/usr/bin/env python3
"""Read the hold below Windows Firewall, without placing it.

    python app/hold-test.py

hold.py puts filters into Windows that stop every program on the machine
from connecting, and keeps them there across restarts. Nothing here does
that, and nothing here opens the Windows filtering engine at all: a test
that held the machine it runs on would take the network from whoever ran it.

What can be held still without it:

  - the plan - which filters, in what order - which is plain data. It is run
    here against connections, by the same rule Windows uses (the heaviest
    filter that matches decides), to see who gets out and who does not;
  - the C# that carries a plan into Windows, compiled by the same compiler
    the elevated PowerShell uses, and run against an engine that only writes
    down what it was asked: the order of placing and lifting, and what is
    left behind when Windows refuses a step;
  - the structures' layout, against the Windows SDK's;
  - the scripts as PowerShell reads them (parsed, never run).

What that leaves unproven is Windows itself taking the filters and acting on
them. That needs a machine nobody minds losing the network on.
"""
import ipaddress
import os
import re
import subprocess
import sys
import tempfile
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hold                                                  # noqa: E402
import tun                                                   # noqa: E402

RELAY = r'C:\Programs\Relay\Relay.exe'
GOST = r'C:\Programs\Relay\gost.exe'
ADAPTER = '198.18.0.1'
FIELD = {guid: name for name, guid in hold.FIELDS.items()}


# ------------------------------------------------- the plan, as Windows reads it

def _matches(cond, conn):
    field, match, kind, value = cond
    name = FIELD[field]
    if name == 'flags':
        assert match == 'all' and kind == 'u32'
        return conn.get('flags', 0) & int(value) == int(value)
    assert match == 'eq'
    got = conn.get(name)
    if got is None:
        return False
    if kind in ('u8', 'u16', 'u32'):
        return int(got) == int(value)
    if kind == 'v4':
        return ipaddress.ip_address(got) == ipaddress.ip_address(value)
    if kind in ('v4net', 'v6net'):
        net = ipaddress.ip_network(value)
        addr = ipaddress.ip_address(got)
        return addr.version == net.version and addr in net
    if kind == 'app':
        return os.path.normcase(got) == os.path.normcase(value)
    raise AssertionError('a kind of value the test does not know: ' + kind)


def decide(filters, **conn):
    """What a sublayer made of `filters` answers for one connection: the
    action of the heaviest filter that matches. Conditions on one field are
    alternatives; different fields must all hold. That is Windows' rule
    (and the reason the plan is ordered by weight at all)."""
    version = 6 if ':' in conn['remote'] else 4
    conn.setdefault('proto', hold.TCP)
    best = None
    for f in filters:
        if f['layer'] != version:
            continue
        by_field = {}
        for cond in f['when']:
            by_field.setdefault(cond[0], []).append(cond)
        if all(any(_matches(c, conn) for c in conds)
               for conds in by_field.values()):
            if best is None or f['weight'] > best['weight']:
                best = f
    assert best is not None, 'the blocks have no conditions: one always matches'
    return 'permit' if best['permit'] else 'block'


def test_a_hold_is_two_blocks_and_what_is_let_past_them():
    for lock in (False, True):
        plan = hold.plan([RELAY, GOST], lock=lock,
                         adapter=ADAPTER if lock else None)
        # The blocks: first, unconditional, lightest, one for each family.
        for place, version in ((0, 4), (1, 6)):
            f = plan[place]
            assert f == {'key': hold.FILTER_KEYS[place], 'layer': version,
                         'name': f'block everything else (IPv{version})',
                         'permit': False, 'weight': 0, 'when': []}, f
        # Every other filter is heavier, so it is asked before them.
        assert all(f['weight'] > 0 for f in plan[2:])
        # Keys come from the fixed list, in order, none twice: lifting looks
        # for exactly that list and for nothing else.
        assert [f['key'] for f in plan] == list(hold.FILTER_KEYS[:len(plan)])
        # A weight is one of Windows' sixteen ranges.
        assert all(0 <= f['weight'] <= 15 for f in plan)
        # Filters of one weight never disagree, so which of them Windows
        # asks first cannot matter.
        for version in (4, 6):
            for weight in {f['weight'] for f in plan}:
                same = {f['permit'] for f in plan
                        if f['layer'] == version and f['weight'] == weight}
                assert len(same) <= 1, (version, weight)
        # Only blocks and the DNS block refuse; nothing else does.
        assert [f['name'] for f in plan if not f['permit']] == [
            'block everything else (IPv4)', 'block everything else (IPv6)',
            'no DNS (IPv4)', 'no DNS (IPv6)']
        # The way through for the adapter is the lock's alone.
        assert any('through the adapter' in f['name'] for f in plan) is lock
    assert hold.W_LOOPBACK > hold.W_ADAPTER > hold.W_DNS > hold.W_PERMIT \
        > hold.W_BLOCK == 0


def test_who_gets_out():
    chrome = r'C:\Program Files\Google\Chrome\chrome.exe'
    line = '192.168.1.5'                 # this PC's address on the router
    kill = hold.plan([RELAY, GOST])
    lock = hold.plan([RELAY, GOST], lock=True, adapter=ADAPTER)

    for plan in (kill, lock):
        def out(**conn):
            conn.setdefault('local', line)
            return decide(plan, **conn)
        # The point of it: a program is held whatever rules it has in
        # Windows Firewall, because nobody asked Windows Firewall.
        assert out(app=chrome, remote='8.8.8.8', rport=443) == 'block'
        assert out(app=chrome, remote='2a00:1450::200e', rport=443) == 'block'
        assert out(app=chrome, remote='1.1.1.1', proto=hold.UDP, rport=443) \
            == 'block'
        assert out(app=chrome, remote='8.8.8.8', proto=1) == 'block'   # ping
        # Relay's own programs reach a server, which is how it reconnects.
        assert out(app=RELAY, remote='185.1.2.3', rport=443) == 'permit'
        assert out(app=GOST.upper(), remote='2a01:4f8::1', rport=443) == 'permit'
        # No lookup leaves on the bare line - not Relay's, not to the
        # router - whatever is allowed otherwise.
        for proto in (hold.UDP, hold.TCP):
            assert out(app=RELAY, remote='8.8.8.8', proto=proto, rport=53) \
                == 'block'
            assert out(app=chrome, remote='192.168.1.1', proto=proto,
                       rport=53) == 'block'
            assert out(app=chrome, remote='fe80::1', proto=proto, rport=53) \
                == 'block'
        # The local network stays: printers, the router's page, shares.
        assert out(app=chrome, remote='192.168.1.1', rport=80) == 'permit'
        assert out(app=chrome, remote='10.4.4.4', rport=445) == 'permit'
        assert out(app=chrome, remote='172.31.255.1', rport=22) == 'permit'
        assert out(app=chrome, remote='172.32.0.1', rport=22) == 'block'
        assert out(app=chrome, remote='224.0.0.251', proto=hold.UDP,
                   rport=5353) == 'permit'
        assert out(app=chrome, remote='fe80::1', rport=80) == 'permit'
        assert out(app=chrome, remote='ff02::fb', proto=hold.UDP,
                   rport=5353) == 'permit'
        assert out(app=chrome, remote='fd00::5', rport=80) == 'block'
        # This machine talking to itself, a local resolver included.
        assert out(app=chrome, remote='127.0.0.1', rport=8080,
                   flags=hold.LOOPBACK) == 'permit'
        assert out(app=chrome, remote='127.0.0.1', proto=hold.UDP, rport=53,
                   flags=hold.LOOPBACK) == 'permit'
        assert out(app=chrome, remote='::1', rport=53,
                   flags=hold.LOOPBACK) == 'permit'
        # The line itself is kept alive for the next connection.
        assert out(app='svchost', remote='255.255.255.255', proto=hold.UDP,
                   lport=68, rport=67) == 'permit'
        assert out(app='svchost', remote='8.8.8.8', proto=hold.UDP,
                   lport=68, rport=67) == 'permit'
        assert out(app='svchost', remote='2a00::1', proto=hold.UDP,
                   lport=546, rport=547) == 'permit'
        for kind in (133, 135, 136):     # ICMPv6 type sits in the port field
            assert out(app='system', remote='2a00::1', proto=hold.ICMP6,
                       lport=kind, rport=0) == 'permit'
        assert out(app='system', remote='2a00::1', proto=hold.ICMP6,
                   lport=128, rport=0) == 'block'           # an echo is not

    # Through the adapter: only under the lock, whose hold stays in place
    # while connected. Everything that leaves from the adapter's own address
    # passes - a lookup too, since sing-box is what answers it there.
    for conn in (dict(remote='8.8.8.8', rport=443),
                 dict(remote='198.18.0.2', proto=hold.UDP, rport=53),
                 dict(remote='8.8.8.8', proto=hold.UDP, rport=53)):
        assert decide(lock, app=chrome, local=ADAPTER, **conn) == 'permit'
    assert decide(lock, app=chrome, local='198.18.0.2', remote='8.8.8.8',
                  rport=443) == 'block'
    # The kill switch's hold has no such way through: it is lifted once a
    # new adapter is up, and until then an adapter would be somebody else's.
    assert decide(kill, app=chrome, local=ADAPTER, remote='8.8.8.8',
                  rport=443) == 'block'
    # The adapter has no IPv6 address, so nothing IPv6 has a way through.
    assert decide(lock, app=chrome, local='fd00::1', remote='2a00::1',
                  rport=443) == 'block'


def test_a_plan_is_refused_rather_than_cut_short():
    def refused(*a, **k):
        try:
            hold.plan(*a, **k)
        except ValueError:
            return True
        return False

    many = [rf'C:\x\p{n}.exe' for n in range(hold.MAX_PROGRAMS + 1)]
    assert refused(many), 'a hold with a program left out is not that hold'
    full = hold.plan(many[:-1], lock=True, adapter=ADAPTER)
    # The fullest hold there can be: twelve fixed filters and two a program.
    assert len(full) == 12 + 2 * hold.MAX_PROGRAMS
    assert len(full) <= hold.KEY_COUNT, 'every filter has a key to be lifted by'
    # The same program twice, by any spelling, is one program; nothing is
    # nothing.
    twice = hold.plan([RELAY, RELAY.upper(), '', None,
                       RELAY.replace('\\', '/')])
    assert sum('Relay.exe' in f['name'] for f in twice) == 2    # v4 and v6
    # What the text cannot carry.
    for bad in ('C:\\a\tb.exe', 'C:\\a\nb.exe', 'C:\\a|b.exe', 'C:\\a\rb.exe'):
        assert refused([bad]), repr(bad)
    # The lock's way through is an address, an IPv4 one.
    assert refused([RELAY], lock=True)
    assert refused([RELAY], lock=True, adapter='not an address')
    assert refused([RELAY], lock=True, adapter='fd00::1')
    for index in (-1, hold.KEY_COUNT):
        try:
            hold.key(index)
        except ValueError:
            continue
        raise AssertionError(index)


def _parse(text):
    """hold.encode() read back, the way HOLD_CS's Parse reads it."""
    layer = {guid: version for version, guid in hold.LAYERS.items()}
    out = []
    for line in text.split('\n'):
        if not line:
            continue
        cells = line.split('\t')
        assert len(cells) >= 5 and cells[0] in ('permit', 'block'), line
        out.append({'permit': cells[0] == 'permit', 'key': cells[1],
                    'weight': int(cells[2]), 'layer': layer[cells[3]],
                    'name': cells[4],
                    'when': [tuple(c.split('|', 3)) for c in cells[5:]]})
    return out


def test_the_text_says_the_plan():
    plan = hold.plan([RELAY, r'C:\Users\O’Brien\Relay beta\gost.exe'],
                     lock=True, adapter=ADAPTER)
    text = hold.encode(plan)
    assert _parse(text) == plan
    assert text == hold.text([RELAY, r'C:\Users\O’Brien\Relay beta\gost.exe'],
                             lock=True, adapter=ADAPTER)
    assert text.endswith('\n') and '\r' not in text
    assert text.startswith('block\t' + hold.FILTER_KEYS[0] + '\t0\t'
                           + hold.LAYERS[4] + '\tblock everything else (IPv4)\n')
    # One address is a number; a network is an address and a mask.
    assert f"{hold.FIELDS['local']}|eq|v4|{ADAPTER}" in text
    assert f"{hold.FIELDS['remote']}|eq|v4net|192.168.0.0/16" in text
    assert f"{hold.FIELDS['flags']}|all|u32|1" in text


def test_the_names_are_ours_and_fixed():
    # Lifting finds a hold by these and nothing else, on any version of
    # Relay and by the README's few lines. Changing one orphans every hold
    # already placed - so they are spelled out here a second time.
    assert hold.PROVIDER == '6d0a1c5e-3b7f-4e52-a000-0052656c6179'
    assert hold.SUBLAYER == '6d0a1c5e-3b7f-4e52-a001-0052656c6179'
    assert hold.KEY_PATTERN == '6d0a1c5e-3b7f-4e52-b0{0:x2}-0052656c6179'
    assert hold.KEY_COUNT == 64
    assert hold.FILTER_KEYS[0] == '6d0a1c5e-3b7f-4e52-b000-0052656c6179'
    assert hold.FILTER_KEYS[63] == '6d0a1c5e-3b7f-4e52-b03f-0052656c6179'
    every = list(hold.FILTER_KEYS) + [hold.PROVIDER, hold.SUBLAYER]
    assert len({uuid.UUID(k) for k in every}) == hold.KEY_COUNT + 2
    # Windows' own names, as its SDK spells them (fwpmu.h).
    assert hold.LAYERS == {4: 'c38d57d1-05a7-4c33-904f-7fbceee60e82',
                           6: '4a72393b-319f-44bc-84c3-ba54dcb3b6b4'}
    assert hold.FIELDS == {
        'app': 'd78e1e87-8644-4ea5-9437-d809ecefc971',
        'local': 'd9ee00de-c1ef-4617-bfe3-ffd8f5a08957',
        'remote': 'b235ae9a-1d64-49b8-a44c-5ff3d9095045',
        'proto': '3971ef2b-623e-4f9a-8cb1-6e79b806b9a7',
        'lport': '0c1ba1af-5765-453f-af22-a8f791ac775b',
        'rport': 'c35a604d-d22b-4e1a-91b4-68f674ee674b',
        'flags': '632ce23b-5167-435c-86d7-e903684aa80c'}
    # The same local network the firewall's own hold lets out to.
    for net in hold.LAN4:
        assert f"'{net.replace('/32', '')}'" in tun.KILL_PS \
            or f"'{net}'" in tun.KILL_PS, net


def test_the_source_is_what_the_old_powershell_compiles():
    cs = hold.HOLD_CS
    assert cs.isascii()
    # C# 5: Windows PowerShell 5.1 compiles nothing newer.
    for newer in ('$"', '?.', 'nameof(', ' => ', 'out var ', ' is null'):
        assert newer not in cs, newer
    # It sits in a here-string, which ends at a line that starts with '@.
    assert not re.search(r"^'@", cs, re.M)
    assert "@'\n" + cs + "\n'@" in hold.HOLD_PS
    # The four ways in that reach Windows - and the script uses three: the
    # rehearsal is for a machine set aside for it, never for the app.
    assert cs.count('new WfpEngine()') == 4
    assert 'Rehearse' not in hold.HOLD_PS.replace(cs, '')
    assert hold.LAYOUT in cs and '@LAYOUT@' not in cs
    # Persistent, all three: a filter that outlives its sublayer or its
    # provider is one Windows refuses.
    for made in ('p.flags = Native.PERSISTENT', 's.flags = Native.PERSISTENT',
                 'f.flags = Native.PERSISTENT'):
        assert made in cs, made
    # "There is none" is the only error read as absent: a hold that could
    # not be looked for must not be reported as lifted.
    assert cs.count('!= 0) return false;') == 0
    assert 'throw Native.Failed("looking for "' in cs
    for word in ('@PROVIDER@', '@SUBLAYER@', '@KEY_PATTERN@', '@KEY_COUNT@',
                 '@NAME@', '@LAST@', '@MARK_KEY@', '@MARK_VALUE@',
                 '@PLACING@', '@PLACED@'):
        assert word not in hold.HOLD_PS and word not in hold.MANUAL_LIFT, word


def test_the_docs_can_lift_it_by_hand():
    here = os.path.dirname(os.path.abspath(__file__))
    lift = hold.MANUAL_LIFT.strip()
    assert hold.KEY_PATTERN in lift and '0..63' in lift
    assert 'FwpmFilterDeleteByKey0' in lift
    # "No such filter" is fine; any other refusal stops it with the reason,
    # instead of "Removed 0" over filters that are all still there. The two
    # numbers are FWP_E_FILTER_NOT_FOUND and FWP_E_NOT_FOUND.
    assert (0x80320003, 0x80320008) == (2150760451, 2150760456)
    assert '$code -ne 2150760451 -and $code -ne 2150760456' in lift
    stuck = lift.index('if ($stuck) { throw ')
    # And the word of the hold goes only after that, with the filters gone.
    assert stuck < lift.index(
        "Remove-Item -LiteralPath 'HKLM:\\" + hold.MARK_KEY + "'")
    with open(os.path.join(here, '..', 'docs', 'manual-unblock.md'),
              encoding='utf-8') as f:
        doc = f.read().replace('\r\n', '\n')
    assert lift in doc, (
        'docs/manual-unblock.md must print hold.MANUAL_LIFT as it is: a hold '
        'that Relay cannot lift has no other way off the machine')


def _exercise():
    """hold-exercise.py as a module: its name is not one `import` takes."""
    import importlib.util
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location(
        'hold_exercise', os.path.join(here, 'hold-exercise.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_exercise_runs_only_where_it_is_told_twice():
    # hold-exercise.py is the one thing in this folder that really holds a
    # machine. Loading it does nothing, and running it does nothing unless
    # both the flag and the variable say the machine is spare.
    ex = _exercise()
    ran = []
    real_run, real_admin = ex.subprocess.run, ex.tun.is_admin
    was = os.environ.pop(ex.VARIABLE, None)
    real_out = sys.stdout
    try:
        ex.subprocess.run = lambda *a, **k: ran.append(a)
        ex.tun.is_admin = lambda: True
        sys.stdout = open(os.devnull, 'w')
        assert ex.main([]) == 2
        assert ex.main([ex.FLAG]) == 2, 'the flag alone is not enough'
        os.environ[ex.VARIABLE] = '1'
        assert ex.main([]) == 2, 'nor the variable alone'
        os.environ[ex.VARIABLE] = 'yes'
        assert ex.main([ex.FLAG]) == 2
        ex.tun.is_admin = lambda: False
        os.environ[ex.VARIABLE] = '1'
        assert ex.main([ex.FLAG]) == 2, 'nor both, unelevated'
        assert ran == []
    finally:
        sys.stdout.close()
        sys.stdout = real_out
        ex.subprocess.run, ex.tun.is_admin = real_run, real_admin
        os.environ.pop(ex.VARIABLE, None)
        if was is not None:
            os.environ[ex.VARIABLE] = was

    text = ex.script(r'C:\Windows\System32\curl.exe')
    body = text[len(tun.KILL_PS):]
    assert text.startswith(tun.KILL_PS), 'the script the app runs, not a copy'
    for word in ('@CURL@', '@LOCKPLAN@', '@KILLPLAN@', '@MANUAL@'):
        assert word not in body, word
    # It will not start on a machine that is already held, or one with no
    # internet to lose...
    told = body.index('$manual = {')
    functions, run = body[:told], body[told:]
    refuse = run.index('if ((Test-Path -LiteralPath $RelayKillKey) -or '
                       '(Get-RelayHoldMark)) {')
    opened = run.index('\ntry {\n')
    closing = run.index('\n} finally {\n')
    assert refuse < run.index('exit 3') < opened
    assert refuse < run.index('reaches nothing to begin with') < opened
    # ...and nothing is placed outside the `try` whose `finally` lifts:
    # by the app's own lifting, then key by key, then the firewall's part.
    # Above it there are only functions, and the one of them that places
    # (Round) is called from inside it.
    placing = [m.start() for m in re.finditer(
        r'Block-RelayOutbound|::Rehearse\(|\n    Round ', run)]
    assert len(placing) == 4, placing
    assert all(opened < at < closing for at in placing), placing
    places = functions[functions.index('function Round('):]
    assert functions.count('Block-RelayOutbound') == 2
    assert places.count('Block-RelayOutbound') == 2
    # Twice by the app's own lifting: if the filters would not go the
    # first time, it stopped before putting the firewall back, and the
    # second - after they were removed by hand - is what does that.
    last = run[closing:]
    assert last.index('$left = Unblock-RelayOutbound') \
        < last.index('& $manual') \
        < last.index('$again = Unblock-RelayOutbound')
    # And it never deletes the firewall hold's key itself: if something is
    # still held at the end, what that key saved is the only record of how
    # the firewall was.
    assert 'Remove-Item -LiteralPath $RelayKillKey' not in body
    assert 'timeout' not in ex.main.__code__.co_names, \
        'killed by a timeout, it would not reach the lifting'
    assert hold.MANUAL_LIFT in body
    for line in body.splitlines():
        if 'Block-RelayOutbound' in line and not line.lstrip().startswith('#'):
            assert re.search(r'\$said = Block-RelayOutbound -Programs '
                             r'@\(\$curl\)', line), line


# ----------------------------------------- the C#, against an engine of paper

# An engine that writes down what it is asked, and can be told to refuse.
# Transactions behave as Windows' do: abort puts back what was there at
# begin. Inside a namespace so its `using` lines may follow hold.py's source.
FAKE_CS = r'''
namespace RelayHoldTest
{
    using System;
    using System.Collections.Generic;
    using System.Text;
    using RelayHold;

    public sealed class Paper : IEngine
    {
        public List<string> Log = new List<string>();
        public List<Guid> Filters = new List<Guid>();
        public List<Guid> Sublayers = new List<Guid>();
        public List<Guid> Providers = new List<Guid>();
        List<Guid> f0, s0, p0;
        public bool Open;
        public int Added;
        public int RefuseAddAt = -1;
        public bool RefuseDeleteFilter, RefuseDeleteSublayer, RefuseCommit, LoseOnCommit;

        void Need() { if (!Open) throw new InvalidOperationException("no transaction"); }

        public void Begin()
        {
            if (Open) throw new InvalidOperationException("a transaction inside a transaction");
            Open = true;
            f0 = new List<Guid>(Filters); s0 = new List<Guid>(Sublayers); p0 = new List<Guid>(Providers);
            Log.Add("begin");
        }
        public void Commit()
        {
            Need();
            if (RefuseCommit) throw new InvalidOperationException("commit refused");
            Open = false;
            if (LoseOnCommit) Filters.Clear();
            Log.Add("commit");
        }
        public void Abort()
        {
            Need();
            Filters = f0; Sublayers = s0; Providers = p0;
            Open = false;
            Log.Add("abort");
        }
        public bool HasFilter(Guid k) { return Filters.Contains(k); }
        public bool HasSublayer(Guid k) { return Sublayers.Contains(k); }
        public bool HasProvider(Guid k) { return Providers.Contains(k); }
        public void DeleteFilter(Guid k)
        {
            Need();
            if (RefuseDeleteFilter) throw new InvalidOperationException("filter stays");
            if (!Filters.Remove(k)) throw new InvalidOperationException("no such filter");
            Log.Add("-filter");
        }
        public void DeleteSublayer(Guid k)
        {
            Need();
            if (RefuseDeleteSublayer || Filters.Count != 0) throw new InvalidOperationException("sublayer in use");
            if (!Sublayers.Remove(k)) throw new InvalidOperationException("no such sublayer");
            Log.Add("-sublayer");
        }
        public void DeleteProvider(Guid k)
        {
            Need();
            if (Sublayers.Count != 0) throw new InvalidOperationException("provider in use");
            if (!Providers.Remove(k)) throw new InvalidOperationException("no such provider");
            Log.Add("-provider");
        }
        public void AddProvider(Guid k, string name)
        {
            Need();
            if (Providers.Contains(k)) throw new InvalidOperationException("provider exists");
            Providers.Add(k);
            Log.Add("+provider");
        }
        public void AddSublayer(Guid k, Guid provider, string name)
        {
            Need();
            if (!Providers.Contains(provider)) throw new InvalidOperationException("no provider for the sublayer");
            if (Sublayers.Contains(k)) throw new InvalidOperationException("sublayer exists");
            Sublayers.Add(k);
            Log.Add("+sublayer");
        }
        public void AddFilter(Spec s, Guid provider, Guid sublayer)
        {
            Need();
            if (Added++ == RefuseAddAt) throw new InvalidOperationException("filter refused");
            if (!Providers.Contains(provider) || !Sublayers.Contains(sublayer)) throw new InvalidOperationException("nothing to hold the filter");
            if (Filters.Contains(s.Key)) throw new InvalidOperationException("filter exists");
            Filters.Add(s.Key);
            Log.Add("+filter");
        }
        public void Dispose() { }

        public string Said() { return string.Join(" ", Log.ToArray()); }
    }

    public delegate void Step();

    public static class Scenes
    {
        static StringBuilder report;

        static void Say(string name, bool ok, string about)
        {
            report.Append(ok ? "ok " : "FAIL ").Append(name);
            if (!ok && about != null) report.Append(": ").Append(about);
            report.Append("\n");
        }

        static string Thrown(Step step)
        {
            try { step(); } catch (Exception e) { return e.GetType().Name + ": " + e.Message; }
            return null;
        }

        static string Times(string word, int n)
        {
            StringBuilder b = new StringBuilder();
            for (int i = 0; i < n; i++) b.Append(" ").Append(word);
            return b.ToString();
        }

        public static string Encode(string plan)
        {
            StringBuilder b = new StringBuilder();
            foreach (Spec s in Hold.Parse(plan))
            {
                b.Append(s.Permit ? "permit" : "block").Append("\t").Append(s.Key.ToString()).Append("\t")
                 .Append(s.Weight.ToString(System.Globalization.CultureInfo.InvariantCulture)).Append("\t")
                 .Append(s.Layer.ToString()).Append("\t").Append(s.Name);
                foreach (Cond c in s.When)
                {
                    b.Append("\t").Append(c.Field.ToString()).Append("|").Append(c.Match).Append("|").Append(c.Type).Append("|").Append(c.Value);
                }
                b.Append("\n");
            }
            return b.ToString();
        }

        // `placed` is how many of the plan's filters name things that are on
        // this disk: a program that is not there is not given a filter.
        public static string Run(string plan, string pattern, int count, string provider, string sublayer, int placed)
        {
            report = new StringBuilder();
            IList<Guid> keys = Hold.Keys(pattern, count);
            Guid prov = new Guid(provider), sub = new Guid(sublayer);
            string adds = Times("+filter", placed), dels = Times("-filter", placed);

            Say("the keys are the pattern, counted", keys.Count == count && keys[0].ToString() == string.Format(pattern, 0) && keys[count - 1].ToString() == string.Format(pattern, count - 1), null);

            // Placing: one transaction, the two that hold the filters first.
            Paper e = new Paper();
            Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true);
            Say("placed in one transaction", e.Said() == "begin +provider +sublayer" + adds + " commit", e.Said());
            Say("and in place", Hold.InPlace(e, keys) && e.Filters.Count == placed && !e.Open, e.Filters.Count.ToString());

            // Again, over itself. The new one is asked of Windows first and
            // taken back; only then do the old filters go, in a transaction
            // of their own; what held them is not made twice.
            e.Log.Clear();
            Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true);
            Say("placed again over itself", e.Said() == "begin +provider +sublayer" + adds + " abort begin" + dels + " commit begin" + adds + " commit", e.Said());
            Say("one hold, not two", e.Filters.Count == placed && e.Providers.Count == 1 && e.Sublayers.Count == 1, null);

            // Windows refuses one filter: none of them stays.
            e = new Paper();
            e.RefuseAddAt = 3;
            string why = Thrown(delegate { Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true); });
            Say("a refused filter is said", why != null && why.Contains("filter refused"), why);
            Say("and leaves nothing", e.Filters.Count == 0 && e.Providers.Count == 0 && e.Sublayers.Count == 0 && !e.Open && e.Said().EndsWith(" abort"), e.Said());
            Say("so nothing is in place", !Hold.InPlace(e, keys), null);

            // The same, over an older hold: it is found out while asking,
            // and the older hold is not touched.
            e = new Paper();
            Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true);
            e.Added = 0; e.RefuseAddAt = 2; e.Log.Clear();
            why = Thrown(delegate { Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true); });
            Say("refused over an older hold", why != null && e.Said() == "begin +provider +sublayer +filter +filter abort", e.Said());
            Say("which is still in place, whole", Hold.InPlace(e, keys) && e.Filters.Count == placed && e.Providers.Count == 1 && e.Sublayers.Count == 1 && !e.Open, e.Filters.Count.ToString());

            // Accepted when asked and refused when placed for real: by then
            // the older one is gone, and that is what is answered - not "in
            // place".
            e.Added = 0; e.RefuseAddAt = placed + 2; e.Log.Clear();
            why = Thrown(delegate { Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true); });
            Say("refused only when placed for real", why != null && e.Said() == "begin +provider +sublayer" + adds + " abort begin" + dels + " commit begin +filter +filter abort", e.Said());
            Say("which leaves none in place", !Hold.InPlace(e, keys) && e.Filters.Count == 0 && !e.Open, e.Filters.Count.ToString());

            // Windows refuses the transaction itself.
            e = new Paper();
            e.RefuseCommit = true;
            why = Thrown(delegate { Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true); });
            Say("a refused commit leaves nothing", why != null && e.Filters.Count == 0 && e.Providers.Count == 0 && !e.Open, why);

            // Windows says yes and the blocks are not there: not believed.
            e = new Paper();
            e.LoseOnCommit = true;
            why = Thrown(delegate { Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true); });
            Say("taken is not believed until it is there", why != null && why.Contains("not there"), why);

            // The rehearsal's path: everything asked, then taken back. A
            // hold already in place is neither removed nor added to.
            e = new Paper();
            Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true);
            e.Log.Clear();
            List<Spec> again = Hold.Parse(plan);
            List<Guid> spare = new List<Guid>();
            foreach (Spec s in again) { s.Key = Guid.NewGuid(); spare.Add(s.Key); }
            Hold.Place(e, again, Guid.NewGuid(), Guid.NewGuid(), spare, "n", false);
            Say("a rehearsal is taken back", e.Said() == "begin +provider +sublayer" + adds + " abort", e.Said());
            Say("and changes nothing", Hold.InPlace(e, keys) && e.Filters.Count == placed && e.Providers.Count == 1 && e.Sublayers.Count == 1 && !e.Open, null);

            // Lifting: the filters, alone, first. Then what held them.
            e.Log.Clear();
            Hold.Lift(e, prov, sub, keys);
            Say("lifted, filters first", e.Said() == "begin" + dels + " commit begin -sublayer -provider commit", e.Said());
            Say("nothing left", e.Filters.Count == 0 && e.Sublayers.Count == 0 && e.Providers.Count == 0 && !e.Open, null);

            // Nothing there: nothing asked of Windows but whether.
            e = new Paper();
            Hold.Lift(e, prov, sub, keys);
            Say("lifting nothing changes nothing", e.Said() == "", e.Said());

            // A filter that will not go: said, and none of them half-gone.
            e = new Paper();
            Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true);
            e.RefuseDeleteFilter = true; e.Log.Clear();
            why = Thrown(delegate { Hold.Lift(e, prov, sub, keys); });
            Say("a filter that stays is said", why != null && why.Contains("filter stays"), why);
            Say("and the hold is whole", Hold.InPlace(e, keys) && e.Filters.Count == placed && e.Said() == "begin abort" && !e.Open, e.Said());

            // What held them will not go: no matter, the filters did.
            e = new Paper();
            Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true);
            e.RefuseDeleteSublayer = true; e.Log.Clear();
            why = Thrown(delegate { Hold.Lift(e, prov, sub, keys); });
            Say("an empty sublayer left behind is not a failure", why == null && e.Filters.Count == 0 && e.Sublayers.Count == 1 && !e.Open, why);

            // Left from a lifting like that: gone the next time.
            e.RefuseDeleteSublayer = false; e.Log.Clear();
            Hold.Lift(e, prov, sub, keys);
            Say("and goes the next time", e.Said() == "begin -sublayer -provider commit" && e.Sublayers.Count == 0, e.Said());

            // Part of a hold - the blocks gone, a permit left - is not "in
            // place", and lifting takes whatever there is of it.
            e = new Paper();
            Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true);
            e.Filters.Remove(keys[1]);
            Say("one block is not a hold in place", !Hold.InPlace(e, keys), null);
            Hold.Lift(e, prov, sub, keys);
            Say("what is left of one is lifted", e.Filters.Count == 0, null);

            // A filter under a key lifting does not look for is not lifted -
            // which is why none is ever placed (below).
            e = new Paper();
            Hold.Place(e, Hold.Parse(plan), prov, sub, keys, "n", true);
            Guid stray = Guid.NewGuid();
            e.Filters.Add(stray);
            why = Thrown(delegate { Hold.Lift(e, prov, sub, keys); });
            Say("lifting takes its own keys only", e.Filters.Count == 1 && e.Filters[0] == stray, why);

            // Plans that are refused before anything is asked of Windows.
            Refused("a key lifting does not know", plan, prov, sub, keys, delegate(List<Spec> f) { f[4].Key = Guid.NewGuid(); });
            Refused("one key twice", plan, prov, sub, keys, delegate(List<Spec> f) { f[4].Key = f[3].Key; });
            Refused("a permit where a block belongs", plan, prov, sub, keys, delegate(List<Spec> f) { Spec t = f[0]; f[0] = f[2]; f[2] = t; });
            Refused("a block that asks a question", plan, prov, sub, keys, delegate(List<Spec> f) { f[1].When.Add(f[2].When[0]); });
            Refused("a block that is not the lightest", plan, prov, sub, keys, delegate(List<Spec> f) { f[0].Weight = 3; });
            Refused("two blocks for one family", plan, prov, sub, keys, delegate(List<Spec> f) { f[1].Layer = f[0].Layer; });
            Refused("one filter", plan, prov, sub, keys, delegate(List<Spec> f) { f.RemoveRange(1, f.Count - 1); });

            // Text that is not a plan.
            Say("a line that is not a filter", Thrown(delegate { Hold.Parse("allow\tx\t0\ty\tz\n"); }) != null, null);
            Say("a short line", Thrown(delegate { Hold.Parse("block\tx\n"); }) != null, null);
            Say("a condition cut short", Thrown(delegate { Hold.Parse(plan.TrimEnd('\n') + "\t" + keys[0].ToString() + "|eq|u8\n"); }) != null, null);
            Say("a weight that is not one", Thrown(delegate { Hold.Parse(plan.Replace("\t0\t", "\t300\t")); }) != null, null);
            Say("Windows' line endings", Hold.Parse(plan.Replace("\n", "\r\n")).Count == Hold.Parse(plan).Count && Hold.Parse(plan.Replace("\n", "\r\n"))[0].Name == Hold.Parse(plan)[0].Name, null);
            return report.ToString();
        }

        public delegate void Spoil(List<Spec> filters);

        static void Refused(string name, string plan, Guid prov, Guid sub, IList<Guid> keys, Spoil spoil)
        {
            List<Spec> f = Hold.Parse(plan);
            spoil(f);
            Paper e = new Paper();
            string why = Thrown(delegate { Hold.Place(e, f, prov, sub, keys, "n", true); });
            Say("refused: " + name, why != null && why.StartsWith("FormatException") && e.Said() == "", why == null ? "it was placed" : why + " / " + e.Said());
        }
    }
}
'''

# What the PowerShell child does: compile, ask for the layout, run the
# scenes, and parse - only parse - the scripts. It calls nothing in
# RelayHold but Layout() (arithmetic) and, through the scenes, the placing
# and lifting that take an engine as their first argument.
DRIVER_PS = r'''
param([string] $Dir)
$ErrorActionPreference = 'Stop'
function Slurp([string] $name) { return [IO.File]::ReadAllText((Join-Path $Dir $name)) }
try {
    Add-Type -TypeDefinition ((Slurp 'hold.cs') + "`n" + (Slurp 'paper.cs')) -Language CSharp
} catch {
    'COMPILE FAILED'
    [string]$_.Exception.Message
    foreach ($e in $error) { if ($e.Exception) { [string]$e.Exception.Message } }
    exit 1
}
'bits: ' + [IntPtr]::Size
'layout: ' + [RelayHold.Hold]::Layout()
$plan = Slurp 'plan.txt'
[IO.File]::WriteAllText((Join-Path $Dir 'encoded.txt'), [RelayHoldTest.Scenes]::Encode($plan))
[RelayHoldTest.Scenes]::Run($plan, (Slurp 'pattern.txt'), 64, (Slurp 'provider.txt'), (Slurp 'sublayer.txt'), [int](Slurp 'placed.txt'))

foreach ($f in Get-ChildItem -LiteralPath $Dir -Filter '*.parse.ps1') {
    $tokens = $null; $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($f.FullName, [ref]$tokens, [ref]$errors)
    'parsed: ' + $f.Name + ' ' + @($errors).Count
    foreach ($e in @($errors)) { '  ' + $e.Message + ' @' + $e.Extent.StartLineNumber }
    # What two of its strings come to once PowerShell has read them: the C#
    # in its here-string, and the plan in its quotes. Read off the parse
    # tree - nothing is run.
    foreach ($name in 'RelayHoldSource', 'deep') {
        $set = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -eq ('$' + $name) }, $true) | Select-Object -First 1
        if ($set -and $set.Right.Expression -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
            [IO.File]::WriteAllText((Join-Path $Dir ($f.BaseName + '.' + $name + '.txt')), $set.Right.Expression.Value)
        }
    }
}

# The README's few lines: their declarations compile. Nothing is called.
. ([ScriptBlock]::Create((Slurp 'manual-declarations.ps1')))
'manual: ' + ((@($wfp.GetMethods() | Where-Object { $_.IsStatic } | ForEach-Object { $_.Name }) | Sort-Object) -join ',')
'''


def _powershell():
    if sys.platform != 'win32':
        return None
    root = os.environ.get('SystemRoot', r'C:\Windows')
    exe = os.path.join(root, 'System32', 'WindowsPowerShell', 'v1.0',
                       'powershell.exe')
    return exe if os.path.exists(exe) else None


def _write(folder, name, text):
    with open(os.path.join(folder, name), 'wb') as f:
        f.write(text.encode('utf-8'))


def _read(folder, name):
    with open(os.path.join(folder, name), 'rb') as f:
        return f.read().decode('utf-8-sig')


def test_placing_and_lifting_against_an_engine_of_paper():
    ps = _powershell()
    if not ps:
        print('  (skipped: needs Windows PowerShell)')
        return
    # The test must not be able to reach the firewall even by mistake.
    for text in (FAKE_CS, DRIVER_PS):
        assert 'WfpEngine' not in text and 'Rehearse' not in text
        assert not re.search(r'\]::(Place|Lift|InPlace)\(', text), \
            'only the engine-taking forms, and only from the scenes'
    assert 'Fwpm' not in FAKE_CS and 'Fwpm' not in DRIVER_PS

    with tempfile.TemporaryDirectory() as d:
        # A program that is on this disk and one that is not: the second
        # gets no filter, since Windows cannot name a program it cannot see.
        there = os.path.normpath(sys.executable)
        gone = os.path.join(d, 'not', 'here.exe')
        plan = hold.plan([there, gone], lock=True, adapter=ADAPTER)
        text = hold.encode(plan)
        placed = len(plan) - 2
        _write(d, 'hold.cs', hold.HOLD_CS)
        _write(d, 'paper.cs', FAKE_CS)
        _write(d, 'plan.txt', text)
        _write(d, 'pattern.txt', hold.KEY_PATTERN)
        _write(d, 'provider.txt', hold.PROVIDER)
        _write(d, 'sublayer.txt', hold.SUBLAYER)
        _write(d, 'placed.txt', str(placed))
        _write(d, 'driver.ps1', DRIVER_PS)

        # The scripts as they are handed to the elevated side.
        obrien = r"C:\Users\O'Brien\Relay\Relay.exe"
        deep = tun.deep_plan([obrien, there])
        wrapper = tun.KILL_PS + tun.STOP_PS + tun.WRAPPER.format(
            howf="'x'",
            exe=tun._ps_string(r"C:\Users\O'Brien\Relay\sing-box.exe"),
            ui=99, out="'o'", err="'e'", pidf="'p'", ready="'r'", failed="'f'",
            stop="'s'", done="'d'", nic="'RelayTun'", watch=1234, startup=25,
            holdf="'h'", held="'hd'", watchf="'w'",
            allow=tun._ps_list([obrien, there]),
            deep=tun._ps_string(deep),
            config=tun._ps_string('{}'))
        locked = tun.deep_plan([obrien, there], lock=True)
        lock = tun.KILL_PS + tun.LOCK_ON.format(
            allow=tun._ps_list([obrien, there]),
            deep=tun._ps_string(locked),
            said=tun._ps_string(r"C:\Users\O'Brien\state\lock.said"))
        lift = tun.KILL_PS + tun.LIFT.format(
            said=tun._ps_string(r"C:\Users\O'Brien\state\unlock.said"))
        _write(d, 'wrapper.parse.ps1', wrapper)
        _write(d, 'lock.parse.ps1', lock)
        _write(d, 'lift.parse.ps1', lift)
        _write(d, 'manual.parse.ps1', hold.MANUAL_LIFT)
        _write(d, 'exercise.parse.ps1', _exercise().script(
            r"C:\Users\O'Brien\curl.exe"))
        manual = hold.MANUAL_LIFT
        _write(d, 'manual-declarations.ps1',
               manual[:manual.index("\n'@\n") + len("\n'@\n")])

        done = subprocess.run(
            [ps, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
             '-File', os.path.join(d, 'driver.ps1'), '-Dir', d],
            capture_output=True, text=True, timeout=300)
        out = done.stdout.replace('\r\n', '\n')
        assert done.returncode == 0 and 'COMPILE FAILED' not in out, \
            (out[-3000:], done.stderr[-2000:])
        lines = [x for x in out.split('\n') if x.strip()]

        # 64-bit, laid out as the SDK lays them out. The C# refuses to open
        # the engine on anything else; this is where that is found out
        # before a release rather than on somebody's machine.
        assert 'bits: 8' in lines, lines[:3]
        layout = [x[8:] for x in lines if x.startswith('layout: ')]
        assert layout == [hold.LAYOUT], layout

        # The C# reads a plan exactly as Python wrote it.
        assert _read(d, 'encoded.txt') == text

        scenes = [x for x in lines if x.startswith(('ok ', 'FAIL '))]
        failed = [x for x in scenes if x.startswith('FAIL ')]
        assert not failed, '\n' + '\n'.join(failed)
        assert len(scenes) == 38, (len(scenes), scenes)
        for line in scenes:
            print('   ', line[3:])

        # PowerShell reads every script whole, with nothing left over.
        parsed = dict(x[8:].rsplit(' ', 1) for x in lines
                      if x.startswith('parsed: '))
        assert parsed == {'wrapper.parse.ps1': '0', 'lock.parse.ps1': '0',
                          'lift.parse.ps1': '0', 'manual.parse.ps1': '0',
                          'exercise.parse.ps1': '0'}, out
        # And what it finds in them is what was put in: the C#, whole, in
        # every script; the plan, with its tabs, lines and the quote in
        # O'Brien, where a block is asked for.
        for stem in ('wrapper', 'lock', 'lift'):
            got = _read(d, f'{stem}.parse.RelayHoldSource.txt')
            assert got.replace('\r\n', '\n').strip('\n') \
                == hold.HOLD_CS.strip('\n'), stem
        assert _read(d, 'wrapper.parse.deep.txt') == deep
        assert "O'Brien" in deep and '\t' in deep and deep.count('\n') > 10
        assert tun._ps_string(locked) in lock

        # The README's lines declare what they then call.
        assert 'manual: FwpmEngineClose0,FwpmEngineOpen0,' \
            'FwpmFilterDeleteByKey0' in lines, lines[-3:]


# ------------------------------------ the word of the hold, over stand-ins

# Enter-RelayDeepHold and Exit-RelayDeepHold are what keep the word of the
# hold true, and they are run here as they are - with the registry played by
# a variable and Windows by another. Nothing else of hold.py's PowerShell is
# in the child at all, so a stand-in that is missing is "no such command",
# never the real one.
WORD_PS = r'''
param([string] $Dir)
$ErrorActionPreference = 'Stop'
function Get-RelayHoldMark { return [string]$script:mark }
function Set-RelayHoldMark {
    param([string] $Value)
    $script:writes++
    if ($script:deaf -eq 'always' -or ($script:deaf -eq 'later' -and $script:writes -gt 1)) { return $false }
    $script:mark = $Value
    return $true
}
function Remove-RelayHoldMark { $script:mark = '' }
function Open-RelayHold { if (-not $script:compiles) { return 'it cannot be compiled' } }
function Set-RelayDeepHold {
    param([string] $Plan)
    $script:asked++
    $script:markWhenAsked = $script:mark
    if ($script:place -eq 'placed') { $script:filters = $true; return }
    if ($script:place -eq 'refused') { return 'Windows refused' }
    if ($script:place -eq 'lost') { $script:filters = $false; return 'Windows refused, after the old ones went' }
    $script:filters = $true
    return 'placed, and then something threw'
}
function Clear-RelayDeepHold {
    $script:asked++
    if ($script:clear -eq 'lifts') { $script:filters = $false; return }
    return 'Windows refused'
}
function Test-RelayDeepHold { if ($script:answers) { return [bool]$script:filters } }

. ([ScriptBlock]::Create([IO.File]::ReadAllText((Join-Path $Dir 'word.ps1'))))

function Kind($why) {
    if ($null -eq $why) { return 'none' }
    if ($why -is [string] -and $why) { return 'said' }
    return 'other'
}

foreach ($was in '', 'placing', '1') {
    foreach ($before in $false, $true) {
        foreach ($compiles in $true, $false) {
            foreach ($deaf in 'no', 'always', 'later') {
                foreach ($place in 'placed', 'refused', 'lost', 'threw') {
                    foreach ($answers in $true, $false) {
                        $script:mark = $was; $script:filters = $before
                        $script:compiles = $compiles; $script:deaf = $deaf
                        $script:place = $place; $script:answers = $answers
                        $script:asked = 0; $script:writes = 0; $script:markWhenAsked = '-'
                        $why = Enter-RelayDeepHold 'a plan'
                        'enter ' + (@($was, [int]$before, [int]$compiles, $deaf, $place, [int]$answers, $script:mark, [int]$script:filters, (Kind $why), $script:asked, $script:markWhenAsked) -join '|')
                    }
                }
            }
        }
    }
}
foreach ($was in '', 'placing', '1') {
    foreach ($before in $false, $true) {
        foreach ($clear in 'lifts', 'refuses') {
            $script:mark = $was; $script:filters = $before; $script:clear = $clear
            $script:asked = 0
            $why = Exit-RelayDeepHold
            'exit ' + (@($was, [int]$before, $clear, $script:mark, [int]$script:filters, (Kind $why), $script:asked) -join '|')
        }
    }
}
'''


def _function(name):
    """One function of hold.HOLD_PS, as text: from its first line to the
    closing brace in the first column."""
    found = re.search(r'^function ' + re.escape(name) + r' \{\n.*?^\}\n',
                      hold.HOLD_PS, re.S | re.M)
    assert found, name
    return found.group(0)


def test_the_word_of_the_hold_is_kept_true():
    word = _function('Enter-RelayDeepHold') + '\n' \
        + _function('Exit-RelayDeepHold')
    # The two reach Windows and the registry only through these, which is
    # what lets them be run here: nothing in their text could touch either.
    stood_in = {'Open-RelayHold', 'Get-RelayHoldMark', 'Set-RelayHoldMark',
                'Remove-RelayHoldMark', 'Set-RelayDeepHold',
                'Clear-RelayDeepHold', 'Test-RelayDeepHold'}
    code = '\n'.join(line.split('#', 1)[0] for line in word.splitlines())
    called = set(re.findall(r'\b[A-Z][a-z]+-[A-Z]\w+', code)) \
        - {'Enter-RelayDeepHold', 'Exit-RelayDeepHold'}
    assert called == stood_in, called ^ stood_in
    for name in stood_in:
        assert re.search(r'^function ' + name + r'\b', WORD_PS, re.M), name
    for never in ('Add-Type', 'RelayHold.', 'HKLM', 'Fwpm', 'NetFirewall',
                  'netsh', 'Item', 'Registry', 'Start-Process', 'Invoke-',
                  '::', '&'):
        assert never not in code, never
    for never in ('Add-Type', 'RelayHold.', 'HKLM', 'Fwpm', 'NetFirewall',
                  'netsh', 'Registry', 'Start-Process', 'hold.cs'):
        assert never not in WORD_PS, never
    # And the firewall's hold goes through these two, not round them.
    block = tun.KILL_PS[len(hold.HOLD_PS):]
    assert '$deepWhy = Enter-RelayDeepHold $Deep' in block
    assert '$why = Exit-RelayDeepHold' in block
    for raw in ('Set-RelayDeepHold', 'Clear-RelayDeepHold',
                'Set-RelayHoldMark', 'Remove-RelayHoldMark'):
        assert raw not in block, raw

    ps = _powershell()
    if not ps:
        print('  (skipped: needs Windows PowerShell)')
        return
    with tempfile.TemporaryDirectory() as d:
        _write(d, 'word.ps1', word)
        _write(d, 'driver.ps1', WORD_PS)
        done = subprocess.run(
            [ps, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
             '-File', os.path.join(d, 'driver.ps1'), '-Dir', d],
            capture_output=True, text=True, timeout=300)
    out = done.stdout.replace('\r\n', '\n')
    assert done.returncode == 0 and not done.stderr.strip(), \
        (out[-2000:], done.stderr[-2000:])
    lines = [x for x in out.split('\n') if x.strip()]
    enter = [x[6:].split('|') for x in lines if x.startswith('enter ')]
    leave = [x[5:].split('|') for x in lines if x.startswith('exit ')]
    assert len(enter) == 3 * 2 * 2 * 3 * 4 * 2 and len(leave) == 12, \
        (len(enter), len(leave), lines[-5:])
    assert len(lines) == len(enter) + len(leave), 'nothing else was printed'

    for row in enter:
        was, deaf, place, mark, kind, at_ask = \
            row[0], row[3], row[4], row[6], row[8], row[10]
        before, compiles, answers, after, asked = \
            (int(row[i]) for i in (1, 2, 5, 7, 9))
        assert kind in ('none', 'said'), row
        failed = kind == 'said'
        # What cannot be compiled asks nothing of Windows and writes no
        # word: one written there could never be cleared.
        if not compiles:
            assert failed and asked == 0 and mark == was, row
        # Windows is asked only once "placing" is written down.
        if asked:
            assert asked == 1 and at_ask == 'placing', row
        # Filters are never left with no word of them. (Unless that is how
        # the machine was found, with nothing to be learned or written.)
        if after and not (before and not was):
            assert mark, row
        # "Placed" is only ever written over filters that are there. (The
        # same exception: found saying so, with no way to find out.)
        if mark == '1' and not after:
            assert was == '1' and not before and (
                not compiles or (deaf == 'always' and not answers)), row
        # "Nothing to say" means placed, asked about, there, and written.
        if not failed:
            assert mark == '1' and after and place == 'placed' \
                and answers and compiles, row
        if compiles and deaf == 'no' and place == 'placed' and answers:
            assert not failed and mark == '1', row
        # Known to be gone: no word is left.
        if compiles and answers and not after:
            assert mark == '', row
        # Windows cannot be asked: the word is "placing" - lifting acts on
        # it, nobody reads it as held - whatever it was before.
        if compiles and not answers and deaf != 'always':
            assert mark == 'placing', row
        # Not placed, and Windows has filters: the word from before stands.
        if compiles and deaf == 'no' and answers and after and failed:
            assert mark == (was or 'placing'), row

    for row in leave:
        was, clear, mark, kind = row[0], row[2], row[3], row[5]
        before, after, asked = (int(row[i]) for i in (1, 4, 6))
        assert kind in ('none', 'said'), row
        if not was:
            # No word: Windows is not even asked.
            assert (mark, after, asked, kind) == ('', before, 0, 'none'), row
        elif clear == 'lifts':
            # On any word, placed or only begun.
            assert (mark, after, asked, kind) == ('', 0, 1, 'none'), row
        else:
            # Refused: the word stays, and so "held" stays what is said.
            assert (mark, after, asked, kind) == (was, before, 1, 'said'), row
    print(f'    {len(enter)} ways in and {len(leave)} ways out')


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_') and callable(fn):
            fn()
            print('ok', name)
