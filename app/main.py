"""Relay — the window, the tray icon, and the promise to put Windows back.

Three things here are not UI, and they are what separate an app from a page
in a box:

  The title bar is the real one. Going frameless on pywebview costs resize
  handles, Aero Snap, double-click-to-maximise, taskbar minimise, the
  open/close animation and correct behaviour under display scaling - each
  with an open unresolved issue - and pywebview restores none of it: there is
  no WndProc, no WM_NCHITTEST, no WS_THICKFRAME anywhere in the package. Its
  drag is a JS-to-Python round trip per mousemove, which is why frameless
  pywebview windows are reported as choppy to drag. Windows gives all of that
  away for free with a title bar, including the rounded corners.

  The identity is set before any window exists. Without an explicit
  AppUserModelID the taskbar button belongs to the Python launcher rather
  than to this app, and no icon fixes that afterwards.

  The tray icon owns the connection's lifetime. Closing the window leaves the
  proxy up, because that is what "connected" should mean; quitting from the
  tray takes it down and restores the machine.
"""

import atexit
import base64
import concurrent.futures as cf
import ctypes
# Up here rather than inside the two functions that want it. Imported in a
# function body, `ctypes` becomes a local name for that whole body - and the
# line above the import that says ctypes.windll then fails with
# UnboundLocalError, on pywebview's own thread, where the traceback is
# printed and swallowed and all you see is a window that does nothing.
import ctypes.wintypes
import json
import os
import re
import secrets
import signal
import socket
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import paths                                                 # noqa: E402

# --ui-drive presses the buttons that move .ovpn files about, so it is given
# a tree of its own to move them in. Redirected here, above every other
# import: engine computes REACH_PATH from paths.STATE_DIR the moment it is
# imported, and a run whose window used a fixture while its engine read the
# real folders would prove nothing about either.
if '--ui-drive' in sys.argv:
    import uidrive
    _DRIVE_TREE = uidrive.fixture()
    paths.DATA_DIR = _DRIVE_TREE
    paths.STATE_DIR = os.path.join(_DRIVE_TREE, '.state')
    paths.AUTH_FILE = os.path.join(_DRIVE_TREE, '.ovpn-auth')
    paths.SAVED_PROXY = os.path.join(paths.STATE_DIR,
                                     'system-proxy-before.json')
    paths.DROPPED_INDEX = os.path.join(paths.STATE_DIR, 'dropped.json')

# Opened from inside the downloaded zip or rar, never extracted: the archive
# tool deletes Relay's files from under the open window, and the first Connect
# fails on a missing ovpn-proxy.py (paths.opened_from_archive). Said now,
# before anything is copied out of that folder, rather than as a traceback
# later.
if paths.FROZEN and paths.WORKER_FLAG not in sys.argv:
    _archive_tool = paths.opened_from_archive()
    if _archive_tool:
        ctypes.windll.user32.MessageBoxW(
            None,
            'Relay was opened from inside the archive it was downloaded in, '
            'without extracting it.\n\n'
            f'{_archive_tool} runs it from a temporary folder and deletes '
            'those files while Relay is still open, so connecting fails.\n\n'
            'Extract the whole archive to a folder first (right-click it, '
            'Extract All / Extract here), then open Relay.exe from that '
            'folder.',
            'Extract Relay first',
            0x30 | 0x10000 | 0x40000)   # warning, foreground, topmost
        raise SystemExit(1)

# A packaged app keeps its executable and scripts read-only. Import the
# shipped starter files and any state left by older portable builds before
# engine, accounts and the worker resolve their paths.
if paths.FROZEN and not paths.DEMO and '--ui-drive' not in sys.argv:
    paths.prepare_data()

APP_ID = 'ovpnpin.relay.demo' if paths.DEMO else 'ovpnpin.relay'
APP_NAME = 'Relay Demo' if paths.DEMO else 'Relay'
# Where Connect goes when no location has been chosen.
DEFAULT_PICK = 'de'


def run_as_worker():
    """Be the proxy rather than the window.

    Frozen, sys.executable is this app, so the window cannot start a proxy by
    running a script - it would start a second window. It runs this exe again
    with a flag instead, and this branch becomes ovpn-proxy.py for that run.

    The redirection is not defensive dressing: a --noconsole build has no
    standard streams, so sys.stdout is None, and ovpn-proxy.py asks stdout
    whether it is a terminal the moment it is imported. Without somewhere to
    write, the worker dies before running a line and the window can only
    report that nothing came up.
    """
    os.makedirs(paths.STATE_DIR, exist_ok=True)
    log = os.path.join(paths.STATE_DIR, 'worker.log')
    if sys.stdout is None or sys.stderr is None:
        stream = open(log, 'a', encoding='utf-8', buffering=1)
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream
    try:
        import engine
        px = engine.px
        sys.argv = ['ovpn-proxy.py'] + [a for a in sys.argv[1:]
                                        if a != paths.WORKER_FLAG]
        px.main()
    except SystemExit:
        raise
    except BaseException:
        with open(log, 'a', encoding='utf-8') as f:
            f.write('\n--- worker died ---\n')
            traceback.print_exc(file=f)
        raise


if paths.WORKER_FLAG in sys.argv:
    run_as_worker()
    raise SystemExit(0)

# NordVPN's sign-in page, in a process of its own so that its browser can be
# pointed at Relay (app/nordwindow.py). Ahead of the single-instance claim and
# everything else a window does: this is not the app, only a page.
if '--nord-window' in sys.argv:
    import nordwindow
    nordwindow.run(sys.argv[sys.argv.index(nordwindow.FLAG) + 1:])
    raise SystemExit(0)

# Firefox's, the same way (app/firefoxwindow.py).
if '--firefox-window' in sys.argv:
    import firefoxwindow
    firefoxwindow.run(sys.argv[sys.argv.index(firefoxwindow.FLAG) + 1:])
    raise SystemExit(0)


def _diagnostics_to_file(name):
    """A --noconsole build has no stdout at all, so a diagnostic that prints
    is a diagnostic nobody can read. Everything goes to a file as well, and
    the path is the answer to "send me the output"."""
    os.makedirs(paths.STATE_DIR, exist_ok=True)
    path = os.path.join(paths.STATE_DIR, name)
    stream = open(path, 'w', encoding='utf-8', buffering=1)
    if sys.stdout is None:
        sys.stdout = sys.stderr = stream
        return stream, path

    class Tee:
        def write(self, t):
            real.write(t)
            stream.write(t)

        def flush(self):
            real.flush()
            stream.flush()

        def isatty(self):
            # ovpn-proxy.py asks this the moment it is imported, to decide
            # whether to use colour. Without it, --selftest run from a
            # terminal died on an AttributeError before printing a line -
            # while the same command in the built app worked, because there
            # sys.stdout is None and this class is never used. A diagnostic
            # that only fails where you can watch it fail is the wrong way
            # round.
            return real.isatty()

    real = sys.stdout
    sys.stdout = Tee()
    return stream, path


SETTINGS = os.path.join(paths.STATE_DIR, 'settings.json')

# The window's shape. The height is set by the front of the app rather than
# by the settings sheet, which scrolls: the card, the orb above it and the
# hint below have to sit together without the orb being squeezed into an
# oval to make room. These are the proportions and the fallback; the size it
# actually opens at is a share of the screen, so that it is neither a
# postage stamp on a 4K monitor nor taller than a laptop's.
WINDOW_W = 400
WINDOW_H = 740
WINDOW_SHARE = 0.85          # of the work area's height
SW_SHOWNOACTIVATE = 4
WINDOW_MIN = (380, 640)      # unless the screen itself is smaller

# The window's own switches, in the tray menu and in Settings alike. What
# the close button does is not among them: it has three answers rather than
# two and lives in the settings file on its own (onClose).
WINDOW_DEFAULTS = {'lockWindow': False, 'onTop': False, 'speedOverlay': True}

# The speed over the top of the screen while connected (ui/overlay.html): a
# window of its own, click-through and never focused, so it can sit over
# whatever is in front. Its size is fixed - one line of two numbers.
OVERLAY_TITLE = APP_NAME + ' speed'
OVERLAY_SIZE = (300, 30)
OVERLAY_OPACITY = (40, 92, 100)     # least, default, most - in percent

# When an exit that is still "connected" has stopped answering (see
# Api._watch_exit). All three, because each alone is ordinary: a quiet line
# is somebody not browsing, a few misses are a few dead sites, and many
# misses to one place are one program retrying it. Measured against the
# outage of 2026-12-15: about twenty misses a minute to a dozen places, for
# nine minutes - this calls it in the first thirty seconds.
EXIT_QUIET = 30.0        # seconds since the exit last answered anything
EXIT_MISSES = 6          # tries that went unanswered in that time
EXIT_TARGETS = 3         # to this many different places
# How long to leave it before looking again after a look found no other exit
# answering either: once, twice, and from then on. Nothing answering is as
# often this line as the exits, and racing the country every few seconds
# while the line is down would only be noise on a line that has none to spare.
EXIT_BACKOFF = (60, 180, 600)

# Connecting through the upstream relay (Api._through_relay). Of a country's
# candidates, at most RELAY_CHECK_MOST are asked for a handshake from the
# server, RELAY_CHECK_WIDTH at once with RELAY_CHECK_WAIT seconds each, until
# RELAY_CHECK have answered; of those, RELAY_UPLOAD_TRIES are set on the
# server in turn and asked to carry an upload. One that carries none is asked
# for a plain request within RELAY_PROBE_WAIT before it is called dead.
RELAY_CHECK = 6
RELAY_CHECK_MOST = 36
RELAY_CHECK_WIDTH = 12
RELAY_CHECK_WAIT = 6
RELAY_UPLOAD_TRIES = 6
RELAY_PROBE_WAIT = 8
# Exporting through the relay signs in to each chosen exit from the server
# once (Api._export_slots), this many at a time.
EXPORT_ASK_WIDTH = 4


def export_password(api_password):
    """See Api._export_password; mobile/core/exportslots.go ExportPassword."""
    import hashlib
    import hmac
    mac = hmac.new(str(api_password).encode(), b'relay-export-ss',
                   hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b'=').decode()[:24]


def _try(fn, *args):
    """(result, None), or (None, the exception) - for a pool map that has to
    keep every answer, failures included, in order."""
    try:
        return fn(*args), None
    except Exception as e:
        return None, e


def exit_stalled(health):
    """Whether what the worker says of its exit (Engine.exit_health) is an
    exit that has stopped answering, rather than a quiet line or a few
    sites that will not open."""
    return bool(health
                and health.get('quiet', 0) >= EXIT_QUIET
                and health.get('misses', 0) >= EXIT_MISSES
                and health.get('targets', 0) >= EXIT_TARGETS)


def _log_line(name, text, cap=64_000):
    """One line, stamped, at the end of a log in .state - kept short, since
    what is wanted is the last few, not a history. Never raises - a log that
    cannot be written must not become the failure."""
    try:
        os.makedirs(paths.STATE_DIR, exist_ok=True)
        path = os.path.join(paths.STATE_DIR, name)
        with open(path, 'a', encoding='utf-8') as f:
            f.write(time.strftime('%Y-%m-%d %H:%M:%S ')
                    + ' '.join(str(text).split()) + '\n')
        if os.path.getsize(path) > cap:
            with open(path, encoding='utf-8', errors='replace') as f:
                tail = f.read()[-cap // 2:]
            with open(path, 'w', encoding='utf-8') as f:
                f.write(tail[tail.find('\n') + 1:])
    except OSError:
        pass


def app_version():
    """The release this copy was built from, or 'dev' when run from source."""
    try:
        with open(paths.VERSION_TXT, encoding='utf-8') as f:
            return f.read().strip() or 'dev'
    except OSError:
        return 'dev'


def load_settings():
    try:
        with open(SETTINGS, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


# The Share on Wi-Fi password, sealed with DPAPI (windscribe._dpapi) so the
# settings file does not hold it in the clear: only this Windows user on this
# machine can open it. Where there is no DPAPI (a test run off Windows) it is
# kept as typed, marked so it is never mistaken for a sealed one.
SEALED = 'sealed:'


def seal_secret(text):
    sealed = windscribe._dpapi(text.encode('utf-8'))
    if sealed is None:
        return 'plain:' + text
    return SEALED + base64.b64encode(sealed).decode('ascii')


def open_secret(stored):
    if not isinstance(stored, str) or not stored:
        return None
    if stored.startswith('plain:'):
        return stored[len('plain:'):]
    if not stored.startswith(SEALED):
        return stored          # from before it was sealed
    try:
        opened = windscribe._dpapi(base64.b64decode(stored[len(SEALED):]),
                                   unprotect=True)
    except (ValueError, OSError):
        return None
    return opened.decode('utf-8', 'replace') if opened else None


def share_password(settings):
    """The share password the settings keep, or None when there is none or
    it does not meet the rule - a password no phone would accept is not one
    to share with."""
    import engine          # --selftest asks before the module-level import
    pw = open_secret(settings.get('lanSharePassword'))
    return pw if engine.lan_password_ok(pw) else None


def save_settings(data):
    try:
        os.makedirs(paths.STATE_DIR, exist_ok=True)
        tmp = SETTINGS + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, SETTINGS)
    except OSError:
        pass


def _tray_importable():
    try:
        import pystray                                        # noqa: F401
        return True
    except Exception:
        return False


def px_live_elsewhere(port, ours=()):
    """Whether another copy of this app has a proxy up on a different port.

    Two of these share a data folder, so they share the record of what is
    running and the stash of what Windows looked like beforehand. Neither
    file is wrong; the mistake would be reading either as ours.
    """
    try:
        mine = {str(port)} | {str(p) for p in ours}
        return any(str(r.get('port')) not in mine
                   for r in engine.px.read_states())
    except Exception:
        return False


def run_selftest():
    """Say what this copy can see, without opening a window.

    Bundled apps fail by not finding things, silently, behind a window that
    only says something went wrong. This answers what support would otherwise
    have to ask over the phone, and it is how the build is checked.
    """
    import accounts
    import engine
    import pin
    import split
    import sweep
    import windscribe
    import nordvpn
    import winproxy
    out = {'frozen': paths.FROZEN, 'app': paths.APP_DIR,
           'resources': paths.RES_DIR, 'data': paths.DATA_DIR,
           'proxyScriptFound': os.path.isfile(paths.PROXY_PY),
           'uiFound': os.path.isfile(os.path.join(paths.UI_DIR, 'index.html')),
           'fuseFound': os.path.isfile(os.path.join(paths.UI_DIR, 'fuse.js')),
           'iconFound': os.path.isfile(paths.ICON),
           'trayAvailable': _tray_importable(),
           'servers': paths.servers_dir(),
           'authFound': os.path.isfile(paths.AUTH_FILE),
           # Everything "Time the servers properly" needs, named separately,
           # because "it says it cannot run" is otherwise three questions.
           'sweepScriptFound': os.path.isfile(sweep.script_path()),
           'sweepLibraryFound': os.path.isfile(sweep.library_path()),
           'openvpn': sweep.find_openvpn(),
           # And what "Pin them to real addresses" reads and writes. It runs
           # the same resolver the sweep dot-sources, so sweepLibraryFound
           # above answers for it too - these are the two folders.
           'pinSource': pin.source_dir(),
           'pinSourceCount': len(sweep.configs_in(pin.source_dir())),
           'pinOut': pin.out_dir(),
           # What would bring up the adapter in tunnel mode.
           'tunEngine': paths.singbox_exe(),
           # The Iran preset split tunnelling reads; zeros mean lists/ was
           # not bundled.
           'splitLists': split.iran_counts()}
    try:
        saved = load_settings()
        e = engine.Engine(winproxy.SystemProxy(paths.SAVED_PROXY),
                          folder=saved.get('folder') or None,
                          port=saved.get('port'),
                          set_system_proxy=saved.get('systemProxy', True),
                          route_with=saved.get('routeWith', 'proxy'),
                          split_settings=saved.get('split'),
                          lan_share=bool(saved.get('lanShare')),
                          lan_password=share_password(saved))
        # Set up the way the window sets it up, or this reports a different
        # app from the one that is running: it would read one folder and no
        # provider filter, and answer "533 servers" for a copy that is
        # actually offering 125 from the other provider. A diagnostic whose
        # numbers are not the app's numbers sends whoever reads it the wrong
        # way, which is worse than not printing them.
        if (saved.get('source') or
                ('folder:x' if saved.get('folderIsSite') else 'all')) in ('all', 'starred'):
            for name in paths.SERVER_DIRS:
                path = os.path.join(paths.DATA_DIR, name)
                if os.path.isdir(path) and path not in e.folders:
                    e.folders.append(path)
        chosen = saved.get('providers')
        e.providers = set(chosen) if chosen else None
        out['port'] = e.port
        out['folders'] = e.sources()
        out['providers'] = sorted(e.providers) if e.providers else None
        out['byProvider'] = e.counts_by_provider()
        out['serverCount'] = len(e.servers())
        out['countryCount'] = len(e.catalogue())
        # One line per provider, and none of them fatal. This was a single
        # call to e.credentials() back when there was one credential to have;
        # with that file gone it raised, and took the whole rest of the
        # diagnostic - the status, which is the part anyone actually wants -
        # down with it. A self-test that stops at the first missing thing
        # reports the first missing thing and nothing else.
        #
        # Whether the file matches the account, and not only whether it has
        # two lines in it. Those are different questions and the second one
        # was the only one being asked: a credential file holding an older
        # account than the roster reads as a healthy True here, while every
        # exit answers 407 and the window blames the fleet. That happened -
        # 27 of 37 Surfshark exits refused, and this line said the
        # credentials were fine throughout.
        #
        # The username only. It is not a secret - it is in the roster in
        # clear and on the provider's own setup page - and this file is
        # written to be pasted into a chat window when something is wrong.
        out['credentials'] = {}
        try:
            active = accounts.load().get('active') or {}
        except Exception:
            active = {}
        for name, path in ((accounts.SURFSHARK, paths.AUTH_FILE),
                           (accounts.WINDSCRIBE, windscribe.AUTH_FILE),
                           (accounts.NORDVPN, nordvpn.AUTH_FILE)):
            got = {'file': False, 'user': None,
                   'activeAccount': None, 'matches': None}
            try:
                with open(path, encoding='utf-8') as f:
                    lines = [line.strip() for line in f if line.strip()]
                got['file'] = len(lines) >= 2
                got['user'] = lines[0] if lines else None
            except OSError:
                pass
            account = accounts.find(active.get(name) or '')
            if account:
                secrets = accounts.secrets(account['id']) or {}
                want = (secrets.get('username') if name == accounts.SURFSHARK
                        else (secrets.get('proxy') or ('', ''))[0])
                got['activeAccount'] = want or None
                if want and got['user']:
                    got['matches'] = got['user'] == want
            out['credentials'][name] = got
        out['status'] = e.status()
    except Exception as exc:
        out['engineError'] = repr(exc)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    os.makedirs(paths.STATE_DIR, exist_ok=True)
    with open(os.path.join(paths.STATE_DIR, 'selftest.json'), 'w',
              encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=2)


if '--selftest' in sys.argv:
    _diagnostics_to_file('selftest.txt')
    run_selftest()
    raise SystemExit(0)


def run_probe_test():
    """Try to reach a handful of exits and print exactly why each failed.

    Written because the built app could not connect while the same code run
    from the repo connected in three seconds, and the difference was
    invisible from outside: no log, no worker, nothing to read. A frozen app
    fails in ways source never does - a missing certificate store being the
    classic - and the only way to see it is to make the frozen binary say so
    itself.
    """
    import time
    import engine
    import winproxy
    px = engine.px

    e = engine.Engine(winproxy.SystemProxy(paths.SAVED_PROXY))
    print(f'servers folder : {e.folder}')
    print(f'servers        : {len(e.servers())}')

    try:
        import ssl
        ctx = ssl.create_default_context()
        stats = ctx.cert_store_stats()
        print(f'CA certificates: {stats}')
        if not stats.get('x509_ca'):
            print('  !! no CA certificates loaded - every TLS handshake will fail')
    except Exception as exc:
        print(f'CA certificates: FAILED {exc!r}')

    user, password = e.credentials()
    pool = sorted(e.servers(), key=lambda s: (s.seconds is None, s.seconds or 0))
    seen, tries = set(), []
    for s in pool:
        key = f'{s.country}-{s.city}'
        if key in seen:
            continue
        seen.add(key)
        tries.append(s)
        if len(tries) >= 8:
            break

    print()
    for s in tries:
        ip, host = px.read_config(s.path)
        t0 = time.monotonic()
        try:
            took = px.can_connect(
                px.Exit(ip, paths.exit_port(host), host, user, password), 8)
            print(f'  OK    {host:38} {took:.2f}s')
        except Exception as exc:
            print(f'  FAIL  {host:38} {time.monotonic()-t0:.2f}s  '
                  f'{type(exc).__name__}: {exc}')
    print()


if '--probe-test' in sys.argv:
    _stream, _path = _diagnostics_to_file('probe-test.txt')
    try:
        run_probe_test()
    except Exception:
        traceback.print_exc(file=sys.stdout)
    print(f'(written to {_path})')
    raise SystemExit(0)


# Before anything draws. Microsoft's documentation is specific that this has
# to happen before the first window, and skipping it hides the taskbar button
# under whatever launched the process.
try:
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
except Exception:
    pass

# The name and picture Windows puts on this app's notifications. Without a
# registration under the id above, a notification is headed with the raw id
# ("ovpnpin.relay"). The current user's own classes, so nothing needs admin.
try:
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                          rf'Software\Classes\AppUserModelId\{APP_ID}') as _k:
        winreg.SetValueEx(_k, 'DisplayName', 0, winreg.REG_SZ, APP_NAME)
        if os.path.isfile(paths.ICON_PNG):
            winreg.SetValueEx(_k, 'IconUri', 0, winreg.REG_SZ, paths.ICON_PNG)
except Exception:
    pass

# WebView2 paints its own background before the page loads, and the default
# is white - a full-window flash on every launch, which no CSS can prevent
# because it happens before there is any CSS.
os.environ.setdefault('WEBVIEW2_DEFAULT_BACKGROUND_COLOR', '00111113')

# Before pywebview loads .NET: a zip unpacked by Explorer marks every file
# as downloaded, and .NET refuses Python.Runtime.dll so marked (webmark.py).
if paths.FROZEN:
    import webmark                                           # noqa: E402
    webmark.strip(paths.APP_DIR)

import dropped                                               # noqa: E402
import oneinstance                                           # noqa: E402
import engine                                                # noqa: E402
import guard                                                 # noqa: E402
import pin                                                   # noqa: E402
import tunnel                                                # noqa: E402
import sweep                                                 # noqa: E402
import tun                                                   # noqa: E402
import split                                                 # noqa: E402
import phoneexport                                           # noqa: E402
import multi                                                 # noqa: E402
import webview                                               # noqa: E402
import winproxy                                              # noqa: E402
import winwindow                                             # noqa: E402
import accounts                                              # noqa: E402
import countries                                             # noqa: E402
import uishot                                                # noqa: E402
import vdesk                                                 # noqa: E402
import surfshark                                             # noqa: E402
import quickpin                                              # noqa: E402
import upstream                                              # noqa: E402
if paths.DEMO:
    import demo                                              # noqa: E402
    demo.install()
import windscribe                                            # noqa: E402
import nordvpn                                               # noqa: E402
import nordwindow                                            # noqa: E402
import firefox                                               # noqa: E402
import firefoxwindow                                         # noqa: E402
from engine import Engine                                    # noqa: E402


# Why the proxy the exits are reached through cannot be used, by
# pin.proxy_answer's word for it.
UPSTREAM_SAYS = {
    'none': 'nothing is listening on the proxy set in Proxy & sharing',
    'auth': 'the proxy set in Proxy & sharing wants a password',
    'refused': 'the proxy set in Proxy & sharing will not open a connection',
}



# Where Settings -> Upstream relay server points for the server's installer:
# attached to every desktop release by .github/workflows/desktop-release.yml.
RELAY_INSTALLER_URL = ('https://github.com/ERelay/ovpn-pin/releases/latest/'
                       'download/install-server.sh')


def _short(e, n=140):
    said = str(e) or e.__class__.__name__
    return said if len(said) <= n else said[:n - 1] + '…'


def _relay_said(e):
    """A relay failure as a sentence."""
    said = str(e)
    if said == 'relay-no-key':
        return 'No relay key is saved.'
    if said == 'relay-no-client':
        return ('the relay client (relay-tunnel.exe) is missing from this '
                'copy of Relay. Download Relay again.')
    if isinstance(e, tunnel.ClientBlocked):
        return f'{e}: antivirus flagged it as unwanted software'
    if isinstance(e, tunnel.PinChanged):
        return said
    if isinstance(e, (TimeoutError, socket.timeout)):
        return 'the server did not answer in time'
    if isinstance(e, ConnectionRefusedError):
        return 'the server refused the connection'
    if isinstance(e, OSError):
        return tunnel.api_said(e)
    return _short(e)


