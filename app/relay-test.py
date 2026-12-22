#!/usr/bin/env python3
"""The upstream relay's half of main.Api: the key, the switch, and where a
connect goes with it on.

Settings are an in-memory dict and save_settings is stubbed, so nothing here
touches the person's real settings; the engine and the gost client are
stubbed, so nothing dials anything.
"""

import base64
import json
import time

import main


def key(**over):
    body = {'v': 1, 'host': '46.29.34.53', 'pin': '', 'pw': 'tunnel-pw',
            'apw': 'api-pw',
            'ss': {'method': 'chacha20-ietf-poly1305', 'password': 'ss-pw',
                   'port': 8388, 'exitPort': 8389}}
    body.update(over)
    raw = json.dumps(body).encode()
    return 'relay://' + base64.urlsafe_b64encode(raw).decode().rstrip('=')


class FakeClient:
    def __init__(self):
        self.stopped = 0

    def stop(self):
        self.stopped += 1

    def forget_cert(self):
        pass


def api():
    main.save_settings = lambda data: None
    a = main.Api()
    a._settings = {'picked': 'de'}
    a._engine.running = lambda: False
    a._engine.exit_info = None
    a._relay_client = lambda: FakeClient()
    # Everything the server is asked about an exit's handshake answers yes,
    # unless a test says otherwise: nothing here dials anything.
    a._relay_alive = lambda servers, progress, want=main.RELAY_CHECK: \
        list(servers)[:want]
    return a


def scratch_reach():
    """engine's reach file in a folder of its own, for the run."""
    import os
    import tempfile
    main.engine.REACH_PATH = os.path.join(tempfile.mkdtemp(), 'reach.json')
    return main.engine.REACH_PATH


def server(name, country='de', provider='surfshark'):
    return type('S', (), {'path': f'/x/{name}', 'file': name,
                          'country': country, 'provider': provider})()


class Carrying(FakeClient):
    """A relay client whose server can set any exit, and which carries an
    upload through those in `upload`, a plain request through those in
    `answers`, and nothing through the rest."""
    exe = 'sing-box.exe'

    def __init__(self, upload=(), answers=()):
        super().__init__()
        self.upload, self.answers = set(upload), set(answers)
        self.exits = []

    def start(self):
        pass

    def set_exit(self, ip, user, password, name='current', port=443, host=''):
        self.exits.append(name)
        self.hosts = getattr(self, 'hosts', []) + [host]

    def upload_rate(self, mode='multi'):
        return 1 << 20 if self.exits[-1] in self.upload else 0

    def probe(self, mode='single', timeout=30):
        if self.exits[-1] in self.upload | self.answers:
            return '203.0.113.9'
        raise TimeoutError('timed out')

    def address(self, mode='single'):
        return '127.0.0.1:9091'

    def dial_ips(self):
        return ['46.29.34.53']


def test_a_bad_key_is_refused_in_a_sentence():
    a = api()
    r = a.setRelayKey('hello')
    assert not r['ok'], r
    assert r['error'][0].isupper() and r['error'].endswith('.'), r
    assert not a.relayInfo()['hasKey']


def test_a_key_is_saved_and_switches_the_relay_on():
    a = api()
    r = a.setRelayKey(key())
    assert r['ok'], r
    assert r['hasKey'] and r['on'], r
    assert r['host'] == '46.29.34.53', r
    assert r['transport'] == 'ss' and r['port'] == 8389, r
    assert r['keyHead'].startswith('relay://'), r
    assert a._settings['relayPassword'] == 'tunnel-pw'


def test_no_password_goes_back_to_the_page():
    a = api()
    a.setRelayKey(key())
    said = json.dumps(a.relayInfo())
    for secret in ('tunnel-pw', 'api-pw', 'ss-pw'):
        assert secret not in said, said


def test_the_switch_needs_a_key():
    a = api()
    r = a.setRelay(True)
    assert not r['ok'] and r['error'] == 'relay-no-key', r


def test_the_switch_asks_for_a_reconnect_only_when_up():
    a = api()
    a.setRelayKey(key())
    main.paths.gost_exe = lambda: 'gost.exe'
    r = a.setRelay(False)
    assert r['ok'] and not r['on'] and not r['reconnect'], r
    a._engine.running = lambda: True
    r = a.setRelay(True)
    assert r['ok'] and r['on'] and r['reconnect'], r


def test_forgetting_clears_everything():
    a = api()
    a.setRelayKey(key())
    r = a.forgetRelayKey()
    assert r['ok'] and not r['hasKey'] and not r['on'], r
    assert not any(k.startswith('relay') for k in a._settings), a._settings


