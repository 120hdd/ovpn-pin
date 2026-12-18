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

REPO = 'https://github.com/120hdd/ovpn-pin'
# By the repository's number rather than its name. The project has been
# renamed and moved between owners (ERelay/ovpn-pin answers 301 to where it
# is now), and a copy that asks by name stops hearing of new versions the day
# the old name is taken by somebody else. The number does not change.
RELEASES = 'https://api.github.com/repositories/1338867525/releases?per_page=30'
PAGE = REPO + '/releases'
# Every address this project's pages have had. openReleases opens only one
# of these: the address comes back from a web page, and a page is not trusted
# to name what this machine opens.
REPOS = ('https://github.com/120hdd/ovpn-pin', 'https://github.com/ERelay/ovpn-pin')


def is_ours(url):
    """Whether this address is a page of this project, under any of the
    names it has had."""
    return isinstance(url, str) and any(url == r or url.startswith(r + '/')
                                        for r in REPOS)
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
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
# How the swap's PowerShell is started. Never DETACHED: Windows PowerShell
# given no console at all exits at once with status 0 and runs not one line
# of its script. With DETACHED the swap never ran, this copy quit as if it
# had, and the next start was the old build with nothing said. That is how
# every in-app update from 0.3.2 to 0.4.1 failed. CREATE_NO_WINDOW gives it
# a console nobody sees, and it outlives this process all the same. Out of
# this copy's job where Windows allows it, so whatever started Relay cannot
# take the swap down with it.
SWAP_FLAGS = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP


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


# Where the swap says how it went, beside its log, and what the next copy
# reads (and deletes) when it opens.
RESULT_NAME = 'update-result.json'
# Written by the swap as its first line, so the copy that started it knows
# it is running before quitting for it.
STARTED_NAME = 'swap-started'
# Written by this copy once the swap is running: the version it is updating
# to. The next start compares that with its own, so an update that did not
# land is said even when the swap left no note at all.
PENDING_NAME = 'update-pending.json'


def _take_json(path):
    """A small JSON file's object, removed as it is read. None when it is
    absent or holds anything but plain facts."""
    try:
        with open(path, encoding='utf-8-sig') as f:
            got = json.load(f)
    except (OSError, ValueError):
        got = None
    try:
        os.remove(path)
    except OSError:
        pass
    return got if isinstance(got, dict) else None


def mark_pending(work, version):
    try:
        with open(os.path.join(work, PENDING_NAME), 'w', encoding='utf-8') as f:
            json.dump({'version': str(version or '')}, f)
    except OSError:
        pass


def read_result(work, running=None):
    """What the last update came to, once: {'ok', 'version', 'why'}, or None
    when this start was not an update. Both files are removed as they are
    read, so a result is only ever reported to one start.

    `running` is this copy's own version. When given, it is the last word:
    a swap that says it worked but left this version running did not work,
    and an update that was started and left no note at all is a failure
    too, unless this copy is the version it was going to."""
    note = _take_json(os.path.join(work, RESULT_NAME))
    pending = _take_json(os.path.join(work, PENDING_NAME))
    if note is None and pending is None:
        return None
    note = note or {}
    want = str(note.get('version') or (pending or {}).get('version') or '')
    if note:
        got = {'ok': bool(note.get('ok')), 'version': want,
               'why': str(note.get('why') or '')}
    else:
        got = {'ok': True, 'version': want, 'why': ''}
    landed = running is None or not want or parse(running) == parse(want)
    if not landed and (got['ok'] or not got['why']):
        got = {'ok': False, 'version': want,
               'why': (f'The update to {want} did not take: this is still '
                       f'{running or "the old version"}. Download {want} from '
                       'the releases page and replace the Relay folder with it.')}
    return got