class Api:
    def __init__(self):
        # Underscored on purpose. pywebview walks this object to decide what
        # to expose, recursing into any public non-callable attribute - and
        # recursing into a Window reaches .NET types and throws, which kills
        # the whole bridge and leaves a page that loads and can call nothing.
        self._sysproxy = winproxy.SystemProxy(paths.SAVED_PROXY)
        self._settings_early = load_settings()
        # Sharing needs a password now. A copy that had it switched on from
        # before there was one comes up with it off, and says so in the
        # Share on Wi-Fi panel until a password is chosen: a switch that is
        # off for a reason nobody saw reads as the app forgetting.
        share_pw = share_password(self._settings_early)
        self._share_notice = ''
        if self._settings_early.get('lanShare') and not share_pw:
            self._settings_early['lanShare'] = False
            save_settings(self._settings_early)
            self._share_notice = (
                'Share on Wi-Fi was turned off: it now needs a password, so '
                'that only devices you give it to can use this connection. '
                'Turn it on to choose one.')
        self._engine = Engine(
            self._sysproxy,
            folder=self._settings_early.get('folder') or None,
            set_system_proxy=self._settings_early.get('systemProxy', True),
            port=self._settings_early.get('port'),
            route_with=self._settings_early.get('routeWith', 'proxy'),
            split_settings=split.clean(self._settings_early.get('split'))[0],
            lan_share=bool(self._settings_early.get('lanShare')),
            lan_password=share_pw,
            kill_switch=self._settings_early.get('killSwitch', True))
        self._engine.webrtc_guard = bool(self._settings_early.get('webrtcGuard'))
        # Geo spoofing follows the connection on a thread of its own: every
        # way a connection ends (Disconnect, a failure, a switch, a drop) is
        # one it notices, not one somebody had to remember to call it from.
        self._geo = guard.Geo(self._geo_now, on_change=self._geo_changed)
        self._geo.start(bool(self._settings_early.get('geoSpoof')))
        # Chromium browsers' WebRTC preference, written whenever one is closed.
        self._webrtc_keeper = guard.Keeper(lambda: self._engine.webrtc_guard)
        self._webrtc_keeper.start()
        # A newer release, once GitHub has said there is one: the title bar's
        # Update button reads this. Asked a little after start and every six
        # hours, never in the demo copy.
        self._update = None
        self._updating = False
        self._window = None
        # Set while the kill switch is holding on purpose - the worker went
        # and the machine is left pointed at its port - so a reload of the
        # page does not "recover" what was a choice.
        self._holding = False
        self._overlay = None         # the speed window, see _overlay_feed
        self._overlay_up = False
        self._overlay_hwnd = None
        self._overlay_sending = threading.Lock()
        self._hwnd_cache = None
        self._tray = None
        self._busy = False
        # The exit watch (_watch_exit): looks in a row that found nothing else
        # answering, when it may look again, and - while a switch it started
        # is connecting - what to tell the page once it is up.
        self._exit_tries = 0
        self._exit_wait = 0.0
        self._switch_note = None
        self._settings = self._settings_early
        # With nothing chosen, Germany. "auto" (whichever answers first) is no
        # longer offered in the list, so a copy still set to it moves to the
        # default rather than keeping a choice it cannot show.
        if self._settings.get('picked') in (None, '', 'auto'):
            self._settings['picked'] = DEFAULT_PICK
            save_settings(self._settings)
        self._since = None
        self._real_ip = None
        self._stop = threading.Event()
        if not paths.DEMO:
            threading.Thread(target=self._watch_updates, daemon=True).start()
        self._sweep = sweep.Sweep()
        self._pin = pin.Pin()
        self._apply_upstream()
        self._sync_vantage()
        self._apply_sources()
        self._sync_providers()
        self._rename_city_picks()
        # Before anything can be dialled with the wrong one.
        self._reconcile_credentials()
        # Spans the two halves of a Windscribe sign-in - the name and password
        # that fetched a puzzle, waiting for the puzzle to be let go of.
        self._ws_pending = None
        # And of a NordVPN one: the PKCE pair from step 1, waiting for Nord's
        # page to hand back an exchange token. The window it is open in.
        self._nv_pending = None
        self._nv_window = None
        self._fx_window = None
        # One reachability test at a time. It is eight connections wide
        # already; two of them racing would measure each other.
        self._testing = False
        # Set once the tray exists: leaving for good is one action, wherever
        # it is asked for.
        self._quit = None
        # Multi connection: more workers, each on its own port, pointed at by
        # nothing. See app/multi.py.
        self._pool_cache = (0.0, {})
        self._multi = multi.Multi(self._engine, self._settings, save_settings,
                                  self._find_server, px=engine.px,
                                  relay=self._multi_via_relay)
        # Set while that action is under way. Quitting closes the window,
        # and without this the close would be answered with "put it in the
        # tray" and refused - an app that could not be quit at all.
        self._leaving = False

    # -- talking to the page ----------------------------------------------

    def _emit(self, name, payload=None):
        if not self._window:
            return
        if name == 'Connected' and isinstance(payload, dict):
            # Every Connected, not only the first: the status is pushed
            # again when the independent check answers, and the warning
            # must not vanish with it.
            warn = self._held_while_connected()
            if warn:
                payload = dict(payload, exitWarning=warn)
        try:
            self._window.evaluate_js(
                f'window.on{name}({json.dumps(payload or {}, ensure_ascii=False)})')
        except Exception:
            pass

    def _retray(self, state=None):
        """The icon to a new state, or with none given, only the menu - whose
        status line, Connect item and favourites are read when it is built,
        and on Windows it is built ahead of being opened, not as it opens."""
        if not self._tray:
            return
        if state:
            self._tray.set_state(state)
        else:
            self._tray.refresh()

    # -- what the page asks for -------------------------------------------

    def _provider_state(self):
        """What each provider has, and therefore whether it can be offered.

        Two halves, and both are needed. Servers without an account is a list
        of exits nothing can open - which is what removing an account used to
        leave behind, since the configs are files and stay where they are.
        An account without servers is the opposite and just as useless.

        Kept apart in the answer rather than collapsed into one flag, because
        "none pinned" and "no account" want completely different things doing
        about them, and a chooser that greys a provider out without saying
        which is a chooser nobody can act on.
        """
        counts = self._engine.counts_by_provider()
        waiting = self._unpinned_by_provider()
        roster = accounts.listing()
        out = {}
        for name in accounts.PROVIDERS:
            servers = counts.get(name, 0)
            signed = any(a['provider'] == name and a['signedIn'] for a in roster)
            out[name] = {'servers': servers, 'account': signed,
                         'waiting': waiting.get(name, 0),
                         'usable': bool(servers) and signed}
        return out

    @staticmethod
    def _unpinned_by_provider():
        """Configs fetched but not pinned yet, per provider.

        The one thing the pane could not tell apart. "Nothing to connect
        through" and "three hundred of them, one run away" both came out as
        "none pinned", so the card that had a next step and the card that had
        a problem read identically - and the next step was a folder picker in
        another screen either way.

        Counted off the filename, which is where every other part of this app
        reads a provider from, rather than by asking each provider what it
        thinks it wrote.
        """
        out = {}
        for name, folder, mark in (
                (accounts.WINDSCRIBE, windscribe.CONFIG_DIR, '.ws.'),
                (accounts.SURFSHARK, pin.source_dir(), '.prod.')):
            try:
                out[name] = sum(1 for f in os.listdir(folder)
                                if f.endswith('.ovpn') and mark in f)
            except OSError:
                out[name] = 0
        # NordVPN's arrive pinned - its list carries the addresses - so none
        # of them is ever waiting.
        out[accounts.NORDVPN] = 0
        out[accounts.FIREFOX] = 0
        return out

    def _usable_providers(self):
        return sorted(k for k, v in self._provider_state().items()
                      if v['usable'])

    def _sync_providers(self):
        """Keep the selection inside what is actually usable.

        Called after anything that changes the roster. A provider whose
        account has just been removed has to leave the selection by itself -
        left in, its exits stay in the list and the app offers to connect
        through a credential that is not there any more.
        """
        usable = self._usable_providers()
        chosen = [p for p in (self._settings.get('providers') or usable)
                  if p in usable]
        if not chosen:
            chosen = usable
        # Nothing usable is not the same as "offer nothing". With no accounts
        # at all, an empty filter empties the country list too - and a person
        # looking at 533 pinned servers and a blank picker has been told
        # nothing. Connecting is already refused, with a message that says
        # why, so the list is left showing what is there.
        self._engine.providers = set(chosen) if chosen else None
        if self._settings.get('providers') != chosen:
            self._settings['providers'] = chosen
            save_settings(self._settings)
        return chosen

    def _reconcile_credentials(self):
        """Make the file the proxy reads match the account said to be in use.

        Nothing downstream knows about accounts - the engine opens
        .ovpn-auth, the sweep scripts read .env - so activating an account
        means writing those files, and _write_active is the only thing that
        does it. It runs when an account is added or switched to, and never
        again. That is one write against a file three other things also
        touch, and they drift:

          the build copies a fresh .ovpn-auth out of the repo and carries
          accounts.json across separately, so a rebuild can pair a new
          roster with an old credential;

          .env is edited by hand and by the shell half, and it wins - the
          next sweep rewrites .ovpn-auth from it.

        Measured, on this machine: the roster's Surfshark account was
        accepted by 11 of 11 exits and the one in .ovpn-auth by 0 of 11, 407
        every time. The window showed the working account as active and
        dialled with the other, so every exit read as "no proxy for this
        account" - a sentence about the fleet, printed because of a file.

        Checked rather than rewritten. Writing the credential out at every
        start would touch .env on machines where nothing is wrong, and the
        comparison costs one line of one file.
        """
        fixed = []
        try:
            active = accounts.load().get('active') or {}
        except Exception:
            return fixed

        for provider, path in ((accounts.SURFSHARK, paths.AUTH_FILE),
                               (accounts.WINDSCRIBE, windscribe.AUTH_FILE),
                               (accounts.NORDVPN, nordvpn.AUTH_FILE)):
            account = accounts.find(active.get(provider) or '')
            if not account:
                continue
            got = accounts.secrets(account['id']) or {}
            # Both files are two lines, username first - windscribe writes
            # its proxy credential in .ovpn-auth's shape precisely so that
            # one reader does for both.
            want = (got.get('username') if provider == accounts.SURFSHARK
                    else (got.get('proxy') or ('', ''))[0])
            if not want:
                continue
            try:
                with open(path, encoding='utf-8') as f:
                    on_disk = f.readline().strip()
            except OSError:
                on_disk = ''
            if on_disk == want:
                continue
            # _write_active rather than a write here: for Surfshark it goes
            # through the engine's own writer, which is what keeps .env in
            # step - and .env is the copy that would otherwise undo this on
            # the next sweep.
            if not self._write_active(account):
                fixed.append(provider)
        return fixed

    def _forget_provider(self, provider):
        """Take away what the app was using to sign in as that provider.

        Removing the last account of a provider has to remove its credential
        too. Leaving it is what "I removed Surfshark and it is still there"
        was: the roster said no account, the file on disk said otherwise, and
        the file is what actually connects.
        """
        if provider == accounts.WINDSCRIBE:
            return windscribe.forget()
        if provider == accounts.NORDVPN:
            return nordvpn.forget()
        if provider == accounts.FIREFOX:
            return firefox.forget()
        gone = []
        try:
            os.remove(paths.AUTH_FILE)
            gone.append(paths.AUTH_FILE)
        except OSError:
            pass
        return gone

    def _describe(self):
        return {'countries': self._engine.catalogue(),
                'serverCount': len(self._engine.servers()),
                'folder': self._engine.folder,
                'folders': self._engine.sources(),
                'sources': self.sources(),
                'providers': sorted(self._engine.providers)
                if self._engine.providers is not None else None,
                'providerState': self._provider_state(),
                'systemProxy': self._engine.set_system_proxy,
                'routeWith': self._engine.route_with,
                # Share on Wi-Fi: whether other devices on the network may
                # use this proxy. Details are lanShareState().
                'lanShare': self._engine.lan_share,
                # Never the password itself: that is lanSharePassword(),
                # asked for only when someone presses Show or Copy.
                'lanSharePasswordSet': bool(self._engine.lan_password),
                'lanShareNotice': self._share_notice,
                # Whether there is an adapter to offer at all, and whether
                # bringing it up will put a UAC prompt in front of somebody.
                'tunReady': tun.available(),
                'elevated': tun.is_admin(),
                'split': split.clean(self._settings.get('split'))[0],
                'splitLists': split.iran_counts(),
                'port': self._engine.port,
                'defaultPort': engine.DEFAULT_PORT,
                'picked': self._settings.get('picked') or DEFAULT_PICK,
                'favourites': self._settings.get('favourites') or [],
                'sortBy': self._sort_by(),
                'reachPerProvider': engine.clean_per_provider(
                    self._settings.get('reachPerProvider',
                                       engine.REACH_PER_PROVIDER)),
                'quickAt': int(self._settings.get(self._quick_key()) or 0),
                'nordPerCity': nordvpn.clean_per_city(
                    self._settings.get('nordPerCity', nordvpn.PER_CITY)),
                'ssPerHost': quickpin.clean_per_host(
                    self._settings.get('ssPerHost', quickpin.PER_HOST)),
                'connected': bool(self._engine.running()),
                'keepOnClose': bool(self._settings.get('keepOnClose')),
                'window': self._window_options(),
                'orbColors': self._settings.get('orbColors', 'signal'),
                'orbMotion': self._orb_motion(),
                'onClose': self._settings.get('onClose', ''),
                'theme': self._settings.get('theme', 'midnight'),
                'introSeen': bool(self._settings.get('introSeen')),
                'hasCredentials': self._has_credentials(),
                'username': self._engine.username(),
                'version': app_version(),
                'about': (f'{APP_NAME} {app_version()}  -  port {self._engine.port}'
                          f'\n{paths.APP_DIR}'),
                'places': {'app': paths.APP_DIR, 'data': paths.DATA_DIR,
                           'log': os.path.join(paths.STATE_DIR, 'proxy.log')},
                'failover': self._failover(),
                # Block internet if the connection drops, and "internet only
                # through Relay" - with what the lock cannot hold, if any.
                'killSwitch': self._engine.kill_switch,
                'lock': self._lock_state(),
                'privacy': self._privacy(),
                'update': self._update_view(),
                'demo': paths.DEMO}

    def info(self):
        """Everything the settings sheet needs, re-read rather than cached -
        the folder can change while the window is open."""
        return self._describe()

    def boot(self):
        recovered = False
        # A stash with no proxy of ours running is the wreckage of a copy
        # that was killed - unless another copy is up and using it right now,
        # in which case it is not wreckage, it is theirs.
        # Or unless this copy is holding the line on purpose (the kill
        # switch, after the worker went) and the page has merely been loaded
        # again: that is a choice made with Disconnect, not by a reload. A
        # fresh launch never has _holding set, so a crash is still undone.
        if (self._sysproxy.stashed() and not self._engine.running()
                and not self._holding
                and not px_live_elsewhere(self._engine.port,
                                          self._multi_ports())):
            recovered = self._sysproxy.restore()
        # The adapter's version of the same wreckage: its worker gone and the
        # script that should have noticed gone with it. Told apart from the
        # proxy setting, because the page says which of the two it put back.
        recovered_tun = False
        if not self._holding:
            try:
                recovered_tun = self._engine.tun.tidy()
            except Exception:
                pass
            # And the firewall's hold, when sing-box went too (tun.KILL_PS).
            # Not on this thread: lifting it may be a UAC prompt, and the
            # page is waiting on this answer to draw anything at all. Never
            # the lock's hold: with "internet only through Relay" on, opening
            # Relay lifts nothing - connecting does, or turning the lock off.
            try:
                if (not self._engine.running()
                        and self._engine.tun.held_by_kill_switch()):
                    threading.Thread(
                        target=self._release_firewall_after_crash,
                        daemon=True).start()
            except Exception:
                pass
        status = dict(self._engine.status())
        if status.get('state') == 'on' and self._since:
            # So a window opened onto a connection already up counts from
            # when it came up, not from when the window did.
            status['since'] = self._since
        self._retray('on' if status.get('state') == 'on' else 'off')
        out = self._describe()
        try:
            if self._holding or (not self._engine.running()
                                 and self._engine.blocked()):
                status['blocked'] = True
        except Exception:
            pass
        out.update({'status': status, 'recovered': recovered,
                    'recoveredTun': recovered_tun,
                    'hasCredentials': self._has_credentials()})
        return out

    def whoami(self):
        """Ask once, now."""
        threading.Thread(target=self._look_up_self, daemon=True).start()
        return {'ok': True}

    def _look_up_self(self):
        """The address you have when nothing of ours is in the way.

        Only meaningful while disconnected: routed, this comes back with the
        exit's address and would claim it as yours.
        """
        if self._engine.running():
            return
        try:
            info = self._engine.current_ip()
        except Exception:
            info = {}
        if info.get('ip') != self._real_ip or self._real_ip is None:
            self._real_ip = info.get('ip')
            self._emit('RealIp', info)
            self._retray()

    def _watch_self(self):
        """Keep that address honest while it is not ours to change.

        It used to be fetched once at startup, so unplugging another VPN left
        the window showing an address that had stopped being true - and on
        this machine that is the normal case, the whole point being to watch
        one address become another.

        Only while disconnected, and only every fifteen seconds: connected
        there is nothing to learn, and a tighter loop would be a request to
        somebody else's server every few seconds forever.
        """
        while not self._stop.wait(15):
            if self._engine.running():
                continue
            try:
                self._look_up_self()
            except Exception:
                pass

    def traffic(self):
        """What the meter says right now, for a page that has just loaded.

        The push below is what keeps it moving; this exists so that a window
        reopened onto a connection that was already up does not have to sit
        with an empty meter until the next tick.
        """
        try:
            return self._engine.traffic() or {'live': False}
        except Exception:
            return {'live': False}

    def hosts(self):
        """The log sheet's list, pulled while it is open.

        Pulled rather than pushed, unlike the meter. The meter is four numbers
        and is on screen whenever a route is up; this is a hundred rows and is
        on screen only while somebody is looking at it, and pushing it every
        second into a window with the sheet closed would be several kilobytes
        of JSON a second spent on nothing.
        """
        try:
            return self._engine.hosts() or {'live': False, 'rows': []}
        except Exception:
            return {'live': False, 'rows': []}

    def _watch_traffic(self):
        """Once a second while something is up, and once more when it stops.

        A second is what the worker writes at, so asking more often would
        only re-read the same file. It is also slow enough that the page has
        to do the smoothing - which it should, because a counter that steps
        once a second looks like it is measuring in steps, and bytes do not
        arrive that way.

        Nothing is sent while disconnected. The page is told once, so it can
        put the meter away, and then left alone - an idle window should not
        be evaluating a script every second for the rest of the afternoon.
        """
        quiet = True
        while not self._stop.wait(1.0):
            try:
                reading = self._engine.traffic()
            except Exception:
                reading = None
            if reading:
                quiet = False
                self._emit('Traffic', reading)
                self._overlay_feed(reading)
            elif not quiet:
                quiet = True
                self._emit('Traffic', {'live': False})
                self._overlay_feed(None)

    def _overlay_feed(self, reading):
        """The speed window: shown while something is up and Speed on
        screen is on, given the same reading as the home, and hidden
        otherwise. Shown and hidden through the platform, not pywebview, so
        it never takes the focus from what is being typed in."""
        win = self._overlay
        if not win:
            return
        want = bool(reading and reading.get('live')
                    and self._window_option('speedOverlay'))
        try:
            hwnd = self._overlay_hwnd
            if not winwindow.alive(hwnd):
                hwnd = self._overlay_hwnd = winwindow.find(OVERLAY_TITLE)
            if want and not self._overlay_up:
                # Not found until the window is built, which can be after
                # the first reading: tried again on the next one.
                if not (winwindow.overlay(
                        hwnd, *OVERLAY_SIZE,
                        alpha=round(self._overlay_opacity() * 2.55))
                        and winwindow.show_quietly(hwnd, True)):
                    return
                self._overlay_up = True
            elif not want and self._overlay_up:
                winwindow.show_quietly(hwnd, False)
                self._overlay_up = False
            if want and not self._overlay_sending.locked():
                # On a thread of its own, and skipped while the last one is
                # still on its way: the home's meter is fed from this thread
                # and must never wait on the speed window's page.
                script = ('window.onTraffic && window.onTraffic('
                          + json.dumps(reading, ensure_ascii=False) + ')')

                def send():
                    with self._overlay_sending:
                        try:
                            win.evaluate_js(script)
                        except Exception:
                            pass
                threading.Thread(target=send, daemon=True).start()
        except Exception:
            pass

    def _overlay_opacity(self):
        least, default, most = OVERLAY_OPACITY
        try:
            pct = int(self._settings.get('overlayOpacity', default))
        except (TypeError, ValueError):
            pct = default
        return max(least, min(most, pct))

    def setOverlayOpacity(self, pct=None):
        """How solid the speed window is; applied at once if it shows."""
        least, _, most = OVERLAY_OPACITY
        try:
            pct = max(least, min(most, int(pct)))
        except (TypeError, ValueError):
            return {'ok': False, 'error': 'not a percentage'}
        self._settings['overlayOpacity'] = pct
        save_settings(self._settings)
        if self._overlay_up:
            try:
                winwindow.set_alpha(self._overlay_hwnd, round(pct * 2.55))
            except Exception:
                pass
        return {'ok': True, 'window': self._window_options()}

    # -- when the connection goes by itself ---------------------------------

    def _watch_drop(self):
        """Notice the worker going away without being asked.

        It is a separate process on purpose (Engine._spawn), so it can die
        without this window hearing a thing - a crash, an antivirus, a
        taskkill. What happens next is the kill switch's to decide:

          on   the machine stays pointed at the port nobody answers, so
               nothing goes out on the bare line. The page is told it is
               blocked, and offered Reconnect or Disconnect.
          off  the machine is put back, as Disconnect would, and the page is
               told the connection dropped.

        Every two seconds, and only while a connection is meant to be up -
        a connect in flight, a port move or a disconnect is not a drop.
        """
        while not self._stop.wait(2.0):
            if self._busy or not self._engine.expected_up:
                continue
            try:
                if self._engine.running():
                    if self._adapter_lost():
                        self._lose_adapter()
                    continue
            except Exception:
                continue
            # Asked again under the engine's lock: a move or a switch holds
            # it, and what looked like a drop may be one of those halfway.
            if not self._engine.lock.acquire(timeout=0.5):
                continue
            try:
                if not self._engine.expected_up or self._engine.running():
                    continue
                self._engine.expected_up = False
                held = self._engine.kill_holding()
            finally:
                self._engine.lock.release()
            self._since = None
            self._retray('off')
            if held:
                self._holding = True
                self._emit('Blocked', {'reason': 'dropped',
                                       'status': self._engine.status()})
            else:
                try:
                    self._engine.disconnect(quiet=True)
                except Exception:
                    pass
                self._emit('Dropped', {'status': self._engine.status()})

    def _adapter_lost(self):
        """The worker is up, but the adapter carrying the machine to it ended
        by itself - sing-box crashed, or an antivirus took it. The worker
        alone carries nothing then: every program is either on the bare line
        or, with the kill switch on, held by the firewall (tun.KILL_PS)."""
        eng = self._engine
        return bool(eng.set_system_proxy and eng.route_with == 'tun'
                    and eng.tun.ended_by_itself())

    def _lose_adapter(self):
        """What a drop is, for the adapter: the same two answers as the
        worker going, decided by whether the firewall is holding."""
        if not self._engine.lock.acquire(timeout=0.5):
            return
        try:
            if (not self._engine.expected_up or self._busy
                    or not self._adapter_lost()):
                return
            self._engine.expected_up = False
            # The kill switch's own hold, which the script raised as sing-box
            # went - or, with the lock on, the lock's, which stands in for it
            # when the kill switch is on. Off, the drop is put back as it
            # always was, and the lock holds on its own.
            t = self._engine.tun
            held = (t.held_by_kill_switch()
                    or (self._engine.kill_switch and t.locked()))
            try:
                self._engine.disconnect(quiet=True, hold=held)
            except Exception:
                pass
        finally:
            self._engine.lock.release()
        self._since = None
        self._retray('off')
        if held:
            self._holding = True
            self._emit('Blocked', {'reason': 'adapter',
                                   'status': self._engine.status()})
        else:
            self._emit('Dropped', {'status': self._engine.status()})

    # -- when the exit goes quiet ------------------------------------------

    def _watch_exit(self):
        """Notice an exit that stopped answering while everything on this
        side stayed up, and move to another one that answers.

        _watch_drop sees the worker go and the adapter go. Neither happens
        here: on 2026-12-15 both stayed up for nine minutes while every
        connection timed out at the exit, the window said Connected, and the
        only way out was noticing and reconnecting by hand.

        Every three seconds while a connection is meant to be up. Never for
        a connection through the upstream relay (gost and the relay server
        choose that exit, not this), nor one this run did not open itself -
        without its config's name there is nothing to race it against.
        Off with the setting exitWatch: false."""
        while not self._stop.wait(3.0):
            try:
                self._check_exit()
            except Exception as e:
                _log_line('exit-watch.log', f'look failed: {e!r}')

    def _check_exit(self):
        """One look; what _watch_exit does every three seconds. Says what it
        did, for the test: 'idle', 'fine', 'answered', 'switched', 'stayed'."""
        if paths.DEMO or not self._settings.get('exitWatch', True):
            return 'idle'
        eng = self._engine
        if self._busy or not eng.expected_up:
            return 'idle'
        info = eng.exit_info or {}
        if info.get('tunnel') or not info.get('file'):
            return 'idle'
        if time.monotonic() < self._exit_wait:
            return 'idle'
        if not exit_stalled(eng.exit_health()):
            return 'fine'
        # The worker's word is a count of failures; this is the question
        # itself, through the same worker, to a site that always answers.
        # And the worker's word again afterwards: the check failing with the
        # exit having answered it (a reset partway, a slow handshake) is not
        # an exit that is gone.
        try:
            eng.verify(timeout=10)
            answered = True
        except Exception:
            answered = False
        if not answered:
            time.sleep(1.5)       # the worker writes its reading once a second
            answered = not exit_stalled(eng.exit_health())
        if answered:
            self._exit_tries = 0
            return 'answered'
        if eng.exit_info is not info or not eng.expected_up or self._busy:
            return 'idle'          # something else moved it meanwhile
        if self._switch_exit(info):
            self._exit_tries = 0
            self._exit_wait = time.monotonic() + EXIT_BACKOFF[0]
            return 'switched'
        wait = EXIT_BACKOFF[min(self._exit_tries, len(EXIT_BACKOFF) - 1)]
        self._exit_tries += 1
        self._exit_wait = time.monotonic() + wait
        if eng.exit_info is info and eng.expected_up:
            # The page was told it is finding another; it is not, so it goes
            # back to the connection it has, with why. (Not after a
            # Disconnect pressed during the race: that page is already right.)
            self._emit('Connected', eng.status())
            self._emit('ExitStalled', {'host': info.get('host') or '',
                                       'minutes': max(1, round(wait / 60))})
        return 'stayed'

    def _switch_exit(self, info):
        """Race the country for an exit other than this one, with this one
        still up; connect to the first that answers. False when none did,
        and then nothing has been touched."""
        if self._busy:
            return False
        dead = info.get('file')
        where = info.get('host') or info.get('ip') or dead
        _log_line('exit-watch.log', f'{where} stopped answering; looking '
                  f'for another in {info.get("country")}')
        self._busy = True
        try:
            self._emit('Progress', {'phase': 'stalled'})
            found = self._engine.replacement(
                {dead}, lambda p: self._emit('Progress', p))
        finally:
            self._busy = False
        if not found:
            _log_line('exit-watch.log', 'none answered; staying')
            return False
        if self._engine.exit_info is not info or not self._engine.expected_up:
            return False
        _log_line('exit-watch.log', f'switching to {found}')
        self._switch_note = {'from': info.get('host') or ''}
        got = self.connect('file:' + found)
        if not got.get('ok'):
            self._switch_note = None
            return False
        return True

    def _release_firewall_after_crash(self):
        """Relay opened again onto a firewall hold it did not make in this
        run: the last window went while holding, and opening again is what
        the hold waits for. One UAC prompt; refused, it stays held and the
        page keeps saying so."""
        try:
            if self._engine.tun.release_firewall():
                self._emit('Dropped', {'status': self._engine.status()})
        except Exception:
            pass

    def setKillSwitch(self, on):
        """Whether a dropped connection blocks the internet until you
        reconnect or disconnect (on, the default), or lets traffic fall back
        to the bare line (off). Turned off while it is holding, the hold is
        let go of at once - that is what turning it off means."""
        on = bool(on)
        self._engine.kill_switch = on
        try:
            if self._engine.tun.engaged_for(self._engine.port):
                self._engine.tun.set_hold(on)
        except Exception:
            pass
        released, held = False, ''
        # The lock's hold is not this switch's to let go of, and with only
        # that in place there is nothing here to put back.
        if not on and not self._engine.running() and (
                self._engine.engaged()
                or self._engine.tun.held_by_kill_switch()):
            try:
                self._engine.disconnect(quiet=True)
                released = True
            except Exception:
                pass
            self._holding = False
            held = self._still_held()
            if held:
                released = False
        self._settings['killSwitch'] = on
        save_settings(self._settings)
        return {'ok': True, 'killSwitch': on, 'released': released,
                'held': held, 'locked': self._engine.tun.locked()}

    # -- WebRTC and geo (guard.py) -----------------------------------------

    def _privacy(self):
        try:
            policy = guard.chromium_state()
        except Exception:
            policy = {}
        return {'webrtc': self._engine.webrtc_guard, 'policy': policy,
                'geo': self._geo.enabled, 'place': self._geo.describe()}

    def _geo_now(self):
        """(port, the address sites see, its country) while connected."""
        info = self._engine.exit_info
        if not info or not self._engine.running():
            return None
        seen = info.get('seen_as') or {}
        if not seen.get('ip'):
            return None
        return self._engine.port, seen['ip'], seen.get('country') or ''

    def _geo_changed(self, place):
        self._emit('Privacy', self._privacy())

    def setWebrtcGuard(self, on):
        on = bool(on)
        self._engine.webrtc_guard = on
        _, said, waiting = guard.set_webrtc(on)
        self._webrtc_keeper.nudge()
        self._settings['webrtcGuard'] = on
        save_settings(self._settings)
        # The proxy reads its rules again on the next connection; the
        # adapter's DNS is in sing-box's config, so it needs a reconnect.
        self._engine.hand_split()
        tunnel = (self._engine.running() and self._engine.set_system_proxy
                  and self._engine.route_with == 'tun')
        return {'ok': True, 'said': said, 'privacy': self._privacy(),
                'reconnect': bool(tunnel), 'restart': waiting}

    def setGeoSpoof(self, on):
        self._settings['geoSpoof'] = bool(on)
        save_settings(self._settings)
        self._geo.set_enabled(on)
        return {'ok': True, 'privacy': self._privacy()}

    def _lock_state(self):
        """tun.lock_state(), or an empty answer where it cannot be asked -
        the page hides the row then rather than show a switch that would do
        nothing."""
        try:
            return tun.lock_state()
        except Exception:
            return {'on': False, 'problems': [], 'leaks': '', 'leakCount': 0,
                    'deep': False}

    def _held_while_connected(self):
        """A connection that came up over the kill switch's hold and could
        not lift it: what uses the Windows proxy works and nothing else does.
        Said with the connection rather than left to be found out."""
        try:
            t = self._engine.tun
            if not t.held_by_kill_switch():
                return ''
            said = t.release_said
            why = (said[:1].upper() + said[1:] + '.' if said else
                   'The block the kill switch left was not lifted.')
            return (why + ' Programs that do not use the Windows proxy stay '
                    'blocked until it is: Disconnect asks again.')
        except Exception:
            return ''

    def _still_held(self):
        """Why the kill switch's hold is still there after being told to
        go - or ''. Read off the machine: a prompt that was refused and a
        script that never finished say nothing, and the machine is held all
        the same."""
        try:
            t = self._engine.tun
            if not t.held_by_kill_switch():
                return ''
            said = t.release_said
            if said:
                return said[:1].upper() + said[1:] + '.'
        except Exception:
            return ''
        return ('The block was not lifted: Windows was not given '
                'administrator approval, or did not finish.')

    def resetNetwork(self):
        """Settings → Reset network: Relay's hold on the firewall taken off
        by hand, for when it and something else (an antivirus's firewall)
        have left the machine with no internet. Disconnects first if a
        connection is up. One UAC prompt; refused, nothing changed."""
        if self._busy:
            return {'ok': False, 'error': 'Not while it is connecting. Try once it settles.'}
        if os.name != 'nt':
            return {'ok': False, 'error': 'This is for Windows.'}
        if self._engine.running():
            try:
                self.disconnect()
            except Exception:
                pass
        try:
            ok, said = self._engine.tun.reset_network()
        except Exception as e:
            ok, said = False, str(e)[:200]
        if said == 'cancelled':
            return {'ok': False, 'cancelled': True,
                    'error': 'Windows asked for administrator rights and they '
                             'were not given, so nothing changed.'}
        self._holding = False
        self._retray('off')
        if ok:
            threading.Thread(target=self._look_up_self, daemon=True).start()
        return {'ok': ok, 'said': said, 'error': '' if ok else said,
                'lock': self._lock_state(), 'status': self.status()}

    def setLockdown(self, on):
        """"Internet only through Relay": Windows Firewall (and filters
        below it) hold everything on this machine whenever Relay is not
        connected - from Windows starting, after Disconnect, after quitting
        - and only a connection, or turning this off, lets anything out.
        One UAC prompt either way; refused, nothing changed."""
        on = bool(on)
        if self._busy:
            return {'ok': False, 'lock': self._lock_state(),
                    'status': self.status(),
                    'error': 'Not while it is connecting. Try once it settles.'}
        try:
            ok, said = self._engine.tun.set_lock(on)
        except Exception as e:
            ok, said = False, str(e)[:200]
        try:
            if not self._engine.kill_holding():
                self._holding = False
        except Exception:
            pass
        self._retray()
        if ok and not on:
            threading.Thread(target=self._look_up_self, daemon=True).start()
        return {'ok': ok, 'lock': self._lock_state(), 'status': self.status(),
                'error': '' if ok else said, 'said': said if ok else ''}

    # -- a newer copy ---------------------------------------------------------

    def checkUpdate(self):
        """Whether GitHub has a newer Windows release than this copy - the
        About screen's button (updates.py)."""
        import updates
        r = updates.check(app_version())
        if r.get('ok'):
            self._update = r
            self._emit('Update', self._update_view())
            # So About can offer the real update, not the page to download a
            # zip from: whether this copy can replace itself.
            r['canInstall'] = bool(paths.FROZEN and r.get('zip'))
        return r

    def _update_view(self):
        u = self._update or {}
        return {'newer': bool(u.get('newer')), 'latest': u.get('latest', ''),
                'tag': u.get('tag', ''), 'canInstall': bool(paths.FROZEN and u.get('zip')),
                'busy': self._updating}

    def _watch_updates(self):
        import updates
        if self._stop.wait(20):
            return
        while True:
            r = updates.check(app_version())
            if r.get('ok'):
                self._update = r
                if r.get('newer'):
                    self._emit('Update', self._update_view())
            if self._stop.wait(6 * 3600):
                return

    def installUpdate(self):
        """The title bar's Update button. A copy run from source has nothing
        to replace, so it is shown the release page instead."""
        import updates
        u = self._update or {}
        if not u.get('newer'):
            return {'ok': False, 'error': 'There is no newer version to update to.'}
        if not (paths.FROZEN and u.get('zip')):
            return self.openReleases(u.get('url'))
        if self._updating:
            return {'ok': True}
        self._updating = True

        def work():
            work_dir = os.path.join(paths.DATA_DIR, 'update')
            try:
                def progress(done, total):
                    self._emit('UpdateProgress', {'done': done, 'total': total})
                new = updates.stage(u, work_dir, progress)
                self._emit('UpdateProgress', {'phase': 'restarting'})
                ok, said = updates.launch_swap(new, paths.APP_DIR, os.getpid(),
                                               work_dir, u.get('latest', ''))
                if not ok:
                    raise RuntimeError(said)
            except Exception as e:
                self._updating = False
                self._emit('UpdateProgress', {'error': str(e)[:200]})
                return
            # The swap waits for this process to end; quitting is the same
            # as the tray's Quit, so the connection is put away as usual.
            if self._quit:
                self._quit()

        threading.Thread(target=work, daemon=True).start()
        return {'ok': True}

    def updateResult(self):
        """How the update this copy was started by went, once: the swap
        leaves a note (updates.read_result) and this takes it. None when this
        start was not an update. A failure is said in the title bar, since
        the copy that opened is the old one and nothing else would tell."""
        import updates
        got = updates.read_result(os.path.join(paths.DATA_DIR, 'update'),
                                  app_version())
        return {'ok': True, 'result': got}

    def openReleases(self, url=None):
        """The release page, in the default browser. Only ever this
        project's page: the address comes back from the page, and a page is
        not trusted to name what this machine opens."""
        import updates
        url = str(url or '')
        if not updates.is_ours(url):
            url = updates.PAGE
        try:
            os.startfile(url)
        except (OSError, AttributeError) as e:
            return {'ok': False, 'error': f'Could not open the browser: {e}'}
        return {'ok': True}

    def setSystemProxy(self, on):
        """Whether connecting should move the whole machine or just serve.

        Changing it while connected takes effect immediately, in the
        direction asked for - the alternative is a switch that lies until the
        next connect.
        """
        on = bool(on)
        was = self._engine.set_system_proxy
        self._engine.set_system_proxy = on
        if self._engine.running():
            try:
                if on:
                    self._engine.reroute()
                else:
                    self._engine.release()
            except Exception as e:
                # Only the adapter can say no - a dismissed UAC prompt - and
                # then the switch goes back to where it was rather than
                # claiming a routing the machine does not have.
                self._engine.set_system_proxy = was
                return {'ok': False, 'systemProxy': was,
                        'error': tun.explain(e) or str(e)[:200]}
        self._settings['systemProxy'] = on
        save_settings(self._settings)
        return {'ok': True, 'systemProxy': on}

    def setRouteWith(self, way):
        """The proxy setting or the adapter, for when Windows is routed.

        Applied at once to a connection that is up, like the switch above,
        and undone if the adapter will not come up - with the old way put
        back, so a refused prompt costs nothing but the prompt.
        """
        way = way if way in tun.KINDS else 'proxy'
        if way == 'tun' and not tun.available():
            return {'ok': False, 'routeWith': self._engine.route_with,
                    'error': tun.explain('tun-missing')}
        was = self._engine.route_with
        self._engine.route_with = way
        if (way != was and self._engine.set_system_proxy
                and self._engine.running()):
            try:
                self._engine.reroute()
            except Exception as e:
                self._engine.route_with = was
                try:
                    self._engine.reroute()
                except Exception:
                    pass
                return {'ok': False, 'routeWith': was,
                        'error': tun.explain(e) or str(e)[:200]}
        self._settings['routeWith'] = way
        save_settings(self._settings)
        return {'ok': True, 'routeWith': way}

    def setPort(self, port):
        """Where the proxy listens. 8877 unless something else has it.

        Kept between runs, because the machine that made you move off 8877
        will still have whatever moved you on the next launch.

        Not while a connect is in flight: the engine holds its lock for the
        length of the race, so this would sit on the bridge with the window
        unable to answer anything, and the port it landed on would be a
        surprise to the connection that had just finished.
        """
        if self._busy:
            return {'ok': False, 'port': self._engine.port,
                    'error': 'Not while it is connecting. Try once it settles.'}
        try:
            if int(port) in {s['port'] for s in self._multi.slots()}:
                return {'ok': False, 'port': self._engine.port,
                        'error': f'{int(port)} is used by Multi connection.'}
        except (TypeError, ValueError):
            pass
        try:
            result = self._engine.set_port(port)
        except RuntimeError as e:
            return {'ok': False, 'port': self._engine.port, 'error': str(e)}
        except Exception as e:
            # A move that fell over mid-flight leaves nothing running, and the
            # page has to hear that rather than a port change that "worked".
            self._retray('off')
            self._emit('Failed', {'kind': 'moved-and-died', 'detail': str(e)})
            return {'ok': False, 'port': self._engine.port,
                    'error': f'Moved to {self._engine.port}, but the '
                             f'connection did not come back up: {e}'}
        self._settings['port'] = self._engine.port
        save_settings(self._settings)
        if result.get('moved'):
            # The window is showing an exit whose worker has just been
            # replaced. Same exit, same address, new pid - and the readout is
            # rebuilt from the answer rather than left to drift.
            self._emit('Connected', self._engine.status())
        return {'ok': True, **result}

    # -- Share on Wi-Fi ------------------------------------------------------

    def _lan_rule_for(self, port):
        """Make sure the firewall lets the local subnet reach `port`.
        (ok, firewall, error). Asks nothing when the rule is already there,
        and nothing when the network is Public - the rule is scoped to
        Private networks, so adding it there would cost a UAC prompt and do
        nothing; the caller reports the network instead."""
        info = engine.probe_network(port, fresh=True)
        state = engine.firewall_verdict(info)
        if state in ('ok', 'public-network'):
            return True, state, None
        ok, why = engine.change_firewall('add', port)
        if not ok:
            return False, state, why
        info = engine.probe_network(port, fresh=True)
        return True, engine.firewall_verdict(info) if info else 'ok', None

    def setLanShare(self, on, password=None):
        """Offer the connection to other devices on the same Wi-Fi.

        A phone sets its Wi-Fi HTTP proxy to this PC's address and this
        port, and its traffic leaves by whatever this app is connected
        through. Nothing about the account goes anywhere: the phone talks to
        a proxy, and the proxy is the one holding the credentials.

        Turning it on opens a firewall rule first (one UAC prompt, skipped if
        the rule is already there), then moves a live connection onto a
        worker that listens beyond the loopback - the same exit, as with a
        port change. If the prompt is refused nothing has changed and the
        answer says so. Turning it off moves the worker back first and then
        removes the rule; a refused prompt there leaves the rule behind
        (harmless with nothing listening, and `firewallLeft` says so) rather
        than leaving sharing on.

        `applied` is 'now' when a running connection was restarted onto the
        new setting and 'next' when nothing was up and the next connect will
        listen the way it was asked.

        Sharing needs a password: with none kept and none given, nothing
        changes and the answer has `needPassword`, which is the page's cue
        to ask for one. A password sent with the switch replaces the kept
        one, and a worker already sharing is restarted to take it.
        """
        on = bool(on)
        was = self._engine.lan_share
        if self._busy:
            return {'ok': False, 'lanShare': was,
                    'error': 'Not while it is connecting. Try once it settles.'}
        port = self._engine.port
        out = {}
        changed = False
        if on:
            given = password if isinstance(password, str) else None
            pw = given if given is not None else self._engine.lan_password
            if not engine.lan_password_ok(pw):
                return {'ok': False, 'lanShare': was, 'needPassword': True,
                        'error': (f'Choose a password of '
                                  f'{engine.LAN_PASSWORD_MIN} to '
                                  f'{engine.LAN_PASSWORD_MAX} characters - '
                                  'English letters, digits, spaces and '
                                  'punctuation. Devices give it to use this '
                                  'PC as their proxy.')}
            changed = pw != self._engine.lan_password
        if on:
            ok, state, why = self._lan_rule_for(port)
            if not ok:
                return {'ok': False, 'lanShare': was, 'firewall': state,
                        'error': why}
            out['firewall'] = state
            if state == 'public-network':
                out['warning'] = ('This network is set to Public in Windows, '
                                  'which blocks other devices from reaching '
                                  'this PC. Set the Wi-Fi to Private in '
                                  'Windows settings, then try the phone '
                                  'again.')
        if on and changed:
            # Kept before the move, so a move that fails still leaves the
            # password chosen rather than asking for it again.
            self._engine.lan_password = pw
            self._settings['lanSharePassword'] = seal_secret(pw)
            self._share_notice = ''
            save_settings(self._settings)
        try:
            # A new password for a worker already sharing means a new
            # worker: the old one holds the old password in its environment.
            result = self._engine.set_lan_share(on, force=on and changed)
        except Exception as e:
            # A move that fell over mid-flight leaves nothing running, and
            # the page has to hear that rather than a switch that "worked".
            self._retray('off')
            self._emit('Failed', {'kind': 'moved-and-died', 'detail': str(e)})
            return {'ok': False, 'lanShare': self._engine.lan_share,
                    'error': f'The connection did not come back up: {e}'}
        self._settings['lanShare'] = on
        save_settings(self._settings)
        if result.get('moved'):
            self._emit('Connected', self._engine.status())
        if not on and was:
            info = engine.probe_network(port, fresh=True)
            if info is None or info.get('found'):
                ok, why = engine.change_firewall('remove', port)
                if not ok:
                    out['firewallLeft'] = True
                    out['warning'] = ('Sharing is off, but the firewall rule '
                                      f'"{engine.firewall_rule_name(port)}" '
                                      f'could not be removed: {why}')
        return {'ok': True, 'lanShare': on, 'applied': result['applied'],
                **out}

    def lanSharePassword(self):
        """The share password, for the moment someone asks to see it - to
        type it into a phone. Never part of info() or lanShareState(), which
        are painted on every visit to the screen."""
        pw = self._engine.lan_password
        ok = engine.lan_password_ok(pw)
        return {'ok': ok, 'password': pw if ok else ''}

    def fixLanShareFirewall(self):
        """Add the firewall rule again while sharing is on - after a port
        change, say, which leaves the rule on the old port. One UAC prompt.
        Returns {ok, firewall, error?}."""
        if not self._engine.lan_share:
            return {'ok': False, 'firewall': 'unknown',
                    'error': 'Share on Wi-Fi is off.'}
        ok, state, why = self._lan_rule_for(self._engine.port)
        out = {'ok': ok, 'firewall': state}
        if why:
            out['error'] = why
        return out

    def lanShareState(self):
        """What the sharing panel shows: the address to type into the phone,
        whether Windows will let it in, and who has been using it.

        `addrs` are this PC's private IPv4 addresses on real adapters, the
        Wi-Fi first - not the loopback, not what an adapter gives itself
        with no network, and not the virtual ones (the TUN adapter, Hyper-V,
        WSL, VM hosts, other VPNs) that a phone can never reach.

        `firewall` is 'ok', 'missing' (no rule for the current port),
        'public-network' (Windows treats the Wi-Fi as Public and will block
        it whatever the rules say) or 'unknown'. `listening` is whether the
        running worker is really bound beyond the loopback, which differs
        from `on` between flipping the switch and the next connect.
        `clients` counts distinct other devices seen in the last five
        minutes. Reading it starts PowerShell (cached for a few seconds), so
        poll it slowly.
        """
        port = self._engine.port
        info = engine.probe_network(port)
        if info:
            adapters = info.get('adapters')
            if isinstance(adapters, dict):
                adapters = [adapters]
            lan = engine.usable_lan_adapters(adapters)
        else:
            lan = engine.socket_addresses()
        return {'on': self._engine.lan_share,
                'port': port,
                'addrs': [a for a, _, _ in lan],
                'adapters': [{'ip': a, 'name': n, 'network': c}
                             for a, n, c in lan],
                'firewall': engine.firewall_verdict(info),
                'listening': self._engine.lan_listening(),
                'clients': len(self._engine.lan_clients())}

    def setSplit(self, payload):
        """Which connections go around the exit. See split.py.

        Cleaned first, and what could not be a rule is handed back as typed
        rather than dropped. Applied at once to a connection that is up: the
        worker reads its file again by itself, and the adapter - which takes
        its rules only when it starts - is brought up again, which may ask
        for administrator approval. A refusal puts the old rules back.
        """
        if not isinstance(payload, dict):
            payload = {}
        cleaned, rejected = split.clean(payload)
        was = self._engine.split
        self._engine.split = cleaned
        applied = 'next'
        running = self._engine.running()
        try:
            adapter = (self._engine.set_system_proxy
                       and self._engine.route_with == 'tun')
            if running and adapter and self._engine.tun.engaged_for(
                    self._engine.port):
                if split.rules(was) != split.rules(cleaned):
                    self._engine.reroute()
                applied = 'now'
            else:
                self._engine.hand_split()
                applied = 'now' if running else 'next'
        except Exception as e:
            self._engine.split = was
            try:
                self._engine.reroute() if running else self._engine.hand_split()
            except Exception:
                pass
            return {'ok': False, 'split': split.clean(was)[0],
                    'rejected': rejected,
                    'error': tun.explain(e) or str(e)[:200]}
        self._settings['split'] = cleaned
        save_settings(self._settings)
        return {'ok': True, 'split': cleaned, 'rejected': rejected,
                'applied': applied}

    def pickApps(self):
        """Programs for the split list, chosen in Windows' own file picker.
        Only the exe names come back - a rule matches a program by name, so
        it still matches after the program updates itself to a new folder.
        """
        try:
            picked = self._window.create_file_dialog(
                webview.OPEN_DIALOG, allow_multiple=True,
                file_types=('Programs (*.exe)', 'All files (*.*)'))
        except Exception as e:
            return {'apps': [], 'error': f'Could not open the file picker: {e}'}
        names = []
        for path in picked or ():
            try:
                name = split.normalize_app(path)
            except split.Invalid:
                continue
            if name not in names:
                names.append(name)
        return {'apps': names}

    def runningApps(self):
        """The programs running now, by exe name, for picking from a list
        instead of hunting for them on disk. Windows' own and this app's are
        left out: nobody means to route svchost.exe.
        """
        import subprocess
        try:
            out = subprocess.run(
                ['tasklist', '/fo', 'csv', '/nh'], capture_output=True,
                text=True, timeout=10, creationflags=0x08000000).stdout
        except Exception as e:
            return {'apps': [], 'error': str(e)[:200]}
        skip = {'system', 'system idle process', 'registry', 'smss.exe',
                'csrss.exe', 'wininit.exe', 'services.exe', 'lsass.exe',
                'svchost.exe', 'winlogon.exe', 'fontdrvhost.exe', 'dwm.exe',
                'conhost.exe', 'sihost.exe', 'taskhostw.exe', 'ctfmon.exe',
                'runtimebroker.exe', 'dllhost.exe', 'tasklist.exe',
                'searchindexer.exe', 'spoolsv.exe', 'memory compression',
                'secure system', 'lsaiso.exe', 'wmiprvse.exe', 'audiodg.exe',
                os.path.basename(sys.executable).lower(), 'sing-box.exe'}
        names = set()
        for line in out.splitlines():
            name = line.split('","', 1)[0].strip('"').lower()
            if name and name.endswith('.exe') and name not in skip:
                names.add(name)
        return {'apps': sorted(names)}

    def chooseFolder(self):
        """A real Windows folder picker, not a text box to paste a path into."""
        try:
            picked = self._window.create_file_dialog(
                webview.FOLDER_DIALOG, directory=self._engine.folder)
        except Exception as e:
            return {'ok': False, 'error': f'Could not open the folder picker: {e}'}
        if not picked:
            return {'ok': False}
        folder = picked[0] if isinstance(picked, (list, tuple)) else picked
        try:
            count = len([f for f in os.listdir(folder) if f.endswith('.ovpn')])
        except OSError as e:
            return {'ok': False, 'error': f'Cannot read that folder: {e}'}
        if not count:
            return {'ok': False,
                    'error': 'No .ovpn files in that folder, so it was not used.'}
        self._engine.folder = folder
        self._settings['folder'] = folder
        save_settings(self._settings)
        return {'ok': True, 'folder': folder, 'count': count}

    def resetFolder(self):
        self._engine.folder = paths.servers_dir()
        self._settings.pop('folder', None)
        # And back to reading every folder, which is what "the servers that
        # came with the app" means once there is more than one provider.
        self._settings.pop('folderIsSite', None)
        self._settings['source'] = 'all'
        save_settings(self._settings)
        self._apply_sources()
        return {'ok': True, 'folder': self._engine.folder,
                'source': 'all',
                'folders': self._engine.sources()}

    def copy(self, text):
        """A fallback for the clipboard API, which needs a secure context and
        does not always get one from file://."""
        try:
            self._window.evaluate_js(
                'navigator.clipboard.writeText(%s)' % json.dumps(str(text)))
        except Exception:
            pass
        return {'ok': True}

    def paste(self):
        """The clipboard's text, for the relay key's Paste button: WebView2
        can refuse navigator.clipboard.readText to a file:// page. Read
        through PowerShell rather than the Win32 clipboard calls, which need
        the clipboard opened from a thread with a message loop."""
        if os.name != 'nt':
            return ''
        try:
            import subprocess
            out = subprocess.run(
                ['powershell', '-NoProfile', '-NonInteractive', '-Command',
                 'Get-Clipboard -Raw'],
                capture_output=True, text=True, timeout=5,
                creationflags=0x08000000)          # CREATE_NO_WINDOW
            return (out.stdout or '').strip()[:4096]
        except Exception:
            return ''

    def _has_credentials(self):
        """Whether anything at all can be connected through.

        Not "is there a .ovpn-auth". That was the same question back when
        there was one provider, and it stopped being so the moment there were
        two: an app signed in to Windscribe, with a hundred and twenty-five
        of its exits pinned, answered no - and the button that asks this is
        the Connect button, so it said NOT SET UP and refused to do the thing
        it was perfectly able to do.

        A provider counts when it has both an account and exits, which is the
        same test the chooser uses. One of them is enough.
        """
        return bool(self._usable_providers())

    # saveCredentials and forgetCredentials used to live here, writing
    # .ovpn-auth straight from the old Surfshark pane. Nothing calls them any
    # more - accounts do that now, through _write_active - and leaving them
    # would have left two ways to set a credential, one of which produces the
    # state this app has already been caught by once: a credential file on
    # disk with no account behind it, so the roster says the provider is gone
    # and the file says it is not.

    # -- accounts ----------------------------------------------------------
    #
    # One roster over both providers. What differs between them is only how
    # an account is proved: Surfshark's is a service credential that can be
    # pasted, Windscribe's needs a login and a puzzle. Everything after that
    # - which one is in use, what it is called, how it is dropped - is the
    # same question, so it is the same code.
    #
    # The captcha is drawn in the page from the two images the API sends;
    # what comes back here is where the person let go of the piece and the
    # path their pointer took getting there. Neither is generated anywhere in
    # this app - a solved captcha that nobody solved is the one thing this
    # flow must not be able to produce.

    def _write_active(self, account):
        """Put an account's credential where the rest of the app reads it.

        This is the whole of what "in use" means. Nothing downstream knows
        about accounts: the engine reads .ovpn-auth and .windscribe-auth, the
        sweep scripts read .env, and all of them keep working because
        activating an account rewrites those and changes nothing else.
        """
        secrets = accounts.secrets(account['id'])
        if not secrets:
            return 'That account could not be read back.'

        if account['provider'] == accounts.SURFSHARK:
            if not (secrets['username'] and secrets['password']):
                return ('That Surfshark account has no password stored - '
                        'remove it and add it again.')
            try:
                # The engine's own writer, so that .env stays in step. The
                # PowerShell half reads that one first.
                self._engine.save_credentials(secrets['username'],
                                              secrets['password'])
            except (RuntimeError, OSError) as e:
                return str(e)
            return None

        user, password = secrets['proxy']
        if account['provider'] == accounts.FIREFOX:
            if not password:
                return ('That Firefox VPN account has no sign-in stored - '
                        'remove it and sign in again.')
            try:
                firefox.activate(password)
            except firefox.ApiError as e:
                return str(e)
            except OSError as e:
                return str(e)
            return None
        if account['provider'] == accounts.NORDVPN:
            if not (user and password):
                return ('That NordVPN account has no credential stored - '
                        'remove it and sign in again.')
            try:
                nordvpn.save_credentials(user, password)
            except OSError as e:
                return str(e)
            return None
        if not (user and password):
            return ('That Windscribe account has no proxy credential stored '
                    '- press Refresh credential, or sign in again.')
        try:
            windscribe.save_proxy_credentials(user, password)
            if secrets['session']:
                windscribe.save_token(secrets['session'], secrets['username'])
        except OSError as e:
            return str(e)
        return None

    def accountsList(self):
        # Whatever was already signed in becomes the first entries, once.
        # Someone who has been using this app should not open the new pane
        # and be told they have no accounts while both providers are plainly
        # connected.
        accounts.adopt(self._engine)
        return {'ok': True, 'accounts': accounts.listing()}

    def accountAdd(self, provider, label, username, password):
        username = (username or '').strip()
        if provider not in accounts.PROVIDERS:
            return {'ok': False, 'error': 'Unknown provider.'}
        if provider == accounts.NORDVPN:
            # Never a password in a box here: Nord takes it on its own page.
            return {'ok': False,
                    'error': 'NordVPN is signed in to on its own page - '
                             'press Sign in with NordVPN.'}
        if provider == accounts.FIREFOX:
            return {'ok': False,
                    'error': 'Firefox VPN is signed in to on Mozilla\'s own '
                             'page - press Sign in with Firefox.'}
        if not username:
            return {'ok': False, 'error': 'Enter the username.'}
        if not password:
            return {'ok': False, 'error': 'Enter the password.'}

        if provider == accounts.SURFSHARK:
            account = accounts.put(provider, label, username, password=password)
            in_use = accounts.is_active(account)
            if in_use:
                problem = self._write_active(account)
                if problem:
                    return {'ok': False, 'error': problem}
            self._sync_providers()
            return {'ok': True, 'id': account['id'], 'label': account['label'],
                    'spare': not in_use}

        # Windscribe: the puzzle stands between here and an account, so this
        # only fetches it. The account is written when the login lands.
        try:
            out = windscribe.begin_login(username, password)
        except windscribe.ApiError as e:
            return {'ok': False, 'error': str(e), 'code': e.code}
        self._ws_pending = {'username': username, 'password': password,
                            'label': (label or '').strip()}
        return {'ok': True, 'token': out['token'], 'captcha': out['captcha']}

    def accountUse(self, account_id):
        account = accounts.activate(account_id)
        if not account:
            return {'ok': False, 'error': 'No such account.'}
        problem = self._write_active(account)
        if problem:
            return {'ok': False, 'error': problem}
        out = {'ok': True, 'label': account['label'],
               'provider': account['provider']}
        if account['provider'] == accounts.WINDSCRIBE:
            # A free account put in use over a Pro one's servers (or the
            # other way round) would race exits that refuse it. What it was
            # told at sign-in is enough to know - no need to ask again here.
            plan = account.get('plan')
            out['refetch'] = bool(plan) and (
                windscribe.tier_of(plan) != windscribe.fleet_tier())
            out['limit'] = windscribe.limit_said(plan) or ''
        return out

    def accountRemove(self, account_id):
        gone = accounts.remove(account_id)
        if not gone:
            return {'ok': False, 'error': 'No such account.'}
        # Whatever took over as active for that provider has to be written
        # out, or the file on disk still holds the account just removed.
        left = accounts.active(gone['provider'])
        if left:
            self._write_active(left)
        else:
            # None left, so the credential goes too. The configs stay - they
            # are files, they cost nothing, and they are worth having if the
            # account comes back - but the provider stops being offered,
            # which is what _sync_providers does next.
            self._forget_provider(gone['provider'])
        self._sync_providers()
        return {'ok': True, 'label': gone.get('label') or '',
                'providers': sorted(self._engine.providers or [])}

    def windscribeFinish(self, token, solution,
                         trailX=None, trailY=None, code2fa=''):
        """Half two of a Windscribe sign-in, run the moment the puzzle is let
        go of.

        The name and password come from the call that fetched the puzzle
        rather than from the page, so they cross the bridge once. One
        attempt: note.md records an account blocked after about seventy
        security alerts, so a failure here is reported and left alone.
        """
        pending = getattr(self, '_ws_pending', None)
        if not pending:
            return {'ok': False,
                    'error': 'That sign-in expired. Start it again.'}
        try:
            who = windscribe.finish_login(
                pending['username'], pending['password'], token, solution,
                trailX or [], trailY or [],
                # "123 456" is how authenticator apps show it.
                ''.join((code2fa or '').split()))
        except windscribe.ApiError as e:
            if e.code in windscribe.TWO_FACTOR:
                # The password was right - two-factor is what is missing, or
                # the code had already rolled over. So the name and password
                # are kept for windscribeRestart, which starts a fresh login
                # with the code once it is typed: the token is spent, and
                # Windscribe's own client starts over here the same way.
                return {'ok': False, 'error': str(e), 'code': e.code,
                        'need2fa': True,
                        'bad2fa': e.code == windscribe.BAD_2FA}
            # Spent either way - the token is single-use and so is the
            # puzzle - so it is dropped rather than left for a retry that
            # would be refused for a reason nobody could see.
            self._ws_pending = None
            return {'ok': False, 'error': str(e), 'code': e.code,
                    'why': e.description}

        # The credential the whole login was for. Fetched here rather than
        # left for later, because this is the one moment the session is
        # certainly good - and an account saved without one is an account
        # that looks signed in and cannot connect.
        proxy, trouble = None, None
        try:
            proxy = windscribe.proxy_credentials(who['session_auth_hash'])
        except windscribe.ApiError as e:
            trouble = str(e)

        account = accounts.put(
            accounts.WINDSCRIBE, pending.get('label'), who['username'],
            # Only now, and only because it has just been proved right.
            # Saving a password before it has worked is how a wrong one gets
            # remembered and quietly reused until the account locks.
            password=pending['password'],
            session=who['session_auth_hash'], proxy=proxy,
            plan=who.get('plan'))
        self._ws_pending = None

        if not proxy:
            problem = trouble
        elif accounts.is_active(account):
            problem = self._write_active(account)
        else:
            problem = None
        self._sync_providers()
        plan = who.get('plan') or {}
        limit = windscribe.limit_said(plan)
        if limit:
            self._log_account(account, limit)
        return {'ok': True, 'username': who['username'],
                'credentials': bool(proxy) and not problem,
                # From what put() just returned rather than looked up again -
                # a second read that comes back empty would crash on the way
                # out of a sign-in that had actually worked.
                'remembered': account.get('password') is not None,
                'error': problem or trouble or '',
                'premium': who['premium'],
                'tier': windscribe.tier_of(plan),
                'usage': windscribe.usage_said(plan),
                'limit': limit or ''}

    def windscribeRestart(self):
        """Start the sign-in waiting for a two-factor code over again.

        The name and password stayed on this side when Windscribe answered
        that a code was needed; the token that answer spent cannot be used
        twice, so this asks for a new one - and a new puzzle, when Windscribe
        wants one. Only ever run by the person pressing Continue: still one
        attempt per press, never a loop.
        """
        pending = getattr(self, '_ws_pending', None)
        if not pending:
            return {'ok': False,
                    'error': 'That sign-in expired. Start it again.'}
        try:
            out = windscribe.begin_login(pending['username'],
                                         pending['password'])
        except windscribe.ApiError as e:
            self._ws_pending = None
            return {'ok': False, 'error': str(e), 'code': e.code}
        return {'ok': True, 'token': out['token'], 'captcha': out['captcha']}

    def windscribeCancel(self):
        """Forget a sign-in left waiting for its two-factor code."""
        self._ws_pending = None
        return {'ok': True}

    # -- what a Windscribe account is allowed ------------------------------

    def _log_account(self, account, said):
        """Written down as well as shown: a used-up month is the kind of
        thing somebody asks about the next day, after the message is gone."""
        try:
            path = os.path.join(paths.STATE_DIR, 'connect-errors.log')
            who = (account or {}).get('label') or (account or {}).get(
                'username') or 'Windscribe'
            with open(path, 'a', encoding='utf-8') as f:
                f.write(time.strftime('%Y-%m-%d %H:%M:%S ')
                        + f'windscribe-limit [{who}]: {said}\n')
        except OSError:
            pass

    def _ws_session(self, account):
        secrets = accounts.secrets(account['id']) if account else None
        return (secrets or {}).get('session') or (
            (windscribe.load_token() or {}).get('session_auth_hash'))

    def _ws_plan(self, account=None, ask=True):
        """What Windscribe says this account is allowed: asked now when it
        can be, or what it said last time. None when neither is known.

        Asking can fail on this line - their API turns away some addresses
        that the server list does not - so the answer kept from the last
        time is the fallback rather than nothing."""
        account = account or accounts.active(accounts.WINDSCRIBE)
        if not account:
            return None
        if ask:
            session = self._ws_session(account)
            if session:
                try:
                    plan = windscribe.account_status(session)
                    accounts.set_plan(account['id'], plan)
                    return plan
                except windscribe.ApiError:
                    pass
                except Exception:
                    pass
        return account.get('plan') or None

    # Warned at this share of a free month, once a day per account.
    WS_WARN_AT = 0.9

    def _ws_watch(self, result):
        """After a connect through Windscribe, how much of a free month is
        left - said before it runs out rather than after.

        Asked in the background and at most every half hour: the traffic is
        leaving through this app by now, so their API answers, and the
        connection does not wait on it.
        """
        if not isinstance(result, dict) or \
                result.get('provider') != accounts.WINDSCRIBE:
            return

        def work():
            account = accounts.active(accounts.WINDSCRIBE)
            if not account:
                return
            kept = account.get('plan') or {}
            plan = (kept if time.time() - (kept.get('at') or 0) < 1800
                    else self._ws_plan(account))
            if not plan or plan.get('premium'):
                return
            most, used = plan.get('max') or 0, plan.get('used') or 0
            if most <= 0 or used < self.WS_WARN_AT * most:
                return
            today = time.strftime('%Y-%m-%d')
            warned = getattr(self, '_ws_warned', {})
            if warned.get(account['id']) == today:
                return
            warned[account['id']] = today
            self._ws_warned = warned
            self._emit('Notice', {
                'text': (f"Windscribe ({account.get('label') or 'free'}): "
                         f"{windscribe.usage_said(plan).replace('Free · ', '')}"
                         ' this month. When the free data runs out, every '
                         'server turns the account away until it resets.'),
                'bad': False})
        threading.Thread(target=work, daemon=True).start()

    def windscribeRefresh(self):
        """The whole of what this app does on its own: token in, working
        proxy credential out, no captcha anywhere. Also the answer to the one
        open question in windscribe.md - if this still works in a month, the
        sign-in was a one-time thing."""
        account = accounts.active(accounts.WINDSCRIBE)
        session = self._ws_session(account)
        if not session:
            return {'ok': False, 'error': 'Not signed in to Windscribe.'}
        try:
            user, password = windscribe.proxy_credentials(session)
        except windscribe.ApiError as e:
            return {'ok': False, 'error': str(e), 'code': e.code}
        windscribe.save_proxy_credentials(user, password)
        if account:
            accounts.put(accounts.WINDSCRIBE, account.get('label'),
                         account.get('username'), proxy=(user, password),
                         account_id=account['id'])
        # And how much of the month is left, while the API is answering.
        plan = self._ws_plan(account) if account else None
        return {'ok': True, 'proxyUser': user,
                'usage': windscribe.usage_said(plan),
                'limit': windscribe.limit_said(plan) or '',
                'tier': windscribe.tier_of(plan),
                'refetch': windscribe.tier_of(plan) != windscribe.fleet_tier()
                if plan else False}

    def windscribeServers(self, freeOnly=False):
        """Fetch the published fleet and write it out as configs to pin.

        Unpinned on purpose. These are hostnames, and a hostname is the thing
        this line answers dishonestly - so they go through the same pinning
        the rest of the app uses rather than being resolved here.

        Which fleet is the account's business: a free account is given the
        free list and a Pro one the Pro list, and the two share no server.
        Asked of Windscribe now where it answers, else what it said at
        sign-in; freeOnly asks for the free list whatever the account is.
        """
        plan = self._ws_plan()
        premium = False if freeOnly else windscribe.tier_of(plan) == windscribe.PRO
        try:
            out = windscribe.write_configs(
                premium=premium,
                # Where the old list's pinned copies would be: the app's own
                # pinned folder, and wherever Settings sends pins instead.
                prune_in=[pin.out_dir(), self._settings.get('pinOut')])
        except windscribe.ApiError as e:
            return {'ok': False, 'error': str(e)}
        except OSError as e:
            return {'ok': False,
                    'error': f'Could not write into {windscribe.CONFIG_DIR}: {e}'}

        # And point the pinning inbox at what was just written.
        #
        # The page says "pin them next - the Servers group below does it",
        # and until this line that group was still pointed at configs/, which
        # is Surfshark's inbox. Pressing Start there re-pinned Surfshark and
        # left Windscribe with nothing pinned - so its box stayed grey saying
        # "none pinned" directly under a roster showing it signed in, and the
        # only way through was to know the folder existed and walk the picker
        # to it. The instruction and the control now agree.
        self._settings['pinFolder'] = windscribe.CONFIG_DIR
        save_settings(self._settings)

        out['ok'] = True
        out['pinFolder'] = windscribe.CONFIG_DIR
        out['limit'] = windscribe.limit_said(plan) or ''
        out['pin'] = self._quick_pin(accounts.WINDSCRIBE)
        return out

    def surfsharkServers(self):
        """Fetch the published cluster list and fill in what the folder is
        missing.

        The same shape as windscribeServers and for the same reason: these
        are hostnames, and a hostname is the thing this line answers
        dishonestly, so they go through the same pinning as everything else
        rather than being resolved here.

        Additive. A config already in the folder is left alone - it may be
        the user's own download - so this is safe to press twice, and safe
        to press on a folder somebody has curated.
        """
        try:
            out = surfshark.write_configs()
        except surfshark.ApiError as e:
            return {'ok': False, 'error': str(e)}
        except OSError as e:
            return {'ok': False,
                    'error': f'Could not write into {surfshark.CONFIG_DIR}: {e}'}
        out['ok'] = True
        out['pin'] = self._quick_pin(accounts.SURFSHARK)
        return out

    def _quick_pin(self, provider):
        """Pin what was just fetched, here and now (quickpin.py): seconds,
        where the PowerShell run took a minute. Surfshark gets as many
        addresses a server as Settings says; a Windscribe name has one.

        Never fatal to the fetch it follows. When the lookups cannot get out
        the answer says so, and Pin servers - the script, with its own way of
        finding a route - is still there.
        """
        if provider == accounts.WINDSCRIBE:
            folder, per, mine = windscribe.CONFIG_DIR, 1, windscribe.is_windscribe
        else:
            folder, mine = pin.source_dir(), (lambda f: '.prod.' in f)
            per = quickpin.clean_per_host(
                self._settings.get('ssPerHost', quickpin.PER_HOST))
        _, into = self._pin_folders()
        try:
            out = quickpin.pin_folder(folder, into, per_host=per, keep=mine)
        except quickpin.NoAnswer as e:
            _log_line('setup.log', f'{provider}: quick pin: {e}')
            return {'ok': False, 'error': str(e)}
        except Exception as e:
            _log_line('setup.log', f'{provider}: quick pin failed: {e!r}')
            return {'ok': False, 'error': f'Pinning failed: {e}'}
        try:
            self._apply_sources()
            self._sync_providers()
        except Exception as e:
            _log_line('setup.log', f'refreshing the server list after a '
                                   f'quick pin failed: {e}')
        if out['written'] or out['kept']:
            self.setupDone(provider)
        out['ok'] = True
        out['perHost'] = per
        return out

    def setSsPerHost(self, n=None):
        """How many addresses each Surfshark server is pinned to. Read by
        the next Get servers; more is added then, and nothing is taken
        away."""
        n = quickpin.clean_per_host(n)
        self._settings['ssPerHost'] = n
        save_settings(self._settings)
        return {'ok': True, 'ssPerHost': n}

    # -- NordVPN -----------------------------------------------------------
    #
    # Signed in to the way Nord's own app signs in (app/nordvpn.py): a PKCE
    # pair made here, Nord's login page opened in a window of its own, and
    # the exchange token its success page carries traded for the service
    # credential. The email and password are typed into Nord's page and
    # never pass through this app.

    def nordvpnSignIn(self, label=''):
        """Open Nord's login in a window and wait for it to finish.

        Blocks this call - pywebview runs each one on its own thread - until
        the window reaches the success page, is closed, or fifteen minutes
        pass. The window is watched by its address rather than by anything
        inside the page, so nothing here reads or types into Nord's page.
        """
        if self._nv_window is not None:
            return {'ok': False,
                    'error': 'A NordVPN sign-in window is already open.'}
        try:
            pending = nordvpn.begin_login()
        except nordvpn.ApiError as e:
            return {'ok': False, 'error': str(e)}
        pending['label'] = (label or '').strip()
        self._nv_pending = pending

        # The page goes out through Relay whenever Relay is connected - the
        # same as the requests that began this sign-in did - so someone whose
        # own line cannot reach NordVPN can sign in through a connection that
        # can. Not connected: the page goes the way the line goes.
        try:
            win = nordwindow.Window(pending['url'], self._relay_port())
        except OSError as e:
            return self._nv_in_browser(pending, e)
        self._nv_window = win
        answer = win.wait()
        self._nv_window = None

        if answer.get('unavailable'):
            return self._nv_in_browser(pending, answer['unavailable'])
        exchange, failed = answer.get('exchange'), answer.get('failed')

        if failed:
            self._nv_pending = None
            return {'ok': False, 'error': failed}
        if not exchange:
            self._nv_pending = None
            return {'ok': False, 'cancelled': True,
                    'error': 'The NordVPN window was closed before the '
                             'sign-in finished.'}
        return self._nv_finish(exchange)

    def _nv_in_browser(self, pending, why):
        """No window to be had: Nord's page in the browser instead, and the
        link its Continue button carries pasted back. The browser goes the
        way this machine does - through Relay only where a system proxy or an
        adapter already sends it."""
        import webbrowser
        webbrowser.open(pending['url'])
        return {'ok': False, 'paste': True,
                'error': f'Could not open a window ({why}). NordVPN opened '
                         'in your browser - sign in there, then copy the '
                         'Continue button\'s link and paste it here.'}

    def nordvpnFromLink(self, link):
        """The browser fallback: the Continue button's nordvpn:// link, or
        the success page's address, pasted back."""
        exchange = nordvpn.exchange_from(link)
        if not exchange:
            return {'ok': False,
                    'error': 'That is not the link from NordVPN\'s Continue '
                             'button. It starts nordvpn://login and has '
                             'exchange_token in it.'}
        return self._nv_finish(exchange)

    def nordvpnCancel(self):
        win = self._nv_window
        if win is not None:
            threading.Thread(target=win.close, daemon=True).start()
        self._nv_pending = None
        return {'ok': True}

    def _nv_finish(self, exchange):
        pending = self._nv_pending
        self._nv_pending = None
        if not pending:
            return {'ok': False,
                    'error': 'That sign-in expired. Start it again.'}
        try:
            got = nordvpn.complete(pending, exchange)
        except nordvpn.ApiError as e:
            return {'ok': False, 'error': str(e)}
        username = got['email'] or got['username'] or got['user']
        account = accounts.put(
            accounts.NORDVPN, pending.get('label') or username, username,
            proxy=(got['user'], got['password']))
        in_use = accounts.is_active(account)
        problem = self._write_active(account) if in_use else None
        self._sync_providers()
        if problem:
            return {'ok': False, 'error': problem}
        return {'ok': True, 'username': username, 'label': account['label'],
                'spare': not in_use}

    def nordvpnServers(self):
        """Fetch Nord's proxy servers and write them, already pinned, into
        the pinned folder. Its list carries each server's address, so there
        is no Pin step after it."""
        try:
            out = nordvpn.write_configs(
                dest=pin.out_dir(),
                per_city=nordvpn.clean_per_city(
                    self._settings.get('nordPerCity', nordvpn.PER_CITY)))
        except nordvpn.ApiError as e:
            return {'ok': False, 'error': str(e)}
        except OSError as e:
            return {'ok': False,
                    'error': f'Could not write into {pin.out_dir()}: {e}'}
        out['ok'] = True
        return out

    # -- Firefox VPN -------------------------------------------------------
    #
    # Mozilla's page in a window of its own (app/firefoxwindow.py); what it
    # hands back is the session token the page kept, which is traded for a
    # refresh token and spent (app/firefox.py). The email, password, captcha
    # and codes are typed into Mozilla's page and never pass through here.

    def firefoxSignIn(self, label=''):
        """Open Mozilla's sign-in in a window and wait for it to finish.
        Blocks this call until the account is signed in, the window is
        closed, or fifteen minutes pass."""
        if self._fx_window is not None:
            return {'ok': False,
                    'error': 'A Firefox sign-in window is already open.'}
        try:
            win = firefoxwindow.Window(firefox.SIGN_IN_URL, self._relay_port())
        except OSError as e:
            return {'ok': False, 'error': f'Could not open a window ({e}).'}
        self._fx_window = win
        answer = win.wait()
        self._fx_window = None
        if answer.get('unavailable'):
            return {'ok': False,
                    'error': f'Could not open a window ({answer["unavailable"]}).'}
        if not answer.get('session'):
            return {'ok': False, 'cancelled': True,
                    'error': 'The Firefox window was closed before the '
                             'sign-in finished.'}
        return self._fx_finish(answer['session'], answer.get('email') or '',
                               label)

    def _fx_finish(self, session, email, label):
        try:
            got = firefox.complete(session)
        except firefox.ApiError as e:
            return {'ok': False, 'error': str(e)}
        username = email or 'Firefox account'
        account = accounts.put(accounts.FIREFOX, (label or '').strip() or username,
                               username, proxy=('refresh', got['refresh']))
        in_use = accounts.is_active(account)
        problem = self._write_active(account) if in_use else None
        self._sync_providers()
        if problem:
            return {'ok': False, 'error': problem}
        return {'ok': True, 'username': username, 'label': account['label'],
                'spare': not in_use,
                'quota': (firefox.state().get('quota') or {}) if in_use else {}}

    def firefoxCancel(self):
        win = self._fx_window
        if win is not None:
            threading.Thread(target=win.close, daemon=True).start()
        return {'ok': True}

    def firefoxServers(self):
        """Fetch Mozilla's proxy servers and write them, already pinned, into
        the pinned folder. Each name has one address and the list is short
        - one server a country, about thirty countries."""
        try:
            out = firefox.write_configs(dest=pin.out_dir())
        except firefox.ApiError as e:
            return {'ok': False, 'error': str(e)}
        except OSError as e:
            return {'ok': False,
                    'error': f'Could not write into {pin.out_dir()}: {e}'}
        out['ok'] = True
        return out

    def firefoxStatus(self):
        """What the pass last said, for the account row: the quota, and that
        a pass exists. No secret in it."""
        st = firefox.state()
        return {'ok': True, 'signedIn': firefox.have_credentials(),
                'quota': st.get('quota') or {}, 'exp': st.get('exp') or 0}

    # -- measuring the servers properly ------------------------------------

    def _sweep_choices(self):
        return {'sites': self._settings.get('sites', ''),
                'scope': self._settings.get('sweepScope', 'all'),
                'chosen': self._settings.get('sweepLandlords', []),
                'first': int(self._settings.get('sweepFirst', 0) or 0),
                'through': self._settings.get('sweepRoute', 'provider')}

    def sweepPlan(self, folder=None, quick=False, **over):
        """What a test would cost and what would stop it, asked before the
        person commits to either.

        quick leaves out the one check that costs a PowerShell process -
        whether another VPN holds the default route. Right when the sheet
        opens and right before Start; wrong on every click of a chip, which
        made each choice take a second and a half to show its new number.
        """
        choices = {**self._sweep_choices(), **{k: v for k, v in over.items()
                                               if v is not None}}
        return self._sweep.plan(self._engine, folder or None,
                                ask_windows=not quick, **choices)

    def setSweepRoute(self, route=None):
        """Which leg the test measures, kept between runs.

        Its own call rather than another argument to setSweepScope, because
        changing it changes what the pane is allowed to say: the route
        decides which blockers apply, and asking for them under the old route
        would show a UAC warning for a run that never elevates.
        """
        if route in sweep.ROUTES:
            self._settings['sweepRoute'] = route
            save_settings(self._settings)
        return self.sweepPlan(quick=True)

    def setSweepScope(self, scope=None, chosen=None, first=None):
        """One address each, or one per location, or one per company - and
        which companies. Kept between runs, because these are the choices that
        turn an afternoon into a quarter of an hour and nobody wants to make
        them twice.

        Each argument left out is left alone. The page used to resend the
        scope alongside a change of company, reading it out of the last answer
        it had been given - so a company clicked while that answer was still
        in flight put the scope back to whatever it had been before.
        """
        if scope in sweep.SCOPES:
            self._settings['sweepScope'] = scope
        if chosen is not None:
            self._settings['sweepLandlords'] = list(chosen)
        if first is not None:
            try:
                self._settings['sweepFirst'] = max(0, int(first))
            except (TypeError, ValueError):
                self._settings['sweepFirst'] = 0
        save_settings(self._settings)
        return self.sweepPlan(quick=True)

    def lookUpOwners(self, folder=None):
        """Ask who the untraced addresses are rented from.

        Its own button rather than something the sheet does on opening: it is
        a request to somebody else's service per hundred addresses, with a
        deliberate wait between them, and doing that because a settings sheet
        was opened would be rude to them and slow for you.
        """
        target = folder or self._engine.folder
        result = sweep.look_up_owners(target)
        if not result.get('ok'):
            return result
        return {**result, 'plan': self.sweepPlan(target)}

    def chooseSweepFolder(self):
        try:
            picked = self._window.create_file_dialog(
                webview.FOLDER_DIALOG, directory=self._engine.folder)
        except Exception as e:
            return {'ok': False, 'error': f'Could not open the folder picker: {e}'}
        if not picked:
            return {'ok': False}
        folder = picked[0] if isinstance(picked, (list, tuple)) else picked
        plan = self._sweep.plan(self._engine, folder, **self._sweep_choices())
        if not plan['total']:
            return {'ok': False,
                    'error': 'No .ovpn files in that folder, so there is '
                             'nothing to test.'}
        return {'ok': True, **plan}

    def saveSites(self, text):
        """The sites to ask each exit about, kept between runs.

        Cleaned here rather than at the last moment, so what is stored is
        what will be asked - the sweep drops anything that does not look like
        a hostname without saying so, and a site silently never tested is
        worse than one refused out loud.
        """
        named, dropped = sweep.split_sites(text)
        self._settings['sites'] = ','.join(named)
        save_settings(self._settings)
        return {'ok': True, 'sites': named, 'dropped': dropped,
                'minutes': sweep.estimate_minutes(
                    len(sweep.configs_in(self._engine.folder)), len(named))}

    def _apply_sources(self):
        """Which folders the engine reads.

        Everything, or one thing, and the setting says which. `all` is the
        chosen folder plus the other places pinned configs land: both
        providers have to be visible at once for "use both" to mean anything,
        and they do not share a folder - Surfshark's configs are downloaded
        and pinned, Windscribe's are fetched and pinned, and nobody should
        have to merge two folders by hand to have both offered.

        Anything else is one folder and nothing beside it. That used to be
        allowed only for a site folder, with a guard against narrowing onto
        one of the standard three - because back then narrowing was a side
        effect of a button called "connect through these" and never something
        anyone asked for by name. It is asked for by name now, so the guard
        would be refusing the request; what stands in its place is that the
        head of the list says which source is on at all times, so exits
        cannot go missing without the reason being on screen.
        """
        source = self._source()
        folders = [self._engine.folder]
        # The favourites are picked out of everything, so they read every
        # folder too: a hearted exit may live in any of them.
        if source in ('all', 'starred'):
            for name in paths.SERVER_DIRS:
                path = os.path.join(paths.DATA_DIR, name)
                if os.path.isdir(path) and path not in folders:
                    folders.append(path)
        self._engine.folders = folders
        # Cleared before it is worked out, not after. _starred_files reads
        # the servers on offer to turn a favourite into filenames, and with
        # the old filter still on it would only ever see what the last one
        # let through - a list that could shrink on every call and never
        # grow back.
        self._engine.only_files = None
        self._engine.view_files = None
        if source == 'starred':
            starred = self._starred_files()
            if starred:
                # A view, not a limit: the list shows the favourites, and a
                # place chosen before still connects.
                self._engine.view_files = starred
            else:
                # Nothing hearted: an empty filter is an empty list, and a
                # list that says nothing matches when nothing was searched.
                # Back to everything.
                self._settings['source'] = 'all'
                save_settings(self._settings)
        return folders

    @staticmethod
    def _standard_source(folder):
        """Whether this is one of the folders the app reads anyway."""
        if not folder:
            return False
        here = os.path.normcase(os.path.abspath(folder))
        return any(
            here == os.path.normcase(os.path.abspath(
                os.path.join(paths.DATA_DIR, name)))
            for name in paths.SERVER_DIRS)

    def _source(self):
        """Which pool to connect out of: `all`, or one named source.

        Read through a method rather than off the settings dict so that a
        settings file written before this existed still comes up right. The
        old shape was a folder plus a folderIsSite flag, which said "narrowed"
        without saying onto what; it is mapped once, here, and then forgotten.
        """
        source = self._settings.get('source')
        if source:
            return source
        if self._settings.get('folderIsSite'):
            return f'folder:{self._engine.folder}'
        return 'all'

    def _source_folder(self, source):
        """The folder a source names, or None for the ones that are not one."""
        if source in ('all', 'starred'):
            return None
        if source.startswith('folder:'):
            return source[7:]
        if source.startswith('site:'):
            return os.path.join(sweep.sitetest_dir(), source[5:])
        return os.path.join(paths.DATA_DIR,
                            {'pinned': 'pinned',
                             'verified': self._verified_name()}.get(source, ''))

    @staticmethod
    def _verified_name():
        """What this copy calls the folder of things that connected.

        A shipped copy carries `servers/` and a repo has `success/`; they hold
        the same thing under two names, and only one of them exists at a time.
        """
        for name in ('success', 'servers'):
            path = os.path.join(paths.DATA_DIR, name)
            try:
                if any(f.endswith('.ovpn') for f in os.listdir(path)):
                    return name
            except OSError:
                continue
        return 'success'

    def _starred_files(self):
        """The config filenames behind the starred places.

        Favourites are picker codes - a country, a city, one provider's share
        of a country, a single exit - and _pool_for already turns any of those
        into servers. Resolved to filenames so the engine can filter on them
        without knowing what a favourite is.
        """
        out = set()
        for code in (self._settings.get('favourites') or []):
            for s in self._pool_for(code):
                out.add(s.file)
        return out

    def _rename_city_picks(self):
        """Picks and favourites saved under a city's code, moved to its key.

        A city named only by its code used to be keyed by it too - "ar/bua"
        - and held only the provider whose code that was. Now that it has its
        name it is one city with both providers in it, keyed "buenosaires",
        and a pick still saying "bua" would reach half of it and light no row
        in the list.
        """
        try:
            moved = self._engine.renamed_cities()
        except Exception:
            return

        def rename(code):
            if not isinstance(code, str) or code.startswith('file:'):
                return code
            where, colon, via = code.partition(':')
            country, slash, city = where.partition('/')
            key = moved.get((country, city.lower())) if slash else None
            return f'{country}/{key}{colon}{via}' if key else code

        changed = False
        picked = self._settings.get('picked')
        if rename(picked) != picked:
            self._settings['picked'] = rename(picked)
            changed = True
        favs = self._settings.get('favourites')
        if isinstance(favs, list):
            new = []
            for code in favs:
                code = rename(code)
                if code not in new:
                    new.append(code)
            if new != favs:
                self._settings['favourites'] = new
                changed = True
        if changed:
            save_settings(self._settings)

    def setProviders(self, providers=None):
        """Which providers to offer exits from.

        An empty choice is refused rather than obeyed. "None of them" is a
        setting whose only effect is an app that cannot connect and does not
        say why, and the button that produced it looked like a filter.
        """
        wanted = [p for p in (providers or []) if p in accounts.PROVIDERS]
        if not wanted:
            return {'ok': False,
                    'error': 'Pick at least one — with none chosen there is '
                             'nothing to connect through.'}

        state = self._provider_state()
        usable = [p for p in wanted if state[p]['usable']]
        if not usable:
            names = accounts.LABELS
            # Which half is missing, because the two want opposite things
            # doing about them and "unavailable" says neither.
            why = []
            for p in wanted:
                if not state[p]['account']:
                    why.append(f'no {names.get(p, p)} account')
                elif not state[p]['servers']:
                    why.append(f'no pinned {names.get(p, p)} servers')
            return {'ok': False, 'error': (' and '.join(why) or 'nothing to '
                                           'connect through') + '.'}

        self._engine.providers = set(usable)
        self._settings['providers'] = sorted(usable)
        save_settings(self._settings)
        return {'ok': True, 'providers': sorted(usable),
                'serverCount': len(self._engine.servers()),
                'countries': self._engine.catalogue()}

    def useSiteFolder(self, folder):
        """Point the app at one site's folder.

        This is what the whole thing was for: connecting only through servers
        that were measured getting into the site you named, rather than
        through whatever is quickest and hoping.
        """
        if not sweep.configs_in(folder or ''):
            return {'ok': False,
                    'error': 'That folder has no servers in it any more.'}
        self._engine.folder = folder
        self._settings['folder'] = folder
        # Narrowed on purpose. The point of a site folder is "only the exits
        # that were measured getting into this site", and quietly reading the
        # other folders beside it would give back exactly what was excluded.
        #
        # Said as a source rather than as a flag, so that the head of the list
        # can name it. The old flag could say "narrowed" but not onto what,
        # which is how narrowing onto pinned/ - a folder that was already
        # being read - managed to look like a filter while its only effect
        # was to drop the Surfshark folder beside it.
        self._settings['source'] = self._source_for_folder(folder)
        self._settings.pop('folderIsSite', None)
        save_settings(self._settings)
        self._apply_sources()
        return {'ok': True, 'folder': folder,
                'source': self._settings['source'],
                'narrowed': self._settings['source'] != 'all',
                'count': len(sweep.configs_in(folder))}

    def _source_for_folder(self, folder):
        """The source name for a folder, so the same place is spelled one way.

        A folder picked out of the file dialog that happens to be pinned/ is
        the pinned source, not a stranger with the same path - otherwise the
        list head would say "a folder of your own" about the app's own folder,
        and switching to Pinned afterwards would look like a different place.
        """
        here = os.path.normcase(os.path.abspath(folder))

        def same(path):
            return here == os.path.normcase(os.path.abspath(path))

        if same(os.path.join(paths.DATA_DIR, 'pinned')):
            return 'pinned'
        if same(os.path.join(paths.DATA_DIR, self._verified_name())):
            return 'verified'
        site = sweep.sitetest_dir()
        if os.path.normcase(os.path.abspath(os.path.dirname(folder))) == \
                os.path.normcase(os.path.abspath(site)):
            return f'site:{os.path.basename(os.path.normpath(folder))}'
        return f'folder:{folder}'

    # -- which pool to connect out of --------------------------------------

    def _count_in(self, folders, only=None):
        """What a source would offer: how many places, and how many exits.

        Counted the way the list counts, not by listing .ovpn files: a folder
        of 352 Windscribe configs offers nothing at all while only Surfshark
        is selected, and a row promising 352 that opens onto an empty list is
        worse than no number.

        Both numbers, because the sheet needs them for different jobs. The
        line above the list has always counted places - it used to read "All
        locations, 99" - so the column in the chooser has to be places too,
        or picking Pinned would set a line saying 99 from a row that said
        1564. The exits are the size of the pool and belong in the sentence.
        """
        was = (self._engine.folder, self._engine.folders,
               self._engine.only_files)
        try:
            # The primary folder as well, not only the list. sources() is
            # [folder] + folders, so setting the list alone left whatever is
            # currently chosen on the front of every count - and Pinned and
            # Everything both came back 1601 on a tree where pinned holds
            # 1564. A count that is the same for two different answers is
            # worse than no count.
            self._engine.folder = folders[0]
            self._engine.folders = list(folders)
            self._engine.only_files = only
            got = self._engine.servers()
            return len({s.country for s in got}), len(got)
        finally:
            (self._engine.folder, self._engine.folders,
             self._engine.only_files) = was

    def sources(self):
        """The pools worth offering, with what each one holds.

        Every row is somewhere exits already are - no row is offered for a
        folder that does not exist, because a source with nothing in it is a
        way to empty the list and then wonder why.
        """
        here = self._source()
        rows = []

        def row(key, name, note, folders, only=None):
            """One choice, or nothing at all if it would offer nothing."""
            places, exits = self._count_in(folders, only)
            if not places:
                return
            # The size of the pool goes in the sentence rather than in the
            # column. Two bare numbers on a row - 99 and 1564 - is a row
            # nobody can read, and only one of them is what the line above
            # the list is about to say.
            rows.append({'key': key, 'name': name,
                         'note': f'{exits} exits · {note}',
                         'count': places, 'exits': exits})

        every = [self._engine.folder]
        for name in paths.SERVER_DIRS:
            path = os.path.join(paths.DATA_DIR, name)
            if os.path.isdir(path) and path not in every:
                every.append(path)
        row('all', 'Everything', 'every folder the app reads', every)

        verified = self._verified_name()
        for key, folder, name, note in (
                ('pinned', 'pinned', 'Pinned',
                 'each one resolved to an address'),
                ('verified', verified, 'Verified',
                 'what actually connected, with its times')):
            path = os.path.join(paths.DATA_DIR, folder)
            if os.path.isdir(path):
                row(key, name, note, [path])

        if self._settings.get('favourites'):
            starred = self._starred_files()
            if starred:
                row('starred', 'Favorites', 'only the places you hearted',
                    every, starred)

        try:
            sites = sorted(os.listdir(sweep.sitetest_dir()))
        except OSError:
            sites = []
        for name in sites:
            path = os.path.join(sweep.sitetest_dir(), name)
            if os.path.isdir(path):
                # The folder is named www-reddit-com because a folder cannot
                # be called www.reddit.com on Windows without inviting
                # trouble. The row is about the site, so it says the site.
                row(f'site:{name}', name.replace('-', '.'),
                    'measured getting into this site', [path])

        # A folder of somebody's own is only a row once it is the one in use;
        # before that it is the button underneath, which opens a file dialog.
        if here.startswith('folder:'):
            folder = here[7:]
            row(here, os.path.basename(os.path.normpath(folder)) or folder,
                folder, [folder])

        keys = {r['key'] for r in rows}
        return {'ok': True, 'rows': rows,
                # A source whose folder has since gone reads as Everything
                # rather than as a name with nothing behind it.
                'source': here if here in keys else 'all'}

    def setSource(self, source=None):
        """Connect out of this pool from now on."""
        source = source or 'all'
        if source not in {r['key'] for r in self.sources()['rows']}:
            return {'ok': False, 'error': 'There is nothing in that one.'}

        folder = self._source_folder(source)
        if folder:
            if not os.path.isdir(folder):
                return {'ok': False, 'error': 'That folder is not there any '
                                              'more.'}
            self._engine.folder = folder
            self._settings['folder'] = folder
        elif source == 'all':
            # Back to the folder the app would have chosen for itself. Leaving
            # the last narrow choice as the primary would put it first in the
            # union - harmless for what is offered, misleading for what the
            # settings sheet says the folder is.
            self._engine.folder = paths.servers_dir()
            self._settings.pop('folder', None)

        self._settings['source'] = source
        self._settings.pop('folderIsSite', None)
        save_settings(self._settings)
        self._apply_sources()
        return {'ok': True, 'source': source,
                'folder': self._engine.folder,
                'folders': self._engine.sources(),
                'countries': self._engine.catalogue(),
                'serverCount': len(self._engine.servers())}

    def startSweep(self, folder=None):
        return self._sweep.start(
            self._engine, folder or self._engine.folder,
            lambda p: self._emit('Sweep', p), **self._sweep_choices())

    def cancelSweep(self):
        return self._sweep.cancel()

    # -- pinning them to real addresses ------------------------------------

    def _relay_port(self):
        """The port this app's own proxy answers on, while it is up - in
        proxy mode and as a tunnel alike. None when it is not connected."""
        try:
            return self._engine.port if self._engine.running() else None
        except Exception:
            return None

    def _apply_upstream(self):
        """Tell the fetchers which way Settings says to go out, and the
        engine whether the exits are reached that way too - the bolt's test
        has to ask them the way connecting will."""
        upstream.choose(self._settings.get('pinRoute', 'system'),
                        pin.clean_port(self._settings.get('pinPort')))
        # And through Relay itself first, whenever it is connected.
        upstream.relay_through(self._relay_port)
        info = self._engine.exit_info or {}
        if info.get('relayed') and self._engine.running():
            # A connection up through the relay by this PC's worker: its
            # exits are dialled through the server, the exit watch's race
            # included, whatever the person's own proxy setting says.
            return
        self._engine.via = self._upstream_via()

    def _upstream_via(self):
        """The proxy the exits are reached through, as (host, port), or None.

        None unless Settings says the proxy is for the connection too, and
        None for Direct. For System, whatever Windows is set to - except
        while that is this app itself, from the connection before: dialling
        the exit through our own worker is a loop, so the setting Windows
        had before we moved it is the one meant.
        """
        if self._settings.get('proxyUse') != 'all':
            return None
        route = self._settings.get('pinRoute', 'system')
        if route == 'proxy':
            found = ('127.0.0.1', pin.clean_port(self._settings.get('pinPort')))
        elif route != 'system':
            return None
        else:
            found = pin.system_proxy()
            if self._own_proxy(found):
                saved = self._sysproxy.stashed() or {}
                legacy = saved.get('legacy') or {}
                server = (legacy.get('ProxyServer')
                          if legacy.get('ProxyEnable') else None)
                found = pin.parse_proxy_server(server) if server else None
        # Relay's own port is a fine way out for lookups and sign-ins while it
        # is up, so Settings is allowed to name it. Not for the connection:
        # dialling the exit through the proxy that connecting is meant to
        # bring up is a loop, and it failed every Connect with "nothing is
        # listening on 127.0.0.1:8877" (2026-12-21). The exit is dialled
        # directly instead.
        return None if self._own_proxy(found) else found

    def _own_proxy(self, found):
        """Whether (host, port) is one of this app's own listeners: the main
        port, or one a second exit is set to, whether it is running or not."""
        if not found or found[0] not in ('127.0.0.1', 'localhost', '::1'):
            return False
        try:
            port = int(found[1])
        except (TypeError, ValueError):
            return False
        own = {int(self._engine.port)}
        try:
            own |= {int(s['port']) for s in self._multi.slots()}
        except Exception:
            pass
        return port in own

    def _pin_choices(self):
        """The four choices, and what they are when nobody has made them.

        Through a proxy on 10808 is the default because it is the one that
        works on the line this app exists for: direct DoH is the first thing
        a censored resolver takes away, and a person who could resolve
        directly would not be pinning anything.
        """
        return {'route': self._settings.get('pinRoute', 'system'),
                'port': pin.clean_port(self._settings.get('pinPort')),
                'max_ips': pin.clean_max_ips(self._settings.get('pinMaxIps')),
                'test': bool(self._settings.get('pinTest', True))}

    def _pin_folders(self):
        return (self._settings.get('pinFolder') or pin.source_dir(),
                self._settings.get('pinOut') or pin.out_dir())

    def pinPlan(self, folder=None, out=None, quick=False):
        """What is in the inbox, where it would go, and what would stop it.

        quick leaves out the one check that touches a socket - whether the
        proxy named is really listening. Right when the sheet opens and right
        before Start; wrong on every keystroke in the port field, which would
        make typing a port cost a second a digit.
        """
        was, into = self._pin_folders()
        choices = self._pin_choices()
        test = choices.pop('test')
        plan = self._pin.plan(folder or was, out or into, quick=quick,
                              **choices)
        # Not the resolver's business - it is either passed -NoTest or it is
        # not - but the page has a switch for it and has to draw it.
        plan['test'] = test
        # What the proxy above is for: the lookups and fetches only, or the
        # connection to the exit as well. Settings draws it beside the route.
        plan['use'] = ('all' if self._settings.get('proxyUse') == 'all'
                       else 'lookups')
        # Whether what comes out of a run is somewhere the app reads already.
        # It decides whether there is anything to offer afterwards: for the
        # default pinned/ the answer is no, the exits are in the list the
        # moment the run ends, and the button that used to be drawn there
        # took two other folders out of the list instead.
        plan['outIsStandard'] = self._standard_source(plan.get('out'))
        return plan

    def setPinRoute(self, route=None, port=None, maxIps=None, test=None,
                    use=None):
        """Kept between runs. Each argument left out is left alone, for the
        same reason the sweep's choices are: the page sends one change at a
        time, and resending the others from an answer still in flight is how
        a click puts something else back to what it was."""
        if route in pin.ROUTES:
            self._settings['pinRoute'] = route
            # Picked by hand: the setup leaves it alone from now on.
            self._settings.pop('pinRouteAuto', None)
        if port is not None:
            self._settings['pinPort'] = pin.clean_port(port)
        if maxIps is not None:
            self._settings['pinMaxIps'] = pin.clean_max_ips(maxIps)
        if test is not None:
            self._settings['pinTest'] = bool(test)
        if use in ('lookups', 'all'):
            self._settings['proxyUse'] = use
        save_settings(self._settings)
        self._apply_upstream()
        return self.pinPlan(quick=True)

    def pinForProvider(self, provider):
        """Point the pinning inbox at one provider's pile.

        What the card's Pin button presses before it moves you to the screen
        that runs it. The alternative was the folder picker, and knowing
        which of two folders to walk it to is exactly the knowledge somebody
        pressing a button called Pin does not have.
        """
        if provider == accounts.NORDVPN:
            return {'ok': False,
                    'error': 'NordVPN servers arrive pinned - there is '
                             'nothing to pin.'}
        if provider == accounts.FIREFOX:
            return {'ok': False,
                    'error': 'Firefox VPN servers arrive pinned - there is '
                             'nothing to pin.'}
        folder = (windscribe.CONFIG_DIR if provider == accounts.WINDSCRIBE
                  else pin.source_dir())
        if not sweep.configs_in(folder):
            return {'ok': False,
                    'error': f'Nothing waiting in {folder}.'}
        self._settings['pinFolder'] = folder
        self._choose_pin_route()
        save_settings(self._settings)
        return {'ok': True, **self.pinPlan()}

    def _choose_pin_route(self):
        """Settle how the setup's lookups go out, when nobody has chosen.

        The setup sheet has no route or port control, so when the route was
        never picked in Settings - or the last pick was this method's own -
        it is found out here, every time: DNS-over-HTTPS straight out, else
        whichever local proxy (v2rayN, Clash, Nekoray, Hiddify...) really
        carries a lookup, else Windows' own proxy setting as before. Kept
        where Settings shows it, marked as found rather than chosen, so a
        later setup asks again instead of holding on to a proxy that has
        since been closed.

        A route somebody picked is theirs and is left alone; the only guess
        made for it is the port, when they chose a proxy and never named
        one. Happ listens on 10808 and wants a password there; its HTTP port
        is 10809, and whichever port really carries a lookup is kept."""
        chosen = ('pinRoute' in self._settings
                  and not self._settings.get('pinRouteAuto'))
        if chosen:
            if (self._settings.get('pinRoute') == 'proxy'
                    and 'pinPort' not in self._settings):
                found = pin.find_port()
                if found:
                    self._settings['pinPort'] = found
            return True
        route, port = pin.auto_route(self._settings.get('pinPort')
                                     or pin.DEFAULT_PORT)
        self._settings['pinRoute'] = route or 'system'
        self._settings['pinRouteAuto'] = True
        if port:
            self._settings['pinPort'] = port
        _log_line('setup.log', 'lookups go '
                  + (route or 'by the Windows proxy setting')
                  + (f' (127.0.0.1:{port})' if port else ''))
        return bool(route)

    @staticmethod
    def _provider_of_folder(folder):
        """Which provider's download folder this is, or None."""
        try:
            here = os.path.normcase(os.path.abspath(folder or ''))
            for name, mine in ((accounts.SURFSHARK, pin.source_dir()),
                               (accounts.WINDSCRIBE, windscribe.CONFIG_DIR)):
                if here == os.path.normcase(os.path.abspath(mine)):
                    return name
        except (TypeError, ValueError):
            pass
        return None

    def setupDone(self, provider=None):
        """A setup that got to the end: fetched and pinned. Stamped so it
        can be said when, and written to setup.log."""
        if provider not in accounts.PROVIDERS:
            return {'ok': False}
        done = self._settings.get('setupAt')
        done = dict(done) if isinstance(done, dict) else {}
        done[provider] = int(time.time())
        self._settings['setupAt'] = done
        save_settings(self._settings)
        _log_line('setup.log', f'{provider}: finished')
        return {'ok': True, 'at': done[provider]}

    def logSetup(self, provider=None, why=None):
        """A setup that did not finish, written down. The sheet shows one
        sentence and then it is gone; without this a setup that fails once
        and works on Try again leaves nothing to say which step it was. The
        route in use goes with it - most of what decides whether a lookup
        can work."""
        _log_line('setup.log',
                  f'{provider or "?"}: {str(why or "no reason given")[:600]} '
                  f'[route={self._settings.get("pinRoute", "-")} '
                  f'port={self._settings.get("pinPort", "-")} '
                  f'auto={bool(self._settings.get("pinRouteAuto"))}]')
        return {'ok': True}

    def choosePinFolder(self):
        """Where the files you downloaded are."""
        was, _ = self._pin_folders()
        picked = self._ask_for_folder(was)
        if not isinstance(picked, str):
            return picked
        if not sweep.configs_in(picked):
            return {'ok': False,
                    'error': 'No .ovpn files in that folder, so there is '
                             'nothing to pin.'}
        self._settings['pinFolder'] = picked
        save_settings(self._settings)
        return {'ok': True, **self.pinPlan()}

    def choosePinOut(self):
        """And where the pinned copies should land. Allowed to be empty -
        that is the normal case, and the run is what fills it."""
        _, into = self._pin_folders()
        picked = self._ask_for_folder(into)
        if not isinstance(picked, str):
            return picked
        self._settings['pinOut'] = picked
        save_settings(self._settings)
        return {'ok': True, **self.pinPlan()}

    def _ask_for_folder(self, start):
        """The picker, and the two ways it does not give you a folder.

        Returns the path, or the answer to hand straight back to the page -
        which is what lets the two callers above be four lines each.
        """
        try:
            picked = self._window.create_file_dialog(
                webview.FOLDER_DIALOG, directory=start if os.path.isdir(start)
                else paths.DATA_DIR)
        except Exception as e:
            return {'ok': False, 'error': f'Could not open the folder picker: {e}'}
        if not picked:
            return {'ok': False}
        return picked[0] if isinstance(picked, (list, tuple)) else picked

    def startPin(self, route=None):
        """Start a pin run with the saved choices - or, with route
        'direct', this one run straight out: what the page offers when the
        proxy the choices name is not answering. The saved route stays."""
        was, into = self._pin_folders()
        choices = self._pin_choices()
        if route == 'direct':
            choices['route'] = 'direct'

        def progress(p):
            # A finished run may have created a folder that was not there
            # when the sources were worked out. pinned/ is in SERVER_DIRS but
            # _apply_sources only lists it when it exists, and the first pin
            # run is what makes it exist - so without this the engine goes on
            # reading the same folders it read at startup, and everything
            # just written is invisible until the app is restarted. That is
            # what left Windscribe greyed out saying "none pinned" straight
            # after pinning it.
            try:
                if isinstance(p, dict) and p.get('phase') == 'finished':
                    self._apply_sources()
                    self._sync_providers()
                    # A run that pinned a provider's own folder is that
                    # provider set up, whichever screen started it.
                    who = self._provider_of_folder(was)
                    if who and p.get('written') and not p.get('error'):
                        self.setupDone(who)
            except Exception as e:
                _log_line('setup.log', f'refreshing the server list after '
                                       f'pinning failed: {e}')
            finally:
                self._emit('Pin', p)

        return self._pin.start(was, into, progress, **choices)

    def cancelPin(self):
        return self._pin.cancel()

    def usePinnedFolder(self, folder=None):
        """Connect through what was just pinned. The same move as picking a
        site's folder, and the same guard on it."""
        _, into = self._pin_folders()
        return self.useSiteFolder(folder or into)

    # -- which of them answer, and how fast --------------------------------

    def _pool_for(self, code):
        """The exits behind one row of the list.

        Same shapes exitsIn takes and the same parsing, because the row that
        opens a list of exits and the row that tests them are the same row: a
        country, a city inside one, either of those narrowed to a provider,
        or a single file.
        """
        code = code or ''
        if code == 'quick':
            # Testing servers: every exit there is. A handshake each, and
            # nothing is signed in to, so the whole list is a fair thing to ask.
            return list(self._engine.servers())
        if code.startswith('file:'):
            name = code[5:]
            return [s for s in self._engine.servers() if s.file == name]
        where, _, via = code.partition(':')
        city = None
        if '/' in where:
            where, city = where.split('/', 1)
        notes = windscribe.meta() if city else {}
        out = []
        for s in self._engine.servers():
            if where and s.country != where:
                continue
            if via and s.provider != via:
                continue
            if city and not self._engine.in_city(s, city, notes):
                continue
            out.append(s)
        return out

    def _quick_pool(self):
        """One exit per country: enough to put a time on every row of the
        list, at a fraction of the cost of asking every exit - a few hundred
        handshakes in a burst is what this line starts dropping, and what a
        provider may read as one address hammering its logins.

        The one asked is the one most likely to stand for its country: the
        last to answer, else one never tried, else the first.
        """
        found = self._engine.fresh_reach()
        best = {}
        for s in self._engine.servers():
            rec = found.get(s.file)
            rank = 1 if rec is None else (2 if rec.get('ok') else 0)
            if s.country not in best or rank > best[s.country][0]:
                best[s.country] = (rank, s)
        return [s for _, s in best.values()]

    def quickTest(self):
        """Testing servers: which exits answer on this line, and how long a
        handshake takes. The whole list, no account asked.

        The first half of a pair. The bolt on a country is the second: it
        signs in to get the real ping, and only to what this found alive.

        Only while disconnected. Through a connection, every exit would be
        timed from wherever it comes out, which says nothing about this line.
        With the relay on it is asked from the server, through the relay's
        own client rather than the connection - so connected is fine then.
        """
        if self._engine.running() and not self._relay_on():
            return {'ok': False,
                    'error': "Disconnect first: through a connection, the "
                             "times would be the connection's."}
        return self.testReach('quick')

    def setAutoQuick(self, on=True):
        """Whether opening the list times a stale one on its own."""
        self._settings['autoQuick'] = bool(on)
        save_settings(self._settings)
        return {'ok': True, 'autoQuick': bool(on)}

    def testReach(self, code=None):
        """Ask the exits behind one row whether they take the credentials.

        The one thing the app could never say. An exit filtered on this line
        looks exactly like one that is merely slow, and the only way to tell
        them apart is to ask - which the connect race does every time and
        then throws away. This asks once and keeps the answer.

        One row at a time, and that is the whole of the change. Asking all
        four hundred was a single button in the header, and it was the wrong
        shape twice over: nobody wants to know about ninety countries, and a
        run that long is where the line starts dropping connections and the
        answers stop being about the exits - see _second_look. A country is
        twenty addresses and four seconds, and it is the country somebody was
        already looking at.
        """
        if self._testing:
            return {'ok': False, 'error': 'busy'}

        pool = self._pool_for(code)
        if not pool:
            return {'ok': False, 'error': 'Nothing to test.'}
        relayed = self._relay_on()
        self._sync_vantage()
        only = {s.file for s in pool}
        quick = code == 'quick'
        self._testing = True
        before = self._engine.via

        def work():
            try:
                # The whole list is the gentle run: fewer at once, shorter
                # waits, so a minute of it does not read as an attack.
                # And the handshake-only kind, because nothing is signed in to.
                kw = {'width': 24, 'timeout': 3.5, 'check': 'tls'} if quick else {}
                if relayed and not quick:
                    # And whether each carries an upload from there: from
                    # the server, some exits answer at 186 ms and move
                    # nothing (engine._carry_pass).
                    kw['carry'] = True
                if relayed:
                    # From the server: every exit is dialled through the
                    # relay port that leaves there, so the time, the
                    # handshake and the sign-in are the server's. The
                    # handshake has the Shadowsocks leg in front of it, so
                    # the waits are a little longer.
                    if quick:
                        kw['timeout'] = 6
                    try:
                        self._engine.via = self._relay_via()
                    except tunnel.ClientBlocked as e:
                        raise RuntimeError(
                            f'Windows security blocked '
                            f'{os.path.basename(e.exe)}, so the relay could '
                            'not start and nothing could be tested '
                            'through it.') from e
                    except Exception as e:
                        raise RuntimeError('Your relay did not come up, so '
                                           'nothing could be tested through '
                                           f'it: {_relay_said(e)}') from e
                else:
                    # The way connecting would go, asked fresh for the same
                    # reason connect() asks it.
                    self._engine.via = self._upstream_via()
                out = self._engine.test_reach(
                    lambda p: self._emit('Reach', p), only=only,
                    per_provider=engine.clean_per_provider(
                        self._settings.get('reachPerProvider',
                                           engine.REACH_PER_PROVIDER)),
                    **kw)
                if quick and not out.get('cancelled'):
                    self._settings[self._quick_key()] = int(time.time())
                    save_settings(self._settings)
                    out['quickAt'] = self._settings[self._quick_key()]
                # Moved out of the way of `ok`, which every call in this
                # class uses for "the call worked" and which was being set
                # over the top of it here - so the count reached the page as
                # `true`, printed itself as "true of 37 answered", and left
                # the test that names a credential problem reading !true.
                out['answered'] = out.pop('ok', 0)
                out['ok'] = True
                out['code'] = code
                out['relay'] = relayed
                out['countries'] = self._engine.catalogue()
                self._emit('ReachDone', out)
            except Exception as e:
                self._emit('ReachDone',
                           {'ok': False, 'code': code, 'error': str(e)})
            finally:
                self._testing = False
                if relayed:
                    # Back to how the connection that is up dials, which
                    # the exit watch's race uses between tests.
                    self._engine.via = before

        threading.Thread(target=work, daemon=True).start()
        return {'ok': True, 'total': len(only), 'relay': relayed}

    def cancelReach(self):
        self._engine.cancelled.set()
        return {'ok': True}

    # -- taking the dead ones out, on purpose ------------------------------

    def _dead(self):
        """The exits the last test refused, by filename.

        `ok is False` and nothing else. `ok is None` is what _second_look
        leaves on an exit it asked twice and could not judge, and treating
        "we could not tell" as "it is dead" is how one bad thirty seconds on
        this line used to cost a provider its whole fleet.
        """
        # Nor a refusal of the account: that is a fact about the credential,
        # and the exit that turned one account away may let the next one in.
        # Offering to delete it for that was offering to delete the fleet
        # every time an account went bad.
        # And from this line, never the relay's: an exit the server cannot
        # reach can be one this PC reaches in half a second.
        return {f: rec for f, rec in self._engine.fresh_reach(here=True).items()
                if rec.get('ok') is False
                and engine.REFUSED not in (rec.get('why') or '')}

    def deadExits(self):
        """What would go, where from, and why - without anything going.

        The header button opens this and nothing else. Every folder holding a
        copy is offered separately, including pinned/, because the folders
        mean different things: one says these connected once, one holds the
        only copy there is. Which of them to take a config out of is a
        judgement, so it is asked rather than assumed.
        """
        dead = self._dead()
        if not dead:
            return {'ok': True, 'folders': [], 'exits': [], 'shelved': [],
                    'aside': sum(s['count']
                                 for s in dropped.shelved().values())}
        by_base = {sweep.base_name(f): rec for f, rec in dead.items()}
        folders = dropped.folders_holding(set(by_base), self._engine.sources())
        notes = windscribe.meta()

        # One row per file per folder: the same exit in success\ and in
        # pinned\ is two files, and the sheet has to be able to say that one
        # of them is being taken and the other left.
        seen = {}
        for s in self._engine.scan():
            seen.setdefault(sweep.base_name(s.file), s)
        rows = []
        for folder in folders:
            for name in folder['files']:
                base = sweep.base_name(name)
                s = seen.get(base)
                # Whichever copy was the tested one carries the verdict; the
                # others are the same config under another name, and inherit
                # it through the base they share.
                rec = by_base.get(base) or {}
                rows.append({
                    'file': name,
                    'folder': folder['path'],
                    'tag': folder['tag'],
                    'country': s.country if s else '',
                    'city': (self._engine.city_of(s, notes)[1] if s else ''),
                    'provider': s.provider if s else '',
                    'ip': rec.get('ip', ''),
                    'why': rec.get('why', ''),
                    'at': rec.get('at'),
                })
        shelves = dropped.shelved()
        return {'ok': True,
                'folders': [{k: v for k, v in f.items() if k != 'files'}
                            for f in folders],
                'exits': rows,
                # Exits, not rows. The same config in two folders is two
                # files and one exit, and the header says how many stopped
                # answering - which is a fact about exits.
                'dead': len({sweep.base_name(r['file']) for r in rows}),
                'shelved': sorted(shelves.values(),
                                  key=lambda x: x['label']),
                'aside': sum(s['count'] for s in shelves.values())}

    def dropExits(self, folders=None):
        """Move the dead ones out of the folders that were ticked.

        Only folders deadExits() just offered, and only the files it named.
        A path arriving from the page that is not on that list is refused
        rather than acted on - this is the one call in here that moves
        somebody's configs about, and "whatever the page said" is not a good
        enough reason to.
        """
        wanted = {os.path.normcase(os.path.abspath(f))
                  for f in (folders or []) if f}
        if not wanted:
            return {'ok': False, 'error': 'Nothing was ticked.'}

        dead = self._dead()
        # By base name, so the reason is found for the pinned copy of an exit
        # as well as for the timed one the verdict was written against.
        why = {sweep.base_name(f): (rec.get('why') or '')
               for f, rec in dead.items()}
        offered = dropped.folders_holding(set(why), self._engine.sources())

        moved, failed, folders_done = [], [], []
        for folder in offered:
            if os.path.normcase(folder['path']) not in wanted:
                continue
            went, stuck = dropped.put_aside(folder['path'], folder['files'],
                                            why)
            moved += went
            failed += stuck
            if went:
                folders_done.append(folder['label'])
        if not moved and not failed:
            return {'ok': False, 'error': 'Those folders hold none of them '
                                          'any more.'}
        return {'ok': True, 'moved': len(moved), 'failed': len(failed),
                'folders': folders_done,
                'countries': self._engine.catalogue(),
                'serverCount': len(self._engine.servers())}

    def restoreDropped(self, tags=None):
        """Put them back where they came from."""
        back, stuck = dropped.put_back(tags or None)
        if not back and not stuck:
            return {'ok': False, 'error': 'There is nothing set aside.'}
        return {'ok': True, 'back': len(back), 'stuck': len(stuck),
                'countries': self._engine.catalogue(),
                'serverCount': len(self._engine.servers())}

    def exitsIn(self, country, provider=None):
        """The individual exits behind one country or city, with their times."""
        where, _, via = (country or '').partition(':')
        city = None
        if '/' in where:
            where, city = where.split('/', 1)
        return {'ok': True,
                'exits': self._engine.exits(where, provider or via or None,
                                            city)}

    # -- export for phones ----------------------------------------------

    def _export_pool(self):
        """Every pinned server of both providers, whatever the picker is
        showing: a provider switched off in Accounts, a single folder chosen
        as the source or the favourites view are about what this PC connects
        through, not about what can be handed to a phone."""
        folders = list(self._engine.sources())
        for name in paths.SERVER_DIRS:
            path = os.path.join(paths.DATA_DIR, name)
            if os.path.isdir(path) and path not in folders:
                folders.append(path)
        return self._engine.scan(folders)

    # -- multi connection ----------------------------------------------------

    def _find_server(self, file):
        """A config by its file name, out of every pinned folder. The scan is
        kept for a few seconds: the Multi connection screen asks about each
        row every second and a half, and fifteen hundred files read that
        often would be most of what the app does."""
        at, by_file = self._pool_cache
        if time.time() - at > 10 or file not in by_file:
            by_file = {s.file: s for s in self._export_pool()}
            self._pool_cache = (time.time(), by_file)
        return by_file.get(file)

    def _multi_ports(self):
        try:
            return self._multi.ports()
        except Exception:
            return set()

    @staticmethod
    def _multi_refused(e):
        return {'ok': False, 'error': str(e), 'field': getattr(e, 'field', None)}

    def multiList(self):
        """The servers to pick from (the same rows as the export screen) and
        the list as it stands."""
        got = self.exportList()
        return {'ok': True, 'max': multi.MAX_SLOTS, 'rows': got['rows'],
                'slots': self._multi.status(), 'mainPort': self._engine.port,
                'relay': self._relay_brief()}

    def multiStatus(self):
        return {'ok': True, 'slots': self._multi.status(),
                'mainPort': self._engine.port}

    def multiAdd(self, file, port=None, relay=False):
        try:
            slot = self._multi.add(file, port, relay=bool(relay))
        except multi.Refused as e:
            return self._multi_refused(e)
        return {'ok': True, 'slot': slot, 'slots': self._multi.status()}

    def multiPort(self, old, new):
        try:
            port = self._multi.set_port(old, new)
        except multi.Refused as e:
            return self._multi_refused(e)
        return {'ok': True, 'port': port, 'slots': self._multi.status()}

    def multiRelay(self, port, on):
        """Whether that port reaches its exit through the relay."""
        try:
            self._multi.set_relay(port, bool(on))
        except multi.Refused as e:
            return self._multi_refused(e)
        return {'ok': True, 'slots': self._multi.status()}

    def _multi_via_relay(self):
        """The relay's port that exits at the server, up: what a Multi
        connection port dials its own exit through when it goes by the
        relay. Each port keeps its own exit - the server only carries it."""
        try:
            client = self._relay_client()
            client.start()
        except tunnel.ClientBlocked as e:
            raise multi.Refused(f'Windows security blocked {os.path.basename(e.exe)}, '
                                'so the relay could not start.')
        except Exception as e:
            raise multi.Refused(f'Your relay did not come up: {_relay_said(e)}.')
        return ('127.0.0.1', tunnel.PORTS['single'])

    def multiRemove(self, port):
        try:
            self._multi.remove(port)
        except multi.Refused as e:
            return self._multi_refused(e)
        return {'ok': True, 'slots': self._multi.status()}

    def multiStart(self, port):
        try:
            self._multi.start(port)
        except multi.Refused as e:
            return {**self._multi_refused(e), 'slots': self._multi.status()}
        return {'ok': True, 'slots': self._multi.status()}

    def multiStop(self, port):
        self._multi.stop(port)
        return {'ok': True, 'slots': self._multi.status()}

    def multiStopAll(self):
        self._multi.stop_all()
        return {'ok': True, 'slots': self._multi.status()}

    def exportList(self):
        """Every pinned server, for the export screen to tick from: the same
        rows the picker's server list shows, one country at a time, with the
        country put on each so the page can flag and name it. A config not
        pinned to an address is left out - a phone given only the name would
        look it up on a line that answers with the wrong address."""
        pool = self._export_pool()
        rows = []
        for cc in sorted({s.country for s in pool}):
            for r in self._engine.exits(cc, pool=pool):
                if r.get('ip'):
                    rows.append({**r, 'country': cc})
        return {'ok': True, 'max': phoneexport.MAX_SERVERS, 'rows': rows,
                'relay': self._relay_brief()}

    def _relay_brief(self):
        """What Export and Multi need to know about the relay, and nothing
        secret: whether there is one, where, and whether a phone can use it
        (only over Shadowsocks: a phone has no client for the WebSocket)."""
        st = self._settings
        ss = st.get('relaySs') if isinstance(st.get('relaySs'), dict) else None
        return {'hasKey': bool(st.get('relayHost')), 'host': st.get('relayHost', ''),
                'ss': bool(ss), 'on': self._relay_on()}

    def exportConfigs(self, files, name, through=None):
        """Write the chosen servers (at most twelve) into one sing-box .json
        for a phone, where Windows' own Save dialog says, under the name
        given. See phoneexport.py for the file and the limit."""
        try:
            stem = phoneexport.clean_name(name)
        except phoneexport.Invalid as e:
            return {'ok': False, 'error': str(e), 'field': 'name'}
        files = [f for f in dict.fromkeys(files or []) if isinstance(f, str)]
        if not files:
            return {'ok': False, 'error': 'Choose at least one server.'}
        if len(files) > phoneexport.MAX_SERVERS:
            return {'ok': False, 'error': f'At most {phoneexport.MAX_SERVERS} '
                                          'servers in one file.'}
        by_file = {s.file: s for s in self._export_pool()}
        exits, servers = [], []
        for f in files:
            s = by_file.get(f)
            if s is None:
                return {'ok': False, 'error': f'{f} is no longer in the list. '
                                              'Open the screen again.'}
            if s.provider == accounts.FIREFOX:
                # Its pass is a bearer token renewed every few minutes, and
                # a phone's file (or the relay, for "through") can only hold
                # a username and password sent as Basic: it would be refused
                # from the start, or ten minutes later.
                return {'ok': False, 'error': f"{f} is Firefox VPN, which "
                        "can't be put in a phone's file: its pass runs out in "
                        'minutes. Leave it out.'}
            try:
                ip, host = engine.px.read_config(s.path)
            except SystemExit:
                return {'ok': False, 'error': f'{f} could not be read.'}
            if not host:
                return {'ok': False, 'error': f'{f} has no server name to '
                                              'check its certificate against.'}
            try:
                user, password = engine.Engine.read_auth(
                    self._engine.auth_file_for(s))
            except RuntimeError:
                who = accounts.LABELS.get(s.provider, s.provider)
                return {'ok': False, 'error': f'There is no {who} account signed '
                                              f'in to open {f} with.'}
            exits.append({'ip': ip, 'name': host, 'user': user,
                          'password': password,
                          'port': paths.exit_port(host)})
            servers.append(s)
        relay = None
        if through == 'relay':
            st = self._settings
            ss = st.get('relaySs') if isinstance(st.get('relaySs'), dict) else None
            if not st.get('relayHost'):
                return {'ok': False, 'error': 'No relay key is saved. Add one in '
                                              'Settings → Upstream relay server.'}
            if not ss:
                return {'ok': False, 'error': "Your relay's key has no "
                        'Shadowsocks, and a phone can only reach a relay over '
                        'Shadowsocks. Set it up on the server and save the new key.'}
            relay = ss
        else:
            config = phoneexport.build(exits)
        try:
            picked = self._window.create_file_dialog(
                webview.SAVE_DIALOG,
                directory=os.path.join(os.path.expanduser('~'), 'Downloads'),
                save_filename=stem + '.json',
                # Letters, digits and spaces only before the bracket:
                # pywebview refuses "sing-box" for its hyphen.
                file_types=('Sing box config (*.json)',))
        except Exception as e:
            return {'ok': False, 'error': f'Could not open the Save dialog: {e}'}
        if not picked:
            return {'ok': False, 'cancelled': True}
        path = picked if isinstance(picked, str) else picked[0]
        if not path.lower().endswith('.json'):
            path += '.json'
        persisted = None
        if relay:
            # After the dialog, so a Cancel leaves the server as it was.
            try:
                slots, persisted = self._export_slots(servers, exits, relay)
                config = phoneexport.build_slots(slots)
            except (RuntimeError, OSError) as e:
                return {'ok': False, 'error': str(e)}
        try:
            phoneexport.write(path, config)
        except OSError as e:
            return {'ok': False, 'error': f'Could not write {path}: {e}'}
        self._last_export = path
        return {'ok': True, 'path': path, 'count': len(exits),
                'relay': bool(relay), 'persisted': persisted}

    def _export_password(self):
        """The Shadowsocks password of the server's export ports: worked out
        from the key's API password, the same way on every device with the
        key (mobile/core ExportPassword), so a slot the phone set and this
        PC reuses - or the other way round - keeps the password the first
        file holds. Not the key's Shadowsocks password: the file goes to
        other people, and that one opens the ports this PC uses, one of them
        leaving by whichever exit, with whichever account, it last used."""
        return export_password(self._settings.get('relayApiPassword', ''))

    def _export_slots(self, servers, exits, ss):
        """A slot on the relay server for each exit (tunnel.Tunnel.set_slot),
        after asking each exit from the server, with its account, what the
        slot will ask it: a node whose exit the server cannot reach, or
        whose account the exit turns away, is a node that never connects.
        2026-12-16: a Surfshark slot set with a password the account no
        longer had came up on the server, listened, and cut every
        connection. An exit that already has a slot keeps it, so a file
        made earlier goes on working. Returns (slots for build_slots,
        whether the server saved them to survive a restart)."""
        def ask(pair):
            s, e = pair
            path = self._engine.auth_file_for(s)
            return self._engine.ask_exit(
                s, {path: (e['user'], e['password'])}, RELAY_CHECK_WAIT)

        try:
            client = self._relay_client()
            before = self._engine.via
            try:
                self._engine.via = self._relay_via()
                # A sign-in each, from the server: a few at a time, so the
                # provider does not read it as one address hammering logins.
                with cf.ThreadPoolExecutor(
                        max_workers=min(len(servers), EXPORT_ASK_WIDTH)) as ex:
                    got = list(ex.map(lambda pr: _try(ask, pr),
                                      zip(servers, exits)))
            finally:
                self._engine.via = before
        except tunnel.ClientBlocked as e:
            raise RuntimeError(f'Windows security blocked '
                               f'{os.path.basename(e.exe)}, so your relay '
                               'could not be asked.') from e
        except RuntimeError as e:
            raise RuntimeError(f'Your relay did not come up: '
                               f'{_relay_said(e)}.') from e
        refused = [s.file.split('_')[0] for s, (_, err) in zip(servers, got)
                   if err and engine.REFUSED in str(err)]
        if refused:
            one = len(refused) == 1
            raise RuntimeError(
                f"{', '.join(refused)} turned the account away - its saved "
                'password is not one the provider takes any more. Sign in '
                f"again in Accounts, or leave {'it' if one else 'them'} out.")
        dead = [s.file.split('_')[0] for s, (_, err) in zip(servers, got) if err]
        if dead:
            one = len(dead) == 1
            raise RuntimeError(
                f"Your server can't reach {', '.join(dead)} - from there "
                f"{'it does' if one else 'they do'} not complete a handshake. "
                f"Leave {'it' if one else 'them'} out, or export Straight.")
        try:
            have = client.slots()
            used = set(have.values())
            out = []
            password = self._export_password()
            for s, e in zip(servers, exits):
                k = have.get(s.file)
                if k is None:
                    k = next((i for i in range(1, tunnel.SLOT_MAX + 1)
                              if i not in used), None)
                    if k is None:
                        raise RuntimeError(
                            f'All {tunnel.SLOT_MAX} export places on your '
                            'server are taken by other exits.')
                    used.add(k)
                port = client.set_slot(k, e['ip'], e['user'], e['password'],
                                       s.file, e['port'], ss['method'],
                                       password, host=e['name'])
                out.append({'tag': phoneexport.tag_for(e['name'], e['ip']),
                            'server': self._settings['relayHost'],
                            'port': port, 'method': ss['method'],
                            'password': password})
        except (RuntimeError, OSError) as e:
            raise RuntimeError('Your relay would not take the exits: '
                               f'{_relay_said(e)}.') from e
        try:
            client.persist()
            persisted = True
        except Exception:
            persisted = False
        return out, persisted

    def showExport(self):
        """Show the file just written in its folder. Only that one: the page
        never hands a path in."""
        path = getattr(self, '_last_export', None)
        if not path or not os.path.isfile(path):
            return {'ok': False, 'error': 'The file is not there any more.'}
        import subprocess
        try:
            subprocess.Popen(['explorer', '/select,', path])
        except OSError as e:
            return {'ok': False, 'error': str(e)}
        return {'ok': True}

    # -- the ones worth keeping ------------------------------------------

    def favourites(self):
        return {'ok': True, 'codes': self._settings.get('favourites') or []}

    def toggleFavourite(self, code):
        """Star a place, or unstar it.

        Kept as picker codes rather than as countries, so that whatever can
        be picked can be starred: a country, a city inside it, one provider's
        share of a country, or a single exit. They are the same strings the
        connect button already understands, which is what stops a favourite
        meaning something the app cannot act on.
        """
        codes = list(self._settings.get('favourites') or [])
        if code in codes:
            codes.remove(code)
            on = False
        else:
            codes.append(code)
            on = True
        self._settings['favourites'] = codes
        save_settings(self._settings)
        self._retray()
        out = {'ok': True, 'codes': codes, 'on': on}
        # Looking at the favourites, the list is the favourites: it changes
        # with them. With none left, the list goes back to everything.
        if self._source() == 'starred':
            if not codes:
                return {**out, **self.setSource('all')}
            self._apply_sources()
            out.update({'source': 'starred',
                        'countries': self._engine.catalogue(),
                        'serverCount': len(self._engine.servers())})
        return out

    SORTS = ('ping', 'name', 'load')

    def _sort_by(self):
        """The saved order; fastest first when nothing has been chosen.

        Fastest first went once, because it needed every country timed and
        timing every country was a burst of logins on each account. It is
        back because Testing servers now times one exit per country with a
        handshake alone - nothing signed in to - and the list moves into
        that order when a run ends."""
        kind = self._settings.get('sortBy')
        if kind is None:
            return 'ping'
        return kind if kind in self.SORTS else 'name'

    def setSort(self, kind=None):
        """How the list is ordered. Answering-first stays underneath every
        one of them: a blocked exit is not a good answer to "sort by name"
        either."""
        kind = kind if kind in self.SORTS else 'name'
        self._settings['sortBy'] = kind
        save_settings(self._settings)
        return {'ok': True, 'sortBy': kind}

    def setReachPerProvider(self, n=None):
        """How many exits of one provider a test asks at once. Each ask is
        a login with that provider's account; see engine.REACH_PER_PROVIDER.
        Read by the next test, so a run already going keeps its own."""
        n = engine.clean_per_provider(n)
        self._settings['reachPerProvider'] = n
        save_settings(self._settings)
        return {'ok': True, 'reachPerProvider': n}

    def setNordPerCity(self, n=None):
        """How many of each city's NordVPN servers Get servers keeps: any
        number, or 0 for all of them. Read by the next fetch; what is on disk
        now is left as it is until then."""
        n = nordvpn.clean_per_city(n)
        self._settings['nordPerCity'] = n
        save_settings(self._settings)
        return {'ok': True, 'nordPerCity': n}

    def whatsNew(self, fresh=False):
        """What changed since the last version this copy showed the person,
        for the window opened once after an update (whatsnew.py).

        `fresh` is a first run, which has nothing to catch up on: it only
        records the version, so the next update starts from here. Anything
        else is shown once - it is recorded as seen as it is handed out, so
        closing the window any way at all does not bring it back."""
        import whatsnew
        current = app_version()
        if whatsnew.updates.parse(current) is None:
            return {'ok': True, 'entries': [], 'version': current}
        seen = self._settings.get('seenVersion')
        found = [] if fresh else whatsnew.pick(
            whatsnew.load(paths.WHATSNEW_JSON), 'desktop', seen, current)
        if seen != current:
            self._settings['seenVersion'] = current
            save_settings(self._settings)
        return {'ok': True, 'entries': found, 'version': current}

    def markIntroSeen(self):
        """The intro is shown once, the first time this copy opens."""
        self._settings['introSeen'] = True
        save_settings(self._settings)
        return {'ok': True}

    def setTheme(self, key='midnight'):
        """One of the nine themes the Android app has."""
        known = ('midnight', 'graphite', 'black', 'ocean', 'forest', 'plum',
                 'ember', 'slate', 'white')
        key = key if key in known else 'midnight'
        self._settings['theme'] = key
        save_settings(self._settings)
        menu_theme(key)
        return {'ok': True, 'theme': key}

    ORB_MOTIONS = ('float', 'spin', 'pulse', 'liquid', 'sway', 'still')

    def _orb_motion(self):
        kind = self._settings.get('orbMotion')
        return kind if kind in self.ORB_MOTIONS else 'still'

    def notify(self, text='', title=''):
        """An error, shown as a Windows notification as well as in the
        page's messages. The same words within half a minute are shown once:
        a retry loop failing every few seconds should not be a stream of
        pop-ups."""
        text = str(text or '').strip()
        if not text:
            return {'ok': False}
        now = time.time()
        last = getattr(self, '_notified', None)
        if last and last[0] == text and now - last[1] < 30:
            return {'ok': True, 'shown': False}
        self._notified = (text, now)
        shown = bool(self._tray and self._tray.notify(text, title or f'{APP_NAME}: something went wrong'))
        return {'ok': True, 'shown': shown}

    def openPlace(self, which):
        """Open the app folder, the data folder, or show the log in its
        folder - the About screen's rows."""
        waiting, pinned = self._pin_folders()
        places = {'app': paths.APP_DIR, 'data': paths.DATA_DIR,
                  'log': os.path.join(paths.STATE_DIR, 'proxy.log'),
                  'servers': self._engine.folder,
                  'waiting': waiting, 'pinned': pinned}
        path = places.get(which)
        if not path:
            return {'ok': False, 'error': 'Nothing by that name.'}
        try:
            if which == 'log':
                if not os.path.isfile(path):
                    return {'ok': False, 'error': 'No log yet - it starts with the first connection.'}
                subprocess.Popen(['explorer', '/select,', path])
            else:
                if not os.path.isdir(path):
                    return {'ok': False, 'error': f'{path} does not exist yet.'}
                os.startfile(path)
        except OSError as e:
            return {'ok': False, 'error': str(e)}
        return {'ok': True}

    def splitIranList(self):
        """The Iran preset as it is written, for the list that can take
        lines out of it."""
        d, r = split.iran_lists()
        return {'ok': True, 'domains': d, 'ranges': r}

    def _failover(self):
        got = self._settings.get('failover')
        got = got if isinstance(got, dict) else {}
        return {p: bool(got.get(p, True)) for p in accounts.PROVIDERS}

    def setFailover(self, provider, on=True):
        """Whether a provider's next account is tried when the one in use
        is turned away."""
        if provider not in accounts.PROVIDERS:
            return {'ok': False, 'error': 'No such provider.'}
        got = self._failover()
        got[provider] = bool(on)
        self._settings['failover'] = got
        save_settings(self._settings)
        return {'ok': True, 'failover': got}

    def _mark_active(self, provider, verdict):
        """Put the servers' verdict on the account of that provider in use."""
        try:
            account = accounts.active(provider)
            if account:
                accounts.mark_health(account['id'], verdict)
        except Exception:
            pass

    def _note_health(self, error):
        """What a failed connect says about the accounts in use.

        Refused everywhere is the account; refused here but taken elsewhere
        is the account being fine. Anything else says nothing about it."""
        said = str(error)
        refused = getattr(self._engine, 'refused_by', None) or {}
        verdict = ('refused' if said.startswith('credentials-refused')
                   else 'ok' if said.startswith('place-refused') else None)
        if verdict:
            for provider in refused:
                self._mark_active(provider, verdict)

    def _next_account(self, error, tried):
        """After a connect failed because the account was turned away: put
        another account of the provider that refused in use, and say which.
        None when there is nothing else to try."""
        if 'credentials-refused' not in str(error):
            return None
        refused = getattr(self._engine, 'refused_by', None) or {}
        order = sorted(refused, key=lambda p: -refused[p])
        wants = self._failover()
        for provider in order:
            if provider not in accounts.PROVIDERS or not wants.get(provider):
                continue
            for spare in accounts.spares(provider, skip=tried):
                tried.add(spare['id'])
                if provider == accounts.WINDSCRIBE:
                    plan = spare.get('plan')
                    # Known to be used up, or on the other list's servers
                    # from the ones on disk: either is a spare every exit
                    # here would turn away, and trying it costs a full race.
                    if windscribe.limit_said(plan) or (
                            plan and windscribe.tier_of(plan)
                            != windscribe.fleet_tier()):
                        continue
                accounts.activate(spare['id'])
                if self._write_active(spare) is None:
                    return spare
        return None

    def setOrbMotion(self, kind='still'):
        """How the orb on the home screen moves; still, with a light passing
        over it, unless chosen otherwise."""
        kind = kind if kind in self.ORB_MOTIONS else 'still'
        self._settings['orbMotion'] = kind
        save_settings(self._settings)
        return {'ok': True, 'orbMotion': kind}

    def setOrbColors(self, kind='signal'):
        """Traffic light or the desktop's own lavender and teal."""
        kind = kind if kind in ('signal', 'desktop') else 'signal'
        self._settings['orbColors'] = kind
        save_settings(self._settings)
        return {'ok': True, 'orbColors': kind}

    def setKeepOnClose(self, on=False):
        self._settings['keepOnClose'] = bool(on)
        save_settings(self._settings)
        return {'ok': True, 'keepOnClose': bool(on)}

    def remember(self, code):
        self._settings['picked'] = code
        save_settings(self._settings)
        self._retray()
        return {'ok': True}

    def status(self):
        return self._engine.status()

    # -- the upstream relay: your own server between this line and the exit --
    #
    # A server set up with tunnel/install-server.sh, described by the
    # relay:// key it printed. With the relay on, a connection goes from here
    # to that server over Shadowsocks (or its WebSocket, for a key without
    # Shadowsocks), and the server leaves by the provider exit picked here:
    # set through the server's own API just before the worker comes up. From
    # a line that throttles uploads per foreign address, the leg from an
    # Iranian server to the exit is the one that carries them.

    RELAY_KEYS = ('relayHost', 'relayPassword', 'relayApiPassword',
                  'relayPin', 'relayPort', 'relaySs', 'relayKeyHead')

    def _relay_client(self):
        """The gost client for the saved key, rebuilt when the key changes.

        RuntimeError('relay-no-key') without a key, ('relay-no-client')
        without gost to run."""
        st = self._settings
        if not st.get('relayHost'):
            raise RuntimeError('relay-no-key')
        ss = st.get('relaySs') if isinstance(st.get('relaySs'), dict) else None
        exe, singbox, wsclient = self._relay_exes(ss)
        if not (exe or singbox or wsclient):
            raise RuntimeError('relay-no-client')
        port = st.get('relayPort')
        port = port if isinstance(port, int) and 0 < port < 65536 else 443
        want = (exe, st['relayHost'], st.get('relayPassword', ''),
                st.get('relayApiPassword', ''),
                json.dumps(ss, sort_keys=True) if ss else '',
                st.get('relayPin', ''), port, singbox, wsclient)
        client = getattr(self, '_relay', None)
        if not client or getattr(self, '_relay_want', None) != want:
            if client:
                # Its config is the old server's, and start() only writes a
                # new one when nothing is listening.
                try:
                    client.stop()
                except Exception:
                    pass
            client = tunnel.Tunnel(
                exe=exe, workdir=paths.TUNNEL_STATE, domain=want[1],
                password=want[2], api_password=want[3], ss=ss,
                expected_pin=want[5], port=want[6], singbox=singbox,
                wsclient=wsclient)
            self._relay, self._relay_want = client, want
        return client

    @staticmethod
    def _relay_exes(ss):
        """(gost, sing-box, relay-tunnel) for a key. sing-box carries
        Shadowsocks and relay-tunnel the WebSocket, so neither kind of key
        needs gost - which Defender quarantines on sight."""
        return (paths.gost_exe(), paths.singbox_exe() if ss else None,
                None if ss else paths.relay_tunnel_exe())

    def _relay_has_client(self):
        ss = self._settings.get('relaySs')
        return any(self._relay_exes(ss if isinstance(ss, dict) else None))

    def _relay_on(self):
        return bool(self._settings.get('relayOn')
                    and self._settings.get('relayHost'))

    def _relay_carrying(self):
        info = self._engine.exit_info or {}
        return bool(self._engine.running()
                    and (info.get('tunnel') or info.get('relayed')))

    # -- judging the exits from the relay's side ----------------------------
    #
    # With the relay on, the exit is reached by the server, not by this PC,
    # and the two are on different networks with different filters. The
    # times on the list, Testing servers, the bolt and the choice made when
    # connecting all have to be asked from the server, or they describe a
    # road the connection does not take. 2026-12-16: every NordVPN exit
    # answered this PC in half a second and timed out from the server, and
    # the relay connected to one, said Connected, and carried nothing.

    def _sync_vantage(self):
        """Point the engine's reach file at where the exits are judged from:
        the relay's own while it is on, this line's otherwise."""
        host = self._settings.get('relayHost')
        self._engine.vantage = f'relay-{host}' if self._relay_on() and host else None

    def _quick_key(self):
        """When Testing servers last ran from where the exits are judged
        now: a run from this line says nothing about how stale the relay's
        times are, and the list would not time them on its own."""
        return 'quickAtRelay' if self._relay_on() else 'quickAt'

    def _relay_via(self):
        """The relay client's port that leaves at the server, up, as
        (host, port): an exit dialled through it is dialled by the server,
        as the connection itself will be. Raises what _relay_client and
        start raise."""
        client = self._relay_client()
        client.start()
        return ('127.0.0.1', tunnel.PORTS['single'])

    @staticmethod
    def chain_holds(server):
        """Whether the server's exit chain can be set to this exit.

        The chain signs in to the exit itself, with a username and password
        sent as Basic - the way Surfshark, Windscribe and NordVPN want it.
        Firefox VPN's proxy takes a bearer pass replaced every few minutes,
        which the chain cannot be given. It still goes through the relay,
        another way: this PC's worker dials it through the relay port that
        leaves at the server, and the pass never leaves this PC - the server
        carries a TCP connection to a Fastly address and nothing else
        (Api._relay_by_via)."""
        return server.provider != accounts.FIREFOX

    def relayInfo(self):
        """What the chip and the settings screen draw. The passwords never
        go back to the page - a screenshot of Settings should not be a leak -
        only the start of the key, which spells the server and nothing else."""
        st = self._settings
        ss = st.get('relaySs') if isinstance(st.get('relaySs'), dict) else None
        port = st.get('relayPort')
        return {
            'hasKey': bool(st.get('relayHost')),
            'on': self._relay_on(),
            'host': st.get('relayHost', ''),
            'transport': 'ss' if ss else 'ws',
            'port': (ss or {}).get('exitPort') if ss else (port or 443),
            'keyHead': st.get('relayKeyHead', ''),
            'hasClient': self._relay_has_client(),
            'carrying': self._relay_carrying(),
            'installUrl': RELAY_INSTALLER_URL,
        }

    def setRelayKey(self, text):
        """Save the server a relay:// key describes, replacing any other.

        Everything is replaced at once - a key is one server's whole
        description, and half of one mixed with half of another is a server
        that exists nowhere."""
        try:
            key = tunnel.parse_key(text)
        except ValueError as e:
            return {'ok': False, 'error': str(e)[:1].upper() + str(e)[1:] + '.'}
        if self._relay_carrying():
            return {'ok': False, 'error': 'Disconnect first: the relay is '
                                          'carrying the connection right now.'}
        self._multi.stop_relayed()
        try:
            self._relay_client().stop()
        except Exception:
            pass
        self._relay = None
        st = self._settings
        st['relayHost'] = key['host']
        st['relayPassword'] = key['password']
        st['relayApiPassword'] = key['api_password']
        st['relayPin'] = key['pin']
        if key['port'] != 443:
            st['relayPort'] = key['port']
        else:
            st.pop('relayPort', None)
        if key['ss']:
            st['relaySs'] = key['ss']
        else:
            st.pop('relaySs', None)
        raw = ''.join((text or '').split())
        st['relayKeyHead'] = raw[:36]
        # Saving a key is asking to use it.
        st['relayOn'] = True
        save_settings(st)
        self._sync_vantage()
        # A server set up again has a new certificate, and the key's pin is
        # the authority on which one is real.
        try:
            self._relay_client().forget_cert()
        except RuntimeError:
            pass
        return {'ok': True, **self.relayInfo()}

    def forgetRelayKey(self):
        if self._relay_carrying():
            return {'ok': False, 'error': 'Disconnect first: the relay is '
                                          'carrying the connection right now.'}
        self._multi.stop_relayed()
        try:
            client = self._relay_client()
            client.stop()
            client.forget_cert()
        except Exception:
            pass
        self._relay = None
        for k in self.RELAY_KEYS + ('relayOn',):
            self._settings.pop(k, None)
        save_settings(self._settings)
        self._sync_vantage()
        return {'ok': True, **self.relayInfo()}

    def setRelay(self, on):
        """The chip. Returns whether the page should reconnect: a connection
        that is up goes on the old way until it is made again."""
        on = bool(on)
        if on and not self._settings.get('relayHost'):
            return {'ok': False, 'error': 'relay-no-key', **self.relayInfo()}
        if on and not self._relay_has_client():
            return {'ok': False, 'error': 'relay-no-client', **self.relayInfo()}
        self._settings['relayOn'] = on
        save_settings(self._settings)
        self._sync_vantage()
        up = self._engine.running() and not self._busy
        return {'ok': True, 'reconnect': bool(up and on != self._relay_carrying()),
                **self.relayInfo()}

    def testRelay(self):
        """Carry one request through the server and ask its API one question.

        Two separate answers, because they fail separately: the tunnel can
        work with a wrong API password (and then the exit cannot be chosen),
        and the API can answer while the Shadowsocks port is filtered."""
        try:
            client = self._relay_client()
            client.start()
        except Exception as e:
            return {'ok': False, 'error': _relay_said(e)}
        t0 = time.monotonic()
        try:
            ip = client.probe('single', timeout=12)
        except Exception as e:
            return {'ok': False, 'error': 'Nothing came back through the relay '
                                          f'({_short(e)}). Is its port open?'}
        ms = int((time.monotonic() - t0) * 1000)
        try:
            client.current_exit()
            api = ''
        except Exception as e:
            api = _relay_said(e)
        return {'ok': not api, 'ip': ip, 'ms': ms, 'api': api,
                'error': ('The tunnel works, but the server would not let the '
                          f'exit be chosen: {api}') if api else ''}

    def _through_relay(self, country, provider=None, only=None, city=None):
        """Connect by way of the upstream relay to the exit that was picked.

        The exit is set on the server before the worker comes up, and only
        one the server has been seen to reach is set. Three steps:

          1. the candidates in the order the relay's own tests left them -
             alive from the server first, by time; dead from it last;
          2. a handshake with each of the first few, asked from the server
             all at once, so an exit the server cannot reach costs a few
             seconds together rather than a timeout each;
          3. for a country or a city, each survivor set on the server in
             turn and asked to carry an upload end to end, and the first
             that does is kept: from a server in Iran, upload is throttled
             per foreign exit address, and most in a city carry next to
             nothing up. One server picked by hand is asked to carry a
             request, and refused if it carries nothing.

        Never Connected over an exit nothing came back through: on
        2026-12-16 the server was pointed at a NordVPN exit it could not
        complete a handshake with, the window said Connected, and no byte
        went anywhere.
        """
        progress = lambda p: self._emit('Progress', p)
        # As find_exit does for a connection from this line: a Stop pressed
        # during an earlier test is not a Stop of this.
        self._engine.cancelled.clear()
        try:
            client = self._relay_client()
            progress({'phase': 'relay', 'country': '', 'city': ''})
            client.start()
        except tunnel.ClientBlocked as e:
            raise RuntimeError(f'relay-blocked: {os.path.basename(e.exe)}') from e
        except Exception as e:
            raise RuntimeError(f'relay-down: {_relay_said(e)}') from e
        ordered = self._engine.candidates(
            None if country in (None, '', 'auto') else country,
            provider=provider, only=only, city=city)
        if not ordered:
            raise RuntimeError('no-servers')
        chained = [s for s in ordered if self.chain_holds(s)]
        # Firefox VPN: through the relay by this PC's own worker (see
        # chain_holds). Asked for by itself - a Firefox city, server or
        # "fr:firefox" - it is the only way; in a country with others it is
        # the way left when the server's chain found nothing.
        by_via = len(chained) < len(ordered)
        if not chained:
            return self._relay_by_via(client, country, progress,
                                      provider=provider, only=only, city=city)
        try:
            return self._relay_by_chain(client, chained, progress, only)
        except RuntimeError as e:
            if str(e) == 'relay-throttled' and only and len(chained) == 1:
                return self._relay_near(client, chained[0], progress)
            if not (by_via and str(e).startswith('relay-exit')):
                raise
            try:
                return self._relay_by_via(client, country, progress,
                                          provider=accounts.FIREFOX,
                                          only=only, city=city)
            except Exception:
                raise e from None

    def _relay_near(self, client, picked, progress):
        """The server picked by hand answers the relay and carries nothing
        from there: connect through one that carries, in the same city
        first, then the same country - the same provider either way, since
        that is the account that was picked - and say so once connected
        (onExitSwitched). Nothing that carries: say that, and stay off."""
        def chained(**where):
            return [s for s in self._engine.candidates(
                        picked.country, provider=picked.provider, **where)
                    if s.file != picked.file and self.chain_holds(s)]
        where = getattr(picked, 'city', None)
        city = chained(city=where) if where else []
        country = [s for s in chained() if s not in city]
        ip, host = engine.px.read_config(picked.path)
        was = f'{(host or "").split(".")[0] or "That server"} ({ip})'
        for pool, near in ((city, 'in the same city'),
                           (country, 'in the same country')):
            if not pool:
                continue
            try:
                got = self._relay_by_chain(client, pool, progress,
                                           carries=True)
            except RuntimeError as e:
                if str(e) == 'no-servers' or str(e).startswith(
                        ('relay-exit', 'relay-throttled')):
                    continue
                raise
            now = (self._engine.exit_info or {}).get('exitFile')
            to = next((s for s in pool if s.file == now), None)
            to_ip, to_host = (engine.px.read_config(to.path) if to
                              else ('', ''))
            self._switch_note = {
                'from': was, 'why': 'throttled', 'near': near,
                'to': (f'{(to_host or "").split(".")[0]} ({to_ip})'
                       if to else '')}
            return got
        raise RuntimeError(
            'relay-exit: that server answers your server but carries almost '
            'nothing from there, and no other one nearby carried an upload '
            'either. Pick another place, or turn the relay off for it')

    def _relay_by_chain(self, client, chained, progress, only=None,
                        carries=False):
        """The server's exit chain set to the best of `chained` that it
        reaches and carries through; the worker on the relay client's port
        that leaves by that chain."""
        try:
            alive = self._relay_alive(
                self._relay_order(chained)[:RELAY_CHECK_MOST], progress,
                want=1 if only else RELAY_CHECK)
        finally:
            # The worker is started with --tunnel, and a via beside it would
            # send it round the relay twice.
            self._engine.via = None
        if not alive:
            raise RuntimeError(
                'relay-exit: ' + (
                    "your server can't reach that exit - it does not "
                    'complete a handshake with it from there, though it may '
                    'from here. Pick another, or turn the relay off for it'
                    if only else
                    f"your server can't reach any of the "
                    f"{min(len(chained), RELAY_CHECK_MOST)} "
                    "exits it was asked to - from there they do not complete "
                    'a handshake. Run Testing servers with the relay on to '
                    'see which do'))
        try:
            server, ip, _u, _p, _rate = self._best_exit(
                client, alive, 1 if only else RELAY_UPLOAD_TRIES,
                lambda s: progress({
                    'phase': 'starting', 'country': s.country,
                    'city': f'testing upload via {s.file.split("_")[0]}'}),
                carries=carries or bool(only))
        except (RuntimeError, OSError) as e:
            # OSError too: a connection the line cut is a URLError, and let
            # through as it was, it reached the page as "Could not connect:
            # <urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] ...>".
            if str(e) in ('no-servers',) or str(e).startswith(
                    ('no-windscribe', 'no-nordvpn', 'no-firefox',
                     'firefox-pass', 'relay-exit', 'relay-throttled')):
                raise
            raise RuntimeError(f'relay-api: {_relay_said(e)}') from e
        return self._engine.connect_tunnel(
            client.address('multi'), server.country, progress,
            carrier=client.exe, exit_ip=ip, provider=server.provider,
            keep=client.dial_ips(), file=server.file)

    def _relay_by_via(self, client, country, progress, provider=None,
                      only=None, city=None):
        """Through the relay with this PC's own worker at the far end: the
        worker dials the exit through the relay port that leaves at the
        server, and the TLS to the exit, its certificate and the account's
        pass are all between this PC and the exit. The server carries a
        TCP connection and sees nothing inside it.

        The race that picks the exit is asked the same way, so an exit the
        server cannot reach loses it here rather than after Connected, and
        the worker's own record of whether its exit answers is the truth -
        which is what keeps the exit watch working on this connection."""
        self._engine.via = self._relay_via()
        return self._engine.connect(
            country, progress, provider=provider, only=only, city=city,
            relay=(client.exe, client.dial_ips()))

    def _relay_order(self, servers):
        """Candidates in the order the relay's own tests left them: answered
        the server, fastest first; never asked from there; refused by it.
        Stable, so the engine's order stands within each."""
        found = self._engine.fresh_reach()

        def rank(s):
            rec = found.get(s.file) or {}
            if rec.get('ok') is True:
                return (0, rec.get('ms') or rec.get('opened') or 0)
            if rec.get('ok') is False:
                return (2, 0)
            return (1, 0)
        return sorted(servers, key=rank)

    def _relay_alive(self, servers, progress, want=RELAY_CHECK):
        """The first `want` of `servers` that complete a TLS handshake when
        the server dials them, in the order given. Asked RELAY_CHECK_WIDTH
        at a time; what each said is kept in the relay's reach file, so the
        list shows what connecting found."""
        self._engine.via = self._relay_via()
        alive, notes = [], {}
        progress({'phase': 'relayCheck', 'done': 0, 'total': len(servers)})

        def one(s):
            return self._engine.tls_check(s, RELAY_CHECK_WAIT)

        for at in range(0, len(servers), RELAY_CHECK_WIDTH):
            batch = servers[at:at + RELAY_CHECK_WIDTH]
            with cf.ThreadPoolExecutor(max_workers=len(batch)) as ex:
                got = list(ex.map(lambda s: _try(one, s), batch))
            now = int(time.time())
            for s, (took, err) in zip(batch, got):
                if err is None:
                    alive.append(s)
                    notes[s.file] = {'ok': True, 'ms': int(took[0] * 1000),
                                     'opened': round(took[0], 3),
                                     'check': 'tls', 'ip': took[1], 'at': now}
                else:
                    notes[s.file] = {'ok': False, 'ms': None, 'at': now,
                                     'why': self._engine.said(err)}
            progress({'phase': 'relayCheck', 'done': min(at + len(batch),
                                                       len(servers)),
                      'total': len(servers)})
            if len(alive) >= want or self._engine.cancelled.is_set():
                break
        self._engine.note_reach(notes)
        return alive[:want]

    def _best_exit(self, client, ordered, tries, testing=None, carries=False):
        """The server's exit-chain on whichever of `ordered` carries an
        upload best, tried in order: (server, ip, user, password, rate).

        An exit that carries no upload in time is asked for a plain request
        as well: one that answers that is throttled, and still a connection
        - kept if nothing better turns up; one that does not carry anything
        at all is no connection, and is never kept.

        carries (always, for one server picked by hand) keeps only an exit
        that carries the upload. One that answers the plain request and
        carries nothing is written down as throttled - and when that is all
        there was, 'relay-throttled' is raised for the caller to look nearby.
        Before 2026-12-22 a hand pick was asked only the plain request, and
        a throttled exit (de-ber 86.38.98.56: 0 bytes of 10 MB) read as
        Connected."""
        best, last, dead = None, None, {}
        throttled = 0
        for server in ordered[:tries]:
            ip, host = engine.px.read_config(server.path)
            # The chosen exit's own provider's credential: a Windscribe exit
            # handed the Surfshark one refuses, and the server then answers
            # 503 to every connection after. And its own port - NordVPN's
            # proxies are on 89 (paths.exit_port).
            user, password = self._engine.credentials_for(server)
            port = paths.exit_port(host)
            # host too: a Windscribe exit is dialled from the server by its
            # name, which there is what carries (px.exit_chain_tls).
            client.set_exit(ip, user, password, name=server.file, port=port,
                            host=host)
            last = server.file
            if testing:
                testing(server)
            rate = client.upload_rate('multi')
            if not rate:
                try:
                    client.probe('multi', timeout=RELAY_PROBE_WAIT)
                except Exception as e:
                    dead[server.file] = {
                        'ok': False, 'ms': None, 'at': int(time.time()),
                        'why': ('nothing came back through it: '
                                f'{_short(e)}')[:60]}
                    continue
                if carries:
                    throttled += 1
                    dead[server.file] = {
                        'ok': False, 'ms': None, 'at': int(time.time()),
                        'throttled': True, 'up': 0,
                        'why': 'throttled at your server: answers, carried '
                               '0 KB/s up'}
                    continue
            if best is None or rate > best[4]:
                best = (server, ip, user, password, rate, port, host)
            if tries == 1 or rate >= 64 << 10:
                break
        self._engine.note_reach(dead)
        if best is None and throttled:
            raise RuntimeError('relay-throttled')
        if best is None:
            if dead:
                raise RuntimeError(
                    'relay-exit: ' + (
                        'your server reaches that exit, but nothing came '
                        'back through it - the account may be turned away '
                        'there, or the exit is not carrying anything. Pick '
                        'another' if tries == 1 else
                        f'your server reached {len(dead)} exits there and '
                        'nothing came back through any of them. Pick '
                        'another place, or turn the relay off'))
            raise RuntimeError('no-servers')
        server, ip, user, password, rate, port, host = best
        if server.file != last:
            client.set_exit(ip, user, password, name=server.file, port=port,
                            host=host)
        return best[:5]

    def connect(self, country, route=None):
        """Connect to a pick. route 'direct' is this one connection
        without the person's own proxy - the page's answer when that proxy
        is not taking connections. The setting stays as it was."""
        if self._busy:
            return {'ok': False, 'error': 'busy'}
        self._busy = True
        self._retray('busy')

        # "fr" is France through whichever provider answers first;
        # "fr:windscribe" is France through that one. A country reached by
        # both is one place with two ways in, and which way in is a real
        # choice - they are different companies, different addresses and,
        # on this line, different odds of being filtered.
        # Three shapes, narrowing. "fr" is France through whichever provider
        # answers first; "fr:windscribe" is France through that one;
        # "file:<config>" is one named exit, picked off a list that had its
        # measured time beside it - so racing its neighbours instead would be
        # answering a question nobody asked.
        only, city = None, None
        if (country or '').startswith('file:'):
            only = country[5:]
            where, want = None, None
        else:
            where, _, want = (country or '').partition(':')
            want = want if want in accounts.PROVIDERS else None
            # "fr/par" is one city inside France. A slash rather than another
            # colon so that the two never have to be told apart by counting
            # them - a city and a provider are different kinds of narrowing
            # and reading them wrong connects somewhere else entirely.
            if '/' in where:
                where, city = where.split('/', 1)
        # A saved pick can outlive the provider it names - switched off in
        # the roster, or its account removed. Asking for it anyway is
        # guaranteed to find nothing and to say so in terms of folders, which
        # is not what went wrong. The country on its own still works.
        if want and self._engine.providers is not None \
                and want not in self._engine.providers:
            want = None

        relay = self._relay_on()

        def attempt():
            if relay:
                # gost dials the server itself; the person's own proxy has
                # no part in a relayed connection.
                self._engine.via = None
                return self._through_relay(where, provider=want, only=only,
                                           city=city)
            # Asked again on every connect rather than kept: "System" is
            # whatever Windows says right now, and a proxy that was up an
            # hour ago is not a promise.
            self._engine.via = (None if route == 'direct'
                                else self._upstream_via())
            if self._engine.via:
                host, port = self._engine.via
                answer = pin.proxy_answer(port, host)
                if answer not in ('ok', 'slow'):
                    raise RuntimeError(
                        f'upstream-proxy: {UPSTREAM_SAYS[answer]} '
                        f'({host}:{port})')
            return self._engine.connect(
                where, lambda p: self._emit('Progress', p),
                provider=want, only=only, city=city)

        def work():
            try:
                # The accounts in use now are the ones already tried; a
                # refusal puts the next one of that provider in use and asks
                # again, until one is let in or none are left.
                tried = {a['id'] for a in (accounts.active(p)
                                           for p in accounts.PROVIDERS) if a}
                refreshed = False
                while True:
                    try:
                        result = attempt()
                        break
                    except Exception as e:
                        ws_refused = (
                            str(e).startswith('credentials-refused')
                            and accounts.WINDSCRIBE in (
                                getattr(self._engine, 'refused_by', None)
                                or {}))
                        limit = None
                        # Windscribe's proxy credential is handed out by its
                        # API against the saved session, and it can change
                        # under us. Turned away everywhere, the first thing
                        # to try is a fresh one - no captcha, one request -
                        # before the account is called dead or swapped. The
                        # same trip asks what the account is allowed, and an
                        # account past its allowance is not raced again: a
                        # used-up free month is refused with the same 407 a
                        # wrong password gets, and only the API can say which.
                        if ws_refused and not refreshed:
                            refreshed = True
                            self._emit('Progress', {'phase': 'refreshing'})
                            try:
                                got = self.windscribeRefresh()
                            except Exception:
                                got = {}
                            limit = got.get('limit') or None
                            if got.get('ok') and not limit:
                                continue
                        if ws_refused and not limit:
                            # Refused again with a fresh credential, or the
                            # API could not be asked: what it said last.
                            plan = self._ws_plan(ask=False)
                            if windscribe.still_true(plan):
                                limit = windscribe.limit_said(plan)
                        if limit:
                            self._log_account(
                                accounts.active(accounts.WINDSCRIBE), limit)
                        self._note_health(e)
                        spare = self._next_account(e, tried)
                        if not spare:
                            if limit:
                                raise RuntimeError(
                                    f'windscribe-limit: {limit}') from e
                            raise
                        self._emit('Progress', {
                            'phase': 'account',
                            'label': spare.get('label') or spare.get('username') or '',
                            'provider': spare['provider']})
                self._since = time.time()
                self._holding = False
                if isinstance(result, dict) and result.get('provider'):
                    self._mark_active(result['provider'], 'ok')
                self._retray('on')
                if isinstance(result, dict):
                    result = dict(result, since=self._since)
                self._emit('Connected', result)
                # A switch the exit watch made: why the place changed by
                # itself, said once it has.
                note, self._switch_note = self._switch_note, None
                if note:
                    self._emit('ExitSwitched', note)
                # The independent check runs after the window already says
                # connected, because it is a round trip to somebody else's
                # server and the connection does not depend on it.
                self._confirm()
                self._ws_watch(result)
            except Exception as e:
                self._switch_note = None
                kind = str(e).split(':')[0] if str(e) else e.__class__.__name__
                # Written down, because the window shows one sentence and a
                # failure nobody can read afterwards is a failure nobody can
                # fix. Kept short: the last few, not a history.
                try:
                    path = os.path.join(paths.STATE_DIR, 'connect-errors.log')
                    with open(path, 'a', encoding='utf-8') as f:
                        f.write(time.strftime('%Y-%m-%d %H:%M:%S ')
                                + f'{country!r}\n' + traceback.format_exc() + '\n')
                    if os.path.getsize(path) > 64_000:
                        with open(path, encoding='utf-8') as f:
                            tail = f.read()[-32_000:]
                        with open(path, 'w', encoding='utf-8') as f:
                            f.write(tail)
                except OSError:
                    pass
                # A switch that found nothing to switch to. With the kill
                # switch on, the line the old connection was holding stays
                # held - that is the promise - and the page says so; off, or
                # with nothing held, Windows goes back as it always did.
                try:
                    self._engine.disconnect(
                        quiet=True, hold=self._engine.holding())
                except Exception:
                    pass
                blocked = held = locked = False
                try:
                    blocked = self._engine.blocked()
                    held = self._engine.kill_holding()
                    locked = self._engine.tun.locked()
                except Exception:
                    pass
                self._holding = held
                self._retray('off')
                # The port goes with it: the one failure the page has to name
                # a number in is the port being held by somebody else, and
                # the page has no other way to know which port was tried.
                self._emit('Failed', {'kind': kind, 'detail': str(e),
                                      'port': self._engine.port,
                                      'blocked': blocked, 'locked': locked})
            finally:
                self._busy = False

        threading.Thread(target=work, daemon=True).start()
        return {'ok': True}

    def _confirm(self):
        """Ask Cloudflare, through the proxy, what address it sees.

        This is the only evidence the user has that the app did what it
        claims, so a failure here is reported as unconfirmed rather than
        hidden - but it never turns a working connection into a failed one.
        """
        def work():
            info = self._engine.exit_info
            if not info:
                return
            try:
                info['seen_as'] = self._engine.verify()
            except Exception as e:
                info['unconfirmed'] = str(e)[:120]
            self._geo.nudge()
            if self._engine.exit_info is info:
                self._emit('Connected', self._engine.status())
                self._retray()
        threading.Thread(target=work, daemon=True).start()

    def cancel(self):
        self._engine.cancelled.set()
        return {'ok': True}

    def disconnect(self):
        minutes = 0
        if self._since:
            minutes = max(1, int((time.time() - self._since) / 60))
        self._since = None
        try:
            # Never held: Disconnect is the one way out of the kill switch,
            # and it puts the machine back whatever state it was in.
            self._engine.disconnect()
        except Exception as e:
            return {'ok': False, 'error': str(e)}
        self._holding = False
        self._retray('off')
        self._geo.nudge()
        held = self._still_held()
        if held:
            return {'ok': False, 'error': held, 'held': True}
        # Straight away rather than on the next tick: the address just
        # changed back and the window is still showing the exit's.
        threading.Thread(target=self._look_up_self, daemon=True).start()
        # With the lock on, Disconnect takes the connection down and the
        # internet stays off: the page says that instead of "back to normal".
        return {'ok': True, 'session': {'minutes': minutes},
                'locked': self._engine.tun.locked()}

    def minimise(self):
        if self._window:
            self._window.minimize()

    # -- the window itself ------------------------------------------------

    def _hwnd(self):
        if not winwindow.alive(self._hwnd_cache):
            self._hwnd_cache = winwindow.find(APP_NAME)
        return self._hwnd_cache

    def _window_option(self, key):
        return bool(self._settings.get(key, WINDOW_DEFAULTS[key]))

    def _window_options(self):
        out = {key: self._window_option(key) for key in WINDOW_DEFAULTS}
        out['overlayOpacity'] = self._overlay_opacity()
        return out

    def _set_window_option(self, key, on):
        self._settings[key] = bool(on)
        save_settings(self._settings)
        if key == 'speedOverlay' and not on:
            self._overlay_feed(None)
        self._apply_window()
        self._retray()
        # The same switches are in Settings - tell the page, so a flip from
        # the tray is not contradicted by an open Window screen.
        self._emit('WindowOptions', self._window_options())

    def minimizeWindow(self):
        """The header's own minimise button - there is no Windows one."""
        if self._window:
            self._window.minimize()
        return {'ok': True}

    def hideWindow(self):
        """Out of the way, into the tray. The connection is untouched: this
        is the window going, not the app."""
        try:
            self._remember_place()
        except Exception:
            pass
        if self._window:
            self._window.hide()
        return {'ok': True}

    def quitApp(self):
        """Really leave - the tray's Quit, reachable from the window too."""
        if self._quit:
            threading.Thread(target=self._quit, daemon=True).start()
        return {'ok': True}

    def setOnClose(self, kind=''):
        """What the close button does from now on, or '' to be asked again."""
        kind = kind if kind in ('tray', 'exit') else ''
        self._settings['onClose'] = kind
        save_settings(self._settings)
        return {'ok': True, 'onClose': kind}

    def closeRequest(self):
        """The close button, pressed. Answers what is to happen rather than
        doing it, so that the window's own X and Alt+F4 give the same three
        answers: 'tray', 'exit', or 'ask' - and the page asks.

        Nothing closes while the answer is 'ask'. An app that lives in the
        tray and a window that is merely out of the way are different
        things, and which one the X means is the person's to decide once.
        """
        if not (self._tray and self._tray.icon):
            # Nothing to be hidden in: the X has to be a real close, or the
            # window could not be got rid of at all.
            return {'do': 'exit'}
        kind = self._settings.get('onClose')
        return {'do': kind if kind in ('tray', 'exit') else 'ask'}

    def setWindowOption(self, key, on=False):
        """One of the tray's window switches, from Settings."""
        if key not in WINDOW_DEFAULTS:
            return {'ok': False, 'error': f'no window option called {key}'}
        self._set_window_option(key, bool(on))
        return {'ok': True, 'window': self._window_options()}

    def _apply_window(self):
        """No frame, and always-on-top, as the settings have them.

        Safe to call again, and called again whenever the window comes back
        from the tray or from being minimised: WinForms owns this window and
        keeps its own idea of what its frame should be, so what was set from
        underneath it is put back rather than trusted to have stayed.
        """
        try:
            winwindow.borderless(self._hwnd())
        except Exception:
            traceback.print_exc()
        try:
            # winwindow's, not pywebview's. This runs on whichever thread
            # asked - the tray's, the page's, the one listening for a second
            # copy - and pywebview's on_top setter hangs the app when that is
            # not the window's own thread. See winwindow.on_top.
            winwindow.on_top(self._hwnd(), self._window_option('onTop'))
        except Exception:
            traceback.print_exc()

    def _remember_place(self):
        where = winwindow.placement(self._hwnd())
        if where:
            self._settings['placement'] = where
            save_settings(self._settings)
        return where