def test_a_key_cannot_change_under_a_relayed_connection():
    a = api()
    a.setRelayKey(key())
    a._engine.running = lambda: True
    a._engine.exit_info = {'tunnel': True}
    r = a.setRelayKey(key(host='5.6.7.8'))
    assert not r['ok'] and 'Disconnect first' in r['error'], r


def wait(a):
    for _ in range(100):
        if not a._busy:
            return
        time.sleep(0.05)


def stubbed_connect(a, events):
    a._emit = lambda kind, data=None: events.append((kind, data))
    a._next_account = lambda e, tried: None
    a._mark_active = lambda *x: None
    a._confirm = lambda: None
    a._ws_watch = lambda result: None
    a._note_health = lambda e: None
    a._engine.disconnect = lambda quiet=False, hold=False: None
    main.accounts.active = lambda provider: None


def test_with_the_relay_on_connect_goes_through_it():
    a = api()
    a.setRelayKey(key())
    events, went = [], []
    stubbed_connect(a, events)
    a._through_relay = lambda where, provider=None, only=None, city=None: (
        went.append(where) or {'country': 'Germany', 'provider': 'surfshark'})
    a._engine.connect = lambda *x, **k: (_ for _ in ()).throw(
        AssertionError('went straight to the exit'))
    a._upstream_via = lambda: (_ for _ in ()).throw(
        AssertionError('asked the person\'s proxy'))
    a.connect('de')
    wait(a)
    assert went == ['de'], went
    assert any(k == 'Connected' for k, _ in events), events
    assert a._engine.via is None


def test_direct_once_skips_the_persons_proxy():
    a = api()
    events, seen = [], []
    stubbed_connect(a, events)
    a._upstream_via = lambda: ('127.0.0.1', 1)
    a._engine.connect = lambda *x, **k: (seen.append(a._engine.via)
                                         or {'country': 'Germany'})
    a.connect('de', 'direct')
    wait(a)
    assert seen == [None], seen
    assert any(k == 'Connected' for k, _ in events), events


def test_a_dead_proxy_is_its_own_failure():
    a = api()
    events = []
    stubbed_connect(a, events)
    a._upstream_via = lambda: ('127.0.0.1', 1)
    main.pin.proxy_answer = lambda port, host=None: 'none'
    a._engine.connect = lambda *x, **k: {'country': 'Germany'}
    a.connect('de')
    wait(a)
    failed = [d for k, d in events if k == 'Failed']
    assert failed and failed[0]['kind'] == 'upstream-proxy', events
    assert '127.0.0.1:1' in failed[0]['detail'], failed


def test_a_shadowsocks_key_runs_on_sing_box_not_gost():
    # Defender quarantines gost.exe; sing-box speaks Shadowsocks and ships
    # anyway, so a key with Shadowsocks must not need gost at all.
    ss = {'method': 'chacha20-ietf-poly1305', 'password': 'p', 'port': 8388,
          'exitPort': 8389}
    t = main.tunnel.Tunnel(exe=None, workdir='.', domain='192.0.2.1',
                           password='', api_password='', ss=ss,
                           singbox=r'C:\Relay\sing-box.exe')
    assert t.exe.endswith('sing-box.exe') and t.config_path.endswith('.json')
    cfg = main.tunnel.singbox_config('192.0.2.1', ss)
    ports = {i['tag']: i['listen_port'] for i in cfg['inbounds']}
    assert ports == main.tunnel.PORTS, ports
    outs = {o['tag']: o.get('server_port') for o in cfg['outbounds']}
    assert outs['ss-server'] == 8388 and outs['ss-exit'] == 8389, outs
    assert {'inbound': ['multi'], 'outbound': 'ss-exit'} in cfg['route']['rules']
    assert cfg['route']['final'] == 'ss-server'
    # A WebSocket key runs on relay-tunnel, Relay's own client; gost only
    # when that is missing, since sing-box cannot speak gost's WebSocket.
    ws = main.tunnel.Tunnel(exe=r'C:\Relay\gost.exe', workdir='.',
                            domain='192.0.2.1', password='pw', api_password='',
                            singbox=r'C:\Relay\sing-box.exe',
                            wsclient=r'C:\Relay\relay-tunnel.exe')
    assert ws.exe.endswith('relay-tunnel.exe'), ws.exe
    ws.ensure_cert = lambda timeout=15: None
    ws.pin = lambda: 'ab' * 32
    argv = ws._wsclient_argv()
    assert 'pw' not in argv, 'the password must not be on the command line'
    assert argv[argv.index('-pin') + 1] == 'ab' * 32
    assert argv[argv.index('-multi') + 1] == str(main.tunnel.PORTS['multi'])
    old = main.tunnel.Tunnel(exe=r'C:\Relay\gost.exe', workdir='.',
                             domain='192.0.2.1', password='', api_password='')
    assert old.exe.endswith('gost.exe') and old.config_path.endswith('.yaml')


