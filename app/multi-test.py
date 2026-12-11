"""Multi connection: the list, the ports, and starting and stopping workers,
with the worker and its records stood in for. Run: python app/multi-test.py"""
import os
import socket
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import multi  # noqa: E402

FAILED = []


def check(name, ok):
    print(('ok    ' if ok else 'FAIL  ') + name)
    if not ok:
        FAILED.append(name)


def refused(fn, *a, field=None):
    try:
        fn(*a)
    except multi.Refused as e:
        return field is None or e.field == field
    return False


class Server:
    def __init__(self, file, provider='surfshark'):
        self.file, self.path, self.provider = file, '/x/' + file, provider


class Px:
    LAN_PASSWORD_ENV = 'X'

    def __init__(self):
        self.live = {}

    def read_state(self, port):
        return self.live.get(int(port))

    def read_config(self, path):
        return ('10.0.0.' + str(len(path)), 'host-' + os.path.basename(path))

    def put_states(self, recs):
        pass

    def read_states(self):
        return list(self.live.values())

    def traffic_path(self, port):
        return os.path.join(os.environ.get('TEMP', '/tmp'), f'nope-{port}.json')

    def read_traffic(self, port):
        return {'at': time.time(), 'up': 5, 'down': 9, 'up_bps': 1.0, 'down_bps': 2.0}

    def kill(self, pid):
        for p, r in list(self.live.items()):
            if r['pid'] == pid:
                del self.live[p]


class Engine:
    def __init__(self, px, creds=True):
        self.px, self.port, self.via, self.creds = px, 8877, None, creds

    def auth_file_for(self, server):
        return 'auth-' + server.provider

    def read_auth(self, path):
        if not self.creds:
            raise RuntimeError('no-credentials')
        return ('u', 'p')


class Child:
    def __init__(self, pid, dies=False):
        self.pid, self.dies = pid, dies

    def poll(self):
        return 1 if self.dies else None

    def wait(self, timeout=None):
        return 0


def make(creds=True, fails=False, relay=None):
    px = Px()
    eng = Engine(px, creds)
    settings, saved = {}, []
    servers = {f: Server(f, 'windscribe' if 'ws' in f else 'surfshark')
               for f in ('de-fra.ovpn', 'nl-ams.ovpn', 'ws-lon.ovpn')}
    m = multi.Multi(eng, settings, lambda s: saved.append(dict(s)), servers.get,
                    relay=relay)
    counter = [100]

    def launch(self, ip, host, port, auth, via=None):
        counter[0] += 1
        child = Child(counter[0], dies=fails)
        if not fails:
            px.live[int(port)] = {'pid': child.pid, 'ip': ip, 'name': host,
                                  'port': str(port), 'host': '127.0.0.1'}
        m.launched = (ip, host, port, auth, via)
        return child, None
    m._launch = launch.__get__(m)
    return m, px, settings, saved


