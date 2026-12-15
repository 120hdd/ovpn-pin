"""Where things are, which is two different questions once this is frozen.

Running from the repo, everything is in one tree and none of this matters.
Bundled, it splits in two and confusing them breaks the app in ways that only
show up on the user's machine:

  resources   the page, the fonts, ovpn-proxy.py. Read-only, and inside
              _internal/ next to the exe. PyInstaller reports this as
              sys._MEIPASS.

  data        the .ovpn files, credentials, state and logs. In a frozen build
              these belong to the Windows user under LocalAppData. The exe
              may be under Program Files, where a normal user cannot write.

The proxy worker is the other trap. Frozen, sys.executable is this app, so
launching it with a script path would start a second copy of the window
instead of a proxy. Hence WORKER_FLAG: the exe re-launches itself with it and
becomes the proxy for that run.
"""

import json
import os
import re
import shutil
import sys
import tempfile

FROZEN = bool(getattr(sys, 'frozen', False))
WORKER_FLAG = '--proxy-worker'

if FROZEN:
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
    RES_DIR = getattr(sys, '_MEIPASS', APP_DIR)
    DATA_DIR = os.path.join(
        os.environ.get('LOCALAPPDATA') or
        os.path.join(os.path.expanduser('~'), 'AppData', 'Local'), 'Relay')
    PROXY_PY = os.path.join(RES_DIR, 'ovpn-proxy.py')
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
    RES_DIR = APP_DIR
    DATA_DIR = os.path.dirname(APP_DIR)
    PROXY_PY = os.path.join(DATA_DIR, 'core', 'ovpn-proxy.py')

# The demo copy: the same app with stand-ins for everything that leaves the
# machine (see demo.py), and a data folder of its own so the real copy's
# accounts and settings are never read or written by it.
DEMO = ('--demo' in sys.argv
        or os.path.isfile(os.path.join(APP_DIR, 'demo.flag')))
if DEMO:
    DATA_DIR = (os.path.join(os.path.dirname(DATA_DIR), 'RelayDemo') if FROZEN
                else os.path.join(DATA_DIR, '.demo'))

UI_DIR = os.path.join(RES_DIR, 'ui')
ICON = os.path.join(RES_DIR, 'assets', 'app.ico')
ICON_PNG = os.path.join(RES_DIR, 'assets', 'app.png')
# Written by build.py from the release tag; absent when run from source.
VERSION_TXT = os.path.join(RES_DIR, 'version.txt')
# What changed in each release, for the window shown once after an update:
# bundled beside version.txt, and at the top of the repository from source.
WHATSNEW_JSON = os.path.join(RES_DIR if FROZEN else DATA_DIR, 'whatsnew.json')
STATE_DIR = os.path.join(DATA_DIR, '.state')
AUTH_FILE = os.path.join(DATA_DIR, '.ovpn-auth')
SAVED_PROXY = os.path.join(STATE_DIR, 'system-proxy-before.json')

# sing-box and gost ship beside the exe; from the repo they are in tunnel/.
# PATH last, so a developer who already has one does not need a second copy.
# The relay client's mutable configuration and log live under TUNNEL_STATE,
# in the user's data folder.
TUNNEL_DIR = APP_DIR if FROZEN else os.path.join(DATA_DIR, 'tunnel')
TUNNEL_STATE = os.path.join(STATE_DIR, 'tunnel')


def gost_exe():
    """The relay's tunnel client binary, or None if there is not one to run."""
    name = 'gost.exe' if os.name == 'nt' else 'gost'
    for folder in (DATA_DIR, TUNNEL_DIR):
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
    for folder in os.environ.get('PATH', '').split(os.pathsep):
        path = os.path.join(folder.strip('"'), name)
        if os.path.isfile(path):
            return path
    return None


# The folders an archive tool unpacks into when Relay.exe is double-clicked
# inside a zip or rar that was never extracted. The window starts from there,
# then the tool cleans the folder up under it: what is open (the exe, its
# DLLs) survives, what is only read now and then does not - ovpn-proxy.py
# among them - and the first Connect dies with FileNotFoundError.
#   WinRAR    %TEMP%\Rar$EXa1480.2560.rartemp\
#   7-Zip     %TEMP%\7zO1A2B3C4D\
#   Explorer  %TEMP%\Temp1_Relay-windows-x64.zip\
_ARCHIVE_TEMP = (
    (re.compile(r'^Rar\$[A-Z]{2}', re.I), 'WinRAR'),
    (re.compile(r'^7z[A-Z][0-9A-F]{4,}$', re.I), '7-Zip'),
    (re.compile(r'^Temp\d+_.+\.(?:zip|rar|7z)$', re.I), 'Windows'),
)