def test_a_client_antivirus_blocked_is_named_not_blamed_on_the_server():
    a = api()
    a.setRelayKey(key())
    events = []
    stubbed_connect(a, events)

    class Blocked(FakeClient):
        def start(self):
            raise main.tunnel.ClientBlocked(r'C:\Relay\gost.exe')
    a._relay_client = lambda: Blocked()
    a.connect('de')
    wait(a)
    failed = [d for k, d in events if k == 'Failed']
    assert failed and failed[0]['kind'] == 'relay-blocked', events
    assert 'gost.exe' in failed[0]['detail'], failed


def api_client(answers):
    """A relay client whose API requests get `answers` in turn: an
    exception to raise, or a body to return."""
    import urllib.request
    t = main.tunnel.Tunnel.__new__(main.tunnel.Tunnel)
    t.domain, t.port, t.api_password = 'relay.example', 443, 'api-pw'
    t.API_PAUSE = 0
    asked = []

    class Answer:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *x):
            return False

        def read(self):
            return self.body

    class Opener:
        def open(self, req, timeout=None):
            asked.append(req.get_method())
            got = answers.pop(0)
            if isinstance(got, BaseException):
                raise got
            return Answer(got)
    real = urllib.request.build_opener
    urllib.request.build_opener = lambda *h: Opener()
    return t, asked, lambda: setattr(urllib.request, 'build_opener', real)


def http_error(code, body=b''):
    import io
    import urllib.error
    return urllib.error.HTTPError('https://x/api', code, 'x', {}, io.BytesIO(body))


def test_a_cut_handshake_or_a_500_is_asked_again_and_a_refusal_is_not():
    import ssl
    import urllib.error
    eof = urllib.error.URLError(ssl.SSLEOFError(8, 'EOF occurred in violation of protocol'))
    # 2026-12-10: the handshake cut, then a 500, then it took the exit.
    t, asked, undo = api_client([eof, http_error(500), b'{"ok": true}'])
    try:
        t.set_exit('1.2.3.4', 'u', 'p')
        assert asked == ['PUT', 'PUT', 'PUT'], asked
    finally:
        undo()
    # Three times cut: a sentence, not urllib's repr.
    t, asked, undo = api_client([eof, eof, eof])
    try:
        try:
            t.set_exit('1.2.3.4', 'u', 'p')
        except RuntimeError as e:
            assert str(e) == 'the connection to your server was cut during the secure handshake', e
        else:
            raise AssertionError('three cut handshakes passed')
    finally:
        undo()
    # Refusals are the same on every try: asked once.
    for got, said in ((http_error(401), 'refused the API password'),
                      (http_error(404, b'{"code":40004,"msg":"object not found"}'),
                       'answered 404 to PUT config/chains/exit-chain (object not found)')):
        t, asked, undo = api_client([got, b'{}'])
        try:
            try:
                t.set_exit('1.2.3.4', 'u', 'p')
            except RuntimeError as e:
                assert said in str(e), e
            assert asked == ['PUT'], asked
        finally:
            undo()
    # This PC's own software cutting the connection is named as that.
    aborted = ConnectionAbortedError(10053, 'aborted')
    aborted.winerror = 10053
    assert '10053' in main.tunnel.api_said(urllib.error.URLError(aborted))


def test_a_cut_connection_to_the_api_is_a_relay_failure_not_a_raw_error():
    import ssl
    import urllib.error
    a = api()
    a.setRelayKey(key())
    events = []
    stubbed_connect(a, events)

    class Cut(FakeClient):
        exe = 'sing-box.exe'

        def start(self):
            pass

        def set_exit(self, *x, **k):
            raise urllib.error.URLError(ssl.SSLEOFError(8, 'EOF occurred in violation of protocol'))
    a._relay_client = lambda: Cut()
    server = type('S', (), {'path': '/x/de.ovpn', 'file': 'de.ovpn',
                            'country': 'de', 'provider': 'surfshark'})()
    a._engine.candidates = lambda *x, **k: [server]
    a._engine.credentials_for = lambda s: ('u', 'p')
    main.engine.px.read_config = lambda path: ('1.2.3.4', 'de.example')
    a.connect('de')
    wait(a)
    failed = [d for k, d in events if k == 'Failed']
    assert failed and failed[0]['kind'] == 'relay-api', events
    assert 'urlopen' not in failed[0]['detail'], failed
    assert 'cut during the secure handshake' in failed[0]['detail'], failed


