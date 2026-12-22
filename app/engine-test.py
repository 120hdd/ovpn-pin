"""The two questions the app gets wrong quietly.

    python app/engine-test.py

Neither of these is about the network, and neither shows up as an error
message that means what it says - which is why they are worth a file.

  Whether a process is still running. Windows keeps a process object alive
  for as long as anybody holds a handle to it, and this app holds one on
  every proxy it starts. Asking `OpenProcess` therefore answers "yes, still
  running" about a process that was force-killed half an hour ago - so the
  dead proxy's record survived, and the next connect was refused by its own
  worker with "a proxy is already up on port 8877", naming a pid that no
  longer existed. The app connected exactly once per run and then said "the
  connection opened but did not come up" forever.

  Which exits belong to whom. One folder can hold both providers, only the
  filename says which, and getting it wrong means opening a Windscribe exit
  with a Surfshark credential - which does not fail loudly, it just refuses
  everything.
"""

import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import accounts                                              # noqa: E402
import engine                                                # noqa: E402
import windscribe as ws                                      # noqa: E402

px = engine.px
PASS, FAIL = [], []


def check(name, ok, detail=''):
    (PASS if ok else FAIL).append(name)
    print(f'  [{" ok " if ok else "FAIL"}] {name}{"  " + detail if detail else ""}')
    return ok


def section(title):
    print(f'\n{title}')


def test_alive():
    section('whether a process is really running')
    check('this process is alive', px.alive(os.getpid()))
    check('a pid that never existed is not', not px.alive(999999))
    check('nothing is not', not px.alive(0) and not px.alive(None))

    # The whole bug, reproduced: start one, kill it, and keep the handle -
    # which is exactly what the engine does with the proxies it spawns.
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'],
                             creationflags=0x08 | 0x200 if os.name == 'nt' else 0)
    try:
        check('a running child is alive', px.alive(child.pid))
        px.kill(child.pid)
        time.sleep(1.2)
        # Before the fix this said True, because `child` is still held here.
        check('a killed child is NOT alive while its handle is still held',
              not px.alive(child.pid),
              'this is the one that made the app connect only once')
        child.poll()
        check('and still not after it is reaped', not px.alive(child.pid))
    finally:
        try:
            child.kill()
        except Exception:
            pass


def test_state_file_forgets_the_dead():
    section('the record of what is running')
    was = px.STATE_PATH
    with tempfile.TemporaryDirectory() as tmp:
        px.STATE_PATH = os.path.join(tmp, 'proxy.state')
        try:
            px.put_states([{'pid': 999999, 'host': '127.0.0.1', 'port': '8877',
                            'ip': '1.2.3.4', 'name': 'gone.example.com',
                            'since': '2026-01-01 00:00:00'}])
            check('a record for a dead pid is written',
                  os.path.isfile(px.STATE_PATH))
            check('but reading leaves it out', px.read_states() == [])
            check('and nothing is claimed for that port',
                  px.read_state(8877) is None)
            # Which is what makes writing back what was read the cleanup.
            px.put_states(px.read_states())
            check('writing back what was read removes the file',
                  not os.path.isfile(px.STATE_PATH))
        finally:
            px.STATE_PATH = was


class _NoProxy:
    def engage(self, *a, **k):
        return None

    def restore(self, *a, **k):
        return None