def install_safety(api):
    """Put the machine back on every exit path there is.

    atexit covers the ordinary ones and the signal handlers cover a terminate.
    Nothing covers being killed outright, which is what the saved-settings
    file on disk is for.
    """
    def undo(*_):
        # The proxy is a detached process on purpose, so that a wedged
        # connection cannot take the window down with it. The cost of that is
        # this: closing the window restores the Windows proxy but leaves the
        # worker listening, so the tunnel is up and nothing is using it - and
        # only the registry says so.
        #
        # Off by default, then. Somebody who wants the connection to outlive
        # the window can say so, and the setting is where they would look.
        if not api._settings.get('keepOnClose'):
            try:
                api._engine.disconnect(quiet=True)
            except Exception:
                pass
            # And the Multi connection workers with it, by the same rule.
            try:
                api._multi.stop_all()
            except Exception:
                pass
            # And the relay's client. Started detached like the worker, it
            # outlived the window: still running from dist/ after a quit,
            # it held sing-box.exe open and the next build could not delete
            # the folder (2026-12-10).
            try:
                if api._settings.get('relayHost'):
                    api._relay_client().stop()
            except Exception:
                pass
            # The time zone and location back as they were: the connection
            # they matched has gone.
            try:
                api._geo.restore()
            except Exception:
                pass
        try:
            # Same rule as disconnect: only ours to put back if the machine
            # is pointed at our port. Another copy of this app, on another
            # port, is somebody's live connection and not our business.
            # Whichever way it was pointed - the proxy setting or the adapter.
            api._engine.release()
        except Exception:
            pass
        # A pinning run is an ordinary child of this process rather than
        # something elevated, so closing the window would otherwise leave a
        # PowerShell writing into a folder nobody is watching any more. What
        # it has already written stays written; that is the point of one file
        # at a time rather than a batch at the end.
        try:
            api._pin.cancel()
        except Exception:
            pass

    atexit.register(undo)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_: (undo(), os._exit(0)))
        except (ValueError, OSError):
            pass
    return undo


