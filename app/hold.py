"""The hold below Windows Firewall.

tun.KILL_PS holds the machine with Windows Firewall: "block outbound by
default", and allow rules for Relay. That stops a program nobody has made a
rule for. It does not stop one that has an allow rule of its own, because
Windows Firewall asks a profile's default only when no rule matches - and
Store apps, parts of Windows, and every program on a machine that is run on
a list of allowed programs have exactly such a rule.

Windows Firewall is itself a set of filters in the Windows Filtering
Platform (WFP), and anybody may add their own beside them. Filters live in
sublayers; each sublayer gives one answer, and a block from any of them is a
block whatever the others said. So this adds a sublayer of our own:

    block everything outbound                              weight 0
    permit Relay's own programs, the local network,
           DHCP and IPv6 neighbour discovery               weight 12
    block  DNS (port 53)                                   weight 13
    permit what leaves from the adapter's own address      weight 14  (lock)
    permit loopback                                        weight 15

Inside a sublayer the heaviest filter that matches decides, which is how
"everything except Relay" can be said here and cannot be said with firewall
rules. A permit of ours only means "not blocked by us": Windows Firewall
still has its say afterwards, so a machine's own rules go on applying to
whatever we let through.

The filters are persistent: Windows keeps them and puts them back when its
filtering service starts, so the hold is there after a restart with nothing
of ours running. Outbound connections only (IPv4 and IPv6), like the
firewall hold it stands under.

Being able to lift it matters more than being able to place it, so:

  - every filter has a key from one fixed list (FILTER_KEYS). Lifting is
    "delete each of those keys", which needs no record of what was placed,
    and a few lines of PowerShell can do it on a machine Relay is no longer
    on (MANUAL_LIFT, which the README prints);
  - placing refuses a plan with a key outside that list;
  - the filters are removed in a transaction of their own, before the
    sublayer and provider that held them, so nothing about those two can
    keep a block in place.

Windows offers no command for any of this - netsh can only show filters - so
the calls are made from the elevated PowerShell that already places the
firewall hold, through a small piece of C# it compiles (HOLD_CS). No program
of ours runs elevated for it, and the script is hash-checked like every
other one (sweep.elevated).

What is decided here, in Python, is the plan: which filters, in what order.
It is plain data, and hold-test.py reads it as that. The C# only carries a
plan into Windows. It knows nothing about Relay.

Layer and field identifiers, constants and structure sizes are the ones in
the Windows SDK (fwpmu.h, fwptypes.h, fwpmtypes.h), checked against the
copies in wireguard-windows' tunnel/firewall.

Nothing in this module touches the firewall when imported or tested. The
only code that does is the PowerShell text, when an elevated shell runs it.
"""

import ipaddress
import os

# Ours, made up once and never changed: lifting looks for exactly these.
PROVIDER = '6d0a1c5e-3b7f-4e52-a000-0052656c6179'
SUBLAYER = '6d0a1c5e-3b7f-4e52-a001-0052656c6179'
# {0:x2} is .NET's spelling of "two hex digits": the pattern is handed to
# PowerShell and C# as it is.
KEY_PATTERN = '6d0a1c5e-3b7f-4e52-b0{0:x2}-0052656c6179'
KEY_COUNT = 64
NAME = 'Relay hold'

# The word that a hold is there, for a window that cannot ask Windows itself
# (its record of filters is closed to an unelevated program) and for whatever
# lifts one. In a key of its own, beside the firewall hold's and not inside
# it: every copy of Relay from before these filters removes that key when it
# lifts "the firewall hold", and a word that went with it would leave the
# filters in place with nothing knowing of them.
#
#   PLACING  from before the first filter is asked of Windows
#   PLACED   once Windows has been asked and the blocks are there
#
# Lifting acts on either. Only PLACED is ever read as "it is holding".
MARK_KEY = r'SOFTWARE\Relay\Hold'
MARK_VALUE = 'Deep'
PLACING, PLACED = 'placing', '1'


def key(index):
    """The key of the filter in place `index`."""
    if not 0 <= index < KEY_COUNT:
        raise ValueError(f'a hold has {KEY_COUNT} places, not {index + 1}')
    return KEY_PATTERN.replace('{0:x2}', f'{index:02x}')


FILTER_KEYS = tuple(key(i) for i in range(KEY_COUNT))

# Outbound connections, where Windows asks "may this program connect".
LAYERS = {
    4: 'c38d57d1-05a7-4c33-904f-7fbceee60e82',   # FWPM_LAYER_ALE_AUTH_CONNECT_V4
    6: '4a72393b-319f-44bc-84c3-ba54dcb3b6b4',   # FWPM_LAYER_ALE_AUTH_CONNECT_V6
}
FIELDS = {
    'app': 'd78e1e87-8644-4ea5-9437-d809ecefc971',     # FWPM_CONDITION_ALE_APP_ID
    'local': 'd9ee00de-c1ef-4617-bfe3-ffd8f5a08957',   # ..._IP_LOCAL_ADDRESS
    'remote': 'b235ae9a-1d64-49b8-a44c-5ff3d9095045',  # ..._IP_REMOTE_ADDRESS
    'proto': '3971ef2b-623e-4f9a-8cb1-6e79b806b9a7',   # ..._IP_PROTOCOL
    # For ICMP these two carry the type and the code.
    'lport': '0c1ba1af-5765-453f-af22-a8f791ac775b',   # ..._IP_LOCAL_PORT
    'rport': 'c35a604d-d22b-4e1a-91b4-68f674ee674b',   # ..._IP_REMOTE_PORT
    'flags': '632ce23b-5167-435c-86d7-e903684aa80c',   # FWPM_CONDITION_FLAGS
}
TCP, UDP, ICMP6 = 6, 17, 58
LOOPBACK = 1        # FWP_CONDITION_FLAG_IS_LOOPBACK