def test_missing_credential_is_quiet():
    section('a credential that is not there')
    import contextlib
    import io as _io

    with tempfile.TemporaryDirectory() as tmp:
        e = engine.Engine(_NoProxy(), folder=tmp)
        e.auth_file = os.path.join(tmp, 'nothing-here')

        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                e.credentials()
                said = 'it returned something'
            except RuntimeError as exc:
                said = str(exc)
            name = e.username()
        noise = buf.getvalue()

        check('it says no-credentials', said == 'no-credentials', said)
        check('and username is None rather than a crash', name is None)
        # The point. px.read_auth prints four lines about the Surfshark
        # manual-setup page and exits, which is right for a command line and
        # wrong behind a window: the caller catches it and carries on, having
        # already printed [fail] where somebody can read it and conclude that
        # something broke.
        check('and nothing at all is printed', noise == '',
              repr(noise[:60]) if noise else '')

        # A file that exists but is not two lines is the same answer.
        half = os.path.join(tmp, 'half')
        with open(half, 'w', encoding='utf-8') as f:
            f.write('only-a-username\n')
        e.auth_file = half
        buf = _io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                e.credentials()
                said = 'it returned something'
            except RuntimeError as exc:
                said = str(exc)
        check('half a credentials file is no credentials',
              said == 'no-credentials', said)
        check('and that is quiet too', buf.getvalue() == '')

        # And a real one still reads, blank lines and all.
        good = os.path.join(tmp, 'good')
        with open(good, 'w', encoding='utf-8') as f:
            f.write('\nuser-here\n\npass-here\n\n')
        e.auth_file = good
        check('a real one comes back', e.credentials() == ('user-here', 'pass-here'),
              str(e.credentials()))


def test_provider_routing():
    section('which exits belong to whom')
    with tempfile.TemporaryDirectory() as tmp:
        for name, body in (
            ('de-fra.prod.surfshark.com_tcp_1.2.3.4.ovpn', '1.2.3.4'),
            ('nl-ams.prod.surfshark.com_tcp_1.2.3.5.ovpn', '1.2.3.5'),
            ('at-vie' + ws.MARK + 'at-007.totallyacdn.com_1.2.3.6.ovpn', '1.2.3.6'),
        ):
            with open(os.path.join(tmp, name), 'w', encoding='utf-8') as f:
                f.write(f'# host -> {body}\nclient\nremote {body} 443\n')

        e = engine.Engine(_NoProxy(), folder=tmp)
        got = {s.file: s.provider for s in e.servers()}
        check('three configs read', len(got) == 3, str(len(got)))
        check('the Windscribe one is known by its name',
              [p for f, p in got.items() if ws.MARK in f] == [accounts.WINDSCRIBE])
        check('and the others are not',
              sorted(p for f, p in got.items() if ws.MARK not in f)
              == [accounts.SURFSHARK, accounts.SURFSHARK])

        e.providers = {accounts.WINDSCRIBE}
        check('the filter narrows to one provider', len(e.servers()) == 1)
        e.providers = {accounts.SURFSHARK}
        check('and to the other', len(e.servers()) == 2)
        e.providers = {accounts.SURFSHARK, accounts.WINDSCRIBE}
        check('and back to both', len(e.servers()) == 3)
        e.providers = None
        check('None means all of them', len(e.servers()) == 3)

        # The reason any of it matters.
        ws_one = next(s for s in e.servers() if ws.MARK in s.file)
        ss_one = next(s for s in e.servers() if ws.MARK not in s.file)
        check('a Windscribe exit is opened with the Windscribe credential',
              e.auth_file_for(ws_one) == ws.AUTH_FILE)
        check('and a Surfshark one with the other',
              e.auth_file_for(ss_one) == e.auth_file)

        cat = e.catalogue()
        by = {c['code']: c['by'] for c in cat}
        check('the catalogue counts each provider separately',
              by.get('at') == {accounts.WINDSCRIBE: 1}
              and by.get('de') == {accounts.SURFSHARK: 1}, str(by))


def test_two_folders():
    section('reading more than one folder')
    with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
        one = 'de-fra.prod.surfshark.com_tcp_1.2.3.4.ovpn'
        two = 'at-vie' + ws.MARK + 'at-007.totallyacdn.com_1.2.3.6.ovpn'
        for folder, name in ((a, one), (b, two)):
            with open(os.path.join(folder, name), 'w', encoding='utf-8') as f:
                f.write('# h -> 1.2.3.4\nclient\nremote 1.2.3.4 443\n')
        # And the same config in both, which must not count twice.
        with open(os.path.join(b, one), 'w', encoding='utf-8') as f:
            f.write('# h -> 1.2.3.4\nclient\nremote 1.2.3.4 443\n')

        e = engine.Engine(_NoProxy(), folder=a)
        check('one folder sees one', len(e.servers()) == 1)
        e.folders = [a, b]
        check('two folders see both providers', len(e.servers()) == 2,
              str(sorted(s.provider for s in e.servers())))
        check('and the config in both folders is counted once',
              sum(1 for s in e.servers() if s.file == one) == 1)
        check('the primary folder wins for a repeated name',
              next(s for s in e.servers() if s.file == one).path.startswith(a))


