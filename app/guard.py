"""Two things a VPN's address alone does not hide: WebRTC and where you are.

Settings -> Connection, two switches.

WebRTC leak protection
----------------------
A page can ask the browser for its own network addresses through WebRTC.
The browser finds them with STUN, a UDP packet to a server that answers
"this is the address I saw" - and UDP is what slips past each way Relay
carries traffic:

  Proxy mode   Windows' proxy setting is for TCP. A browser's UDP goes out
               on the line underneath, so STUN answers with the Iranian
               address the proxy was there to hide. Every page can read it.
  Tunnel mode  UDP is refused on the adapter (tun.py), so nothing leaks -
               except what split tunnelling sends straight out, UDP and all.
               Iran's ranges go straight out by default, so a page abroad
               that puts its STUN server on an Iranian address sees you.

So, while the switch is on:

  - Chrome, Edge, Brave, Opera and the other Chromium browsers get the
    profile preference webrtc.ip_handling_policy = disable_non_proxied_udp:
    WebRTC goes through the proxy or not at all, never on UDP around it.
    Not the WebRtcIPHandlingPolicy policy: Chrome 158 calls it unknown (see
    the WebRTC section below for what was measured). No prompt; a browser
    that is open gets it once it is closed, and is covered from its next
    start.
  - Firefox has the same as preferences (proxy_only_if_behind_proxy and
    the two that stop it offering local addresses), kept in a marked block
    of each profile's user.js. No prompt; read when Firefox next starts.
  - In Tunnel mode, browsers' UDP is refused even where split tunnelling
    sends their traffic straight out (tun.build_config, guardUdp) - unless
    the browser itself was put on the "except these" list, which is somebody
    choosing it to go around.

The cost is calls in the browser: with no UDP around the proxy they use TCP
relays, which most services have (Meet, WhatsApp Web, Discord) and a few
direct peer-to-peer ones do not.

Geo spoofing, synced with the IP
--------------------------------
Sites compare the IP's country with two things the IP does not change: the
time zone the browser reports, and the position it gives when a page asks
for location (on Windows, from the Wi-Fi networks around you, looked up by
the browser maker - which places you to the street whatever the IP says).

While connected, with the switch on:

  - Windows' time zone becomes the exit's, and goes back on disconnect. The
    exit's zone is asked of a geolocation service through the exit itself
    (ipwho.is), so it is the zone of the address sites actually see; when
    that does not answer, the country's main zone (lists/country-geo.txt).
    Changing the zone needs no administrator: Windows gives every user the
    right to.
  - Location is turned off for desktop programs (Settings -> Privacy ->
    Location -> "Let desktop apps access your location"), and back to what
    it was on disconnect. A browser then has no position to give. Firefox
    is also told not to ask its own network service instead.

What it does not do: put a made-up position into a desktop browser. That
takes an extension inside the browser; a program outside it can only stop
the real one getting out.

What was there before is written to a file before anything is changed, so a
copy of Relay that was killed mid-connection puts it back the next time it
starts (restore_leftover).
"""

import json
import os
import re
import subprocess
import threading
import time
import urllib.request

import paths
import split

if os.name == 'nt':
    import winreg
else:                                                  # pragma: no cover
    winreg = None

CREATE_NO_WINDOW = 0x08000000

# Browsers by program name, for the Tunnel mode rule. The Chromium ones read
# their policy from the keys below; Opera and Vivaldi read none, and are
# covered in Tunnel mode only.
BROWSERS = ('chrome.exe', 'msedge.exe', 'brave.exe', 'firefox.exe',
            'opera.exe', 'vivaldi.exe', 'chromium.exe', 'librewolf.exe',
            'waterfox.exe', 'thorium.exe')

FIREFOX_PROFILES = os.path.join(os.environ.get('APPDATA', ''),
                                'Mozilla', 'Firefox', 'Profiles')
WEBRTC_PREFS = (
    ('media.peerconnection.ice.proxy_only_if_behind_proxy', 'true'),
    ('media.peerconnection.ice.default_address_only', 'true'),
    ('media.peerconnection.ice.no_host', 'true'),
)
# Firefox on Windows asks Windows for a position first and its own network
# service when that says no; with this empty there is no second place.
GEO_PREFS = (
    ('geo.provider.network.url', '""'),
)

LOCATION_KEY = (r'Software\Microsoft\Windows\CurrentVersion'
                r'\CapabilityAccessManager\ConsentStore\location\NonPackaged')

GEO_SERVICE = 'https://ipwho.is/'
RESTORE_FILE = os.path.join(paths.STATE_DIR, 'geo-restore.json')