def short(text, limit=40):
    """A label the tray menu can be as wide as.

    Windows sizes the menu to its longest item, and the items here carry
    whatever a server or a country is called - "United Kingdom of Great
    Britain and Northern Ireland" through a hostname is a menu half the
    screen wide, for a line nobody reads to the end. Forty characters
    holds a country and an address and cuts only what is absurd.
    """
    text = ' '.join((text or '').split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


# The themes with a light background. Everything the page draws comes
# from its own variables; the tray menu is drawn by Windows out of one of
# two palettes, so each theme is sorted into the nearer of them.
LIGHT_THEMES = ('white',)


def menu_theme(theme):
    """Dark or light for the tray menu, to match the theme the page is in.

    Nine themes against the two Windows has. Worth doing anyway: before
    this, a White copy opened a black menu and every dark copy a white one,
    since the menu followed the system's setting and nothing else in the app
    does.
    """
    try:
        winwindow.menus(theme not in LIGHT_THEMES)
    except Exception:
        traceback.print_exc()


def elapsed(seconds):
    """12 min, 1 h 05 min - how long a connection has been up, for a line
    that is read at a glance."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return 'under a minute'
    if minutes < 60:
        return f'{minutes} min'
    return f'{minutes // 60} h {minutes % 60:02d} min'


class Tray:
    """A real notification-area icon.

    It carries the state in its tooltip, which is the only way to know
    whether you are routed while the window is closed, and its menu is the
    one place that can actually quit - closing the window deliberately does
    not, because a connection that dies when you tidy your desktop is not a
    connection you can rely on.
    """

    def __init__(self, api, on_quit):
        self.api = api
        self.on_quit = on_quit
        self.icon = None
        self.error = None

    def _image(self, state):
        from PIL import Image
        img = Image.open(paths.ICON_PNG).convert('RGBA')
        if state != 'on':
            # Same mark, drained of colour, so the tray reads at a glance
            # without needing two drawings kept in step.
            grey = img.convert('LA').convert('RGBA')
            img = Image.blend(grey, img, 0.25 if state == 'busy' else 0.0)
        return img.resize((64, 64), Image.LANCZOS)

    def start(self):
        """Returns whether it actually appeared. A tray icon that quietly
        fails to exist is worse than one that is absent by design - it was
        missing from the first build because pystray is imported here rather
        than at the top, and nothing said so."""
        try:
            import pystray
        except Exception as e:
            self.error = repr(e)
            return False
        Item, Menu = pystray.MenuItem, pystray.Menu
        api = self.api
        # Before the menu exists, so the first right-click is already in the
        # theme rather than in the system's idea of one.
        menu_theme(api._settings.get('theme', 'midnight'))

        # pystray calls an action with as many of (icon, item) as it takes,
        # counting them from the function's code - so every action here takes
        # none, and nothing is a functools.partial, which has no code to count.
        def toggle(key):
            def flip(*_):
                api._set_window_option(key, not api._window_option(key))
            return flip

        def switch(key, text):
            return Item(text, toggle(key),
                        checked=lambda _: api._window_option(key))

        menu = Menu(
            # Not a button: the one line that answers "am I routed, and as
            # what" without opening the window.
            Item(lambda _: self._status_line(), lambda: None, enabled=False),
            Menu.SEPARATOR,
            Item('Show Relay', self._show, default=True),
            Item(lambda _: self._act_label(), self._act),
            Item('Favourites', Menu(self._favourite_items)),
            Menu.SEPARATOR,
            switch('lockWindow', 'Lock position'),
            switch('onTop', 'Always on top'),
            switch('speedOverlay', 'Speed on screen'),
            Menu.SEPARATOR,
            Item('Quit', self._quit))
        self.icon = pystray.Icon(APP_NAME, self._image('off'),
                                 self._title('off'), menu)
        threading.Thread(target=self.icon.run, daemon=True).start()
        threading.Thread(target=self._tick, daemon=True).start()
        return True

    def _title(self, state):
        text = {'on': 'connected', 'busy': 'connecting…'}.get(state, 'not connected')
        since = self.api._since
        if state == 'on' and since:
            text += f' · {elapsed(time.time() - since)}'
        return f'{APP_NAME} — {text}'

    def notify(self, text, title=APP_NAME):
        """A Windows notification from the tray icon. Returns whether one
        was shown; with no icon (it failed to start) there is nowhere for it
        to come from."""
        icon = getattr(self, 'icon', None)
        if not icon:
            return False
        try:
            icon.notify(str(text)[:250], str(title)[:60])
            return True
        except Exception:
            return False

    def set_state(self, state):
        self._state = state
        if not self.icon:
            return
        try:
            self.icon.icon = self._image(state)
            self.icon.title = self._title(state)
        except Exception:
            pass
        self.refresh()

    def _tick(self):
        # How long it has been up, in the tooltip - which is all of the app
        # there is while the window is closed. Minutes are its resolution,
        # so half a minute is often enough.
        while self.icon:
            time.sleep(30)
            if getattr(self, '_state', None) == 'on':
                try:
                    self.icon.title = self._title('on')
                except Exception:
                    pass

    def refresh(self):
        """Rebuild the menu, which on Windows is built before it is opened
        and so goes on saying whatever was true when it was last built."""
        if not self.icon:
            return
        try:
            self.icon.update_menu()
        except Exception:
            pass

    # -- what the menu says ----------------------------------------------

    def _name(self, code):
        """A picker code as a person would say it. The same four shapes the
        connect call takes: auto, "fr", "fr/par", "fr:windscribe", and
        "file:<config>" for one exit by name."""
        code = code or ''
        if code == 'auto':
            return 'Whichever answers first'
        if not code:
            code = DEFAULT_PICK
        if code.startswith('file:'):
            base = os.path.basename(code[5:])
            return base[:-5] if base.lower().endswith('.ovpn') else base
        where, _, provider = code.partition(':')
        country, _, city = where.partition('/')
        name = countries.country_name(country)
        if city:
            name = f'{self.api._engine.city_label(country, city)}, {name}'
        if provider:
            name += f' ({accounts.LABELS.get(provider, provider.title())})'
        return name

    def _running(self):
        try:
            return self.api._engine.running() is not None
        except Exception:
            return False

    def _status_line(self):
        api = self.api
        if api._busy:
            return 'Connecting…'
        try:
            status = api._engine.status()
        except Exception:
            return 'Status unknown'
        state = status.get('state')
        if state == 'on':
            exit_ = status.get('exit') or {}
            seen = exit_.get('seen_as') or {}
            country = seen.get('country') or exit_.get('country')
            parts = ['Connected',
                     countries.country_name(country) if country else None,
                     # Only the checked address. The proxy's own is not the
                     # one websites see, and the page refuses to show it for
                     # the same reason.
                     seen.get('ip')]
        elif state == 'broken':
            parts = ['Connection broken - open Relay']
        else:
            parts = ['Not connected', api._real_ip]
        return short(' · '.join(p for p in parts if p))

    def _act_label(self):
        if self.api._busy:
            return 'Cancel connecting'
        if self._running():
            return 'Disconnect'
        return short(f"Connect — {self._name(self.api._settings.get('picked'))}")

    def _favourite_items(self):
        import pystray
        codes = self.api._settings.get('favourites') or []
        if not codes:
            yield pystray.MenuItem('None yet - heart a city in the list',
                                   lambda: None, enabled=False)
            return
        for code in codes:
            def pick(*_, code=code):
                self.api._emit('Tray', {'do': 'pick', 'code': code})
            yield pystray.MenuItem(short(self._name(code)), pick,
                                   enabled=lambda _: not self.api._busy)

    # -- what the menu does ----------------------------------------------

    def _show(self, *_):
        try:
            self.api._window.show()
            self.api._window.restore()
        except Exception:
            pass
        self.api._apply_window()

    def _act(self, *_):
        """Connect, cancel or disconnect - whichever the page's own button
        would do now. Asked of the page rather than done here, so that a
        connection started from the tray walks the same steps, and leaves the
        window saying the same thing, as one started from the button."""
        self.api._emit('Tray', {'do': 'act'})

    def _quit(self, *_):
        self.api._leaving = True
        try:
            self.icon.stop()
        except Exception:
            pass
        self.on_quit()


def dress_window():
    """Paint the real title bar in this app's own colours.

    Not a frameless window. Going frameless on pywebview costs the resize
    handles, Aero Snap, double-click-to-maximise, minimise from the taskbar,
    the open and close animations and correct behaviour under display
    scaling - each with an open unresolved issue, and pywebview restores none
    of it. A custom caption drawn in HTML buys a matching colour and pays for
    it with every one of those.

    Windows 11 will recolour the caption it is already drawing instead:
    DWMWA_CAPTION_COLOR takes the bar, DWMWA_TEXT_COLOR takes the title, and
    DWMWA_BORDER_COLOR takes the hairline around the window. The minimise
    and close glyphs are the system's own and follow the caption -
    on a dark one they come out white, which is the ask - and they stay the
    system's, so they keep their hover colours, their tooltips, their snap
    layouts flyout and their hit targets at the very edge of the screen.

    Silently does nothing before Windows 11 22000, where the attributes are
    simply not there. The app looks like it did; nothing breaks.
    """
    if os.name != 'nt':
        return None

    DWMWA_USE_IMMERSIVE_DARK_MODE = 20
    DWMWA_BORDER_COLOR = 34
    DWMWA_CAPTION_COLOR = 35
    DWMWA_TEXT_COLOR = 36

    # COLORREF is 0x00BBGGRR, which is the reverse of every hex colour in the
    # stylesheet. #111113 is the window's own background: the caption stops
    # being a lid on the app and becomes the top of it.
    def colorref(hexrgb):
        r, g, b = (int(hexrgb[i:i + 2], 16) for i in (0, 2, 4))
        return ctypes.c_int((b << 16) | (g << 8) | r)

    handle = ctypes.windll.user32.FindWindowW(None, APP_NAME)
    if not handle:
        return None

    def put(attribute, value):
        try:
            return ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.wintypes.HWND(handle), ctypes.c_uint(attribute),
                ctypes.byref(value), ctypes.sizeof(value)) == 0
        except Exception:
            return False

    done = {
        'dark': put(DWMWA_USE_IMMERSIVE_DARK_MODE, ctypes.c_int(1)),
        'caption': put(DWMWA_CAPTION_COLOR, colorref('111113')),
        'text': put(DWMWA_TEXT_COLOR, colorref('EDEEF0')),
        'border': put(DWMWA_BORDER_COLOR, colorref('2A2C30')),
    }
    return done


def _flat_png(width, height, rgb):
    """A solid rectangle, built here rather than kept as a wall of base64.

    Only the Windscribe captcha check wants these, and only for its geometry:
    it needs an image with a known natural width to measure the drawn scale
    against, and a second one to move. What they look like is irrelevant, so
    a file is not worth carrying.
    """
    import struct
    import zlib
    raw = b''.join(b'\x00' + bytes(rgb) * width for _ in range(height))

    def chunk(tag, data):
        body = tag + data
        return (struct.pack('>I', len(data)) + body
                + struct.pack('>I', zlib.crc32(body) & 0xffffffff))

    png = (b'\x89PNG\r\n\x1a\n'
           + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(raw))
           + chunk(b'IEND', b''))
    import base64
    return base64.b64encode(png).decode()


# The sizes a real puzzle arrives at, measured from one: a 700x400 background
# with a 240x240 piece, cut at top=56. Not round numbers picked to be easy -
# at the width the sheet draws them the scale is about 0.45, so an answer that
# forgot to convert back out of drawn pixels is wrong by more than double, and
# a piece that was not scaled with the background covers a third of it.
UI_CHECK_BG = _flat_png(700, 400, (40, 60, 90))
UI_CHECK_PIECE = _flat_png(240, 240, (200, 180, 60))
UI_CHECK_TOP = 56


def ui_check(window):
    """Open the window, photograph it, and say what the page thinks it shows.

        python app/main.py --ui-check

    A window that loads and then does nothing is this app's characteristic
    failure - a script error early on leaves a page that looks finished and
    answers nothing, and neither --selftest nor --probe-test can see it,
    because both stop before there is a window. This one runs the real page,
    reads back the errors it collected before anything else could throw, and
    leaves a picture of each sheet in .state\\ui-check\\.

    It closes the window when it is done, so it is a check rather than a way
    to start the app.
    """
    out = os.path.join(paths.STATE_DIR, 'ui-check')
    os.makedirs(out, exist_ok=True)
    said = {}

    def our_window():
        """This process's own top-level window, by process id.

        The caption is not an identity: a built Relay open beside the one
        being checked answers to the same name, and whichever Windows hands
        back first is the one that gets photographed.
        """
        mine, found = os.getpid(), []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.wintypes.HWND,
                            ctypes.wintypes.LPARAM)
        def each(handle, _):
            length = ctypes.windll.user32.GetWindowTextLengthW(handle)
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                ctypes.windll.user32.GetWindowTextW(handle, buf, length + 1)
                if buf.value == APP_NAME:
                    owner = ctypes.wintypes.DWORD()
                    ctypes.windll.user32.GetWindowThreadProcessId(
                        handle, ctypes.byref(owner))
                    if owner.value == mine:
                        found.append(handle)
                        return False
            return True

        ctypes.windll.user32.EnumWindows(each, 0)
        return found[0] if found else 0

    def shot(name):
        """Our own window, asked to draw itself. In uishot, so that the
        layout audit takes the same photographs rather than its own.

        The process id goes with it. Finding the window by caption alone is
        what main fixed: a built Relay open beside the one being checked
        answers to the same name, and whichever Windows hands back first is
        the one that gets photographed - every picture in one such run came
        back 237x39 and said 600x1110.
        """
        return uishot.shot(name, out, APP_NAME, os.getpid())

    try:
        time.sleep(2.5)
        # In front, or the picture is of whatever is sitting on top of us.
        # Not when it is running on another desktop: bringing it forward
        # there would take the person with it.
        if not vdesk.wanted():
            try:
                handle = ctypes.windll.user32.FindWindowW(None, APP_NAME)
                ctypes.windll.user32.SetForegroundWindow(handle)
                time.sleep(0.5)
            except Exception:
                pass

        said['probe'] = window.evaluate_js('window.__probe && window.__probe()')
        said['errors'] = window.evaluate_js('window.__errs')
        said['main'] = shot('main')

        # How long opening the exit picker takes, first time and second.
        # Clicked and read back in two steps on purpose: showModal() inside a
        # synchronous evaluate_js deadlocks WebView2's message loop, and the
        # window simply never comes back.
        for _ in range(2):
            window.evaluate_js("document.getElementById('pick').click()")
            time.sleep(0.8)
            window.evaluate_js("document.getElementById('picker').close()")
            time.sleep(0.4)
        said['pickerMs'] = window.evaluate_js('window.__pickerMs')

        # The connect button wears its connected look at rest, which is the
        # whole point of it and the one thing a picture of the idle window
        # cannot show. Pretended rather than connected: this is a check, and
        # opening a real tunnel to take a photograph would be rude.
        for mode, name in (('busy', 'act-busy'), ('on', 'act-on')):
            window.evaluate_js(
                "document.getElementById('act').dataset.mode = %r" % mode)
            time.sleep(0.8)
            said[name] = shot(name)
        window.evaluate_js(
            "document.getElementById('act').dataset.mode = 'off'")

        window.evaluate_js("document.getElementById('settings').click()")
        # Long enough for the sweep readout to arrive: it shells out to
        # PowerShell to ask whether another VPN holds the default route, and
        # reading it sooner reads an empty line and calls that a result.
        time.sleep(4)
        # Does the front of the app fit the window it is given? A card that
        # has grown a control since the size was chosen scrolls, or clips the
        # thing above it, and neither shows up in a screenshot of the part
        # that did fit.
        said['fits'] = window.evaluate_js(
            "JSON.stringify({needs: document.querySelector('.app').scrollHeight,"
            " has: window.innerHeight})")
        said['settingsOpen'] = window.evaluate_js(
            "document.getElementById('prefs').open")
        said['settings'] = shot('settings')
        # What the two new sections are actually saying, which is the part a
        # picture of a scrolled sheet can miss.
        # -- the settings, as a stack ---------------------------------
        #
        # A list of four, then the one you picked, then back. Driven rather
        # than looked at: the thing that can be wrong is whether the other
        # three screens are really gone or merely scrolled past, and a
        # screenshot of the right one showing proves neither.
        said['menu'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.menu__name'))"
            ".map(e => e.textContent)")
        said['screensAtRest'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.screen'))"
            ".filter(s => !s.hidden).length")
        window.evaluate_js(
            "document.querySelector('.menu__row[data-goto=servers]').click()")
        time.sleep(0.5)
        said['screenOpen'] = window.evaluate_js(
            "(document.querySelector('.screen:not([hidden])')||{}).dataset"
            " && document.querySelector('.screen:not([hidden])').dataset.screen")
        said['onlyOneScreen'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.screen'))"
            ".filter(s => !s.hidden).length === 1")
        said['menuGoneWhileIn'] = window.evaluate_js(
            "document.getElementById('prefsMenu').hidden")
        said['backOffered'] = window.evaluate_js(
            "!document.getElementById('prefsBack').hidden")
        said['titleFollows'] = window.evaluate_js(
            "document.getElementById('prefsTitle').textContent")
        window.evaluate_js("document.getElementById('prefsBack').click()")
        time.sleep(0.4)
        said['backWorks'] = window.evaluate_js(
            "!document.getElementById('prefsMenu').hidden"
            " && document.querySelectorAll('.screen:not([hidden])').length === 0"
            " && document.getElementById('prefsBack').hidden")
        said['titleBack'] = window.evaluate_js(
            "document.getElementById('prefsTitle').textContent")
        # Into the one the rest of this check needs.
        window.evaluate_js(
            "document.querySelector('.menu__row[data-goto=accounts]').click()")
        time.sleep(0.4)

        # -- the whys, moved into (i) buttons -------------------------------
        #
        # The paragraphs are not deleted, they are relocated - so the test is
        # that the text still exists, not merely that the paragraphs are gone.
        said['infoButtons'] = window.evaluate_js(
            "document.querySelectorAll('.pane .info').length")
        said['whysLeftInline'] = window.evaluate_js(
            "document.querySelectorAll('.pane__why').length")
        said['infoKeptTheWords'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.info__bubble'))"
            ".every(b => b.textContent.trim().length > 40)")
        said['infoHiddenUntilAsked'] = window.evaluate_js(
            "getComputedStyle(document.querySelector('.info__bubble'))"
            ".visibility")

        # -- the roster -----------------------------------------------------
        said['acctPane'] = window.evaluate_js(
            "!!document.getElementById('prefAccounts')")
        said['acctPill'] = window.evaluate_js(
            "document.getElementById('acctPill').textContent")
        said['acctRows'] = window.evaluate_js(
            "document.querySelectorAll('.acct__row').length")
        said['acctSays'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.acct__row')).map("
            "r => r.dataset.provider + ':' + r.dataset.active)")
        # One form for both providers, and the provider switch changes what
        # it asks for rather than which form is shown.
        # The provider chooser, which is a different question from the
        # roster above it: an account can be signed in and still be one you
        # do not want exits from today.
        said['useBoxes'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.use__opt input'))"
            ".map(b => b.value + ':' + (b.disabled ? 'none' : b.checked))")
        said['useCounts'] = window.evaluate_js(
            "[document.getElementById('useSurfsharkN').textContent,"
            " document.getElementById('useWindscribeN').textContent]")

        # Each provider's card opens its own page; one account per provider,
        # so the roster is emptied in this window first or the form would be
        # the "already has its account" sentence instead.
        window.evaluate_js(
            "acct.rows = []; acct.provider = 'surfshark'; acctShowForm(true)")
        time.sleep(0.5)
        # A dialog over the pane, not a form unfolding inside the list - the
        # list is what "is this one already here" needs to still see.
        said['acctFormOpen'] = window.evaluate_js(
            "document.getElementById('acctDlg').open")
        said['acctCapSurfshark'] = window.evaluate_js(
            "document.getElementById('acctUserCap').textContent")
        window.evaluate_js("acctSetProvider('windscribe'); acctShowForm(true)")
        time.sleep(0.3)
        said['acctCapWindscribe'] = window.evaluate_js(
            "document.getElementById('acctUserCap').textContent")
        said['acctTwoShown'] = window.evaluate_js(
            "!document.getElementById('acctTwoWrap').hidden")
        said['acctForm'] = shot('settings-add-account')
        # A file permission error crosses the pywebview bridge as a rejected
        # promise. The form must report it and release the controls, rather
        # than leaving the person looking at "Saving..." forever.
        window.evaluate_js("""
            window.__acctAddReal = window.pywebview.api.accountAdd;
            window.pywebview.api.accountAdd = () => Promise.reject(
                new Error('Permission denied: accounts.json'));
            acctSetProvider('surfshark');
            acctShowForm(true);
            document.getElementById('acctUser').value = 'test-service-user';
            document.getElementById('acctPass').value = 'test-password';
            document.getElementById('acctSave').click();
        """)
        time.sleep(0.5)
        said['acctSaveError'] = window.evaluate_js(
            "document.getElementById('acctNewSaid').textContent")
        said['acctSaveReadyAfterError'] = window.evaluate_js(
            "!document.getElementById('acctSave').disabled")
        said['acctSaveErrorShot'] = shot('settings-add-account-error')
        window.evaluate_js("""
            window.pywebview.api.accountAdd = window.__acctAddReal;
            document.getElementById('acctUser').value = '';
            document.getElementById('acctPass').value = '';
        """)
        window.evaluate_js("document.getElementById('acctCancel').click()")
        time.sleep(0.3)
        said['acctFormClosed'] = window.evaluate_js(
            "!document.getElementById('acctDlg').open")
        said['accounts'] = shot('settings-accounts')

        # -- the Windscribe puzzle ------------------------------------
        #
        # Driven rather than looked at, because the part that can be wrong is
        # arithmetic and not appearance: the answer has to be given in the
        # background image's own pixels, and what the drag produces is
        # positions in a box that is a different width. A screenshot of a
        # piece in the right place proves none of that.
        #
        # Letting go now sends the puzzle, so the bridge call is replaced
        # first with one that writes down what it was given. Without that,
        # running this test would attempt a real login against a real
        # account - and there is a rate limiter and a lockout on the other
        # end of that. Recording it is also the better test: what matters is
        # what would have been sent.
        said['wsPane'] = window.evaluate_js(
            "!!document.getElementById('acctWsTools')")
        window.evaluate_js("""
            (function () {
              window.__wsReal = window.pywebview.api.windscribeFinish;
              window.__wsSent = null;
              window.pywebview.api.windscribeFinish =
                (token, solution, trailX, trailY, code2fa) => {
                  window.__wsSent = {token, solution, trailX, trailY, code2fa};
                  return Promise.resolve(
                    {ok: false, error: 'not sent - ui-check stub'});
                };
            })()""")

        # The token comes from the call that fetched the puzzle, and this
        # test skips that call - so it is stood in for here. Without it the
        # submit refuses, correctly, and the drag looks broken for a reason
        # that only exists in the test.
        # With the add-account dialog already up, which is where a real
        # puzzle arrives from - one modal opening over another, and the drag
        # having to work in the top one. Shown on its own, this test passed
        # while the flow it stands for was never tried.
        window.evaluate_js("acctShowForm(true); acctSetProvider('windscribe')")
        time.sleep(0.5)
        window.evaluate_js(
            f"wsShowCaptcha({{kind:'slider',top:{UI_CHECK_TOP},"
            f"background:'{UI_CHECK_BG}',slider:'{UI_CHECK_PIECE}'}});"
            "ws.token = 'ui-check-token'")
        time.sleep(1.5)
        said['captchaOverForm'] = window.evaluate_js(
            "document.getElementById('acctDlg').open"
            " && document.getElementById('wsCapDlg').open")
        # The one that decides whether it can be dragged at all: the piece
        # has to be the topmost thing under the pointer where it is drawn.
        said['captchaOnTop'] = window.evaluate_js(
            "(() => { const p = document.getElementById('wsCapPc');"
            " const b = p.getBoundingClientRect();"
            " const hit = document.elementFromPoint(b.left + b.width / 2,"
            "                                       b.top + b.height / 2);"
            " return hit === p ? 'the piece' : (hit && hit.id) || 'something else'; })()")
        # A dialog, so that "is it up" is a question about the window rather
        # than about a hidden attribute somewhere down the settings sheet.
        said['wsCaptchaShown'] = window.evaluate_js(
            "document.getElementById('wsCapDlg').open")
        said['wsScale'] = window.evaluate_js('ws.scale')
        # The two widths the clamp is built out of. Reported because when a
        # drag comes back pinned at zero these are the only two numbers that
        # can be responsible, and neither is visible in a screenshot.
        said['wsStageW'] = window.evaluate_js(
            "document.getElementById('wsCapStage').getBoundingClientRect().width")
        said['wsPieceW'] = window.evaluate_js(
            "document.getElementById('wsCapPc').offsetWidth")
        # The piece is scaled with the background rather than drawn at its own
        # 240px, and sits where the cut is. Both are what make the puzzle
        # solvable at all: an unscaled piece covers a third of the picture.
        said['wsPieceTop'] = window.evaluate_js(
            "document.getElementById('wsCapPc').style.top")
        said['wsCaptcha'] = shot('settings-windscribe')

        # A drag in three moves, so the trail has to collect more than the
        # endpoint. Dispatched at the piece, which is the handle, and from a
        # cursor 7px below the top of the picture - the y values sent are
        # measured from there, so a wrong origin shows up as a trail of the
        # wrong numbers rather than as anything visible.
        window.evaluate_js("""
            (function () {
              const pc = document.getElementById('wsCapPc');
              const box = document.getElementById('wsCapStage')
                            .getBoundingClientRect();
              const y = box.top + 7;
              const at = (type, x) => pc.dispatchEvent(new PointerEvent(type, {
                clientX: x, clientY: y, pointerId: 1, bubbles: true }));
              at('pointerdown', box.left + 10);
              at('pointermove', box.left + 40);
              at('pointermove', box.left + 80);
              at('pointermove', box.left + 120);
              at('pointerup', box.left + 120);
            })()""")
        # Let go is the answer, so by now it should already have gone.
        time.sleep(1.2)

        said['wsLeft'] = window.evaluate_js('ws.left')
        said['wsSolution'] = window.evaluate_js('wsSolution()')
        # The piece must have moved, and the rail's knob with it.
        said['wsPieceMoved'] = window.evaluate_js(
            "document.getElementById('wsCapPc').style.transform")
        said['wsKnobFollowed'] = window.evaluate_js(
            "document.getElementById('wsCapKnob').style.transform")

        # What letting go actually sent - the whole point of the change, and
        # the thing that was silently not happening before.
        said['wsAutoSent'] = window.evaluate_js('!!window.__wsSent')
        said['wsSentSolution'] = window.evaluate_js(
            'window.__wsSent && window.__wsSent.solution')
        said['wsSentMatches'] = window.evaluate_js(
            'window.__wsSent && window.__wsSent.solution === wsSolution()')
        said['wsSentTrail'] = window.evaluate_js(
            'window.__wsSent && window.__wsSent.trailX.length')
        # The trail carries the piece's position, not the cursor's - so the
        # last x has to be the piece's left, and not the pointer's distance
        # across the screen.
        said['wsTrailIsPiece'] = window.evaluate_js(
            'window.__wsSent && window.__wsSent.trailX[window.__wsSent.trailX.length - 1]'
            ' === Math.round(ws.left)')
        # And y is measured from the top of the picture, so a cursor 7px down
        # reads as 7 rather than as several hundred.
        said['wsTrailY'] = window.evaluate_js(
            'window.__wsSent && window.__wsSent.trailY[0]')
        said['wsTrailWhole'] = window.evaluate_js(
            'window.__wsSent && window.__wsSent.trailX.every(Number.isInteger)'
            ' && window.__wsSent.trailY.every(Number.isInteger)')
        # An answer has to land inside what the puzzle can accept, which is
        # the background's own width less the piece - 460 for a real one.
        said['wsSolutionInRange'] = window.evaluate_js(
            'wsSolution() >= 0 && wsSolution() <= 700 - 240')
        # And a rejected puzzle takes the dialog down with it rather than
        # leaving a spent token on screen.
        said['wsClosedOnFail'] = window.evaluate_js(
            "!document.getElementById('wsCapDlg').open && ws.token === null")
        # Where the reason lands moved with the pane: the Windscribe section
        # became one row of the account roster, and a rejected puzzle now
        # reports on the add-account form it was opened from.
        said['wsToldWhy'] = window.evaluate_js(
            "document.getElementById('acctNewSaid').textContent")

        window.evaluate_js(
            'window.pywebview.api.windscribeFinish = window.__wsReal')
        window.evaluate_js('wsHideCaptcha()')
        said['wsCleared'] = window.evaluate_js(
            "!document.getElementById('wsCapDlg').open && ws.token === null")
        # And the form it opened over. Left up, it is a modal covering every
        # screenshot taken after this point - which is how the exits shot
        # came back showing the add-account dialog.
        window.evaluate_js('acctShowForm(false)')
        time.sleep(0.4)
        said['formClosedAfterCaptcha'] = window.evaluate_js(
            "!document.getElementById('acctDlg').open")
        said['sweep'] = window.evaluate_js(
            "document.getElementById('sweepSaid').textContent")
        said['sweepFolder'] = window.evaluate_js(
            "document.getElementById('sweepFolder').textContent")
        window.evaluate_js(
            "document.getElementById('prefSweep').scrollIntoView({block:'start'})")
        time.sleep(0.6)
        said['settingsSweep'] = shot('settings-sweep')
        window.evaluate_js(
            "document.getElementById('prefSweep').scrollIntoView({block:'end'})")
        time.sleep(0.6)
        said['settingsEnd'] = shot('settings-end')
        said['sites'] = window.evaluate_js(
            "document.getElementById('sweepSites').value")
        said['siteFolders'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('#siteFolders .chip'))"
            ".map(c => c.textContent)")

        # The narrowing controls, driven rather than looked at. Every one of
        # them goes out to Python and comes back with a different number, and
        # a chip that looks selected while the count has not moved is the
        # failure this cannot see any other way.
        #
        # Whatever it finds is put back at the end: these choices are kept
        # between runs, and a check that quietly rewrites a setting is a check
        # that costs more than it is worth.
        was = window.evaluate_js('window.__probe()')
        said['choices'] = {'before': {'scope': was.get('sweepScope'),
                                      'chosen': was.get('sweepChosen'),
                                      'count': was.get('sweepCount')}}

        def press(selector):
            # Missing is a result, not a crash. A folder whose addresses have
            # never been looked up has no company chips at all, and that is a
            # state worth checking rather than one that should stop the check.
            return window.evaluate_js(
                "(() => { const el = document.querySelector(%s);"
                " if (!el || el.disabled) return false;"
                " el.click(); return true; })()" % json.dumps(selector))

        def click_and_read(selector, label):
            if not press(selector):
                said['choices'][label] = 'not offered'
                return None
            time.sleep(1.2)
            now = window.evaluate_js('window.__probe()')
            said['choices'][label] = {'scope': now.get('sweepScope'),
                                      'chosen': now.get('sweepChosen'),
                                      'count': now.get('sweepCount'),
                                      'minutes': now.get('sweepMinutes')}
            return now

        def pin_and_read(selector, label):
            if not press(selector):
                said['pinChoices'][label] = 'not offered'
                return None
            time.sleep(1.2)
            now = window.evaluate_js('window.__probe()')
            said['pinChoices'][label] = {'route': now.get('pinRoute'),
                                         'port': now.get('pinPort'),
                                         'addresses': now.get('pinMaxIps'),
                                         'blocked': now.get('pinBlocked')}
            return now

        click_and_read('.scope__row[data-scope="company"]', 'onePerCompany')
        click_and_read('#sweepLords .chip', 'andOneCompany')
        said['choicesShot'] = shot('settings-choices')

        # And what Start looks like once it is running, which is a state no
        # picture of the sheet at rest can show. Pretended, not started: a
        # sweep takes an afternoon and takes the connection down with it.
        window.evaluate_js(
            "document.getElementById('sweepGo').dataset.mode = 'running'")
        time.sleep(0.9)
        said['runningShot'] = shot('settings-running')
        window.evaluate_js(
            "document.getElementById('sweepGo').dataset.mode = 'idle'")

        # The cap, stepped rather than typed - the two chevrons replaced the
        # browser's own spinner and nothing else exercises them.
        click_and_read('#sweepFirstUp', 'cappedUp')
        said['capField'] = window.evaluate_js(
            "document.getElementById('sweepFirst').value")
        click_and_read('#sweepFirstDown', 'cappedDown')
        window.evaluate_js(
            "document.getElementById('sweepFirst').value = '';"
            "document.getElementById('sweepFirst')"
            ".dispatchEvent(new Event('change'))")
        time.sleep(1.0)

        click_and_read('#sweepLords .chip', 'chipOffAgain')
        click_and_read('.scope__row[data-scope="%s"]'
                       % (was.get('sweepScope') or 'all'), 'restored')

        # -- and the section above it, which is where the files come from --
        #
        # Pinning has a folder in, a folder out and one decision in between,
        # and that decision is the only half of it that can be wrong. Driven
        # rather than photographed: a route that looks chosen on screen while
        # Python still believes the other one is exactly the failure a picture
        # cannot show.
        window.evaluate_js(
            "document.getElementById('prefPin').scrollIntoView({block:'start'})")
        time.sleep(0.9)
        said['pin'] = {
            'said': window.evaluate_js(
                "document.getElementById('pinSaid').textContent"),
            'route': window.evaluate_js(
                "document.getElementById('pinRouteSaid').textContent"),
            'from': window.evaluate_js(
                "document.getElementById('pinFolder').textContent"),
            'into': window.evaluate_js(
                "document.getElementById('pinOut').textContent"),
            'waiting': window.evaluate_js(
                "document.getElementById('pinCount').textContent"),
            # Blank until the proxy has really been asked; jade or red after.
            'proxyNode': window.evaluate_js(
                "document.getElementById('pinRouteStep').dataset.live || ''"),
            # The way out of the pane: what it wrote is worth nothing until
            # something is reading from it.
            'use': window.evaluate_js(
                "Array.from(document.querySelectorAll('#pinUse .chip'))"
                ".map(c => c.textContent)"),
        }
        said['pinShot'] = shot('settings-pin')

        was_pin = window.evaluate_js('window.__probe()')
        said['pinChoices'] = {'before': {'route': was_pin.get('pinRoute'),
                                         'port': was_pin.get('pinPort'),
                                         'addresses': was_pin.get('pinMaxIps'),
                                         'waiting': was_pin.get('pinTotal')}}
        pin_and_read('.seg__opt[data-route="direct"]', 'straightOut')
        said['pinDirectShot'] = shot('settings-pin-direct')
        pin_and_read('.seg__opt[data-route="proxy"]', 'throughAProxy')
        pin_and_read('#pinMaxUp', 'oneMoreAddress')
        pin_and_read('#pinMaxDown', 'oneFewer')
        # Put back what it found. These are kept between runs, and a check
        # that quietly rewrites a setting costs more than it is worth.
        pin_and_read('.seg__opt[data-route="%s"]'
                     % (was_pin.get('pinRoute') or 'proxy'), 'restored')

        # And what it looks like with something on it, which no picture of
        # the sheet at rest can show. The events below are the resolver's own
        # vocabulary in its own order - the same ones pin-test.py asserts the
        # reader turns its output into - replayed into the page rather than
        # earned, because earning them means writing a folder full of files
        # to take a photograph.
        window.evaluate_js(
            "window.onPin({phase:'starting',total:3,out:'',"
            " route:'proxy',port:10808});"
            "window.onPin({phase:'route',via:'http://127.0.0.1:10808'});"
            "window.onPin({phase:'result',done:1,total:3,"
            " source:'de-fra.prod.surfshark.com_tcp.ovpn',"
            " name:'de-fra.prod.surfshark.com_tcp_146.70.160.213.ovpn',"
            " outcome:'reachable',ip:'146.70.160.213',port:1443});"
            "window.onPin({phase:'forged',host:'jp-tok.prod.surfshark.com',"
            " addresses:'10.10.34.35'});"
            "window.onPin({phase:'result',done:2,total:3,"
            " source:'jp-tok.prod.surfshark.com_tcp.ovpn',"
            " name:'jp-tok.prod.surfshark.com_tcp_146.70.211.107.ovpn',"
            " outcome:'unreachable',ip:'146.70.211.107',port:1443});"
            "window.onPin({phase:'result',done:3,total:3,"
            " source:'notes.ovpn',outcome:'skipped',"
            " detail:'no remote line, skipped'})")
        # The list is at the bottom of the pane, so the picture has to be of
        # the bottom of it.
        window.evaluate_js(
            "document.getElementById('prefPin').scrollIntoView({block:'end'})")
        time.sleep(0.9)
        said['pinRunningShot'] = shot('settings-pin-running')
        said['pinRows'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('#pinTally li'))"
            ".map(li => li.dataset.outcome + ' - ' + li.textContent)")
        window.evaluate_js(
            "window.onPin({phase:'finished',read:2,total:3,written:2,"
            " reachable:1,unreachable:1,skipped:1,out:'',inFolder:0,"
            " route:'http://127.0.0.1:10808',cancelled:false,error:null})")
        time.sleep(0.7)
        said['pinFinished'] = window.evaluate_js(
            "document.getElementById('pinSaid').textContent")
        said['pinDoneShot'] = shot('settings-pin-done')
        # Back to what the pane really has to say, so the check leaves the
        # page as it found it.
        window.evaluate_js("document.getElementById('pinTally').hidden = true;"
                           "refreshPin(true)")
        time.sleep(1.2)
        # The foot of the pane with nothing running, which is where the way
        # out of it lives: a folder full of pinned configs is worth nothing
        # until something is reading from it.
        window.evaluate_js(
            "document.getElementById('prefPin').scrollIntoView({block:'end'})")
        time.sleep(0.6)
        said['pinRestShot'] = shot('settings-pin-rest')

        window.evaluate_js("document.getElementById('prefsClose').click();"
                           "document.getElementById('pick').click()")
        time.sleep(1.2)
        said['pickerOpen'] = window.evaluate_js(
            "document.getElementById('picker').open")
        said['picker'] = shot('picker')
        # Which provider each country's exits come from, said on the row. The
        # point of the tag is the rows backed by both: with one provider
        # switched on it is decoration, and with two it is the only thing
        # that says which credential is about to open the exit.
        said['rowsTagged'] = window.evaluate_js(
            "document.querySelectorAll('.row .row__tag:not(.row__tag--none)').length")
        said['rowsWithBoth'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row'))"
            ".filter(r => r.querySelectorAll("
            "'.row__tag:not(.row__tag--none)').length > 1).length")
        said['tagLetters'] = window.evaluate_js(
            "Array.from(new Set(Array.from("
            "document.querySelectorAll('.row__tag:not(.row__tag--none)'))"
            ".map(t => t.textContent))).sort()")
        said['tagSaysWhich'] = window.evaluate_js(
            "(document.querySelector('.row__tag:not(.row__tag--none)') || {}).title")

        # -- one country, two ways into it ----------------------------
        #
        # Fed synthetic countries rather than whatever is pinned today: the
        # case that matters is a country both providers reach, and whether
        # this machine happens to have one is not something a test should
        # depend on. The rows are the real ones, built by the real builder.
        window.evaluate_js("""
            (function () {
              window.__realCountries = state.countries;
              state.countries = [
                {code: 'zz', name: 'Bothland', alias: '', cities: 2, count: 12,
                 best: null, by: {surfshark: 9, windscribe: 3}},
                {code: 'zy', name: 'Onlyland', alias: '', cities: 1, count: 4,
                 best: null, by: {windscribe: 4}}
              ];
              drawList('');
            })()""")
        time.sleep(0.6)
        # One row per place now, with a sign for each provider that backs
        # it - the rows-per-provider said less than the signs do and cost a
        # line each, on a list whose whole job is to be scanned.
        said['splitRows'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row[data-code]'))"
            ".map(r => r.dataset.code).filter(c => c.startsWith('z'))")
        said['splitSigns'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row[data-code=zz]"
            " .row__tag:not(.row__tag--none)')).map(t => t.textContent + ':' + t.dataset.state)")
        said['splitOneSign'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row[data-code=zy]"
            " .row__tag:not(.row__tag--none)')).map(t => t.textContent)")
        # And the sign's colour is that provider's own tally, which is the
        # whole reason it replaced the rows: a provider nobody asked about
        # must not inherit the other one's verdict.
        said['signStates'] = window.evaluate_js(
            "(() => { const n = {};"
            " for (const t of document.querySelectorAll('.row__tag:not(.row__tag--none)'))"
            "   n[t.dataset.state] = (n[t.dataset.state] || 0) + 1;"
            " return n; })()")
        # The rows must all be one height. Tags used to sit under the name,
        # so a country that had them was half a row taller than one that did
        # not, for a reason nothing on screen explained.
        said['rowHeights'] = window.evaluate_js(
            "Array.from(new Set(Array.from("
            "document.querySelectorAll('.row:not(.row--auto)'))"
            ".map(r => Math.round(r.getBoundingClientRect().height)))).sort()")
        said['splitSignTitles'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row[data-code=zz]"
            " .row__tag:not(.row__tag--none)')).map(t => t.title)")
        # A country only one provider reaches stays a single plain row - if
        # everything split, the split would mean nothing.
        said['splitLeavesSingles'] = window.evaluate_js(
            'document.querySelectorAll(".row[data-code=zy]").length === 1'
            ' && document.querySelectorAll(".row[data-code^=\'zy:\']").length === 0')
        # And picking one of the sub-rows is what tells the app which.
        said['splitPickable'] = window.evaluate_js(
            '!!document.querySelector(".row[data-code=\'zz:windscribe\']")')
        said['splitNames'] = window.evaluate_js(
            "nameOf('zz:windscribe') + ' | ' + nameOf('zz')")
        # Indented rows must still fit. .row is width:100%, so an indent put
        # on as a margin makes every one of them overhang by exactly the
        # indent and gives the list a horizontal scrollbar.
        said['splitOverflows'] = window.evaluate_js(
            "(() => { const l = document.getElementById('list');"
            " return l.scrollWidth - l.clientWidth; })()")
        said['splitWidest'] = window.evaluate_js(
            "(() => { const l = document.getElementById('list').getBoundingClientRect();"
            " return Math.max(0, ...Array.from(document.querySelectorAll('.row'))"
            ".map(r => Math.round(r.getBoundingClientRect().right - l.right))); })()")
        said['splitShot'] = shot('picker-split')
        window.evaluate_js(
            "state.countries = window.__realCountries; drawList('')")
        # A country only one of them reaches is the other half of the same
        # claim - if every row carried both tags the tag would mean nothing.
        said['rowsOneOnly'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row'))"
            ".filter(r => r.querySelectorAll("
            "'.row__tag:not(.row__tag--none)').length === 1).length")
        # And the chosen row, which is the only one that looks different and
        # is almost never the one at the top of the list.
        said['pickedRow'] = window.evaluate_js(
            "(() => { const r = document.querySelector('.row.is-picked');"
            " if (!r) return null;"
            " r.scrollIntoView({block: 'center'});"
            " return r.dataset.code; })()")
        time.sleep(0.7)
        # -- cities, marks, stars and order ---------------------------
        #
        # The four things Windscribe's own list has that ours did not, and
        # three of them come off data we were already downloading and
        # throwing away.
        # Shut by default now, which is the point - every country's cities
        # at once was a list of cities pretending to be a list of countries.
        said['citiesShutAtRest'] = window.evaluate_js(
            "document.querySelectorAll('.row--city').length")
        said['expandersOffered'] = window.evaluate_js(
            "document.querySelectorAll('[data-expand]').length")
        # From partway down, because the bug was that opening one threw the
        # list back to the top and lost the row that had just been clicked.
        window.evaluate_js(
            "document.getElementById('list').scrollTop = 320")
        time.sleep(0.4)
        said['scrollBefore'] = window.evaluate_js(
            "document.getElementById('list').scrollTop")
        window.evaluate_js(
            "(() => { const ps = document.querySelectorAll('[data-expand]');"
            " const p = ps[Math.min(3, ps.length - 1)];"
            " if (p) p.click(); return !!p; })()")
        time.sleep(0.9)
        said['scrollAfter'] = window.evaluate_js(
            "document.getElementById('list').scrollTop")
        said['cityRows'] = window.evaluate_js(
            "document.querySelectorAll('.row--city').length")
        said['expandDidNotConnect'] = window.evaluate_js(
            "document.getElementById('picker').open && state.mode !== 'busy'")
        said['cityNicks'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row--city .row__nick'))"
            ".slice(0, 4).map(e => e.textContent)")
        said['cityMarks'] = window.evaluate_js(
            "(() => { const r = document.querySelector('.row--city');"
            " if (!r) return null;"
            " return { load: !!r.querySelector('.load'),"
            "          marks: Array.from(r.querySelectorAll('.mark'))"
            "                      .map(m => m.textContent) }; })()")
        # A star is inside a row that would otherwise take the click and
        # connect somewhere, so the one thing worth asserting is that it
        # does not - and that the row it names goes to the top.
        # From a known state, and put back afterwards. A test that toggles
        # leaves the toggle where it left it, so the next run starts from the
        # opposite of what this one assumed and asserts the reverse.
        window.evaluate_js(
            "(async () => { for (const c of state.favourites.slice())"
            "   await window.pywebview.api.toggleFavourite(c);"
            " state.favourites = []; })()")
        time.sleep(0.8)
        said['starBefore'] = window.evaluate_js(
            "(document.querySelectorAll('.row[data-code]')[1] || {}).dataset"
            " && document.querySelectorAll('.row[data-code]')[1].dataset.code")
        window.evaluate_js(
            "(() => { const rows = document.querySelectorAll('.row[data-code]');"
            " const s = rows[1] && rows[1].querySelector('[data-star]');"
            " if (s) s.click(); return !!s; })()")
        time.sleep(1.0)
        said['starDidNotConnect'] = window.evaluate_js(
            "document.getElementById('picker').open && state.mode !== 'busy'")
        # Past the "Fastest available" row, which is always first and is not
        # a place - so the starred one is the first country, not the first
        # row.
        said['starFloatsUp'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row[data-code]'))"
            ".map(r => r.dataset.code).filter(c => c !== 'auto')[0]")
        said['starKept'] = window.evaluate_js('state.favourites.slice(0, 3)')
        # And unstarred again, so the roster this check leaves behind is the
        # one it found.
        window.evaluate_js(
            "(() => { const s = document.querySelector('[data-star][data-on=true]');"
            " if (s) s.click(); })()")
        time.sleep(0.6)
        said['starCleared'] = window.evaluate_js('state.favourites.length')
        # And the order really is a choice now.
        window.evaluate_js(
            "document.querySelector('#sortBy [data-sort=name]').click()")
        time.sleep(0.8)
        said['sortedByName'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row:not(.row--city)"
            "[data-code]')).slice(0, 4).map(r => r.dataset.code)")
        # If the picker has closed by here, something in the steps above
        # picked a row - which is worth knowing about, because none of them
        # is supposed to.
        said['pickerStillOpen'] = window.evaluate_js(
            "document.getElementById('picker').open")
        said['modeNow'] = window.evaluate_js('state.mode')
        said['citiesShot'] = shot('picker-cities')

        # -- picking one connects to it -------------------------------
        #
        # Stubbed, because the assertion is that choosing calls connect with
        # the code that was chosen - not that this machine can reach Austria
        # right now. Letting it through would also leave the check having
        # moved the Windows proxy, which is not a thing a check should do.
        window.evaluate_js("""
            (function () {
              window.__realConnect = window.pywebview.api.connect;
              window.__connectedTo = null;
              window.pywebview.api.connect = (code) => {
                window.__connectedTo = code;
                return Promise.resolve({ok: true});
              };
            })()""")
        window.evaluate_js(
            "(() => { const r = Array.from("
            "document.querySelectorAll('.row[data-code]'))"
            ".find(r => r.dataset.code !== 'auto');"
            " if (r) r.click(); return r && r.dataset.code; })()")
        time.sleep(1.0)
        said['pickConnected'] = window.evaluate_js('window.__connectedTo')
        said['pickClosedSheet'] = window.evaluate_js(
            "!document.getElementById('picker').open")
        # Put it all back: the real call, the idle state, and the status
        # line, which choose() had set to CONNECTING and which nothing else
        # resets while the connection it describes never happened.
        window.evaluate_js(
            'window.pywebview.api.connect = window.__realConnect;'
            "state.mode = 'off'; render();"
            "setStatus('DISCONNECTED', 'off', '', '');"
            'openPicker()')
        time.sleep(1.0)
        # Asserted, because the rows stay in the DOM whether the sheet is up
        # or not - so every check after this one passed while the screenshots
        # showed the window behind it.
        said['pickerBackOpen'] = window.evaluate_js(
            "document.getElementById('picker').open")
        window.evaluate_js(
            "document.querySelector('#sortBy [data-sort=name]').click()")

        # -- which answered, and how fast -----------------------------
        #
        # Read off the real list rather than a synthetic one, because the
        # point of the feature is what it says about exits that have been
        # asked - and by now some of these have been.
        # Testing is per row now, so what proves the feature is on the page
        # is a row carrying its own control, not one button in the header.
        said['reachBar'] = window.evaluate_js(
            "!!document.querySelector('.row [data-test]')")
        said['rowStates'] = window.evaluate_js(
            "(() => { const n = {};"
            " for (const r of document.querySelectorAll('.row[data-state]'))"
            "   n[r.dataset.state] = (n[r.dataset.state] || 0) + 1;"
            " return n; })()")
        said['rowsSayMs'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row__meta'))"
            ".filter(e => / ms| s$|blocked here/.test(e.textContent)).length")
        # Opening one country's exits, which is the "each server" half.
        window.evaluate_js(
            "(() => { const m = document.querySelector('[data-exits]');"
            " if (m) m.click(); return !!m; })()")
        time.sleep(1.2)
        said['exitsOpened'] = window.evaluate_js(
            "document.querySelectorAll('.exit').length")
        said['exitsPickable'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.exit'))"
            ".every(e => (e.dataset.code || '').startsWith('file:'))")
        said['exitsSay'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.exit')).slice(0, 4).map("
            "e => e.dataset.state + ' ' + (e.querySelector('.exit__ping') ? e.querySelector('.exit__ping').textContent : 'marked'))")
        # Which provider each exit is, and that opening one did not throw
        # the reader back to the top of the list.
        said['exitSigns'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.exit .row__tag:not(.row__tag--none)'))"
            ".slice(0, 4).map(t => t.textContent + ':' + t.dataset.state)")
        said['exitNames'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.exit__name'))"
            ".slice(0, 3).map(e => e.textContent)")
        said['exitsShot'] = shot('picker-exits')
        # A country whose every address was refused. It has to read as
        # different from one nobody has asked yet - that difference is the
        # whole feature, and it is the one thing a colour alone cannot carry.
        said['blockedSays'] = window.evaluate_js(
            "(() => { const r = document.querySelector('.row[data-state=blocked]');"
            " if (!r) return null; r.scrollIntoView({block: 'center'});"
            " return r.querySelector('.row__name').textContent + ' | '"
            "      + r.querySelector('.row__meta').textContent; })()")
        time.sleep(0.7)
        said['blockedShot'] = shot('picker-blocked')
        # -- a sweep of the whole list ---------------------------------
        #
        # Asked of the rendered page rather than of the code, because every
        # one of these has been wrong at some point in a way the code read
        # correctly: a row two pixels wider than the list, a control that
        # lost its column, a name that came out as its own filename.
        said['audit'] = window.evaluate_js(r"""
            (function () {
              const list = document.getElementById('list');
              const box = list.getBoundingClientRect();
              // Only the rows actually on screen. The list uses
              // content-visibility, so anything scrolled out of view reports
              // its contain-intrinsic-size placeholder rather than a height
              // anything has measured - and comparing those against real
              // ones invents a difference that is not on the page.
              const rows = Array.from(list.querySelectorAll('.row[data-code]'))
                .filter((r) => {
                  const b = r.getBoundingClientRect();
                  return b.bottom > box.top && b.top < box.bottom;
                });
              const heights = new Set();
              const bad = [];
              let noName = 0, noChip = 0, escaped = 0, rawCode = 0;
              for (const r of rows) {
                const rb = r.getBoundingClientRect();
                heights.add(Math.round(rb.height));
                if (rb.right > box.right + 0.5 || rb.left < box.left - 0.5) {
                  bad.push(r.dataset.code);
                }
                const n = r.querySelector('.row__name');
                if (!n || !n.textContent.trim()) noName++;
                // A name that still looks like a filename or a code.
                if (n && /\.ovpn|\.prod\.|totallyacdn/.test(n.textContent)) rawCode++;
                if (!r.querySelector('.chip')) noChip++;
                if (r.querySelector('.row__meta') &&
                    r.querySelector('.row__meta').scrollWidth
                      > r.querySelector('.row__meta').clientWidth + 1) escaped++;
              }
              // The right-hand controls must all start at the same x, or the
              // column reads as ragged however tidy each row is on its own.
              const starXs = new Set(Array.from(
                list.querySelectorAll('.row > .star'))
                .map(e => Math.round(e.getBoundingClientRect().left)));
              return {
                rows: rows.length,
                heights: [...heights].sort((a, b) => a - b),
                overflowing: bad.slice(0, 4),
                // What sticks out, which is the only sideways overflow a
                // person can see. Not scrollWidth against clientWidth, which
                // differ by the list's own padding and by the width a
                // vertical scrollbar takes back after the rows were sized
                // without it; and not scrollLeft, which moves under script
                // even on a box whose overflow-x is hidden. Both of those
                // report eight pixels of nothing on a list where no row
                // overhangs by one.
                sideways: (function () {
                  let by = 0;
                  for (const el of list.querySelectorAll('.row, .exit')) {
                    const b = el.getBoundingClientRect();
                    by = Math.max(by, b.right - box.right, box.left - b.left);
                  }
                  return Math.round(by);
                })(),
                withoutName: noName,
                withoutFlag: noChip,
                nameIsAFilename: rawCode,
                metaTruncated: escaped,
                starColumns: [...starXs].sort((a, b) => a - b),
                // And if the list scrolls sideways at all, which element is
                // sticking out. "8px of overflow" is not actionable; the
                // class of the thing causing it is.
                overflowX: getComputedStyle(list).overflowX,
                padding: getComputedStyle(list).paddingLeft + '/'
                  + getComputedStyle(list).paddingRight,
                widest: (function () {
                  let worst = null, by = 0;
                  for (const el of list.querySelectorAll('*')) {
                    const over = el.getBoundingClientRect().right - box.right;
                    if (over > by) { by = over; worst = el; }
                  }
                  for (const el of list.querySelectorAll('*')) {
                    const under = box.left - el.getBoundingClientRect().left;
                    if (under > by) { by = under; worst = el; }
                  }
                  return worst
                    ? `${worst.className} ${Math.round(by)}px` : 'nothing';
                })(),
              };
            })()""")
        said['whyTall'] = window.evaluate_js("""
            (function () {
              const pick = (sel) => document.querySelector(sel);
              const shape = (r) => {
                if (!r) return null;
                const cs = getComputedStyle(r);
                const copy = r.querySelector('.row__copy');
                const meta = r.querySelector('.row__meta');
                return {
                  code: r.dataset.code,
                  h: Math.round(r.getBoundingClientRect().height),
                  pad: cs.paddingTop + '/' + cs.paddingBottom,
                  copyH: copy ? Math.round(copy.getBoundingClientRect().height) : 0,
                  metaH: meta ? Math.round(meta.getBoundingClientRect().height) : 0,
                  metaW: meta ? Math.round(meta.getBoundingClientRect().width) : 0,
                  metaScroll: meta ? meta.scrollWidth : 0,
                  kids: Array.from(r.children).map(k => k.className),
                };
              };
              const rows = Array.from(
                document.querySelectorAll('.row[data-code]'));
              const short = rows.find(r =>
                Math.round(r.getBoundingClientRect().height) < 60);
              const tall = rows.find(r =>
                Math.round(r.getBoundingClientRect().height) >= 60);
              return {short: shape(short), tall: shape(tall)};
            })()""")
        said['auditDetail'] = window.evaluate_js("""
            (function () {
              const out = {tall: [], cut: []};
              const lb = document.getElementById('list').getBoundingClientRect();
              for (const r of document.querySelectorAll('.row[data-code]')) {
                const b = r.getBoundingClientRect();
                if (b.bottom <= lb.top || b.top >= lb.bottom) continue;
                const h = Math.round(b.height);
                if (h !== 53) out.tall.push(r.dataset.code + ':' + h);
                const m = r.querySelector('.row__meta');
                if (m && m.scrollWidth > m.clientWidth + 1) {
                  out.cut.push(r.dataset.code + ' :: ' + m.textContent);
                }
              }
              return out;
            })()""")
        # Search, which is the other way into the same list.
        window.evaluate_js(
            "document.getElementById('search').value = 'net';"
            "drawList('net')")
        time.sleep(0.6)
        said['searchFound'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row[data-code]'))"
            ".map(r => r.dataset.code).slice(0, 5)")
        said['searchKeepsControls'] = window.evaluate_js(
            "Array.from(document.querySelectorAll('.row[data-code]'))"
            ".every(r => r.querySelector('.star'))")
        window.evaluate_js(
            "document.getElementById('search').value = ''; drawList('')")
        time.sleep(0.5)
        # Each sort really reorders, and none of them loses a row.
        said['sortCounts'] = window.evaluate_js("""
            (function () {
              const out = {};
              for (const k of ['ping', 'load', 'name']) {
                document.querySelector(`#sortBy [data-sort=${k}]`).click();
                const rows = Array.from(
                  document.querySelectorAll('.row[data-code]'))
                  .map(r => r.dataset.code).filter(c => c !== 'auto');
                out[k] = [rows.length, rows.slice(0, 3).join(',')];
              }
              document.querySelector('#sortBy [data-sort=name]').click();
              return out;
            })()""")
        said['pickedShot'] = shot('picker-picked')
        said['errorsAfter'] = window.evaluate_js('window.__errs')
    except Exception as e:
        said['checkFailed'] = repr(e)

    path = os.path.join(paths.STATE_DIR, 'ui-check.json')
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(said, f, ensure_ascii=False, indent=2)
    print(json.dumps(said, ensure_ascii=False, indent=2))
    try:
        window.destroy()
    except Exception:
        pass


def main():
    # Before anything that touches the proxy, the engine or the settings
    # file: a second copy that got that far would already be fighting the
    # first. It has asked the first to come forward, and that is all it does.
    if not oneinstance.claim():
        # The UI checks drive a copy of their own, so with Relay already open
        # they never ran - and exiting 0 here read as a pass. Say so instead.
        testing = [a for a in ('--ui-check', '--ui-layout', '--ui-drive', '--ui-perf')
                   if a in sys.argv]
        if testing:
            print(f'{testing[0]}: {APP_NAME} is already open. Close it (tray icon, '
                  f'Quit) and run this again - the check needs its own copy.')
            sys.exit(2)
        print(f'{APP_NAME} is already running; brought it to the front.')
        return

    if paths.DEMO:
        demo.install_api(Api, accounts)
    api = Api()
    undo = install_safety(api)

    settings = api._settings

    # The exact rectangle, from the last time it closed, scaled to the
    # screen as it is now. Applied once the window exists - pywebview takes
    # a size in its own units, which is what the size below is for, and that
    # gets it close; this gets it exact, and back onto a screen if the one it
    # was on has gone.
    placed = settings.get('placement') or {}
    size, least = winwindow.opening(
        placed, WINDOW_W / WINDOW_H, WINDOW_SHARE, WINDOW_MIN) \
        or ((WINDOW_W, WINDOW_H), WINDOW_MIN)

    # A check asked to run on another virtual desktop (vdesk.py) opens
    # minimised, so it never shows on this one, and is moved over there
    # once it has a handle. Chromium stops drawing a window it thinks is
    # out of sight, and one on another desktop is - so for a check it is
    # told not to work that out, or every picture would be of a blank page.
    elsewhere = vdesk.wanted() if any(
        flag in sys.argv for flag in ('--ui-check', '--ui-drive',
                                      '--ui-layout', '--ui-perf')) else None
    if elsewhere:
        os.environ['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = (
            os.environ.get('WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS', '')
            + ' --disable-features=CalculateNativeWinOcclusion').strip()

    window = webview.create_window(
        APP_NAME,
        os.path.join(paths.UI_DIR, 'index.html'),
        js_api=api,
        width=size[0], height=size[1],
        x=settings.get('x'), y=settings.get('y'),
        min_size=least,
        on_top=api._window_option('onTop'),
        background_color='#111113',
        # No Windows chrome: the header is the title bar, with its own
        # minimise and close, and dragging it moves the window. Only the
        # parts marked as drag regions drag - never a button.
        frameless=True,
        easy_drag=False,
        shadow=True,
        resizable=False,
        text_select=False,
        zoomable=False,
        minimized=bool(elsewhere),
    )
    api._window = window

    # The speed over the top of the screen. Made now, hidden, so showing it
    # later is a platform call and not a window being built mid-connection.
    overlay = None
    if not elsewhere:
        try:
            overlay = webview.create_window(
                OVERLAY_TITLE, os.path.join(paths.UI_DIR, 'overlay.html'),
                width=OVERLAY_SIZE[0], height=OVERLAY_SIZE[1],
                # pywebview's own floor is 200 x 100, which would leave the
                # one line of numbers floating in a tall dark box.
                min_size=OVERLAY_SIZE, frameless=True, easy_drag=False,
                on_top=True, focus=False, hidden=True, resizable=False,
                shadow=False, text_select=False, zoomable=False,
                background_color='#0b0d0c')
        except Exception:
            traceback.print_exc()
    api._overlay = overlay

    def quit_all():
        if overlay is not None:
            try:
                overlay.destroy()
            except Exception:
                pass
        window.destroy()

    tray = Tray(api, on_quit=quit_all)
    api._tray = tray
    api._quit = tray._quit

    def come_forward():
        # Launched again while already running: the same as Show in the tray
        # menu, and to the front as well, which a click on the tray gets for
        # free and a signal from another process does not.
        tray._show()
        try:
            ctypes.windll.user32.SetForegroundWindow(api._hwnd())
        except Exception:
            pass

    oneinstance.listen(come_forward, api._stop)

    def settle():
        # On its own thread and after the window is on screen, because
        # on_start can run before the form has a handle to find.
        window.events.shown.wait(15)
        if placed:
            try:
                winwindow.place(api._hwnd(), placed, size)
            except Exception:
                traceback.print_exc()
        api._apply_window()
        if elsewhere:
            try:
                handle = api._hwnd()
                print(f'{APP_NAME}: {vdesk.move(handle, elsewhere)}', flush=True)
                # Restored where it now is, without being made the active
                # window - activating it would take the person there too.
                ctypes.windll.user32.ShowWindow(handle, SW_SHOWNOACTIVATE)
            except Exception:
                traceback.print_exc()

    def maximised():
        # There is no maximise button, but Win+Up and a few other ways in
        # are the system's rather than the frame's. Put it straight back.
        try:
            window.restore()
        except Exception:
            traceback.print_exc()

    # Minimise minimises - to the taskbar, where the button says what it
    # does. Putting Relay away in the tray is the close button's question
    # (closeRequest), and a minimise that vanished into the tray as well
    # left no way to get the window off the screen and keep it on the
    # taskbar.
    window.events.maximized += maximised
    window.events.restored += api._apply_window

    def on_start():
        # Each of these on its own, and none able to take the others down.
        # This runs on pywebview's own thread, where an exception is printed
        # and then swallowed - so a mistake in any one of them leaves a window
        # that came up and does nothing, with no tray, no address watcher and
        # no diagnostic. Which is exactly what one of them did.
        for step in (tray.start, dress_window,
                     lambda: threading.Thread(target=settle,
                                              daemon=True).start(),
                     lambda: threading.Thread(target=api._watch_self,
                                              daemon=True).start(),
                     lambda: threading.Thread(target=api._watch_traffic,
                                              daemon=True).start(),
                     lambda: threading.Thread(target=api._watch_drop,
                                              daemon=True).start(),
                     lambda: threading.Thread(target=api._watch_exit,
                                              daemon=True).start()):
            try:
                step()
            except Exception:
                traceback.print_exc()
        # A driven copy closes itself when it is finished, and its close
        # goes through the same handler a person's does - which now asks
        # whether to go to the tray, of a window with nobody at it. The
        # check then waited for an answer for as long as it was left. So a
        # copy that is being driven is leaving from the start.
        if any(flag in sys.argv for flag in ('--ui-check', '--ui-drive',
                                            '--ui-layout', '--ui-perf')):
            api._leaving = True
        if '--ui-check' in sys.argv:
            threading.Thread(target=ui_check, args=(window,),
                             daemon=True).start()
        if '--ui-drive' in sys.argv:
            import uidrive
            threading.Thread(target=uidrive.run, args=(window,),
                             daemon=True).start()
        if '--ui-layout' in sys.argv:
            # An optional scene name after the flag, for the loop where you
            # are fixing one sheet and do not want to sit through nine.
            import uilayout
            i = sys.argv.index('--ui-layout') + 1
            only = sys.argv[i] if len(sys.argv) > i                 and not sys.argv[i].startswith('-') else None
            threading.Thread(target=uilayout.run,
                             args=(window, only, '--notes' in sys.argv),
                             daemon=True).start()
        if '--ui-perf' in sys.argv:
            # The other question about the same window: not whether anything
            # is in the wrong place, but whether it moves without stuttering.
            import uiperf
            i = sys.argv.index('--ui-perf') + 1
            only = sys.argv[i] if len(sys.argv) > i \
                and not sys.argv[i].startswith('-') else None
            threading.Thread(target=uiperf.run, args=(window, only),
                             daemon=True).start()

    def closing():
        # Remember where it was, and leave the connection alone. Quitting is
        # the tray's job; closing the window is just closing the window.
        #
        # The placement first: it is right in every state, including the
        # ones the check below has to refuse - minimised, hidden in the tray.
        try:
            api._remember_place()
        except Exception:
            pass
        try:
            # Only the position: the size is the placement's, as a share of
            # the screen, and a pixel count here would undo that.
            where = {'x': window.x, 'y': window.y}
            # Only if it is somewhere. A window being torn down reports
            # coordinates from the far side of nowhere - -21332 was the real
            # number - and a position like that is remembered faithfully and
            # then restored, at which point the app opens off every screen
            # there is and the person has no way to know why. Nothing is
            # written rather than something that cannot be come back from.
            if all(-8000 < where[k] < 20000 for k in ('x', 'y')) \
                    and window.width >= 300 and window.height >= 400:
                settings.update(where)
                settings.pop('w', None)
                settings.pop('h', None)
                save_settings(settings)
        except Exception:
            pass

        # Alt+F4, or anything else that closes the window without going
        # through the header's X, gets the same three answers the X does.
        # Returning False cancels the close.
        asked = 'exit' if api._leaving else api.closeRequest().get('do')
        if asked == 'tray':
            try:
                window.hide()
            except Exception:
                traceback.print_exc()
            return False
        if asked == 'ask':
            # Off this thread: the closing handler runs on the window's own
            # thread, and asking the page anything from there would wait on
            # the thread that has to answer.
            threading.Thread(target=lambda: api._emit('AskClose', {}),
                             daemon=True).start()
            return False

        undo()
        if overlay is not None:
            # The last window open keeps the app running: the speed one
            # goes with the main one.
            threading.Thread(target=overlay.destroy, daemon=True).start()
        return True

    window.events.closing += closing

    try:
        webview.start(on_start, gui='edgechromium',
                      icon=paths.ICON if os.path.isfile(paths.ICON) else None)
    finally:
        api._stop.set()
        try:
            if tray.icon:
                tray.icon.stop()
        except Exception:
            pass
        undo()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
        try:
            winproxy.SystemProxy(paths.SAVED_PROXY).restore()
        except Exception:
            pass
        raise