def test_city_names_from_notes():
    section('a city the table does not know')
    import json
    import surfshark as ss
    with tempfile.TemporaryDirectory() as tmp:
        sur = 'ar-xyz.prod.surfshark.com_tcp_1.2.3.4.ovpn'
        win = 'ar-qqq' + ws.MARK + 'ar-001.totallyacdn.com_1.2.3.5.ovpn'
        for name in (sur, win):
            with open(os.path.join(tmp, name), 'w', encoding='utf-8') as f:
                f.write('# h -> 1.2.3.4\nclient\nremote 1.2.3.4 443\n')
        smeta = os.path.join(tmp, 'ss.json')
        wmeta = os.path.join(tmp, 'ws.json')
        with open(smeta, 'w', encoding='utf-8') as f:
            json.dump({'servers': {'ar-xyz.prod.surfshark.com':
                                   {'place': 'Testopolis'}}}, f)
        # Windscribe names a different server in that city, not this one.
        with open(wmeta, 'w', encoding='utf-8') as f:
            json.dump({'ar-qqq' + ws.MARK + 'ar-009.totallyacdn.com':
                       {'city': 'Testopolis'}}, f)
        old = ss.META_PATH, ws.META_PATH
        ss.META_PATH, ws.META_PATH = smeta, wmeta
        engine._PLACES['stamp'] = None
        try:
            e = engine.Engine(_NoProxy(), folder=tmp)
            got = {s.provider: e.city_of(s) for s in e.servers()}
            check("Surfshark's own notes name its city",
                  got.get('surfshark') == ('testopolis', 'Testopolis'), str(got))
            check("Windscribe's name borrowed from a server in the same city",
                  got.get('windscribe') == ('testopolis', 'Testopolis'), str(got))
            check('so the two are one city',
                  len(e.candidates('ar', city='testopolis')) == 2)
            check('a pick saved under the old code finds the whole city',
                  len(e.candidates('ar', city='xyz')) == 2)
            check('and is told the key to move to',
                  e.renamed_cities().get(('ar', 'xyz')) == 'testopolis')
            # 2026-11-14 16:53: Surfshark off while its account was being
            # replaced, a pick saved under Surfshark's code - "no-servers",
            # with Windscribe's half of the city sitting right there.
            e.providers = {'windscribe'}
            check("with that code's provider off, the other's half is found",
                  len(e.candidates('ar', city='xyz')) == 1)
            check('and the code is still read, with its provider off',
                  e.renamed_cities().get(('ar', 'xyz')) == 'testopolis')
            e.providers = {'surfshark'}
            os.remove(os.path.join(tmp, sur))
            check('a place only a switched-off provider has says so',
                  e.why_none('ar', city='testopolis') == 'provider-off: windscribe',
                  e.why_none('ar', city='testopolis'))
            check('and a place nobody has is still no-servers',
                  e.why_none('zz') == 'no-servers')
        finally:
            ss.META_PATH, ws.META_PATH = old
            engine._PLACES['stamp'] = None


def test_one_city_two_names():
    section('one city the providers name differently')

    class S:
        def __init__(self, file, provider, city):
            self.file, self.provider, self.city = file, provider, city
    a = engine.place_of(S('in-del.prod.surfshark.com_tcp_1.2.3.4.ovpn',
                          'surfshark', 'del'), {'city': 'Delhi'})
    b = engine.place_of(S('in-del.ws.in-001.totallyacdn.com_1.2.3.5.ovpn',
                          'windscribe', 'del'), {'city': 'New Delhi'})
    check('New Delhi and Delhi are one city', a == b == 'Delhi', f'{a} / {b}')