# -- WebRTC ------------------------------------------------------------------
#
# Chromium browsers: the profile preference webrtc.ip_handling_policy.
# Measured on Chrome 158, the user's own: the WebRtcIPHandlingPolicy policy
# shows on chrome://policy as "Unknown policy" and does nothing, and so does
# --force-webrtc-ip-handling-policy; a Windows Firewall block on chrome.exe's
# UDP is overruled by Avast's firewall. Every one of those still gave a page
# a "srflx" candidate with the line's own address. The preference, written
# into the profile, gave no candidates at all.
#
# A running browser writes its Preferences back when it exits, over anything
# put there meanwhile - so the preference is written only into profiles of a
# browser that is not running, by Keeper below, which looks every few
# seconds. A browser open when the switch is turned on is protected from its
# next start, and the switch says which ones those are.

CHROMIUM_DATA = {
    'chrome.exe': (r'Google\Chrome\User Data', 'LOCALAPPDATA'),
    'msedge.exe': (r'Microsoft\Edge\User Data', 'LOCALAPPDATA'),
    'brave.exe': (r'BraveSoftware\Brave-Browser\User Data', 'LOCALAPPDATA'),
    'vivaldi.exe': (r'Vivaldi\User Data', 'LOCALAPPDATA'),
    'chromium.exe': (r'Chromium\User Data', 'LOCALAPPDATA'),
    'thorium.exe': (r'Thorium\User Data', 'LOCALAPPDATA'),
    'opera.exe': (r'Opera Software\Opera Stable', 'APPDATA'),
}
WEBRTC_POLICY = 'disable_non_proxied_udp'


def chromium_profiles(exe, env=None):
    """The Preferences files of one Chromium browser's profiles."""
    env = os.environ if env is None else env
    sub, var = CHROMIUM_DATA[exe]
    base = os.path.join(env.get(var) or '', sub)
    if not os.path.isdir(base):
        return []
    found = []
    if os.path.isfile(os.path.join(base, 'Preferences')):      # Opera: one profile
        found.append(os.path.join(base, 'Preferences'))
    for name in os.listdir(base):
        if name == 'Default' or name.startswith('Profile '):
            p = os.path.join(base, name, 'Preferences')
            if os.path.isfile(p):
                found.append(p)
    return found


def set_chromium_pref(path, on):
    """Put the preference in one profile, or take ours out. True when the
    file was changed."""
    with open(path, encoding='utf-8') as f:
        prefs = json.load(f)
    webrtc = prefs.get('webrtc') if isinstance(prefs.get('webrtc'), dict) else {}
    has = webrtc.get('ip_handling_policy')
    if on:
        if has == WEBRTC_POLICY:
            return False
        webrtc['ip_handling_policy'] = WEBRTC_POLICY
    else:
        # Only ours: a value the person chose in the browser stays.
        if has != WEBRTC_POLICY:
            return False
        del webrtc['ip_handling_policy']
    prefs['webrtc'] = webrtc
    tmp = path + '.relay-tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(prefs, f, separators=(',', ':'))
    os.replace(tmp, path)
    return True


def sync_chromium(on, running=None):
    """Bring every closed Chromium browser's profiles to the switch.
    Returns the names of the ones left for later because they are open."""
    running = set(open_browsers() if running is None else running)
    waiting = []
    for exe in CHROMIUM_DATA:
        name = NAMES[exe]
        profiles = chromium_profiles(exe)
        if not profiles:
            continue
        if name in running:
            waiting.append(name)
            continue
        for p in profiles:
            try:
                set_chromium_pref(p, on)
            except (OSError, ValueError):
                pass
    return waiting


def chromium_state():
    """{browser: True when every profile has the preference}."""
    out = {}
    for exe in CHROMIUM_DATA:
        profiles = chromium_profiles(exe)
        if not profiles:
            continue
        ok = True
        for p in profiles:
            try:
                with open(p, encoding='utf-8') as f:
                    ok = ok and (json.load(f).get('webrtc') or {}).get(
                        'ip_handling_policy') == WEBRTC_POLICY
            except (OSError, ValueError, AttributeError):
                ok = False
        out[NAMES[exe]] = ok
    return out


def _userjs_block(tag, prefs):
    body = ''.join(f'user_pref("{k}", {v});\n' for k, v in prefs)
    return (f'// Relay {tag}: begin - written by Relay, removed when its switch is off\n'
            f'{body}// Relay {tag}: end\n')


def _userjs_without(text, tag):
    return re.sub(rf'// Relay {tag}: begin.*?// Relay {tag}: end\n?', '', text,
                  flags=re.S)