def test_the_relay_server_is_routed_around_the_tunnel_adapter():
    """2026-12-10 18:15: Tunnel mode on, the relay client's connections to
    the server fell into the adapter and hung five seconds each."""
    import socket
    T = main.tunnel.Tunnel
    t = T.__new__(T)
    t.domain, t.port, t.dir = '46.29.34.53', 443, '.'
    assert t.dial_ips() == ['46.29.34.53']
    t.domain = 'relay.example'
    t.edges = lambda: ['104.18.10.10', 'not-an-ip']
    real = socket.getaddrinfo
    socket.getaddrinfo = lambda *a, **k: [(2, 1, 6, '', ('203.0.113.7', 443))]
    try:
        assert t.dial_ips() == ['104.18.10.10', '203.0.113.7'], t.dial_ips()
    finally:
        socket.getaddrinfo = real

    # connect_tunnel hands them to the adapter as addresses to route around.
    eng = main.Api()._engine
    seen = {}
    eng.disconnect = lambda quiet=False, hold=False: None
    eng.holding = lambda: False
    eng._spawn = lambda *a, **k: (type('C', (), {'pid': 1})(), None)
    eng._wait_listening = lambda child, out: None
    eng._engage = lambda progress=None, keep=None, watch=None: seen.update(keep=keep)
    eng.connect_tunnel('127.0.0.1:9091', 'de', lambda p: None,
                       carrier='sing-box.exe', keep=['46.29.34.53'])
    assert seen['keep'] == ['46.29.34.53'], seen
    assert eng.relay_keep == ['46.29.34.53']
    cfg = main.tun.build_config(8877, keep=['46.29.34.53'], own=['Relay.exe'],
                                carriers=['sing-box.exe'])
    assert '46.29.34.53/32' in cfg['inbounds'][0]['route_exclude_address'], cfg['inbounds'][0]


def test_a_relayed_switch_in_tunnel_mode_keeps_the_adapter():
    """Switching exits through the relay: the adapter is the same one (the
    server's address routed around it does not change), so it is told the
    new worker - no new adapter, no UAC prompt, no gap."""
    eng = main.Api()._engine
    calls = []

    class Adapter:
        def engaged_for(self, port):
            return True

        def same_config(self, port, **want):
            calls.append(('same', want['keep'], want['carriers']))
            return True

        def rewatch(self, pid):
            calls.append(('rewatch', pid))

        def set_hold(self, on):
            calls.append(('hold', on))

        def start(self, *a, **k):
            calls.append(('START',))

        def held_by_kill_switch(self):
            return False

        def running(self):
            return {'port': eng.port}

        def __getattr__(self, name):         # status() asks more; all no
            return lambda *a, **k: False
    eng.tun = Adapter()
    eng.set_system_proxy, eng.route_with, eng.kill_switch = True, 'tun', True
    eng.via = None
    eng.hand_split = lambda adapter=None: None
    eng.disconnect = lambda quiet=False, hold=False: calls.append(('disconnect', hold))
    eng.engaged = lambda: True
    eng._spawn = lambda *a, **k: (type('C', (), {'pid': 42})(), None)
    eng._wait_listening = lambda child, out: None
    eng.connect_tunnel('127.0.0.1:9091', 'de', lambda p: None,
                       carrier='sing-box.exe', keep=['46.29.34.53'])
    assert ('disconnect', True) in calls, calls          # the line held
    assert ('rewatch', 42) in calls, calls               # the adapter kept
    assert ('START',) not in calls, calls                # no new adapter
    assert ('same', ['46.29.34.53'], ['sing-box.exe']) in calls, calls


def export_api(tmp):
    """An Api whose Export has one server and a Save dialog that answers
    with a path in `tmp`."""
    import os
    import types
    a = api()
    srv = types.SimpleNamespace(file='de-fra.ovpn', path='/x/de-fra.ovpn',
                                provider='surfshark')
    a._export_pool = lambda: [srv]
    main.engine.px.read_config = lambda path: ('138.199.19.157', 'de-fra.prod.surfshark.com')
    main.engine.Engine.read_auth = staticmethod(lambda path: ('u', 'p'))
    a._window = types.SimpleNamespace(
        create_file_dialog=lambda *x, **k: os.path.join(tmp, 'phone.json'))
    return a


class SlotServer(FakeClient):
    """A relay server's export slots, in memory: what set_slot was told,
    and whether it was saved."""

    def __init__(self, have=None, persist_fails=False):
        super().__init__()
        self.have = dict(have or {})
        self.set, self.saved = [], 0
        self.persist_fails = persist_fails

    def start(self):
        pass

    def slots(self):
        return dict(self.have)

    def set_slot(self, k, ip, user, password, name, port, method, ss_password,
                 host=''):
        self.set.append((k, ip, user, name, port, method, ss_password))
        self.hosts = getattr(self, 'hosts', []) + [host]
        self.have[name] = k
        return main.tunnel.SLOT_PORT_BASE + k

    def persist(self):
        if self.persist_fails:
            raise RuntimeError('the server answered 500 to POST config')
        self.saved += 1