def test_old_failures_forgotten():
    section('failures that stopped being true')
    import json
    with tempfile.TemporaryDirectory() as tmp:
        auth = os.path.join(tmp, 'auth')
        with open(auth, 'w', encoding='utf-8') as f:
            f.write('u\np\n')
        now = time.time()
        os.utime(auth, (now - 3600, now - 3600))   # account changed an hour ago
        found = {
            'a.ovpn': {'ok': False, 'why': engine.REFUSED, 'at': now - 7200},
            'b.ovpn': {'ok': False, 'why': engine.REFUSED, 'at': now - 60},
            'c.ovpn': {'ok': False, 'why': 'timed out', 'at': now - 8 * 86400},
            'd.ovpn': {'ok': False, 'why': 'timed out', 'at': now - 86400},
            'e.ovpn': {'ok': True, 'ms': 90, 'at': now - 30 * 86400},
        }
        path = os.path.join(tmp, 'reach.json')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(found, f)
        old = engine.REACH_PATH
        engine.REACH_PATH = path
        try:
            e = engine.Engine(_NoProxy(), folder=tmp, auth_file=auth)
            got = e.fresh_reach()
            check("a refusal of the account before it changed is dropped",
                  'a.ovpn' not in got)
            check('a refusal of the account in use now stays', 'b.ovpn' in got)
            check('a failure older than a week is dropped', 'c.ovpn' not in got)
            check('a recent failure stays', 'd.ovpn' in got)
            check('an old success stays', 'e.ovpn' in got)
            check('and the file itself is untouched', len(e.reach()) == 5)
        finally:
            engine.REACH_PATH = old


def test_race_says_why_and_learns():
    section('a connect that finds nothing says why, and keeps what it found')
    names = [f'tr-ist.prod.surfshark.com_tcp_1.2.3.{i}.ovpn' for i in range(4)]
    with tempfile.TemporaryDirectory() as tmp:
        for name in names:
            with open(os.path.join(tmp, name), 'w', encoding='utf-8') as f:
                f.write('# h -> 1.2.3.4\nclient\nremote 1.2.3.4 443\n')
        old = engine.REACH_PATH
        engine.REACH_PATH = os.path.join(tmp, 'reach.json')
        try:
            e = engine.Engine(_NoProxy(), folder=tmp)
            e.with_credentials = lambda pool: (pool, {})
            said = {names[0]: 'timed out', names[1]: 'timed out',
                    names[2]: 'filtered here - TCP answers, TLS gets nothing back',
                    names[3]: 'timed out'}

            def nobody(s, creds, timeout=6):
                raise OSError(said[s.file])
            e.ask_exit = nobody
            try:
                e.find_exit('tr', lambda p: None)
                got = ''
            except RuntimeError as err:
                got = str(err)
            check('every failure counted by kind',
                  got == 'all-refused: 3 timed out, 1 filtered', got)
            kept = e.reach()
            check('filtering is kept for the list', kept.get(names[2], {}).get('ok') is False)
            check('a timeout in the race is not', names[0] not in kept)

            def one(s, creds, timeout=6):
                if s.file == names[2]:
                    return 0.4, '1.2.3.2', 'h'
                raise OSError('timed out')
            e.ask_exit = one
            e.find_exit('tr', lambda p: None)
            rec = e.reach().get(names[2], {})
            check('the winner is kept as answering, its old reason gone',
                  rec.get('ok') is True and not rec.get('why'), str(rec))
        finally:
            engine.REACH_PATH = old


