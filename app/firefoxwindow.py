"""Firefox's sign-in page, in a window that goes out through Relay.

The same arrangement as NordVPN's (app/nordwindow.py) and for the same
reasons - a process of its own, a throwaway profile, the browser's proxy
pointed at Relay's worker when Relay is connected - so this file is only what
differs: what the window is watching for.

Nord's page ends on an address that carries the token. Mozilla's does not; the
page keeps the account it signed in to in its own localStorage, and the only
way to the session token in there is to read it. That is all this reads: one
value, by name, once a second, and nothing is typed into the page. The email,
password, captcha and codes all go into Mozilla's page and no further.

The answer is in the result file:

  {'session': hex, 'email': text}   the sign-in finished
  {}                                the window was closed first
  {'unavailable': text}             no window could be made
"""

import json
import re
import threading
import time

import nordwindow
import paths

FLAG = '--firefox-window'

# What the window runs once a second: the stored account, whole, or null. By
# the name Mozilla's page gives it, with a look through the rest for the same
# thing under a name that has changed.
READ = """(function(){
  var v = localStorage.getItem('__fxa_storage.accounts');
  if (v && v.indexOf('sessionToken') >= 0) return v;
  for (var i = 0; i < localStorage.length; i++) {
    var w = localStorage.getItem(localStorage.key(i)) || '';
    if (w.indexOf('"sessionToken"') >= 0) return w;
  }
  return null;
})()"""


def run(argv):
    """Be the sign-in window rather than the app. argv is what follows FLAG:
    url, port, result file, profile folder."""
    url, port, out, profile = argv[0], int(argv[1] or 0), argv[2], argv[3]

    extra = nordwindow.proxy_argument(port)
    if extra:
        import os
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
        import firefox
        window = webview.create_window(
            'Sign in to Firefox', url, width=520, height=760,
            resizable=True, background_color='#111113')
    except Exception as e:
        nordwindow._write(out, {'unavailable': str(e)})
        return

    answer = {}
    closed = threading.Event()
    window.events.closed += closed.set

    def watch():
        deadline = time.monotonic() + nordwindow.PATIENCE
        # Give the page its first load before asking it anything.
        closed.wait(3.0)
        while not closed.is_set() and time.monotonic() < deadline:
            try:
                value = window.evaluate_js(READ)
                address = window.get_current_url() or ''
            except Exception:
                value, address = None, ''
            got = firefox.session_from_storage(value) if value else None
            # An account the page has stored but not yet confirmed is still
            # waiting for the code Mozilla emailed; the page moves to the
            # account's settings when that is done.
            if got and (got['verified'] or re.search(r'/settings', address)):
                answer.update({'session': got['session'],
                               'email': got['email']})
                break
            closed.wait(1.0)
        if not closed.is_set():
            window.destroy()

    try:
        webview.start(watch, gui='edgechromium', private_mode=True,
                      storage_path=profile,
                      icon=paths.ICON if __import__('os').path.isfile(paths.ICON)
                      else None)
    except Exception as e:
        answer = {'unavailable': str(e)}
    nordwindow._write(out, answer)


class Window(nordwindow.Window):
    """One sign-in window, started and waited for."""
    FLAG = FLAG
    PREFIX = 'relay-firefox-'