def relayed_export(tmp, client, reached=True):
    import types
    a = export_api(tmp)
    a.setRelayKey(key())
    a._relay_client = lambda: client
    a._relay_via = lambda: ('127.0.0.1', main.tunnel.PORTS['single'])

    def ask_exit(s, creds, timeout=6):
        asked.append((s.file, list(creds.values())[0]))
        if reached == 'refused':
            raise OSError(f'{main.engine.REFUSED} (407)')
        if not reached:
            raise OSError('filtered here - TCP answers, TLS gets nothing back')
        return 0.3, '138.199.19.157', 'de-fra.prod.surfshark.com'
    asked = []
    a._engine.ask_exit = ask_exit
    a.asked = asked
    return a


def test_a_phone_file_through_the_relay_is_a_shadowsocks_port_per_exit():
    """Not the exit with a detour to a relay node: clients that import nodes
    drop the detour (the exit then goes straight, upload throttled) and show
    the relay as a node of its own that leaves in Iran. One plain
    Shadowsocks node per exit, on a port of the server's that leaves by it."""
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        a = export_api(tmp)
        r = a.exportConfigs(['de-fra.ovpn'], 'phone', 'relay')
        assert not r['ok'] and 'No relay key' in r['error'], r
        a.setRelayKey(key())
        brief = a._relay_brief()
        assert brief == {'hasKey': True, 'host': '46.29.34.53', 'ss': True,
                         'on': True}, brief
        client = SlotServer()
        a = relayed_export(tmp, client)
        r = a.exportConfigs(['de-fra.ovpn'], 'phone', 'relay')
        assert r['ok'] and r['relay'] and r['persisted'], r
        with open(os.path.join(tmp, 'phone.json'), encoding='utf-8') as f:
            text = f.read()
        outs = {o['tag']: o for o in json.loads(text)['outbounds']}
        assert sorted(outs) == ['de-fra-138.199.19.157', 'exit'], outs
        node = outs['de-fra-138.199.19.157']
        assert (node['type'], node['server'], node['server_port']) == (
            'shadowsocks', '46.29.34.53', main.tunnel.SLOT_PORT_BASE + 1), node
        assert 'detour' not in node, node
        # Its own password, and no provider login and not the key's: worked
        # out from the API password, as the phone works it out, so a slot
        # either one sets keeps the other's file working.
        pw = main.export_password('api-pw')
        assert pw == 'a7OpJs8-48PrQD_3ceDJVdBY', pw   # mobile/core ExportPassword
        assert node['password'] == pw and pw != 'ss-pw', node
        assert 'relayExportPw' not in a._settings
        assert '"u"' not in text and 'ss-pw' not in text, text
        assert client.set == [(1, '138.199.19.157', 'u', 'de-fra.ovpn', 443,
                               'chacha20-ietf-poly1305', pw)], client.set
        assert client.saved == 1
        # Straight is the file it always was.
        r = a.exportConfigs(['de-fra.ovpn'], 'phone', None)
        assert r['ok'] and not r['relay'], r


def test_an_exit_keeps_its_slot_so_older_files_go_on_working():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        client = SlotServer(have={'other.ovpn': 1, 'de-fra.ovpn': 3})
        a = relayed_export(tmp, client)
        assert a.exportConfigs(['de-fra.ovpn'], 'phone', 'relay')['ok']
        assert [x[0] for x in client.set] == [3], client.set
        # A new exit takes the first place nobody holds.
        client = SlotServer(have={'other.ovpn': 1, 'x.ovpn': 2})
        a = relayed_export(tmp, client)
        assert a.exportConfigs(['de-fra.ovpn'], 'phone', 'relay')['ok']
        assert [x[0] for x in client.set] == [3], client.set


def test_an_exit_the_server_cannot_reach_is_not_exported_through_it():
    import os
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        client = SlotServer()
        a = relayed_export(tmp, client, reached=False)
        r = a.exportConfigs(['de-fra.ovpn'], 'phone', 'relay')
        assert not r['ok'] and "can't reach de-fra.ovpn" in r['error'], r
        assert 'it does not' in r['error'], r
        assert not client.set, client.set
        assert not os.path.exists(os.path.join(tmp, 'phone.json'))
        # Asked with the account, from the server: a slot set with a
        # password the provider no longer takes cuts every connection.
        assert a.asked == [('de-fra.ovpn', ('u', 'p'))], a.asked
        a = relayed_export(tmp, client, reached='refused')
        r = a.exportConfigs(['de-fra.ovpn'], 'phone', 'relay')
        assert not r['ok'] and 'turned the account away' in r['error'], r
        assert not client.set, client.set