def test_a_quiet_exit_is_replaced_from_its_country():
    section('an exit that went quiet, replaced while it is still up')
    # 2026-12-15: nine minutes of a connected exit answering nothing. The
    # replacement is raced with the old one still up, from the same country,
    # and never by asking the one that went quiet.
    names = [f'de-fra.prod.surfshark.com_tcp_1.2.3.{i}.ovpn' for i in (1, 2)]
    away = 'fr-par.prod.surfshark.com_tcp_1.2.3.9.ovpn'
    with tempfile.TemporaryDirectory() as tmp:
        for name in names + [away]:
            with open(os.path.join(tmp, name), 'w', encoding='utf-8') as f:
                f.write('# h -> 1.2.3.4\nclient\nremote 1.2.3.4 443\n')
        old = engine.REACH_PATH
        engine.REACH_PATH = os.path.join(tmp, 'reach.json')
        try:
            e = engine.Engine(_NoProxy(), folder=tmp)
            e.with_credentials = lambda pool: (pool, {})
            asked = []

            def answers(s, creds, timeout=6):
                asked.append(s.file)
                return 0.2, '1.2.3.2', 'h'
            e.ask_exit = answers
            quiet = names[0]
            e.exit_info = {'country': 'de', 'file': quiet}
            got = e.replacement({quiet})
            check('another exit in the same country is found', got == names[1], str(got))
            check('the quiet one is never asked', quiet not in asked, str(asked))
            check('nor one in another country', away not in asked, str(asked))

            def nobody(s, creds, timeout=6):
                raise OSError('timed out')
            e.ask_exit = nobody
            check('nothing answering is None, not an error - the line may be down',
                  e.replacement({quiet}) is None)
            e.exit_info = {'country': 'de', 'file': quiet, 'tunnel': True}
            check('a connection through the relay is left to the relay',
                  e.replacement({quiet}) is None)
            e.exit_info = {'country': 'de', 'file': names[1]}
            e.ask_exit = answers
            check('a country with only the quiet one left has none',
                  e.replacement(set(names)) is None)
        finally:
            engine.REACH_PATH = old


def test_exit_health_reading():
    section("what the worker says of its exit, read by the window")
    empty = tempfile.mkdtemp()
    e = engine.Engine(_NoProxy(), folder=empty)
    e.port = 18779
    e.running = lambda: {'pid': os.getpid()}
    try:
        px.write_traffic(e.port, 0, 0, 0, 0, time.time(),
                         {'quiet': 42.0, 'misses': 9, 'targets': 4})
        check('read as it was written',
              e.exit_health() == {'quiet': 42.0, 'misses': 9, 'targets': 4},
              str(e.exit_health()))
        e.STALE_AFTER = -1
        check('a stale reading is no reading - it decides whether to leave',
              e.exit_health() is None)
        e.STALE_AFTER = engine.Engine.STALE_AFTER
        e.running = lambda: {'pid': os.getpid() + 1}
        check("another worker's file is not this one's", e.exit_health() is None)
        e.running = lambda: {'pid': os.getpid()}
        px.write_traffic(e.port, 0, 0, 0, 0, time.time())
        check('a worker that does not say is nothing, not healthy',
              e.exit_health() is None)
    finally:
        px.clear_traffic(e.port)
        os.rmdir(empty)