# The same addresses the firewall hold's "local network" rule lets out to.
LAN4 = ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16',
        '224.0.0.0/4', '255.255.255.255/32')
LAN6 = ('fe80::/10', 'ff00::/8')

# Heaviest first. See the module's own words for why this order.
W_LOOPBACK, W_ADAPTER, W_DNS, W_PERMIT, W_BLOCK = 15, 14, 13, 12, 0

# Two places for the blocks, and the fixed permits; the rest are programs,
# two each (IPv4 and IPv6).
MAX_PROGRAMS = 20


def _is(field, kind, value, match='eq'):
    return (FIELDS[field], match, kind, str(value))


def plan(programs, lock=False, adapter=None):
    """The filters of a hold, as a list of dicts in the order they are
    placed: key, name, layer (4 or 6), permit (bool), weight, when.

    `when` is conditions as (field, match, type, value). Conditions on
    different fields must all hold; several on the same field are
    alternatives.

    `programs` are let out (Relay's own - tun.carriers_of_a_reconnect).
    With `lock`, what leaves from `adapter` (the adapter's own address) is
    let out too: the lock's hold stays in place while connected, and that
    is how the connection's traffic passes it. Without, there is no such
    filter - the kill switch's hold is lifted once a new adapter is up.

    The first two are always the blocks, IPv4 then IPv6, in places 0 and 1:
    those two being there is what "in place" means to whoever asks.
    """
    programs = [p for p in programs if p]
    seen, unique = set(), []
    for p in programs:
        folded = os.path.normcase(os.path.normpath(p))
        if folded not in seen:
            seen.add(folded)
            unique.append(p)
    if len(unique) > MAX_PROGRAMS:
        raise ValueError(f'a hold lets out at most {MAX_PROGRAMS} programs')
    for p in unique:
        if '\t' in p or '\n' in p or '\r' in p or '|' in p:
            raise ValueError('not a path a hold can name: ' + repr(p))
    if lock:
        address = ipaddress.ip_address(adapter)     # raises on nonsense
        if address.version != 4:
            raise ValueError('the adapter has an IPv4 address')

    out = []

    def add(name, version, permit, weight, when=()):
        out.append({'key': key(len(out)),
                    'name': f'{name} (IPv{version})',
                    'layer': version, 'permit': permit, 'weight': weight,
                    'when': list(when)})

    for v in (4, 6):
        add('block everything else', v, False, W_BLOCK)
    for v in (4, 6):
        add('loopback', v, True, W_LOOPBACK,
            [_is('flags', 'u32', LOOPBACK, 'all')])
    if lock:
        add('through the adapter', 4, True, W_ADAPTER,
            [_is('local', 'v4', address)])
    for v in (4, 6):
        # Beats every permit under it: no lookup leaves on the bare line,
        # Relay's own included, and none to the router either. Above it,
        # only loopback and (with the lock) the adapter, where a lookup is
        # answered by sing-box.
        add('no DNS', v, False, W_DNS,
            [_is('proto', 'u8', UDP), _is('proto', 'u8', TCP),
             _is('rport', 'u16', 53)])
    # Without these the address lease runs out and the neighbours are
    # forgotten, and the line the next connection needs goes with them.
    add('DHCP', 4, True, W_PERMIT,
        [_is('proto', 'u8', UDP), _is('lport', 'u16', 68),
         _is('rport', 'u16', 67)])
    add('DHCP', 6, True, W_PERMIT,
        [_is('proto', 'u8', UDP), _is('lport', 'u16', 546),
         _is('rport', 'u16', 547)])
    add('neighbour discovery', 6, True, W_PERMIT,
        [_is('proto', 'u8', ICMP6),
         # Router solicitation, neighbour solicitation and advertisement.
         _is('lport', 'u16', 133), _is('lport', 'u16', 135),
         _is('lport', 'u16', 136), _is('rport', 'u16', 0)])
    add('local network', 4, True, W_PERMIT,
        [_is('remote', 'v4net', net) for net in LAN4])
    add('local network', 6, True, W_PERMIT,
        [_is('remote', 'v6net', net) for net in LAN6])
    for p in unique:
        for v in (4, 6):
            add(os.path.basename(p) or p, v, True, W_PERMIT,
                [_is('app', 'app', p)])
    return out


def encode(filters):
    """A plan as the text HOLD_CS reads: a filter a line, tab-separated -
    permit|block, key, weight, layer, name, then conditions as
    field|match|type|value. A path can hold neither a tab nor a bar."""
    lines = []
    for f in filters:
        cells = ['permit' if f['permit'] else 'block', f['key'],
                 str(int(f['weight'])), LAYERS[f['layer']],
                 f['name'].replace('\t', ' ')]
        cells += ['|'.join(c) for c in f['when']]
        lines.append('\t'.join(cells))
    return '\n'.join(lines) + '\n'


def text(programs, lock=False, adapter=None):
    """plan() as encode() writes it: what is handed to the elevated side."""
    return encode(plan(programs, lock=lock, adapter=adapter))


# The structures' sizes and the places of the fields that are easy to get
# wrong, on 64-bit Windows, as the SDK's headers lay them out. The C# reports
# its own (Layout.Describe) and refuses to touch the firewall if they differ.
LAYOUT = ('FILTER=200 flags@32 provider@40 layer@64 sublayer@80 weight@96 '
          'count@112 conditions@120 action@128 context@152 id@176 '
          'effective@184 CONDITION=40 match@16 value@24 SUBLAYER=72 '
          'flags@32 provider@40 weight@64 PROVIDER=64 flags@32 service@56 '
          'VALUE=16 value@8 BLOB=16 data@8 DISPLAY=16 ACTION=20')

