"""Is there a newer Relay than this copy - and putting it in place.

Asked when the window opens and every few hours after, and when the About
screen's button is pressed. Nothing about this machine is sent: one GET for
the public list of releases, with a User-Agent that names the app and
nothing else. When there is a newer one, the title bar shows an Update
button (where the demo copy says DEMO), and pressing it is install() below.

Why it is worth a button: most copies of this app arrive re-shared, not from
the releases page, and a copy that never hears of a newer one stays on the
build it came with - including builds from before a security fix.

The request goes the way a browser's would: through the system proxy when
there is one, which while connected is this app's own, so it leaves through
the tunnel; then straight out, for when that proxy is set but not running.
"""

import json
import re
import urllib.request

REPO = 'https://github.com/ERelay/ovpn-pin'
RELEASES = 'https://api.github.com/repos/ERelay/ovpn-pin/releases?per_page=30'
PAGE = REPO + '/releases'
UA = 'Relay-update-check'
TIMEOUT = 15

# Windows' own release tags (desktop-release.yml). Android's are android-v*,
# and are not this app's to offer.
TAG = re.compile(r'^desktop-v(\d+(?:\.\d+){0,3})$')

_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def parse(version):
    """'1.2.3' (or 'desktop-v1.2.3') as (1, 2, 3); None for 'dev' and for
    anything that is not a plain release number."""
    text = str(version or '').strip()
    m = TAG.match(text)
    if m:
        text = m.group(1)
    if text.lower().startswith('v'):
        text = text[1:]
    if not re.fullmatch(r'\d+(?:\.\d+){0,3}', text):
        return None
    numbers = tuple(int(n) for n in text.split('.'))
    return numbers + (0,) * (4 - len(numbers))


def _on_github(url):
    return isinstance(url, str) and url.startswith('https://github.com/')


def downloads(release):
    """(zip URL, its .sha256's URL) from a release's assets, or ('', '').
    Only GitHub's own download links: a list that named somewhere else is
    not one this app downloads a program from."""
    zips = {}
    for a in release.get('assets') or []:
        name = str(a.get('name') or '')
        url = a.get('browser_download_url')
        if _on_github(url) and re.fullmatch(r'Relay-windows-x64-[\w.-]+\.zip(\.sha256)?', name):
            zips[name] = url
    for name, url in zips.items():
        if name.endswith('.zip') and name + '.sha256' in zips:
            return url, zips[name + '.sha256']
    return '', ''


def newest(releases):
    """The newest published desktop release in a GitHub releases list, as
    (version tuple, tag, page URL, the release itself) - or None."""
    best = None
    for r in releases if isinstance(releases, list) else []:
        if not isinstance(r, dict) or r.get('draft') or r.get('prerelease'):
            continue
        tag = str(r.get('tag_name') or '')
        if not TAG.match(tag):
            continue
        version = parse(tag)
        url = str(r.get('html_url') or PAGE)
        if not url.startswith('https://github.com/'):
            url = PAGE
        if version and (best is None or version > best[0]):
            best = (version, tag, url, r)
    return best


def _fetch(timeout=TIMEOUT):
    request = urllib.request.Request(
        RELEASES, headers={'Accept': 'application/vnd.github+json',
                           'User-Agent': UA})
    trouble = None
    for opener in (urllib.request.urlopen, _DIRECT.open):
        try:
            with opener(request, timeout=timeout) as response:
                return json.loads(response.read().decode('utf-8', 'replace'))
        except (OSError, ValueError) as e:
            trouble = e
    raise OSError(f'could not reach GitHub: {trouble}')


def check(current, fetch=_fetch):
    """What the button says. Never raises."""
    try:
        releases = fetch()
    except Exception as e:
        return {'ok': False, 'current': current,
                'error': f'Could not check for a newer version ({e}).'}
    found = newest(releases)
    if not found:
        return {'ok': False, 'current': current,
                'error': 'GitHub did not list a Windows release to compare '
                         'with.'}
    latest, tag, url, release = found
    mine = parse(current)
    zip_url, sha_url = downloads(release)
    return {'ok': True, 'current': current,
            'latest': TAG.match(tag).group(1),
            'tag': tag, 'url': url, 'zip': zip_url, 'sha': sha_url,
            # A copy run from source has no number of its own, so it is
            # never told it is behind.
            'newer': bool(mine and latest > mine)}


# -- putting it in place ------------------------------------------------------
#
# A copy runs from a folder unzipped from the release, and keeps nothing of
# the person's in it: accounts, settings and servers are in %LOCALAPPDATA%\
# Relay (paths.DATA_DIR). So updating is: fetch the new zip, check it is the
# one the release published (its .sha256 beside it), unpack it next to the
# data, and - once this copy has exited, because a running exe cannot be
# overwritten - copy it over the app folder and start it again. That last
# part is a PowerShell script left running behind us; it waits for our
# process to end first.

import hashlib
import os
import subprocess
import zipfile