def test_a_server_that_cannot_save_still_gets_the_file_and_says_so():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        a = relayed_export(tmp, SlotServer(persist_fails=True))
        r = a.exportConfigs(['de-fra.ovpn'], 'phone', 'relay')
        assert r['ok'] and r['persisted'] is False, r


def test_firefox_is_not_put_in_a_phone_file():
    import tempfile
    import types
    with tempfile.TemporaryDirectory() as tmp:
        a = export_api(tmp)
        fx = types.SimpleNamespace(file='de-fx.ovpn', path='/x/de-fx.ovpn',
                                   provider=main.accounts.FIREFOX)
        a._export_pool = lambda: [fx]
        for through in (None, 'relay'):
            r = a.exportConfigs(['de-fx.ovpn'], 'phone', through)
            assert not r['ok'] and 'Firefox' in r['error'], r


def test_a_websocket_only_key_cannot_make_a_relayed_phone_file():
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        a = export_api(tmp)
        a.setRelayKey(key(ss=None))
        assert a._relay_brief()['ss'] is False
        r = a.exportConfigs(['de-fra.ovpn'], 'phone', 'relay')
        assert not r['ok'] and 'Shadowsocks' in r['error'], r


def test_a_multi_port_through_the_relay_dials_its_single_port():
    a = api()
    a.setRelayKey(key())
    started = []

    class Up(FakeClient):
        def start(self):
            started.append(1)
    a._relay_client = lambda: Up()
    assert a._multi_via_relay() == ('127.0.0.1', main.tunnel.PORTS['single'])
    assert started

    class Blocked(FakeClient):
        def start(self):
            raise main.tunnel.ClientBlocked(r'C:\Relay\relay-tunnel.exe')
    a._relay_client = lambda: Blocked()
    try:
        a._multi_via_relay()
    except main.multi.Refused as e:
        assert 'relay-tunnel.exe' in str(e), e
    else:
        raise AssertionError('a blocked client was not refused')
    r = a.multiList()
    assert r['relay']['hasKey'] and 'ss-pw' not in json.dumps(r['relay']), r['relay']


def test_the_reach_file_follows_the_relay_switch():
    """The relay's times and this line's are kept apart, and the list reads
    whichever is true for where the exits are reached from."""
    here = scratch_reach()
    a = api()
    a.setRelayKey(key())
    assert a._engine.vantage == 'relay-46.29.34.53', a._engine.vantage
    assert a._engine.reach_path != here
    assert a._engine.reach_path.endswith('reach-relay-46.29.34.53.json')
    a.setRelay(False)
    assert a._engine.vantage is None and a._engine.reach_path == here
    a.setRelay(True)
    a.forgetRelayKey()
    assert a._engine.reach_path == here


def test_dead_exits_are_only_ever_judged_from_this_line():
    """An exit the server cannot reach can be fine here; the button that
    deletes dead exits must not offer it."""
    scratch_reach()
    a = api()
    a.setRelayKey(key())
    now = int(time.time())
    a._engine.note_reach({'nord.ovpn': {'ok': False, 'why': 'timed out',
                                        'at': now}})
    assert 'nord.ovpn' in a._engine.fresh_reach()
    assert 'nord.ovpn' not in a._dead(), a._dead()


def test_with_the_relay_on_tests_go_from_the_server():
    """Testing servers and the bolt dial through the relay port that leaves
    at the server and write to the relay's file - Firefox too: this PC's
    worker reaches it through the server, so the server's view is its."""
    scratch_reach()
    a = api()
    a.setRelayKey(key())
    events, seen = [], {}
    a._emit = lambda kind, data=None: events.append((kind, data))
    ss = server('de-ss.ovpn')
    fx = server('de-fx.ovpn', provider=main.accounts.FIREFOX)
    a._pool_for = lambda code: [ss, fx]
    a._relay_via = lambda: ('127.0.0.1', main.tunnel.PORTS['single'])
    a._upstream_via = lambda: None

    def test_reach(progress, only=None, **kw):
        seen['via'] = a._engine.via
        seen['only'] = set(only)
        seen['carry'] = kw.get('carry')
        return {'tested': 1, 'total': 1, 'ok': 1, 'refused': 0,
                'cancelled': False}
    a._engine.test_reach = test_reach
    a._engine.catalogue = lambda: []
    r = a.testReach('de')
    assert r['ok'] and r['relay'] and r['total'] == 2, r
    for _ in range(100):
        if any(k == 'ReachDone' for k, _ in events):
            break
        time.sleep(0.02)
    assert seen['via'] == ('127.0.0.1', main.tunnel.PORTS['single']), seen
    assert seen['only'] == {'de-ss.ovpn', 'de-fx.ovpn'}, seen
    # From the server, an exit that answers is asked to carry as well.
    assert seen['carry'] is True, seen
    # Put back as it was before the run.
    assert a._engine.via is None, a._engine.via
    # And connected is no reason to refuse it then: the relay's own client
    # does the asking, not the connection.
    a._engine.running = lambda: True
    a._pool_for = lambda code: [ss]
    a._testing = False
    assert a.quickTest()['ok']