# C# 5, which is what Windows PowerShell 5.1's Add-Type compiles. No string
# interpolation, no null-conditional, no out variables.
HOLD_CS = r'''
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;

namespace RelayHold
{
    public sealed class Cond
    {
        public Guid Field;
        public string Match;
        public string Type;
        public string Value;
    }

    public sealed class Spec
    {
        public Guid Key;
        public bool Permit;
        public byte Weight;
        public Guid Layer;
        public string Name;
        public List<Cond> When = new List<Cond>();
    }

    // What placing and lifting need of Windows, and nothing else - so the
    // order things are done in can be run against something that only
    // writes it down.
    public interface IEngine : IDisposable
    {
        void Begin();
        void Commit();
        void Abort();
        bool HasFilter(Guid key);
        bool HasSublayer(Guid key);
        bool HasProvider(Guid key);
        void DeleteFilter(Guid key);
        void DeleteSublayer(Guid key);
        void DeleteProvider(Guid key);
        void AddProvider(Guid key, string name);
        void AddSublayer(Guid key, Guid provider, string name);
        void AddFilter(Spec spec, Guid provider, Guid sublayer);
    }

    public static class Hold
    {
        public static List<Guid> Keys(string pattern, int count)
        {
            List<Guid> keys = new List<Guid>();
            for (int i = 0; i < count; i++)
            {
                keys.Add(new Guid(string.Format(CultureInfo.InvariantCulture, pattern, i)));
            }
            return keys;
        }

        public static List<Spec> Parse(string text)
        {
            List<Spec> filters = new List<Spec>();
            foreach (string raw in text.Split('\n'))
            {
                string line = raw.TrimEnd('\r');
                if (line.Length == 0) continue;
                string[] f = line.Split('\t');
                if (f.Length < 5 || (f[0] != "permit" && f[0] != "block"))
                {
                    throw new FormatException("not a line of a hold: " + line);
                }
                Spec s = new Spec();
                s.Permit = f[0] == "permit";
                s.Key = new Guid(f[1]);
                s.Weight = byte.Parse(f[2], CultureInfo.InvariantCulture);
                s.Layer = new Guid(f[3]);
                s.Name = f[4];
                for (int i = 5; i < f.Length; i++)
                {
                    string[] c = f[i].Split(new char[] { '|' }, 4);
                    if (c.Length != 4)
                    {
                        throw new FormatException("not a condition: " + f[i]);
                    }
                    Cond cond = new Cond();
                    cond.Field = new Guid(c[0]);
                    cond.Match = c[1];
                    cond.Type = c[2];
                    cond.Value = c[3];
                    s.When.Add(cond);
                }
                filters.Add(s);
            }
            return filters;
        }

        // What must be true of a plan before any of it is placed. A filter
        // under a key that lifting does not look for could never be lifted;
        // and the first two places are the blocks, which is what "in place"
        // is read from afterwards.
        public static void Check(IList<Spec> filters, IList<Guid> keys)
        {
            if (keys.Count < 2 || filters.Count < 2)
            {
                throw new FormatException("a hold has two blocks at least");
            }
            List<Guid> used = new List<Guid>();
            foreach (Spec s in filters)
            {
                if (!keys.Contains(s.Key))
                {
                    throw new FormatException("a filter with a key that lifting does not know: " + s.Name);
                }
                if (used.Contains(s.Key))
                {
                    throw new FormatException("two filters with one key: " + s.Name);
                }
                used.Add(s.Key);
            }
            for (int i = 0; i < 2; i++)
            {
                Spec s = filters[i];
                if (s.Key != keys[i] || s.Permit || s.When.Count != 0 || s.Weight != 0)
                {
                    throw new FormatException("the first two filters are the blocks");
                }
            }
            if (filters[0].Layer == filters[1].Layer)
            {
                throw new FormatException("one block for IPv4 and one for IPv6");
            }
        }

        static bool Missing(Spec s)
        {
            foreach (Cond c in s.When)
            {
                if (c.Type == "app" && !File.Exists(c.Value)) return true;
            }
            return false;
        }

        static List<Guid> Existing(IEngine e, IList<Guid> keys)
        {
            List<Guid> there = new List<Guid>();
            foreach (Guid k in keys)
            {
                if (e.HasFilter(k)) there.Add(k);
            }
            return there;
        }

        static void Quietly(IEngine e)
        {
            try { e.Abort(); } catch (Exception) { }
        }

        // The filters, and only them, in a transaction of their own: they
        // are what blocks, and nothing else is allowed to fail them.
        static void Remove(IEngine e, IList<Guid> there)
        {
            if (there.Count == 0) return;
            e.Begin();
            try
            {
                foreach (Guid k in there) e.DeleteFilter(k);
                e.Commit();
            }
            catch (Exception)
            {
                Quietly(e);
                throw;
            }
        }

        public static bool InPlace(IEngine e, IList<Guid> keys)
        {
            return e.HasFilter(keys[0]) && e.HasFilter(keys[1]);
        }

        static Spec Under(Spec s, Guid key)
        {
            Spec c = new Spec();
            c.Key = key;
            c.Permit = s.Permit;
            c.Weight = s.Weight;
            c.Layer = s.Layer;
            c.Name = s.Name;
            c.When = s.When;
            return c;
        }

        // All of it or none of it: Windows takes the filters in one
        // transaction, and what is asked afterwards is whether the blocks
        // are really there.
        //
        // A hold of ours already there has to go before this one can take
        // its keys, and for that moment the firewall's own hold is the only
        // one. So the new one is asked of Windows first, under keys of its
        // own, and taken back: a plan Windows refuses must not cost the
        // hold that is in place.
        public static void Place(IEngine e, IList<Spec> filters, Guid provider, Guid sublayer, IList<Guid> keys, string name, bool commit)
        {
            Check(filters, keys);
            if (commit)
            {
                List<Guid> there = Existing(e, keys);
                if (there.Count != 0)
                {
                    List<Spec> trial = new List<Spec>();
                    foreach (Spec s in filters) trial.Add(Under(s, Guid.NewGuid()));
                    Add(e, trial, Guid.NewGuid(), Guid.NewGuid(), name, false);
                    Remove(e, there);
                }
            }
            Add(e, filters, provider, sublayer, name, commit);
            if (commit && !InPlace(e, keys))
            {
                throw new InvalidOperationException("Windows took the filters and they are not there");
            }
        }

        static void Add(IEngine e, IList<Spec> filters, Guid provider, Guid sublayer, string name, bool commit)
        {
            bool hasProvider = e.HasProvider(provider);
            bool hasSublayer = e.HasSublayer(sublayer);
            e.Begin();
            try
            {
                if (!hasProvider) e.AddProvider(provider, name);
                if (!hasSublayer) e.AddSublayer(sublayer, provider, name);
                foreach (Spec s in filters)
                {
                    if (!Missing(s)) e.AddFilter(s, provider, sublayer);
                }
                if (commit) e.Commit(); else e.Abort();
            }
            catch (Exception)
            {
                Quietly(e);
                throw;
            }
        }

        public static void Lift(IEngine e, Guid provider, Guid sublayer, IList<Guid> keys)
        {
            Remove(e, Existing(e, keys));
            if (Existing(e, keys).Count != 0)
            {
                throw new InvalidOperationException("the filters are still there after being removed");
            }
            // What held them goes too, where Windows lets it. Empty, the two
            // block nothing, so a refusal here leaves no hold behind.
            try
            {
                bool hasSublayer = e.HasSublayer(sublayer);
                bool hasProvider = e.HasProvider(provider);
                if (!hasSublayer && !hasProvider) return;
                e.Begin();
                try
                {
                    if (hasSublayer) e.DeleteSublayer(sublayer);
                    if (hasProvider) e.DeleteProvider(provider);
                    e.Commit();
                }
                catch (Exception)
                {
                    Quietly(e);
                }
            }
            catch (Exception) { }
        }

        // The same, against Windows itself. These are the only four ways in
        // that reach the firewall.

        public static void Place(string plan, string provider, string sublayer, string keyPattern, int keyCount, string name)
        {
            List<Guid> keys = Keys(keyPattern, keyCount);
            List<Spec> filters = Parse(plan);
            Check(filters, keys);
            using (WfpEngine e = new WfpEngine())
            {
                Place(e, filters, new Guid(provider), new Guid(sublayer), keys, name, true);
            }
        }

        // Everything placing does, taken back before Windows acts on any of
        // it: whether this machine accepts each filter, with nothing held
        // and nothing changed. Under keys of its own, so a hold that is in
        // place neither gets in its way nor is touched.
        public static int Rehearse(string plan, string keyPattern, int keyCount, string name)
        {
            List<Guid> keys = Keys(keyPattern, keyCount);
            List<Spec> filters = Parse(plan);
            Check(filters, keys);
            int placed = 0;
            List<Guid> spare = new List<Guid>();
            foreach (Spec s in filters)
            {
                s.Key = Guid.NewGuid();
                spare.Add(s.Key);
                if (!Missing(s)) placed++;
            }
            using (WfpEngine e = new WfpEngine())
            {
                Place(e, filters, Guid.NewGuid(), Guid.NewGuid(), spare, name, false);
            }
            return placed;
        }

        public static void Lift(string provider, string sublayer, string keyPattern, int keyCount)
        {
            using (WfpEngine e = new WfpEngine())
            {
                Lift(e, new Guid(provider), new Guid(sublayer), Keys(keyPattern, keyCount));
            }
        }

        public static bool InPlace(string keyPattern, int keyCount)
        {
            using (WfpEngine e = new WfpEngine())
            {
                return InPlace(e, Keys(keyPattern, keyCount));
            }
        }

        public static string Layout()
        {
            return Native.Describe();
        }
    }

    [StructLayout(LayoutKind.Sequential)]
    struct DISPLAY { public IntPtr name; public IntPtr description; }

    [StructLayout(LayoutKind.Sequential)]
    struct BLOB { public uint size; public IntPtr data; }

    // FWP_VALUE0 and FWP_CONDITION_VALUE0: a type, and a union that is as
    // wide as a pointer. Small numbers sit in the union itself.
    [StructLayout(LayoutKind.Sequential)]
    struct VALUE { public uint type; public IntPtr value; }

    [StructLayout(LayoutKind.Sequential)]
    struct ACTION { public uint type; public Guid filterType; }

    // union { UINT64 rawContext; GUID providerContextKey; }
    [StructLayout(LayoutKind.Sequential)]
    struct CONTEXT { public ulong a; public ulong b; }

    [StructLayout(LayoutKind.Sequential)]
    struct CONDITION
    {
        public Guid fieldKey;
        public uint matchType;
        public VALUE conditionValue;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct FILTER
    {
        public Guid filterKey;
        public DISPLAY displayData;
        public uint flags;
        public IntPtr providerKey;
        public BLOB providerData;
        public Guid layerKey;
        public Guid subLayerKey;
        public VALUE weight;
        public uint numFilterConditions;
        public IntPtr filterCondition;
        public ACTION action;
        public CONTEXT context;
        public IntPtr reserved;
        public ulong filterId;
        public VALUE effectiveWeight;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct SUBLAYER
    {
        public Guid subLayerKey;
        public DISPLAY displayData;
        public uint flags;
        public IntPtr providerKey;
        public BLOB providerData;
        public ushort weight;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct PROVIDER
    {
        public Guid providerKey;
        public DISPLAY displayData;
        public uint flags;
        public BLOB providerData;
        public IntPtr serviceName;
    }

    static class Native
    {
        public const uint RPC_C_AUTHN_DEFAULT = 0xFFFFFFFF;
        public const uint PERSISTENT = 0x00000001;      // filter, sublayer and provider alike
        public const uint ACTION_BLOCK = 0x00001001;    // FWP_ACTION_BLOCK
        public const uint ACTION_PERMIT = 0x00001002;   // FWP_ACTION_PERMIT
        public const uint MATCH_EQUAL = 0;
        public const uint MATCH_FLAGS_ALL_SET = 6;
        public const uint FWP_UINT8 = 1;
        public const uint FWP_UINT16 = 2;
        public const uint FWP_UINT32 = 3;
        public const uint FWP_BYTE_BLOB_TYPE = 12;
        public const uint FWP_V4_ADDR_MASK = 0x100;
        public const uint FWP_V6_ADDR_MASK = 0x101;
        public const uint FILTER_NOT_FOUND = 0x80320003;    // FWP_E_FILTER_NOT_FOUND
        public const uint PROVIDER_NOT_FOUND = 0x80320005;  // FWP_E_PROVIDER_NOT_FOUND
        public const uint SUBLAYER_NOT_FOUND = 0x80320007;  // FWP_E_SUBLAYER_NOT_FOUND
        public const uint NOT_FOUND = 0x80320008;           // FWP_E_NOT_FOUND

        [DllImport("fwpuclnt.dll", CharSet = CharSet.Unicode)]
        public static extern uint FwpmEngineOpen0(string serverName, uint authnService, IntPtr authIdentity, IntPtr session, out IntPtr engineHandle);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmEngineClose0(IntPtr engineHandle);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmTransactionBegin0(IntPtr engineHandle, uint flags);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmTransactionCommit0(IntPtr engineHandle);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmTransactionAbort0(IntPtr engineHandle);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmProviderAdd0(IntPtr engineHandle, ref PROVIDER provider, IntPtr sd);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmProviderGetByKey0(IntPtr engineHandle, ref Guid key, out IntPtr provider);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmProviderDeleteByKey0(IntPtr engineHandle, ref Guid key);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmSubLayerAdd0(IntPtr engineHandle, ref SUBLAYER subLayer, IntPtr sd);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmSubLayerGetByKey0(IntPtr engineHandle, ref Guid key, out IntPtr subLayer);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmSubLayerDeleteByKey0(IntPtr engineHandle, ref Guid key);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmFilterAdd0(IntPtr engineHandle, ref FILTER filter, IntPtr sd, out ulong id);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmFilterGetByKey0(IntPtr engineHandle, ref Guid key, out IntPtr filter);
        [DllImport("fwpuclnt.dll")]
        public static extern uint FwpmFilterDeleteByKey0(IntPtr engineHandle, ref Guid key);
        [DllImport("fwpuclnt.dll", CharSet = CharSet.Unicode)]
        public static extern uint FwpmGetAppIdFromFileName0(string fileName, out IntPtr appId);
        [DllImport("fwpuclnt.dll")]
        public static extern void FwpmFreeMemory0(ref IntPtr p);

        static int At(Type t, string field)
        {
            return Marshal.OffsetOf(t, field).ToInt32();
        }

        public static string Describe()
        {
            Type f = typeof(FILTER), c = typeof(CONDITION), s = typeof(SUBLAYER), p = typeof(PROVIDER);
            return string.Format(CultureInfo.InvariantCulture,
                "FILTER={0} flags@{1} provider@{2} layer@{3} sublayer@{4} weight@{5} count@{6} conditions@{7} action@{8} context@{9} id@{10} effective@{11} "
                + "CONDITION={12} match@{13} value@{14} SUBLAYER={15} flags@{16} provider@{17} weight@{18} PROVIDER={19} flags@{20} service@{21} "
                + "VALUE={22} value@{23} BLOB={24} data@{25} DISPLAY={26} ACTION={27}",
                Marshal.SizeOf(f), At(f, "flags"), At(f, "providerKey"), At(f, "layerKey"), At(f, "subLayerKey"), At(f, "weight"),
                At(f, "numFilterConditions"), At(f, "filterCondition"), At(f, "action"), At(f, "context"), At(f, "filterId"), At(f, "effectiveWeight"),
                Marshal.SizeOf(c), At(c, "matchType"), At(c, "conditionValue"),
                Marshal.SizeOf(s), At(s, "flags"), At(s, "providerKey"), At(s, "weight"),
                Marshal.SizeOf(p), At(p, "flags"), At(p, "serviceName"),
                Marshal.SizeOf(typeof(VALUE)), At(typeof(VALUE), "value"),
                Marshal.SizeOf(typeof(BLOB)), At(typeof(BLOB), "data"),
                Marshal.SizeOf(typeof(DISPLAY)), Marshal.SizeOf(typeof(ACTION)));
        }

        public const string Expected = "@LAYOUT@";

        public static Exception Failed(string what, uint code, string about)
        {
            return new InvalidOperationException(string.Format(CultureInfo.InvariantCulture,
                "{0} said 0x{1:X8}{2}", what, code, about == null ? "" : " for " + about));
        }
    }

    public sealed class WfpEngine : IEngine
    {
        IntPtr handle = IntPtr.Zero;

        public WfpEngine()
        {
            // Structures laid out any other way than Windows expects would
            // be read as something else. Better no hold than that.
            if (IntPtr.Size != 8 || Native.Describe() != Native.Expected)
            {
                throw new PlatformNotSupportedException("this PowerShell does not lay the filter structures out as 64-bit Windows does");
            }
            uint rc = Native.FwpmEngineOpen0(null, Native.RPC_C_AUTHN_DEFAULT, IntPtr.Zero, IntPtr.Zero, out handle);
            if (rc != 0) throw Native.Failed("opening the filtering engine", rc, null);
        }

        public void Dispose()
        {
            if (handle != IntPtr.Zero)
            {
                Native.FwpmEngineClose0(handle);
                handle = IntPtr.Zero;
            }
        }

        static void Must(string what, uint rc, string about)
        {
            if (rc != 0) throw Native.Failed(what, rc, about);
        }

        public void Begin() { Must("beginning a transaction", Native.FwpmTransactionBegin0(handle, 0), null); }
        public void Commit() { Must("committing the transaction", Native.FwpmTransactionCommit0(handle), null); }
        public void Abort() { Must("aborting the transaction", Native.FwpmTransactionAbort0(handle), null); }

        // Only "there is none" is an answer. Not being allowed to look, or
        // the service not answering, is not "absent": read as that, a hold
        // nobody could see would be reported as lifted.
        static bool There(string what, uint rc, ref IntPtr found)
        {
            if (rc == 0)
            {
                Native.FwpmFreeMemory0(ref found);
                return true;
            }
            if (rc == Native.FILTER_NOT_FOUND || rc == Native.PROVIDER_NOT_FOUND
                || rc == Native.SUBLAYER_NOT_FOUND || rc == Native.NOT_FOUND) return false;
            throw Native.Failed("looking for " + what, rc, null);
        }

        public bool HasFilter(Guid key)
        {
            IntPtr found;
            uint rc = Native.FwpmFilterGetByKey0(handle, ref key, out found);
            return There("a filter", rc, ref found);
        }

        public bool HasSublayer(Guid key)
        {
            IntPtr found;
            uint rc = Native.FwpmSubLayerGetByKey0(handle, ref key, out found);
            return There("the sublayer", rc, ref found);
        }

        public bool HasProvider(Guid key)
        {
            IntPtr found;
            uint rc = Native.FwpmProviderGetByKey0(handle, ref key, out found);
            return There("the provider", rc, ref found);
        }

        public void DeleteFilter(Guid key) { Must("removing a filter", Native.FwpmFilterDeleteByKey0(handle, ref key), null); }
        public void DeleteSublayer(Guid key) { Must("removing the sublayer", Native.FwpmSubLayerDeleteByKey0(handle, ref key), null); }
        public void DeleteProvider(Guid key) { Must("removing the provider", Native.FwpmProviderDeleteByKey0(handle, ref key), null); }

        static IntPtr Take(List<IntPtr> heap, int bytes)
        {
            IntPtr p = Marshal.AllocHGlobal(bytes);
            heap.Add(p);
            for (int i = 0; i < bytes; i++) Marshal.WriteByte(p, i, 0);
            return p;
        }

        static IntPtr Text(List<IntPtr> heap, string text)
        {
            IntPtr p = Marshal.StringToHGlobalUni(text);
            heap.Add(p);
            return p;
        }

        static IntPtr Pointer(List<IntPtr> heap, Guid guid)
        {
            IntPtr p = Take(heap, 16);
            Marshal.Copy(guid.ToByteArray(), 0, p, 16);
            return p;
        }

        static void Free(List<IntPtr> heap)
        {
            foreach (IntPtr p in heap) Marshal.FreeHGlobal(p);
            heap.Clear();
        }

        public void AddProvider(Guid key, string name)
        {
            List<IntPtr> heap = new List<IntPtr>();
            try
            {
                PROVIDER p = new PROVIDER();
                p.providerKey = key;
                p.displayData.name = Text(heap, name);
                p.flags = Native.PERSISTENT;
                Must("adding the provider", Native.FwpmProviderAdd0(handle, ref p, IntPtr.Zero), null);
            }
            finally { Free(heap); }
        }

        public void AddSublayer(Guid key, Guid provider, string name)
        {
            List<IntPtr> heap = new List<IntPtr>();
            try
            {
                SUBLAYER s = new SUBLAYER();
                s.subLayerKey = key;
                s.displayData.name = Text(heap, name);
                s.flags = Native.PERSISTENT;
                s.providerKey = Pointer(heap, provider);
                // The heaviest there is: asked first, and a block of ours is
                // not something a lighter sublayer can take back.
                s.weight = 0xFFFF;
                Must("adding the sublayer", Native.FwpmSubLayerAdd0(handle, ref s, IntPtr.Zero), null);
            }
            finally { Free(heap); }
        }

        static uint HostOrder(string address)
        {
            IPAddress ip = IPAddress.Parse(address);
            byte[] b = ip.GetAddressBytes();
            if (b.Length != 4) throw new FormatException("not an IPv4 address: " + address);
            return ((uint)b[0] << 24) | ((uint)b[1] << 16) | ((uint)b[2] << 8) | (uint)b[3];
        }

        static VALUE ValueOf(Cond c, List<IntPtr> heap, List<IntPtr> blobs)
        {
            VALUE v = new VALUE();
            CultureInfo inv = CultureInfo.InvariantCulture;
            switch (c.Type)
            {
                case "u8":
                    v.type = Native.FWP_UINT8;
                    v.value = new IntPtr((long)byte.Parse(c.Value, inv));
                    break;
                case "u16":
                    v.type = Native.FWP_UINT16;
                    v.value = new IntPtr((long)ushort.Parse(c.Value, inv));
                    break;
                case "u32":
                    v.type = Native.FWP_UINT32;
                    v.value = new IntPtr((long)uint.Parse(c.Value, inv));
                    break;
                case "v4":
                    // One address is a number, in the machine's byte order.
                    v.type = Native.FWP_UINT32;
                    v.value = new IntPtr((long)HostOrder(c.Value));
                    break;
                case "v4net":
                    {
                        string[] parts = c.Value.Split('/');
                        if (parts.Length != 2) throw new FormatException("not an IPv4 network: " + c.Value);
                        int bits = int.Parse(parts[1], inv);
                        if (bits < 0 || bits > 32) throw new FormatException("not an IPv4 network: " + c.Value);
                        uint mask = bits == 0 ? 0u : 0xFFFFFFFFu << (32 - bits);
                        IntPtr p = Take(heap, 8);                       // FWP_V4_ADDR_AND_MASK
                        Marshal.WriteInt32(p, 0, unchecked((int)(HostOrder(parts[0]) & mask)));
                        Marshal.WriteInt32(p, 4, unchecked((int)mask));
                        v.type = Native.FWP_V4_ADDR_MASK;
                        v.value = p;
                        break;
                    }
                case "v6net":
                    {
                        string[] parts = c.Value.Split('/');
                        if (parts.Length != 2) throw new FormatException("not an IPv6 network: " + c.Value);
                        int bits = int.Parse(parts[1], inv);
                        byte[] b = IPAddress.Parse(parts[0]).GetAddressBytes();
                        if (b.Length != 16 || bits < 0 || bits > 128) throw new FormatException("not an IPv6 network: " + c.Value);
                        IntPtr p = Take(heap, 17);                      // FWP_V6_ADDR_AND_MASK
                        Marshal.Copy(b, 0, p, 16);
                        Marshal.WriteByte(p, 16, (byte)bits);
                        v.type = Native.FWP_V6_ADDR_MASK;
                        v.value = p;
                        break;
                    }
                case "app":
                    {
                        // The program as Windows names it to filters: its
                        // path on the device, in a blob Windows allocates.
                        IntPtr blob;
                        Must("naming a program", Native.FwpmGetAppIdFromFileName0(c.Value, out blob), c.Value);
                        blobs.Add(blob);
                        v.type = Native.FWP_BYTE_BLOB_TYPE;
                        v.value = blob;
                        break;
                    }
                default:
                    throw new FormatException("not a kind of value: " + c.Type);
            }
            return v;
        }

        static uint MatchOf(string match)
        {
            if (match == "eq") return Native.MATCH_EQUAL;
            if (match == "all") return Native.MATCH_FLAGS_ALL_SET;
            throw new FormatException("not a way of matching: " + match);
        }

        public void AddFilter(Spec spec, Guid provider, Guid sublayer)
        {
            List<IntPtr> heap = new List<IntPtr>();
            List<IntPtr> blobs = new List<IntPtr>();
            try
            {
                int n = spec.When.Count;
                int size = Marshal.SizeOf(typeof(CONDITION));
                IntPtr conditions = IntPtr.Zero;
                if (n > 0) conditions = Take(heap, size * n);
                for (int i = 0; i < n; i++)
                {
                    CONDITION c = new CONDITION();
                    c.fieldKey = spec.When[i].Field;
                    c.matchType = MatchOf(spec.When[i].Match);
                    c.conditionValue = ValueOf(spec.When[i], heap, blobs);
                    Marshal.StructureToPtr(c, new IntPtr(conditions.ToInt64() + (long)i * size), false);
                }
                FILTER f = new FILTER();
                f.filterKey = spec.Key;
                f.displayData.name = Text(heap, spec.Name);
                f.flags = Native.PERSISTENT;
                f.providerKey = Pointer(heap, provider);
                f.layerKey = spec.Layer;
                f.subLayerKey = sublayer;
                f.weight.type = Native.FWP_UINT8;
                f.weight.value = new IntPtr((long)spec.Weight);
                f.numFilterConditions = (uint)n;
                f.filterCondition = conditions;
                f.action.type = spec.Permit ? Native.ACTION_PERMIT : Native.ACTION_BLOCK;
                ulong id;
                Must("adding a filter", Native.FwpmFilterAdd0(handle, ref f, IntPtr.Zero, out id), spec.Name);
            }
            finally
            {
                foreach (IntPtr blob in blobs)
                {
                    IntPtr p = blob;
                    Native.FwpmFreeMemory0(ref p);
                }
                Free(heap);
            }
        }
    }
}
'''.replace('@LAYOUT@', LAYOUT)