def set_firefox(tag, prefs, on):
    """Add or take out our block in every Firefox profile's user.js.
    Returns how many profiles there were."""
    if not os.path.isdir(FIREFOX_PROFILES):
        return 0
    n = 0
    for name in os.listdir(FIREFOX_PROFILES):
        prof = os.path.join(FIREFOX_PROFILES, name)
        if not os.path.isfile(os.path.join(prof, 'prefs.js')):
            continue
        n += 1
        path = os.path.join(prof, 'user.js')
        try:
            with open(path, encoding='utf-8') as f:
                text = f.read()
        except OSError:
            text = ''
        text = _userjs_without(text, tag)
        if on:
            text = text + ('' if not text or text.endswith('\n') else '\n') \
                + _userjs_block(tag, prefs)
        if text.strip():
            with open(path, 'w', encoding='utf-8', newline='\n') as f:
                f.write(text)
        elif os.path.exists(path):
            os.remove(path)
    return n


NAMES = {'chrome.exe': 'Chrome', 'msedge.exe': 'Edge', 'brave.exe': 'Brave',
         'firefox.exe': 'Firefox', 'opera.exe': 'Opera', 'vivaldi.exe': 'Vivaldi',
         'chromium.exe': 'Chromium', 'librewolf.exe': 'LibreWolf',
         'waterfox.exe': 'Waterfox', 'thorium.exe': 'Thorium'}


def open_browsers(listing=None):
    """The browsers running now, by name. They read the policy and user.js
    when they start, so these go on leaking until they are restarted - the
    measured case: Chrome open since the morning, the policy written at
    noon, whoer still showing the line's own address."""
    if listing is None:
        try:
            listing = subprocess.run(
                ['tasklist', '/fo', 'csv', '/nh'], capture_output=True,
                text=True, timeout=10, creationflags=CREATE_NO_WINDOW).stdout
        except (OSError, subprocess.SubprocessError):
            return []
    running = {line.split('","')[0].strip('"').lower()
               for line in listing.splitlines() if line.startswith('"')}
    return [NAMES[b] for b in BROWSERS if b in running]


def set_webrtc(on):
    """Turn the browsers' half on or off: Firefox's user.js now, Chromium
    profiles now for the closed browsers and later for the open ones
    (Keeper). (ok, said, open browsers still to be restarted)."""
    waiting = sync_chromium(on)
    try:
        set_firefox('webrtc', WEBRTC_PREFS, on)
    except OSError as e:
        return True, f'Firefox could not be set: {e}', waiting
    if 'Firefox' in open_browsers():
        waiting.append('Firefox')
    return True, '', waiting


class Keeper:
    """While the switch is on, every Chromium browser that is closed has the
    preference - including one that was open when the switch was turned on,
    and a profile added since. Off, ours is taken back out the same way."""

    EVERY = 5.0

    def __init__(self, wanted):
        self.wanted = wanted            # () -> bool, the switch
        self._wake = threading.Event()

    def start(self):
        threading.Thread(target=self._loop, daemon=True, name='webrtc-keeper').start()

    def nudge(self):
        self._wake.set()

    def _loop(self):
        while True:
            try:
                # Off, only a value of ours is taken out (set_chromium_pref).
                sync_chromium(bool(self.wanted()))
            except Exception:
                pass
            self._wake.wait(self.EVERY)
            self._wake.clear()


# -- where the exit is -------------------------------------------------------

def _table(name, sep=None):
    out = {}
    try:
        with open(os.path.join(split.LISTS_DIR, name), encoding='utf-8') as f:
            for line in f:
                if line.startswith('#') or not line.strip():
                    continue
                parts = line.rstrip('\n').split(sep)
                out[parts[0]] = parts[1:]
    except OSError:
        pass
    return out


_TABLES = {}


def table(name, sep=None):
    if name not in _TABLES:
        _TABLES[name] = _table(name, sep)
    return _TABLES[name]


def country_place(cc):
    """The country's main zone and its city, from lists/country-geo.txt."""
    row = table('country-geo.txt').get((cc or '').lower())
    if not row:
        return None
    return {'zone': row[0], 'lat': float(row[1]), 'lon': float(row[2]),
            'city': row[0].split('/')[-1].replace('_', ' '),
            'country': cc.lower(), 'from': 'country'}