def opened_from_archive(where=None):
    """The tool whose temporary folder `where` (this copy's folder) is in -
    Relay opened from inside an archive without extracting it - or ''."""
    for part in re.split(r'[\\/]+', os.path.abspath(where or APP_DIR)):
        for pattern, tool in _ARCHIVE_TEMP:
            if pattern.match(part):
                return tool
    return ''


def relay_tunnel_exe():
    """Relay's own client for the relay's WebSocket way in, or None:
    mobile/core/cmd/relay-tunnel, built beside the exe (or into tunnel/).
    It does what gost did there; Defender quarantines gost."""
    name = 'relay-tunnel.exe' if os.name == 'nt' else 'relay-tunnel'
    for folder in (DATA_DIR, TUNNEL_DIR):
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
    return None


def singbox_exe():
    """What brings up the adapter in tunnel mode, or None: beside the exe,
    or in tunnel/."""
    name = 'sing-box.exe' if os.name == 'nt' else 'sing-box'
    for folder in (DATA_DIR, TUNNEL_DIR):
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
    for folder in os.environ.get('PATH', '').split(os.pathsep):
        path = os.path.join(folder.strip('"'), name)
        if os.path.isfile(path):
            return path
    return None


# The PowerShell half. In the repo it is in windows/, with the rest of the
# Windows side. The build copies both scripts out of there and puts them
# beside the exe rather than inside _internal. Both scripts are read-only;
# the app passes their writable folders and state path explicitly.
SCRIPTS_DIR = APP_DIR if FROZEN else os.path.join(DATA_DIR, 'windows')

# servers/ first, because that is what a shipped copy is meant to carry. The
# other two are what the repo calls them, so a developer running from source
# gets the same app without moving anything.
SERVER_DIRS = ('servers', 'success', 'pinned')

# Where an exit goes when it is taken out of the list, rather than nowhere.
# The sweep used to delete these outright, which is a fine thing to do to a
# copy and the wrong thing to do to the only one - and either way it left the
# person with no way of disagreeing after the fact. One folder per source
# folder inside it, so putting one back is a move to a path that was written
# down rather than a guess at where it came from.
DROPPED = 'dropped'


def dropped_dir():
    return os.path.join(DATA_DIR, DROPPED)


DROPPED_INDEX = os.path.join(STATE_DIR, 'dropped.json')