# The PowerShell side, put in front of tun.KILL_PS. Plain text, not a
# str.format template. Each function answers with nothing when it did what it
# was asked, and with the reason when it did not - never by throwing, since
# what calls them has a firewall hold to keep straight either way.
HOLD_PS = (r'''
$RelayHoldProvider = '@PROVIDER@'
$RelayHoldSublayer = '@SUBLAYER@'
$RelayHoldKeyPattern = '@KEY_PATTERN@'
$RelayHoldKeyCount = @KEY_COUNT@
$RelayHoldName = '@NAME@'
$RelayHoldKey = 'HKLM:\@MARK_KEY@'
$RelayHoldSource = @'
''' + HOLD_CS + r'''
'@

function Get-RelayHoldMark {
    # '' with no word of a hold, '@PLACING@' while one is being placed,
    # '@PLACED@' once Windows has been asked and it is there.
    return [string](Get-ItemProperty -LiteralPath $RelayHoldKey -ErrorAction SilentlyContinue).@MARK_VALUE@
}

function Set-RelayHoldMark {
    param([string] $Value)
    # $true when the word is there to be read afterwards.
    if (-not (Test-Path -LiteralPath $RelayHoldKey)) {
        New-Item -Path $RelayHoldKey -Force -ErrorAction SilentlyContinue | Out-Null
    }
    New-ItemProperty -LiteralPath $RelayHoldKey -Name @MARK_VALUE@ -Value $Value -PropertyType String -Force -ErrorAction SilentlyContinue | Out-Null
    return ((Get-RelayHoldMark) -eq $Value)
}

function Remove-RelayHoldMark {
    Remove-Item -LiteralPath $RelayHoldKey -Recurse -Force -ErrorAction SilentlyContinue
}

function Use-RelayHold {
    # Compiled when first needed, once in a process: most runs of these
    # scripts never place or lift anything.
    if (-not ('RelayHold.Hold' -as [type])) {
        Add-Type -TypeDefinition $RelayHoldSource -Language CSharp -ErrorAction Stop
    }
}

function Get-RelayHoldWhy {
    param($Failure)
    $e = $Failure.Exception
    while ($e.InnerException) { $e = $e.InnerException }
    return [string]$e.Message
}

function Set-RelayDeepHold {
    param([string] $Plan)
    try {
        Use-RelayHold
        [RelayHold.Hold]::Place($Plan, $RelayHoldProvider, $RelayHoldSublayer, $RelayHoldKeyPattern, $RelayHoldKeyCount, $RelayHoldName)
    } catch {
        return (Get-RelayHoldWhy $_)
    }
}

function Clear-RelayDeepHold {
    try {
        Use-RelayHold
        [RelayHold.Hold]::Lift($RelayHoldProvider, $RelayHoldSublayer, $RelayHoldKeyPattern, $RelayHoldKeyCount)
    } catch {
        return (Get-RelayHoldWhy $_)
    }
}

function Test-RelayDeepHold {
    # $true, $false, or nothing when Windows cannot be asked.
    try {
        Use-RelayHold
        return [bool][RelayHold.Hold]::InPlace($RelayHoldKeyPattern, $RelayHoldKeyCount)
    } catch { }
}

function Open-RelayHold {
    # Nothing when the C# is there to be used, the reason when it is not.
    try { Use-RelayHold } catch { return (Get-RelayHoldWhy $_) }
}

# The two that the firewall's hold calls. They touch Windows only through
# the functions above, and what they are for is the word: it must never say
# more than is known, and never be missing over filters that are there.
# (hold-test.py runs these two, as they are, over stand-ins for the rest.)

function Enter-RelayDeepHold {
    param([string] $Plan)
    # Nothing when the hold is in place as asked, the reason when it is not.
    #
    # What cannot be compiled can place nothing, so that is found out before
    # a word is written: on such a machine nothing could ever clear one.
    $why = Open-RelayHold
    if ($why) { return $why }
    $was = Get-RelayHoldMark
    # '@PLACING@' from before anything is asked of Windows - filters with
    # no word of them could not be found again.
    if (Set-RelayHoldMark '@PLACING@') {
        $why = Set-RelayDeepHold $Plan
    } else {
        $why = 'no word of it could be kept'
    }
    # Asked, not assumed: $true, $false, or nothing when Windows cannot be
    # asked just now.
    $there = Test-RelayDeepHold
    if ($there -eq $true) {
        if (-not $why) {
            if (-not (Set-RelayHoldMark '@PLACED@')) { $why = 'no word that it is placed could be kept' }
        } elseif ($was) {
            # Not placed, and the hold from before is what Windows has: its
            # word is put back as it was.
            [void](Set-RelayHoldMark $was)
        }
    } elseif ($there -eq $false) {
        Remove-RelayHoldMark
    }
    # And when Windows cannot be asked, the word stays '@PLACING@' whatever
    # it was: the filters may be there, so lifting must still act on it, and
    # nobody may read it as "held".
    if (-not $why) {
        if ($null -eq $there) { $why = 'Windows could not be asked whether the filters are there' }
        elseif (-not $there) { $why = 'Windows took the filters and they cannot be found' }
    }
    return $why
}

function Exit-RelayDeepHold {
    # Lifts on any word of a hold - placed, or only begun. Nothing once the
    # filters are gone and the word with them; the reason, and the word left
    # as it is, while they are not.
    if (-not (Get-RelayHoldMark)) { return }
    $why = Clear-RelayDeepHold
    if ($why) { return $why }
    Remove-RelayHoldMark
}
''').replace('@PROVIDER@', PROVIDER).replace('@SUBLAYER@', SUBLAYER) \
    .replace('@KEY_PATTERN@', KEY_PATTERN) \
    .replace('@KEY_COUNT@', str(KEY_COUNT)).replace('@NAME@', NAME) \
    .replace('@MARK_KEY@', MARK_KEY).replace('@MARK_VALUE@', MARK_VALUE) \
    .replace('@PLACING@', PLACING).replace('@PLACED@', PLACED)