def swap_script(new, app_dir, pid, log, version=''):
    """What runs after this copy exits: copy the new one over, start it,
    and say how it went (RESULT_NAME beside the log)."""
    q = lambda s: "'" + str(s).replace("'", "''") + "'"         # noqa: E731
    result = os.path.join(os.path.dirname(log), RESULT_NAME)
    started = os.path.join(os.path.dirname(log), STARTED_NAME)
    return (
        "$ErrorActionPreference = 'Continue'\n"
        f"$new = {q(new)}; $app = {q(app_dir)}; $log = {q(log)}\n"
        f"$result = {q(result)}; $version = {q(version)}\n"
        # First of all: that it is running. The copy waiting to quit reads
        # this, and does not quit until it is there (launch_swap).
        f"Set-Content -LiteralPath {q(started)} -Value $PID -Encoding ascii\n"
        # What happened, for the copy that starts next to read once and say.
        # Written whether it worked or not: a copy that restarts on the old
        # build with nothing said is how an update that "only downloads a
        # zip" looked from the outside.
        "function Say($ok, $why) {\n"
        "  $o = [ordered]@{ ok = [bool]$ok; version = $version; why = [string]$why }\n"
        "  ($o | ConvertTo-Json -Compress) | Set-Content -LiteralPath $result -Encoding utf8\n"
        "}\n"
        f"try {{ Wait-Process -Id {int(pid)} -Timeout 60 -ErrorAction SilentlyContinue }} catch {{}}\n"
        # This copy is gone, but what it started may not be: the proxy worker
        # and the tunnel's sing-box run from the app folder, and a file one of
        # them holds open is a file robocopy cannot replace. They are given a
        # little while to finish stopping, then ended - they are this app's
        # own, started from the folder being replaced.
        "$root = $app.TrimEnd('\\') + '\\'\n"
        "function Held {\n"
        "  @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |\n"
        "    Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($root, [StringComparison]::OrdinalIgnoreCase) })\n"
        "}\n"
        "$until = (Get-Date).AddSeconds(12)\n"
        "while ((Held).Count -gt 0 -and (Get-Date) -lt $until) { Start-Sleep -Milliseconds 400 }\n"
        "foreach ($p in Held) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }\n"
        "Start-Sleep -Milliseconds 800\n"
        # _internal is the bundled Python: mirrored, so nothing of the old
        # build's modules is left to be loaded by mistake. The rest is copied
        # over, so anything put beside the exe by hand stays. robocopy says 8
        # or more when something was not copied, and that is a failed update
        # however the rest of it went.
        #
        # /IS /IT /IM: every file is copied, whatever robocopy thinks of it.
        # By default it skips a file whose size and time match the one
        # already there - and two builds' files can, a version string
        # included: CI caught 0.4.0 left in place by a swap that reported
        # success. /IS alone does not do it on current Windows: a file whose
        # change time differs is "Modified", a class only /IM brings in
        # (measured 2026-12-18 - /E /IS /IT left 0.4.0, /IM copied 0.4.1).
        "& robocopy (Join-Path $new '_internal') (Join-Path $app '_internal') /MIR /IS /IT /IM /R:5 /W:1 /NP /NFL /NDL /LOG:$log | Out-Null\n"
        "$a = $LASTEXITCODE\n"
        "& robocopy $new $app /E /IS /IT /IM /XD (Join-Path $new '_internal') /R:5 /W:1 /NP /NFL /NDL /LOG+:$log | Out-Null\n"
        "$b = $LASTEXITCODE\n"
        "if ($a -ge 8 -or $b -ge 8) {\n"
        "  Say $false \"Windows would not let some files be replaced (copy status $a, $b). Close anything running from the Relay folder and update again.\"\n"
        "} elseif (-not (Test-Path -LiteralPath (Join-Path $app 'Relay.exe'))) {\n"
        "  Say $false 'Relay.exe was not there after the copy.'\n"
        "} else {\n"
        "  Say $true ''\n"
        "}\n"
        "Start-Process -FilePath (Join-Path $app 'Relay.exe') -WorkingDirectory $app\n"
        "Remove-Item -LiteralPath $new -Recurse -Force -ErrorAction SilentlyContinue\n"
        # The download is 80 MB and has done its job, either way.
        "Remove-Item -LiteralPath (Join-Path (Split-Path -Parent $log) 'relay.zip') -Force -ErrorAction SilentlyContinue\n")


def _spawn(args):
    """Start PowerShell with these arguments, left running behind us.
    Returns the Popen."""
    for flags in (SWAP_FLAGS | CREATE_BREAKAWAY_FROM_JOB, SWAP_FLAGS):
        try:
            return subprocess.Popen(['powershell'] + args, creationflags=flags,
                                    close_fds=True)
        except OSError:
            # A job that does not allow breaking away refuses the first.
            if flags == SWAP_FLAGS:
                raise
    raise OSError('PowerShell did not start')


def _started(marker, proc=None, wait=20.0):
    """Whether the swap wrote its first line within `wait` seconds. A
    PowerShell that has already ended without it is not waited for."""
    import time
    until = time.monotonic() + wait
    while time.monotonic() < until:
        if os.path.exists(marker):
            return True
        if proc is not None and proc.poll() is not None:
            time.sleep(0.3)
            return os.path.exists(marker)
        time.sleep(0.2)
    return os.path.exists(marker)


def launch_swap(new, app_dir, pid, work, version='', wait=20.0):
    """Leave the swap script running, elevated if the app folder needs it,
    and see that it really is running before saying so. Returns (ok, said):
    only when ok may this copy quit for it."""
    script = os.path.join(work, 'swap.ps1')
    marker = os.path.join(work, STARTED_NAME)
    for stale in (marker, os.path.join(work, RESULT_NAME),
                  os.path.join(work, PENDING_NAME)):
        try:
            os.remove(stale)
        except OSError:
            pass
    with open(script, 'w', encoding='utf-8-sig') as f:
        f.write(swap_script(new, app_dir, pid, os.path.join(work, 'swap.log'),
                            version))
    args = ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden',
            '-File', script]
    proc = None
    try:
        if writable(app_dir):
            proc = _spawn(args)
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
    if not _started(marker, proc, wait):
        return False, ('Windows did not run the update script, so Relay stayed '
                       'open on this version. Download the new version from the '
                       'releases page.')
    mark_pending(work, version)
    return True, ''