def test_place_is_not_the_account():
    section('every server in one place refusing the account')
    here = [f'ar-bua.prod.surfshark.com_tcp_1.2.3.{i}.ovpn' for i in range(5)]
    there = ['de-fra.prod.surfshark.com_tcp_5.6.7.8.ovpn',
             'nl-ams.prod.surfshark.com_tcp_5.6.7.9.ovpn']
    with tempfile.TemporaryDirectory() as tmp:
        for name in here + there:
            with open(os.path.join(tmp, name), 'w', encoding='utf-8') as f:
                f.write('# h -> 1.2.3.4\nclient\nremote 1.2.3.4 443\n')
        old = engine.REACH_PATH
        engine.REACH_PATH = os.path.join(tmp, 'reach.json')
        try:
            # An account of its own to hold. The hold is keyed on what the
            # credentials file says, so without one this test leaned on
            # whatever .ovpn-auth the machine running it happened to have -
            # and failed on a fresh checkout, which is what CI is.
            auth = os.path.join(tmp, '.ovpn-auth')
            with open(auth, 'w', encoding='utf-8') as f:
                f.write('someone\nsomething\n')
            e = engine.Engine(_NoProxy(), folder=tmp, auth_file=auth)
            e.with_credentials = lambda pool: (pool, {})

            def only_there(s, creds, timeout=6):
                if s.file == there[1]:
                    return 0.5, '5.6.7.9', 'h'
                raise OSError(engine.REFUSED)
            e.ask_exit = only_there
            try:
                e.find_exit('ar', lambda p: None, city='bua')
                got = ''
            except RuntimeError as err:
                got = str(err)
            check('another country taking it makes it the place, not the account',
                  got.startswith('place-refused: 5 of 5'), got)

            # Taken elsewhere is remembered for ten minutes; this is a
            # different moment.
            e.taken_at = {}

            asked = []

            def nobody(s, creds, timeout=6):
                asked.append(s.file)
                raise OSError(engine.REFUSED)
            e.ask_exit = nobody
            try:
                e.find_exit('ar', lambda p: None, city='bua')
                got = ''
            except RuntimeError as err:
                got = str(err)
            check('nobody anywhere taking it is still the account',
                  got.startswith('credentials-refused: 5 of 5'), got)

            # And then it is left alone: a second press asks nobody.
            asked.clear()
            try:
                e.find_exit('ar', lambda p: None, city='bua')
                got = ''
            except RuntimeError as err:
                got = str(err)
            check('pressed again, a turned-away account signs in nowhere',
                  not asked and 'left alone' in got, f'{len(asked)} asked: {got}')
            check('and the spare-account switch still sees it as refused',
                  got.startswith('credentials-refused') and bool(e.refused_by))
        finally:
            engine.REACH_PATH = old


def test_signin_budget():
    section('sign-ins to a provider are rationed')
    b = engine.SignInBudget(burst=3, every=0.2)
    t0 = time.monotonic()
    for _ in range(3):
        b.take('a')
    quick = time.monotonic() - t0
    b.take('a')
    slow = time.monotonic() - t0
    check('the burst goes at once', quick < 0.05, f'{quick:.3f}s')
    check('past it, each waits its turn', 0.15 < slow < 0.6, f'{slow:.3f}s')
    check('another account has its own', (lambda t: (b.take('b'),
          time.monotonic() - t)[1])(time.monotonic()) < 0.05)
    import threading as _t
    stop = _t.Event()
    stop.set()
    for _ in range(5):
        b.take('c')
    check('a cancelled wait gives up', b.take('c', stop) is False)

    section('a turned-away account stays held when the spare is tried')
    with tempfile.TemporaryDirectory() as tmp:
        auth = os.path.join(tmp, 'auth')

        def put(text):
            with open(auth, 'w', encoding='utf-8') as f:
                f.write(text)
        e = engine.Engine(_NoProxy(), folder=tmp, auth_file=auth)
        put('first\npw\n')
        e._keep(e.turned_away, auth)
        put('spare\npw\n')
        check('the spare is not held for the first one', not e._still(e.turned_away, auth))
        put('first\npw\n')
        check('back to the first, it is still held', e._still(e.turned_away, auth))