def main():
    m, px, settings, saved = make()

    a = m.add('de-fra.ovpn')
    check('first row gets the first free port', a['port'] >= multi.FIRST_PORT)
    check('the list is saved', saved and saved[-1]['multi'][0]['file'] == 'de-fra.ovpn')
    b = m.add('nl-ams.ovpn')
    check('the next row gets another port', b['port'] != a['port'])
    check('an unknown file is refused', refused(m.add, 'gone.ovpn'))
    check('the main port is refused', refused(m.add, 'ws-lon.ovpn', 8877, field='port'))
    check('a port in the list is refused', refused(m.add, 'ws-lon.ovpn', a['port'], field='port'))
    check('a port out of range is refused', refused(m.add, 'ws-lon.ovpn', 80, field='port'))
    check('a port that is not a number is refused', refused(m.add, 'ws-lon.ovpn', 'abc', field='port'))

    # Something already listening is skipped by free_port and refused by start.
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    s.listen(1)
    held = s.getsockname()[1]
    c = m.add('ws-lon.ovpn', held)
    check('a held port can be listed', c['port'] == held)
    check('but not started', refused(m.start, held, field='port'))
    st = {r['port']: r for r in m.status()}
    check('and reads as failed, with the reason', st[held]['state'] == 'failed' and 'listening' in st[held]['error'])
    s.close()
    m.remove(held)
    check('removed', held not in {r['port'] for r in m.status()})

    m.start(a['port'])
    st = {r['port']: r for r in m.status()}
    check('started reads as on', st[a['port']]['state'] == 'on')
    check('with traffic', st[a['port']]['traffic']['downRate'] == 2.0)
    check('the other row is still off', st[b['port']]['state'] == 'off')
    check('the worker is given the provider\'s login', m.launched[3] == 'auth-surfshark')
    check('started twice is still one worker', (m.start(a['port']) or True) and len(px.live) == 1)
    check('ports() names it', m.ports() == {a['port']})
    check('the port cannot change while it runs', refused(m.set_port, a['port'], 9999, field='port'))

    # A record on the port for another exit is not ours to call running.
    px.live[b['port']] = {'pid': 5, 'ip': '1.2.3.4', 'port': str(b['port'])}
    check('another exit on the port is not ours', m.running(b['port']) is None)
    check('and is not started over', refused(m.start, b['port'], field='port'))
    del px.live[b['port']]
    m.errors.clear()

    m.stop(a['port'])
    check('stopped', m.status()[0]['state'] == 'off' and not px.live)
    new = m.set_port(a['port'], 9555)
    check('the port changes once stopped', new == 9555 and m.slots()[0]['port'] == 9555)

    for f in ('x1', 'x2'):
        pass
    m.stop_all()

    # The limit.
    m2, *_ = make()
    for i in range(multi.MAX_SLOTS):
        m2._find = lambda f: Server(f)
        m2.add(f'f{i}.ovpn')
    check(f'at most {multi.MAX_SLOTS}', refused(m2.add, 'one-more.ovpn'))

    # No login for the provider.
    m3, *_ = make(creds=False)
    r = m3.add('ws-lon.ovpn')
    check('no login is refused in words', refused(m3.start, r['port']))
    try:
        m3.start(r['port'])
    except multi.Refused as e:
        check('naming the provider', 'Windscribe' in str(e))

    # A worker that dies on the way up.
    m4, *_ = make(fails=True)
    r = m4.add('de-fra.ovpn')
    check('a worker that dies is a failed start', refused(m4.start, r['port']))
    check('and the row says so', m4.status()[0]['state'] == 'failed')

    # Through the relay: each port keeps its own exit, dialled via the relay.
    ups = []

    def relay_up():
        ups.append(1)
        return ('127.0.0.1', 9090)
    m5, px5, settings5, _ = make(relay=relay_up)
    r = m5.add('de-fra.ovpn', relay=True)
    s2 = m5.add('nl-ams.ovpn')
    check('a relayed row is saved as one', settings5['multi'][0].get('relay') is True and r['relay'])
    check('and reads as one', {x['port']: x['relay'] for x in m5.status()} == {r['port']: True, s2['port']: False})
    m5.start(r['port'])
    check('it dials its exit through the relay', m5.launched[4] == ('127.0.0.1', 9090) and ups)
    check('still to its own exit', m5.launched[0] == px5.read_config('/x/de-fra.ovpn')[0])
    check('cannot switch while it runs', refused(m5.set_relay, r['port'], False))
    m5.start(s2['port'])
    check('a plain row goes straight', m5.launched[4] is None)
    m5.stop_relayed()
    st = {x['port']: x['state'] for x in m5.status()}
    check('a relay change stops only the relayed rows', st == {r['port']: 'off', s2['port']: 'on'})
    m5.set_relay(r['port'], False)
    check('switched once stopped', m5.slots()[0]['relay'] is False)
    m5.stop_all()

    def relay_down():
        raise multi.Refused('Your relay did not come up: no answer.')
    m6, *_ = make(relay=relay_down)
    r = m6.add('de-fra.ovpn', relay=True)
    check('a relay that will not come up fails the start', refused(m6.start, r['port']))
    row = m6.status()[0]
    check('and the row says why, not stuck starting', row['state'] == 'failed' and 'relay' in row['error'] and not m6.starting)

    m7, *_ = make()
    check('no relay at all: a relayed row is refused', refused(m7.add, 'de-fra.ovpn', None, True))
    r = m7.add('de-fra.ovpn')
    check('and cannot be switched to one', refused(m7.set_relay, r['port'], True))

    print()
    print('FAILED: ' + ', '.join(FAILED) if FAILED else 'all passed')
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