# For a machine Relay is no longer on: the README prints this, and the test
# holds the README to it. Removing the filters is all it takes - they are
# what blocks - and it needs nothing but the keys. "There is no such filter"
# (the two numbers: FWP_E_FILTER_NOT_FOUND and FWP_E_NOT_FOUND) is fine; any
# other refusal is said, so that a prompt that is not elevated does not
# answer "removed 0" over filters that are all still there. The word of the
# hold goes last, and only once they are gone.
MANUAL_LIFT = (r'''$wfp = Add-Type -PassThru -Namespace RelayManual -Name Wfp -MemberDefinition @'
[DllImport("fwpuclnt.dll")] public static extern uint FwpmEngineOpen0(IntPtr server, uint authn, IntPtr identity, IntPtr session, out IntPtr engine);
[DllImport("fwpuclnt.dll")] public static extern uint FwpmFilterDeleteByKey0(IntPtr engine, ref Guid key);
[DllImport("fwpuclnt.dll")] public static extern uint FwpmEngineClose0(IntPtr engine);
'@
$engine = [IntPtr]::Zero
if ($wfp::FwpmEngineOpen0([IntPtr]::Zero, [uint32]::MaxValue, [IntPtr]::Zero, [IntPtr]::Zero, [ref]$engine) -ne 0) { throw 'Could not open the Windows filtering engine.' }
$removed = 0
$stuck = 0
foreach ($i in 0..@LAST@) {
    [Guid]$key = '@KEY_PATTERN@' -f $i
    $code = $wfp::FwpmFilterDeleteByKey0($engine, [ref]$key)
    if ($code -eq 0) { $removed++ } elseif ($code -ne 2150760451 -and $code -ne 2150760456) { $stuck++ }
}
[void]$wfp::FwpmEngineClose0($engine)
if ($stuck) { throw "$stuck of Relay's filters could not be removed. Is this PowerShell running as administrator?" }
Remove-Item -LiteralPath 'HKLM:\@MARK_KEY@' -Recurse -ErrorAction SilentlyContinue
"Removed $removed of Relay's filters."
''').replace('@KEY_PATTERN@', KEY_PATTERN).replace('@LAST@', str(KEY_COUNT - 1)) \
    .replace('@MARK_KEY@', MARK_KEY)