def test_timing_signs_in_to_nothing():
    section('timing an exit is a handshake, not a sign-in')
    names = [f'de-ber.nv.de{i}.proxy.nordvpn.com_1.2.3.{i}.ovpn' for i in range(3)]
    with tempfile.TemporaryDirectory() as tmp:
        for i, name in enumerate(names):
            with open(os.path.join(tmp, name), 'w', encoding='utf-8') as f:
                f.write(f'# pinned\n#   de{i}.proxy.nordvpn.com -> 1.2.3.{i}\n'
                        f'client\nremote 1.2.3.{i} 89\n')
        old = engine.REACH_PATH
        engine.REACH_PATH = os.path.join(tmp, 'reach.json')
        try:
            e = engine.Engine(_NoProxy(), folder=tmp)
            # Nothing may ask for a credential, spend a sign-in or say
            # "turned away": a test run is not a connection.
            def boom(*a, **k):
                raise AssertionError('timing asked for a sign-in')
            e.ask_exit = boom
            e.with_credentials = boom
            e.signins.take = boom
            e._keep(e.turned_away, e.auth_file_for(e.servers()[0]))

            dialled = []

            class FakeTls:
                def close(self):
                    pass

            def connect(self, timeout=20):
                dialled.append((self.ip, self.port, self.host, timeout))
                if self.ip.endswith('.2'):
                    raise OSError('timed out')
                return FakeTls()
            was = px.Exit.connect
            px.Exit.connect = connect
            e.tcp_ping = lambda ip, port=443, timeout=4, bind=None: 0.05
            try:
                out = e.test_reach(lambda p: None, check='tls')
            finally:
                px.Exit.connect = was
            rec = e.reach()
            good = [n for n in names if rec.get(n, {}).get('ok')]
            check('every exit was handshaken', len(dialled) == 3, str(dialled))
            check('Nord is dialled on 89, with its own name',
                  all(d[1] == 89 and d[2].endswith('.proxy.nordvpn.com') for d in dialled))
            check('the two that answered are ok, marked as a TLS check',
                  len(good) == 2 and all(rec[n].get('check') == 'tls' for n in good), str(rec))
            check('the one that did not is not',
                  rec[names[2]].get('ok') is False and 'timed out' in rec[names[2]].get('why', ''))
            check('the run says how many answered', out['ok'] == 2 and out['refused'] == 0, str(out))
        finally:
            engine.REACH_PATH = old


def test_the_bolt_only_signs_in_to_what_is_alive():
    section('the bolt: alive first, then the account')
    names = [f'de-ber.nv.de{i}.proxy.nordvpn.com_1.2.3.{i}.ovpn' for i in range(4)]
    with tempfile.TemporaryDirectory() as tmp:
        for i, name in enumerate(names):
            with open(os.path.join(tmp, name), 'w', encoding='utf-8') as f:
                f.write(f'# pinned\n#   de{i}.proxy.nordvpn.com -> 1.2.3.{i}\n'
                        f'client\nremote 1.2.3.{i} 89\n')
        old = engine.REACH_PATH
        engine.REACH_PATH = os.path.join(tmp, 'reach.json')
        try:
            e = engine.Engine(_NoProxy(), folder=tmp)
            # 0: found alive a minute ago, so believed. 1: never tested.
            # 2: never tested and dead. 3: answers nothing at all.
            e._save_reach({names[0]: {'ok': True, 'ms': 40, 'at': int(time.time()) - 60,
                                      'check': 'tls'}})
            handshaken, signed_in = [], []
            e.with_credentials = lambda pool: (pool, {})

            def tls_check(s, timeout=6):
                handshaken.append(s.file)
                if s.file == names[2]:
                    raise OSError('timed out')
                return 0.2, '1.2.3.1', 'h'

            def ask_exit(s, creds, timeout=6):
                signed_in.append(s.file)
                return 0.3, '1.2.3.1', 'h'

            e.tls_check, e.ask_exit = tls_check, ask_exit
            e.tcp_ping = lambda ip, port=443, timeout=4, bind=None: (
                (_ for _ in ()).throw(OSError('no answer')) if ip.endswith('.3') else 0.05)
            out = e.test_reach(lambda p: None)
            rec = e.reach()
            check('only the ones that answered a handshake were signed in to',
                  sorted(signed_in) == sorted([names[0], names[1]]), str(signed_in))
            check('the one found alive a minute ago was not handshaken again',
                  names[0] not in handshaken, str(handshaken))
            check('the unknown ones were, and the dead one stopped there',
                  names[1] in handshaken and names[2] in handshaken and names[2] not in signed_in)
            check('the one that never answered a ping was neither',
                  names[3] not in handshaken and names[3] not in signed_in)
            check('marked as a login test, and the dead ones as dead',
                  rec[names[1]].get('check') == 'login' and rec[names[2]].get('ok') is False
                  and rec[names[3]].get('ok') is False, str(rec))
            check('the run counts the ones that took the account', out['ok'] == 2, str(out))
        finally:
            engine.REACH_PATH = old


