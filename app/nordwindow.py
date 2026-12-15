"""NordVPN's sign-in page, in a window that goes out through Relay.

Why a process of its own
------------------------
Someone signing in to NordVPN through Relay is usually doing it because their
own line cannot reach Nord - so the page has to travel the way the app's own
API calls already do (upstream.openers puts Relay first). Those are Python
requests and can be pointed anywhere. The page is a WebView2, and WebView2's
proxy is a browser switch fixed when its first window starts: the main window
is long since up, and every window of one process shares it.

Nor can the main window's own settings be trusted to carry it. A system proxy
is only set when that option is on, and as a tunnel this app is left out of the
adapter (see tun.py) - so the sign-in window went straight onto the line in
both of the modes where someone would most want it not to.

So the window is this exe again, with a flag - the way the worker is - started
with `--proxy-server` aimed at the port Relay's worker listens on. That port
answers on loopback in every mode and without the share password. It is also a
fresh profile, thrown away afterwards: Nord's cookies are not left behind in
the app's own WebView2 storage.

Nothing here reads or types into Nord's page. The window is watched by its
address, as before, and what it hands back is the exchange token.

The two halves talk through a file, not a pipe: a windowed build has no
standard streams to write to.
"""

import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import paths

FLAG = '--nord-window'

# How long a person gets to sign in, from the window opening.
PATIENCE = 15 * 60


def proxy_argument(port):
    """The browser switch that sends everything through Relay's worker, or ''
    when Relay is not connected and the page should go the way it always did."""
    return f'--proxy-server=http://127.0.0.1:{int(port)}' if port else ''


def command(url, port, out, profile, flag=None):
    """argv for the window's process. Frozen, this exe is the app and takes the
    flag; from source, main.py does."""
    if paths.FROZEN:
        head = [sys.executable]
    else:
        head = [sys.executable,
                os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             'main.py')]
    return head + [flag or FLAG, url, str(int(port or 0)), out, profile]


# -- the window's side -------------------------------------------------------


def _write(out, answer):
    tmp = f'{out}.{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(answer, f)
    os.replace(tmp, out)


def run(argv):
    """Be the sign-in window rather than the app. argv is what follows FLAG:
    url, port, result file, profile folder. Returns when the window is gone;
    the answer is in the result file:

      {'exchange': token}   the sign-in finished
      {'failed': text}      Nord's page ended it with an error
      {}                    the window was closed first
      {'unavailable': text} no window could be made
    """
    url, port, out, profile = argv[0], int(argv[1] or 0), argv[2], argv[3]

    extra = proxy_argument(port)
    if extra:
        key = 'WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'
        os.environ[key] = (os.environ.get(key, '') + ' ' + extra).strip()

    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            'ovpnpin.relay.demo' if paths.DEMO else 'ovpnpin.relay')
    except Exception:
        pass

    try:
        import webview
        import nordvpn
        window = webview.create_window(
            'Sign in to NordVPN', url, width=520, height=760,
            resizable=True, background_color='#111113')
    except Exception as e:
        _write(out, {'unavailable': str(e)})
        return

    answer = {}
    closed = threading.Event()
    window.events.closed += closed.set

    def watch():
        deadline = time.monotonic() + PATIENCE
        while not closed.is_set() and time.monotonic() < deadline:
            try:
                address = window.get_current_url() or ''
            except Exception:
                address = ''
            if '/login/error' in address:
                code = re.search(r'[?&]code=(\d+)', address)
                answer['failed'] = (
                    'NordVPN ended the sign-in with an error'
                    + (f' ({code.group(1)})' if code else '')
                    + '. Try again.')
                break
            token = nordvpn.exchange_from(address)
            if token:
                answer['exchange'] = token
                break
            closed.wait(0.4)
        if not closed.is_set():
            window.destroy()

    try:
        webview.start(watch, gui='edgechromium', private_mode=True,
                      storage_path=profile,
                      icon=paths.ICON if os.path.isfile(paths.ICON) else None)
    except Exception as e:
        answer = {'unavailable': str(e)}
    _write(out, answer)


# -- the app's side ----------------------------------------------------------


class Window:
    """One sign-in window, started and waited for."""

    # What a subclass for another provider's page changes.
    FLAG = FLAG
    PREFIX = 'relay-nord-'

    def __init__(self, url, port=None):
        self.folder = tempfile.mkdtemp(prefix=self.PREFIX)
        self.out = os.path.join(self.folder, 'answer.json')
        profile = os.path.join(self.folder, 'profile')
        self.via_relay = bool(port)
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            self.proc = subprocess.Popen(
                command(url, port, self.out, profile, self.FLAG),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=flags)
        except OSError:
            self._sweep()
            raise
        # Quitting the app takes the window with it.
        atexit.register(self.close)

    def wait(self):
        """Blocks until the window is done. The answer: {'exchange': ...},
        {'failed': ...}, {'unavailable': ...}, or {} when it was closed."""
        deadline = time.monotonic() + PATIENCE + 30
        while self.proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.25)
        if self.proc.poll() is None:
            self.close()
        try:
            with open(self.out, encoding='utf-8') as f:
                got = json.load(f)
            answer = got if isinstance(got, dict) else {}
        except (OSError, ValueError):
            answer = {}
        self._sweep()
        return answer

    def close(self):
        """Take the window down - Cancel, or the app quitting."""
        try:
            self.proc.terminate()
        except OSError:
            pass

    def _sweep(self):
        """The folder, once the browser has let go of it - which can be a
        moment after the process is gone."""
        def go():
            for _ in range(20):
                shutil.rmtree(self.folder, ignore_errors=True)
                if not os.path.exists(self.folder):
                    return
                time.sleep(1.0)
        threading.Thread(target=go, daemon=True).start()