def ask_place(port, timeout=8):
    """Where the exit is, asked through it: ipwho.is sees the exit's address
    and says its city, coordinates and time zone. None when it will not."""
    proxy = f'http://127.0.0.1:{port}'
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({'http': proxy, 'https': proxy}))
    req = urllib.request.Request(GEO_SERVICE, headers={'User-Agent': 'Mozilla/5.0'})
    with opener.open(req, timeout=timeout) as r:
        got = json.loads(r.read(65536).decode('utf-8', 'replace'))
    zone = (got.get('timezone') or {}).get('id')
    if not got.get('success') or not zone:
        return None
    return {'zone': zone, 'lat': got.get('latitude'), 'lon': got.get('longitude'),
            'city': got.get('city') or '', 'country': (got.get('country_code') or '').lower(),
            'ip': got.get('ip'), 'from': 'lookup'}


def windows_zone(iana):
    row = table('win-zones.txt', '\t').get(iana)
    return row[0] if row else None


# -- the machine's zone and location -----------------------------------------

def _tzutil(*args):
    return subprocess.run(['tzutil', *args], capture_output=True, text=True,
                          timeout=20, creationflags=CREATE_NO_WINDOW)


def current_zone():
    return _tzutil('/g').stdout.strip()


def set_zone(win):
    done = _tzutil('/s', win)
    if done.returncode != 0:
        raise RuntimeError(done.stdout.strip() or done.stderr.strip()
                           or f'Windows would not take the zone {win}')


def location_value():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, LOCATION_KEY) as k:
            return winreg.QueryValueEx(k, 'Value')[0]
    except OSError:
        return None


def set_location(value):
    if value is None:
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, LOCATION_KEY) as k:
        winreg.SetValueEx(k, 'Value', 0, winreg.REG_SZ, value)


def _read_restore():
    try:
        with open(RESTORE_FILE, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_restore(rec):
    os.makedirs(os.path.dirname(RESTORE_FILE), exist_ok=True)
    with open(RESTORE_FILE, 'w', encoding='utf-8') as f:
        json.dump(rec, f)


class Geo:
    """Keeps the machine's zone and location in step with the connection.

    `connected()` answers (port, exit address, country) while a connection
    is up and None otherwise; a thread looks every few seconds, and
    `nudge()` makes it look now - after a connect, after a disconnect.
    """

    INTERVAL = 4.0

    def __init__(self, connected, on_change=None):
        self.connected = connected
        self.on_change = on_change or (lambda place: None)
        self.enabled = False
        self.place = None          # what is applied now, if anything
        self._for = None           # the exit address it was applied for
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._thread = None

    def start(self, enabled):
        self.enabled = bool(enabled)
        self.restore_leftover()
        if not self._thread:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()
        self.nudge()

    def set_enabled(self, on):
        self.enabled = bool(on)
        self.nudge()

    def nudge(self):
        self._wake.set()

    def _loop(self):
        while True:
            self._wake.wait(self.INTERVAL)
            self._wake.clear()
            try:
                self.step()
            except Exception:
                pass

    def step(self):
        with self._lock:
            now = self.connected() if self.enabled else None
            if not now:
                if self.place or _read_restore():
                    self.restore()
                return
            port, addr, country = now
            if addr and addr == self._for:
                return
            self.apply(port, addr, country)

    def apply(self, port, addr, country):
        place = None
        try:
            place = ask_place(port)
        except Exception:
            place = None
        if not place or (country and place.get('country') and place['country'] != country
                         and not (country == 'uk' and place['country'] == 'gb')):
            place = country_place(country) or place
        if not place:
            return
        win = windows_zone(place['zone'])
        if not _read_restore():
            # Written before anything changes, so a kill in between still
            # leaves the way back on disk.
            _write_restore({'zone': current_zone(), 'location': location_value()})
        if win:
            set_zone(win)
        set_location('Deny')
        try:
            set_firefox('geo', GEO_PREFS, True)
        except OSError:
            pass
        place['windowsZone'] = win or ''
        self.place, self._for = place, addr
        self.on_change(place)

    def restore(self):
        rec = _read_restore()
        if rec:
            if rec.get('zone'):
                try:
                    set_zone(rec['zone'])
                except Exception:
                    pass
            try:
                set_location(rec.get('location') or 'Allow')
            except OSError:
                pass
            try:
                os.remove(RESTORE_FILE)
            except OSError:
                pass
        try:
            set_firefox('geo', GEO_PREFS, False)
        except OSError:
            pass
        was = self.place
        self.place, self._for = None, None
        if was:
            self.on_change(None)

    def restore_leftover(self):
        """A previous copy's change that nothing undid: put it back."""
        if _read_restore() and not (self.enabled and self.connected()):
            self.restore()

    def describe(self):
        p = self.place
        if not p:
            return None
        return {'city': p.get('city', ''), 'country': p.get('country', ''),
                'zone': p.get('zone', ''), 'from': p.get('from', '')}
