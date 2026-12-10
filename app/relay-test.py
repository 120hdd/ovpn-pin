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
    return a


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


def test_a_phone_file_through_the_relay_dials_every_exit_via_its_shadowsocks():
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
        r = a.exportConfigs(['de-fra.ovpn'], 'phone', 'relay')
        assert r['ok'] and r['relay'], r
        with open(os.path.join(tmp, 'phone.json'), encoding='utf-8') as f:
            outs = {o['tag']: o for o in json.load(f)['outbounds']}
        assert outs['relay']['server_port'] == 8388, outs['relay']
        assert outs['de-fra-138.199.19.157']['detour'] == 'relay', outs
        r = a.exportConfigs(['de-fra.ovpn'], 'phone', None)
        assert r['ok'] and not r['relay'], r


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


if __name__ == '__main__':
    for name, fn in list(globals().items()):
        if name.startswith('test_'):
            fn()
            print('ok', name)