CREATE_NO_WINDOW = 0x08000000
DETACHED = 0x00000008


def _download(url, path, progress=None, timeout=60):
    request = urllib.request.Request(url, headers={'User-Agent': UA})
    trouble = None
    for opener in (urllib.request.urlopen, _DIRECT.open):
        try:
            with opener(request, timeout=timeout) as r, open(path, 'wb') as f:
                total = int(r.headers.get('Content-Length') or 0)
                done = 0
                while True:
                    block = r.read(1 << 16)
                    if not block:
                        break
                    f.write(block)
                    done += len(block)
                    if progress:
                        progress(done, total)
            return
        except OSError as e:
            trouble = e
    raise OSError(f'could not download the update: {trouble}')


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def stage(info, work, progress=None):
    """Download and check the release, and unpack it into work/new.
    Returns that folder. Raises with a sentence when anything is wrong."""
    if not (info.get('zip') and info.get('sha')):
        raise RuntimeError('That release has no Windows download to update from.')
    os.makedirs(work, exist_ok=True)
    zpath = os.path.join(work, 'relay.zip')
    spath = os.path.join(work, 'relay.zip.sha256')
    _download(info['sha'], spath)
    with open(spath, encoding='ascii', errors='replace') as f:
        want = (f.read().split() or [''])[0].lower()
    if not re.fullmatch(r'[0-9a-f]{64}', want):
        raise RuntimeError('The release\'s checksum file did not hold a checksum.')
    _download(info['zip'], zpath, progress)
    if sha256_of(zpath) != want:
        raise RuntimeError('The download does not match the checksum the release '
                           'published, so it was not used.')
    new = os.path.join(work, 'new')
    if os.path.isdir(new):
        import shutil
        shutil.rmtree(new, ignore_errors=True)
    with zipfile.ZipFile(zpath) as z:
        for name in z.namelist():
            # Nothing that would land outside the folder it is unpacked into.
            target = os.path.normpath(os.path.join(new, name))
            if not target.startswith(os.path.normpath(new) + os.sep):
                raise RuntimeError('The download holds a path outside its folder.')
        z.extractall(new)
    if not os.path.isfile(os.path.join(new, 'Relay.exe')):
        raise RuntimeError('The download has no Relay.exe in it.')
    return new


def writable(folder):
    try:
        probe = os.path.join(folder, '.relay-update-probe')
        with open(probe, 'w') as f:
            f.write('x')
        os.remove(probe)
        return True
    except OSError:
        return False


def swap_script(new, app_dir, pid, log):
    """What runs after this copy exits: copy the new one over, start it."""
    q = lambda s: "'" + str(s).replace("'", "''") + "'"         # noqa: E731
    return (
        "$ErrorActionPreference = 'Continue'\n"
        f"$new = {q(new)}; $app = {q(app_dir)}; $log = {q(log)}\n"
        f"try {{ Wait-Process -Id {int(pid)} -Timeout 60 -ErrorAction SilentlyContinue }} catch {{}}\n"
        "Start-Sleep -Milliseconds 800\n"
        # _internal is the bundled Python: mirrored, so nothing of the old
        # build's modules is left to be loaded by mistake. The rest is copied
        # over, so anything put beside the exe by hand stays.
        "robocopy (Join-Path $new '_internal') (Join-Path $app '_internal') /MIR /R:5 /W:1 /NP /NFL /NDL /LOG:$log | Out-Null\n"
        "robocopy $new $app /E /XD (Join-Path $new '_internal') /R:5 /W:1 /NP /NFL /NDL /LOG+:$log | Out-Null\n"
        "Start-Process -FilePath (Join-Path $app 'Relay.exe') -WorkingDirectory $app\n"
        "Remove-Item -LiteralPath $new -Recurse -Force -ErrorAction SilentlyContinue\n")


def launch_swap(new, app_dir, pid, work):
    """Leave the swap script running, elevated if the app folder needs it.
    Returns (ok, said)."""
    script = os.path.join(work, 'swap.ps1')
    with open(script, 'w', encoding='utf-8-sig') as f:
        f.write(swap_script(new, app_dir, pid, os.path.join(work, 'swap.log')))
    args = ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden',
            '-File', script]
    try:
        if writable(app_dir):
            subprocess.Popen(['powershell'] + args, creationflags=DETACHED | CREATE_NO_WINDOW,
                             close_fds=True)
        else:
            quoted = ','.join("'" + a.replace("'", "''") + "'" for a in args)
            done = subprocess.run(
                ['powershell', '-NoProfile', '-Command',
                 f'Start-Process powershell -Verb RunAs -WindowStyle Hidden -ArgumentList {quoted}'],
                capture_output=True, timeout=120, creationflags=CREATE_NO_WINDOW)
            if done.returncode != 0:
                return False, ('Administrator rights were refused, and the folder Relay is '
                               'in needs them to be updated.')
    except (OSError, subprocess.SubprocessError) as e:
        return False, f'could not start the update: {e}'
    return True, ''