def prepare_data():
    """Seed per-user storage from an older portable build without overwriting it.

    The release ZIP holds starter configs under the executable. Older Relay
    versions also wrote user state there. Both are copied on first use, and
    new starter names can be added by later releases. A user's existing files
    always win, including DPAPI-sealed accounts from this Windows account.
    """
    if not FROZEN:
        return DATA_DIR

    # Every name ever offered from the app folder, so each is offered once.
    # "Copy what is missing" ran on every launch, and missing is also what a
    # person makes a file by removing it: the last Surfshark account taken
    # out deleted .ovpn-auth, and the next start put the build's copy back;
    # a dead server set aside came back from the starters beside the exe.
    # An install that already has its data but no ledger is an upgrade, and
    # takes everything there now as already offered, copying nothing - its
    # own removals stand, at the cost of starter names new in this release.
    ledger_path = os.path.join(STATE_DIR, 'imported.json')
    try:
        with open(ledger_path, encoding='utf-8') as f:
            offered = set(json.load(f))
        upgrade = False
    except (OSError, ValueError, TypeError):
        offered = set()
        upgrade = os.path.isfile(os.path.join(STATE_DIR, 'settings.json'))
    before = set(offered)

    def copy_missing(source, target):
        if not os.path.isfile(source):
            return False
        key = os.path.relpath(target, DATA_DIR).replace(os.sep, '/')
        if key in offered:
            return False
        offered.add(key)
        if upgrade:
            return False
        return _copy_file(source, target)

    def _copy_file(source, target):
        if os.path.exists(target):
            return False
        parent = os.path.dirname(target)
        os.makedirs(parent, exist_ok=True)
        # Complete the copy before its final name becomes visible. A crash or
        # second instance must not leave a half-written accounts.json that
        # the next launch mistakes for an already migrated one.
        tmp = None
        try:
            with open(source, 'rb') as src:
                fd, tmp = tempfile.mkstemp(prefix='.relay-import-', dir=parent)
                with os.fdopen(fd, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
            try:
                os.rename(tmp, target)  # On Windows this refuses an existing file.
            except FileExistsError:
                return False
        finally:
            if tmp and os.path.exists(tmp):
                os.remove(tmp)
        return True

    def moved_path(value):
        if not isinstance(value, str) or not os.path.isabs(value):
            return value
        old = os.path.normcase(os.path.abspath(APP_DIR))
        here = os.path.normcase(os.path.abspath(value))
        try:
            inside = os.path.commonpath((old, here)) == old
        except ValueError:
            inside = False
        if not inside:
            return value
        return os.path.join(DATA_DIR, os.path.relpath(value, APP_DIR))

    def rewrite_json(name, change):
        target = os.path.join(STATE_DIR, name)
        try:
            with open(target, encoding='utf-8') as f:
                record = json.load(f)
            if not change(record):
                return
            tmp = target + '.migrating'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(record, f, indent=2)
            os.replace(tmp, target)
        except (OSError, ValueError, TypeError):
            # The original is still available beside the exe for recovery.
            return

    def move_settings(record):
        if not isinstance(record, dict):
            return False
        changed = False
        for key in ('folder', 'pinFolder'):
            before = record.get(key)
            after = moved_path(before)
            if after != before:
                record[key] = after
                changed = True
        before = record.get('source')
        if isinstance(before, str) and before.startswith('folder:'):
            after = 'folder:' + moved_path(before[7:])
            if after != before:
                record['source'] = after
                changed = True
        return changed

    def move_dropped(record):
        if not isinstance(record, dict):
            return False
        changed = False
        for row in record.values():
            if isinstance(row, dict) and 'from' in row:
                before = row['from']
                after = moved_path(before)
                if after != before:
                    row['from'] = after
                    changed = True
        return changed

    def copy_tree_missing(name):
        source = os.path.join(APP_DIR, name)
        if not os.path.isdir(source):
            return
        for root, dirs, files in os.walk(source):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
            target_dir = os.path.join(DATA_DIR, os.path.relpath(root, APP_DIR))
            os.makedirs(target_dir, exist_ok=True)
            for file in files:
                if os.path.islink(os.path.join(root, file)):
                    continue
                copy_missing(os.path.join(root, file), os.path.join(target_dir, file))

    os.makedirs(STATE_DIR, exist_ok=True)
    for name in ('.ovpn-auth', '.windscribe-auth', '.env'):
        copy_missing(os.path.join(APP_DIR, name), os.path.join(DATA_DIR, name))
    for name in ('servers', 'configs', 'windscribe', 'pinned', 'success',
                 'dropped', 'sitetest'):
        copy_tree_missing(name)
    # The old state directory can contain settings and encrypted passwords.
    # Process and system-proxy recovery records refer to the old installation
    # and must not be imported as if they belonged to this new data root.
    old_state = os.path.join(APP_DIR, '.state')
    if os.path.isdir(old_state):
        for root, dirs, files in os.walk(old_state):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
            target_dir = os.path.join(STATE_DIR, os.path.relpath(root, old_state))
            os.makedirs(target_dir, exist_ok=True)
            for file in files:
                if root == old_state and file in (
                        'proxy.state', 'system-proxy-before.json'):
                    continue
                if os.path.islink(os.path.join(root, file)):
                    continue
                copied = copy_missing(os.path.join(root, file),
                                      os.path.join(target_dir, file))
                if copied and root == old_state and file == 'settings.json':
                    rewrite_json(file, move_settings)
                if copied and root == old_state and file == 'dropped.json':
                    rewrite_json(file, move_dropped)
    for name in ('servers', 'configs'):
        os.makedirs(os.path.join(DATA_DIR, name), exist_ok=True)
    if offered != before:
        try:
            fd, tmp = tempfile.mkstemp(prefix='.imported-', dir=STATE_DIR)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(sorted(offered), f)
            os.replace(tmp, ledger_path)
        except OSError:
            pass
    return DATA_DIR


def servers_dir():
    for name in SERVER_DIRS:
        path = os.path.join(DATA_DIR, name)
        try:
            if any(f.endswith('.ovpn') for f in os.listdir(path)):
                return path
        except OSError:
            continue
    return os.path.join(DATA_DIR, SERVER_DIRS[0])


# Where the worker listens. The loopback is the whole of the default: only
# this machine can reach the port. LAN_HOST is "Share on Wi-Fi" - every
# interface, so a phone on the same network can use the machine as its proxy.
LOOPBACK_HOST = '127.0.0.1'
LAN_HOST = '0.0.0.0'


# The port an exit's HTTPS proxy answers on, from the name its certificate
# serves. 443 for Surfshark and Windscribe; NordVPN's proxies are on 89 and
# their certificate is *.proxy.nordvpn.com (app/nordvpn.py). Here rather than
# in nordvpn.py because the worker's command line is built here, and every
# dial - the race, the test, the worker - has to agree on it.
NORD_PROXY_SUFFIX = '.proxy.nordvpn.com'
NORD_PROXY_PORT = 89


# Firefox VPN's are Mozilla's, behind Fastly, on 2499 (app/firefox.py).
FIREFOX_PROXY_SUFFIX = '.fastly-masque.net'
FIREFOX_PROXY_PORT = 2499


def exit_port(host):
    host = (host or '').lower()
    if host.endswith(NORD_PROXY_SUFFIX):
        return NORD_PROXY_PORT
    if host.endswith(FIREFOX_PROXY_SUFFIX):
        return FIREFOX_PROXY_PORT
    return 443


def worker_argv(ip, host, port, auth, listen=LOOPBACK_HOST, via=None,
                tunnel=None):
    """What to run to get a proxy process, on either side of freezing.

    With `tunnel` set the worker carries traffic through the relay client
    already listening on this machine instead of dialling an exit, so the
    address is the whole of what it needs: no config, no certificate name, no
    account - and no `via`, because the relay client dials the server itself.

    `listen` is the address it binds. The loopback unless the person has
    turned on sharing, in which case LAN_HOST; the worker then refuses
    anything that is not a local-network address on its own (see
    client_allowed in core/ovpn-proxy.py). Always passed explicitly, even for
    the loopback, so the command line says what the process is doing.

    `via` is (host, port) of the person's own proxy when the exit is to be
    reached through it rather than straight from this line.
    """
    head = [sys.executable] + ([WORKER_FLAG] if FROZEN else [PROXY_PY])
    # Split tunnelling's rules, which the window rewrites and the worker
    # reads again on its own - see app/split.py.
    rules = ['--split', os.path.join(STATE_DIR, 'split.json'),
             '--listen', listen or LOOPBACK_HOST]
    if tunnel:
        return head + ['--tunnel', tunnel, '--port', str(port), '--quiet'] + rules
    if via:
        rules += ['--via', f'{via[0]}:{via[1]}']
    if exit_port(host) != 443:
        rules += ['--exit-port', str(exit_port(host))]
    return head + [ip, '--host', host,
                   '--port', str(port), '--auth', auth, '--quiet'] + rules


def point_proxy_module_at_data(px):
    """ovpn-proxy.py resolves everything relative to its own file, which is
    right in a repo and wrong in a bundle - there, "beside itself" is inside
    _internal, which is read-only in spirit and unwritable under Program
    Files, and holds none of the user's things.

    Its ROOT is what its argument defaults are built from, so moving that
    fixes the credentials file and the servers folder together. The state and
    log paths were already computed when the module was imported, so those
    are set again by hand.

    Both the window and the worker call this, which is the point: if they
    disagreed about where the state file lives, the window could not find the
    proxy it had just started, and would report that nothing came up.
    """
    os.makedirs(STATE_DIR, exist_ok=True)
    px.ROOT = DATA_DIR
    px.AUTH_DEFAULT = AUTH_FILE
    px.STATE_PATH = os.path.join(STATE_DIR, 'proxy.state')
    px.LOG_PATH = os.path.join(STATE_DIR, 'proxy.log')
    px.TUNNEL_SETTINGS = os.path.join(STATE_DIR, 'tunnel.json')
    px.TUNNEL_STATE = TUNNEL_STATE