def test_from_the_relay_an_exit_that_answers_must_also_carry():
    section('carry: answers is not the same as carries')
    names = [f'de-fra.prod.surfshark.com_tcp_1.2.3.{i}.ovpn' for i in range(3)]
    with tempfile.TemporaryDirectory() as tmp:
        for i, name in enumerate(names):
            with open(os.path.join(tmp, name), 'w', encoding='utf-8') as f:
                f.write(f'# pinned\n#   de-fra.prod.surfshark.com -> 1.2.3.{i}\n'
                        f'client\nremote 1.2.3.{i} 443\n')
        old = engine.REACH_PATH
        engine.REACH_PATH = os.path.join(tmp, 'reach.json')
        try:
            e = engine.Engine(_NoProxy(), folder=tmp)
            e.vantage = '46.29.34.53'
            e.with_credentials = lambda pool: (pool, {})
            e.tls_check = lambda s, timeout=6: (0.2, '1.2.3.1', 'h')
            e.tcp_ping = lambda ip, port=443, timeout=4, bind=None: 0.18
            # 0 carries, 1 answers and carries nothing (149.88.19.84 on
            # 2026-12-22), 2 turns the account away.
            def ask_exit(s, creds, timeout=6):
                if s.file == names[2]:
                    raise OSError('no proxy for this account')
                return 0.3, '1.2.3.1', 'h'
            carried = []

            def carry_exit(s, creds, timeout=engine.CARRY_WAIT):
                carried.append(s.file)
                return 350 << 10 if s.file == names[0] else 0
            e.ask_exit, e.carry_exit = ask_exit, carry_exit
            phases = []
            out = e.test_reach(lambda p: phases.append(p.get('phase')), carry=True)
            rec = e.reach()
            check('only the ones that took the account were asked to carry',
                  sorted(carried) == sorted(names[:2]), str(carried))
            check('the one that carries stays ok, with its rate',
                  rec[names[0]].get('ok') is True and rec[names[0]].get('up') == 350,
                  str(rec[names[0]]))
            check('the one that carries nothing is failed as throttled, at your server',
                  rec[names[1]].get('ok') is False and rec[names[1]].get('throttled')
                  and rec[names[1]]['why'].startswith('throttled at your server'),
                  str(rec[names[1]]))
            check('the run counts only what carries', out['ok'] == 1, str(out))
            check('and the page is told the stage', 'carrying' in phases, str(set(phases)))
            # Without carry, nothing is asked to carry.
            carried.clear()
            e.test_reach(lambda p: None)
            check('a plain login run asks nothing to carry', not carried, str(carried))
        finally:
            engine.REACH_PATH = old


def main():
    print(__doc__.strip().splitlines()[0])
    test_alive()
    test_state_file_forgets_the_dead()
    test_missing_credential_is_quiet()
    test_provider_routing()
    test_two_folders()
    test_city_names_from_notes()
    test_one_city_two_names()
    test_old_failures_forgotten()
    test_race_says_why_and_learns()
    test_a_quiet_exit_is_replaced_from_its_country()
    test_exit_health_reading()
    test_place_is_not_the_account()
    test_signin_budget()
    test_timing_signs_in_to_nothing()
    test_the_bolt_only_signs_in_to_what_is_alive()
    test_from_the_relay_an_exit_that_answers_must_also_carry()
    print(f'\n{len(PASS)} passed, {len(FAIL)} failed')
    for name in FAIL:
        print(f'  failed: {name}')
    return 1 if FAIL else 0


if __name__ == '__main__':
    raise SystemExit(main())