def test_an_exit_the_server_cannot_reach_is_never_connected():
    """2026-12-16: the server was set to a NordVPN exit it could not finish
    a handshake with, and the window said Connected over nothing."""
    scratch_reach()
    a = api()
    a.setRelayKey(key())
    events = []
    stubbed_connect(a, events)
    client = Carrying()
    a._relay_client = lambda: client
    a._relay_alive = lambda servers, progress, want=1: []
    a._engine.candidates = lambda *x, **k: [server('nord.ovpn', provider='nordvpn')]
    a._engine.connect_tunnel = lambda *x, **k: (_ for _ in ()).throw(
        AssertionError('came up on an exit the server cannot reach'))
    a.connect('file:nord.ovpn')
    wait(a)
    failed = [d for k, d in events if k == 'Failed']
    assert failed and failed[0]['kind'] == 'relay-exit', events
    assert "can't reach that exit" in failed[0]['detail'], failed
    assert not client.exits, client.exits
    assert not any(k == 'Connected' for k, _ in events), events


def test_an_exit_that_carries_nothing_is_not_kept():
    """Reached, set, and nothing came back through it: the next one, and
    with none left, a failure rather than Connected."""
    scratch_reach()
    a = api()
    a.setRelayKey(key())
    events, up = [], []
    stubbed_connect(a, events)
    main.engine.px.read_config = lambda path: ('1.2.3.4', 'de.example')
    a._engine.credentials_for = lambda s: ('u', 'p')
    a._engine.candidates = lambda *x, **k: [server('a.ovpn'), server('b.ovpn'),
                                            server('c.ovpn')]
    a._engine.connect_tunnel = lambda *x, **k: up.append(k.get('file')) or {
        'country': 'de'}
    # a carries nothing, b answers but its upload is throttled, c is clean.
    client = Carrying(upload={'c.ovpn'}, answers={'b.ovpn'})
    a._relay_client = lambda: client
    a.connect('de')
    wait(a)
    assert up == ['c.ovpn'], (up, events)
    assert client.exits == ['a.ovpn', 'b.ovpn', 'c.ovpn'], client.exits
    assert a._engine.reach()['a.ovpn']['ok'] is False
    # Throttled is still a connection when it is the best there is.
    up.clear()
    client = Carrying(answers={'b.ovpn'})
    a._relay_client = lambda: client
    a.connect('de')
    wait(a)
    assert up == ['b.ovpn'], (up, events)
    assert client.exits[-1] == 'b.ovpn', client.exits
    # Nothing carries anything: Failed, never Connected.
    up.clear()
    events.clear()
    a._relay_client = lambda: Carrying()
    a.connect('de')
    wait(a)
    assert not up, up
    failed = [d for k, d in events if k == 'Failed']
    assert failed and failed[0]['kind'] == 'relay-exit', events


def test_a_hand_pick_is_asked_to_carry_and_swapped_when_it_does_not():
    """2026-12-22: de-ber 86.38.98.56 answered the plain request a hand
    pick was asked, read as Connected, and carried 0 bytes of 10 MB. Now it
    is asked for an upload; throttled, the next that carries in its city."""
    scratch_reach()
    a = api()
    a.setRelayKey(key())
    events, up = [], []
    stubbed_connect(a, events)
    main.engine.px.read_config = lambda path: ('1.2.3.4', 'de-ber.example')
    a._engine.credentials_for = lambda s: ('u', 'p')
    pick = server('pick.ovpn')
    pick.city = 'ber'
    near = [server('near1.ovpn'), server('near2.ovpn')]
    asked = []

    def candidates(country, provider=None, only=None, city=None):
        asked.append((country, provider, only, city))
        if only:
            return [pick]
        return [pick] + near
    a._engine.candidates = candidates

    def came_up(*x, **k):
        up.append(k.get('file'))
        a._engine.exit_info = {'exitFile': k.get('file')}
        return {'country': 'de'}
    a._engine.connect_tunnel = came_up

    # The pick carries: kept, nothing said about a swap.
    client = Carrying(upload={'pick.ovpn'})
    a._relay_client = lambda: client
    a.connect('file:pick.ovpn')
    wait(a)
    assert up == ['pick.ovpn'], (up, events)
    assert not any(k == 'ExitSwitched' for k, _ in events), events

    # Throttled: near1 answers and carries nothing too, near2 carries.
    up.clear()
    events.clear()
    client = Carrying(upload={'near2.ovpn'}, answers={'pick.ovpn', 'near1.ovpn'})
    a._relay_client = lambda: client
    a.connect('file:pick.ovpn')
    wait(a)
    assert up == ['near2.ovpn'], (up, events)
    assert ('de', 'surfshark', None, 'ber') in asked, asked
    switched = [d for k, d in events if k == 'ExitSwitched']
    assert switched and switched[0]['why'] == 'throttled', events
    assert switched[0]['near'] == 'in the same city', switched
    seen = a._engine.reach()
    assert seen['pick.ovpn']['ok'] is False and seen['pick.ovpn']['throttled'], seen
    assert seen['near1.ovpn']['throttled'], seen

    # Nothing nearby carries: Failed, never Connected over a throttled one.
    up.clear()
    events.clear()
    a._relay_client = lambda: Carrying(answers={'pick.ovpn', 'near1.ovpn',
                                                'near2.ovpn'})
    a.connect('file:pick.ovpn')
    wait(a)
    assert not up, up
    failed = [d for k, d in events if k == 'Failed']
    assert failed and failed[0]['kind'] == 'relay-exit', events
    assert 'carries almost nothing' in failed[0]['detail'], failed
    assert not any(k == 'Connected' for k, _ in events), events


def test_the_relay_order_puts_what_the_server_reached_first():
    scratch_reach()
    a = api()
    a.setRelayKey(key())
    now = int(time.time())
    a._engine.note_reach({
        'dead.ovpn': {'ok': False, 'why': 'timed out', 'at': now},
        'slow.ovpn': {'ok': True, 'ms': 400, 'at': now},
        'fast.ovpn': {'ok': True, 'ms': 90, 'at': now}})
    got = a._relay_order([server('dead.ovpn'), server('new.ovpn'),
                          server('slow.ovpn'), server('fast.ovpn')])
    assert [s.file for s in got] == ['fast.ovpn', 'slow.ovpn', 'new.ovpn',
                                     'dead.ovpn'], [s.file for s in got]


def test_firefox_goes_through_the_relay_by_this_pcs_worker():
    """Its pass never leaves this PC: the server's chain is not touched, and
    the worker dials the exit through the relay port that leaves at the
    server, with the relay client and the server kept off the adapter."""
    scratch_reach()
    a = api()
    a.setRelayKey(key())
    events, went = [], []
    stubbed_connect(a, events)
    client = Carrying()
    a._relay_client = lambda: client
    a._relay_via = lambda: ('127.0.0.1', main.tunnel.PORTS['single'])
    a._engine.candidates = lambda *x, **k: [
        server('fx.ovpn', provider=main.accounts.FIREFOX)]

    def connect(country, progress, provider=None, only=None, city=None,
                relay=None):
        went.append((a._engine.via, only, relay))
        return {'country': 'de', 'provider': 'firefox'}
    a._engine.connect = connect
    a.connect('file:fx.ovpn')
    wait(a)
    assert went == [(('127.0.0.1', main.tunnel.PORTS['single']), 'fx.ovpn',
                     ('sing-box.exe', ['46.29.34.53']))], (went, events)
    assert not client.exits, client.exits
    assert any(k == 'Connected' for k, _ in events), events
    # And it counts as the relay carrying the connection.
    a._engine.running = lambda: True
    a._engine.exit_info = {'file': 'fx.ovpn', 'relayed': True}
    assert a._relay_carrying()
    assert not a.setRelayKey(key())['ok']


def test_a_country_falls_back_to_firefox_when_the_chain_finds_nothing():
    """Germany through the relay: Nord first by the chain, which the server
    cannot reach; Germany's Firefox exit by this PC's worker after."""
    scratch_reach()
    a = api()
    a.setRelayKey(key())
    events, went = [], []
    stubbed_connect(a, events)
    a._relay_client = lambda: Carrying()
    a._relay_via = lambda: ('127.0.0.1', main.tunnel.PORTS['single'])
    a._relay_alive = lambda servers, progress, want=1: []
    a._engine.candidates = lambda *x, **k: [
        server('nord.ovpn', provider='nordvpn'),
        server('fx.ovpn', provider=main.accounts.FIREFOX)]
    a._engine.connect = lambda country, progress, provider=None, only=None, \
        city=None, relay=None: went.append((country, provider)) or {
            'country': 'de'}
    a.connect('de')
    wait(a)
    assert went == [('de', main.accounts.FIREFOX)], (went, events)
    # With no Firefox there, the chain's own failure is what is said.
    went.clear()
    events.clear()
    a._engine.candidates = lambda *x, **k: [server('nord.ovpn', provider='nordvpn')]
    a.connect('de')
    wait(a)
    assert not went, went
    failed = [d for k, d in events if k == 'Failed']
    assert failed and failed[0]['kind'] == 'relay-exit', events


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            fn()
            print('ok', name)
