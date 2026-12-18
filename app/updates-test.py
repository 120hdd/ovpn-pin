#!/usr/bin/env python3
"""The newer-version check, against release lists written here.

    python app/updates-test.py

Offline: the list GitHub would answer with is handed in.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import updates                                               # noqa: E402

failed = []


def check(name, got, want):
    if got == want:
        print(f'  ok    {name}')
    else:
        print(f'  FAIL  {name}\n          got  {got!r}\n          want {want!r}')
        failed.append(name)


LIST = [
    {'tag_name': 'android-v9.0.0', 'html_url': 'https://github.com/x/a'},
    {'tag_name': 'desktop-v1.10.0', 'draft': True},
    {'tag_name': 'desktop-v1.9.2', 'prerelease': True},
    {'tag_name': 'desktop-v1.4.0',
     'html_url': 'https://github.com/ERelay/ovpn-pin/releases/tag/desktop-v1.4.0'},
    {'tag_name': 'desktop-v1.3.12', 'html_url': 'https://evil.example/x'},
]

print('reading versions')
check('a plain number', updates.parse('1.2.3'), (1, 2, 3, 0))
check('a tag', updates.parse('desktop-v1.10'), (1, 10, 0, 0))
check('a copy from source has none', updates.parse('dev'), None)
check('a CI build number is not a release', updates.parse('0.0.0-dev.12'), None)

print('choosing the newest')
best = updates.newest(LIST)
check('drafts, pre-releases and Android are not offered', best[1],
      'desktop-v1.4.0')
check('1.4.0 beats 1.3.12', best[0] > updates.parse('1.3.12'), True)

print('what the button says')
got = updates.check('1.3.12', fetch=lambda: LIST)
check('behind', (got['ok'], got['newer'], got['latest']), (True, True, '1.4.0'))
check('a link only to GitHub', got['url'].startswith('https://github.com/'),
      True)
got = updates.check('1.4.0', fetch=lambda: LIST)
check('up to date', got['newer'], False)
got = updates.check('dev', fetch=lambda: LIST)
check('from source, never told it is behind', got['newer'], False)
evil = updates.newest([{'tag_name': 'desktop-v2.0',
                        'html_url': 'https://evil.example/x'}])
check('a link off GitHub becomes the releases page', evil[2], updates.PAGE)


def down():
    raise OSError('no route')


got = updates.check('1.0', fetch=down)
check('no answer is said, not raised', (got['ok'], 'no route' in got['error']),
      (False, True))
check('an empty list is said too', updates.check('1.0', fetch=lambda: [])['ok'],
      False)

print('what it would download')
REL = {'assets': [
    {'name': 'Relay-windows-x64-desktop-v1.4.0.zip',
     'browser_download_url': 'https://github.com/x/releases/download/desktop-v1.4.0/a.zip'},
    {'name': 'Relay-windows-x64-desktop-v1.4.0.zip.sha256',
     'browser_download_url': 'https://github.com/x/releases/download/desktop-v1.4.0/a.zip.sha256'},
]}
check('the zip and its checksum', updates.downloads(REL),
      ('https://github.com/x/releases/download/desktop-v1.4.0/a.zip',
       'https://github.com/x/releases/download/desktop-v1.4.0/a.zip.sha256'))
off = {'assets': [dict(a, browser_download_url='https://evil.example/a') for a in REL['assets']]}
check('nothing from off GitHub', updates.downloads(off), ('', ''))
check('no checksum, no download', updates.downloads({'assets': REL['assets'][:1]}), ('', ''))

print('staging')
import hashlib    # noqa: E402
import io         # noqa: E402
import tempfile   # noqa: E402
import zipfile    # noqa: E402


def fake_release(files, sha=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        for name, data in files.items():
            z.writestr(name, data)
    body = buf.getvalue()
    digest = sha or hashlib.sha256(body).hexdigest()

    def download(url, path, progress=None, timeout=60):
        with open(path, 'wb') as f:
            f.write((digest + '  x.zip\n').encode() if url.endswith('.sha256') else body)
    return download


INFO = {'zip': 'https://github.com/a.zip', 'sha': 'https://github.com/a.zip.sha256'}
real = updates._download
with tempfile.TemporaryDirectory() as work:
    updates._download = fake_release({'Relay.exe': 'exe', '_internal/x.pyd': 'x'})
    new = updates.stage(INFO, work)
    check('unpacked with Relay.exe', os.path.isfile(os.path.join(new, 'Relay.exe')), True)
    updates._download = fake_release({'Relay.exe': 'exe'}, sha='0' * 64)
    try:
        updates.stage(INFO, work)
        check('a wrong checksum is refused', 'staged', 'refused')
    except RuntimeError as e:
        check('a wrong checksum is refused', 'checksum' in str(e), True)
    updates._download = fake_release({'../evil.txt': 'x', 'Relay.exe': 'exe'})
    try:
        updates.stage(INFO, work)
        check('a path outside the folder is refused', 'staged', 'refused')
    except RuntimeError as e:
        check('a path outside the folder is refused', 'outside' in str(e), True)
updates._download = real
s = updates.swap_script('C:/Users/a b/new', "C:/Relay's", 4242, 'C:/l.log', '0.4.0')
check('waits for this copy to exit', 'Wait-Process -Id 4242' in s, True)
check('quotes a path with an apostrophe', "'C:/Relay''s'" in s, True)
check('starts the new copy', "Join-Path $app 'Relay.exe'" in s, True)
check('waits for what this copy started, then ends it', 'function Held' in s and 'Stop-Process' in s, True)
check('only what runs from the app folder', "TrimEnd('\\')" in s and 'StartsWith($root' in s, True)
check('a copy status of 8 or more is a failure', '$a -ge 8 -or $b -ge 8' in s, True)
check('both robocopy statuses are read right after the call',
      s.index('$a = $LASTEXITCODE') < s.index('& robocopy $new $app') < s.index('$b = $LASTEXITCODE'), True)
check('says how it went, with the version', "$version = '0.4.0'" in s and 'Say $true' in s and 'Say $false' in s, True)
check('result goes beside the log', "update-result.json'" in s, True)
check('still starts a copy when the update failed',
      s.index('Say $false') < s.index('Start-Process -FilePath'), True)

# The note the swap leaves is read once, and only ever as plain facts.
with tempfile.TemporaryDirectory() as w:
    check('no note, no result', updates.read_result(w), None)
    path = os.path.join(w, updates.RESULT_NAME)
    with open(path, 'w', encoding='utf-8-sig') as f:
        f.write('{"ok":false,"version":"0.4.0","why":"locked"}')
    got = updates.read_result(w)
    check('a failure comes back with its reason', got,
          {'ok': False, 'version': '0.4.0', 'why': 'locked'})
    check('and is only said once', updates.read_result(w), None)
    with open(path, 'w', encoding='utf-8') as f:
        f.write('[1, 2]')
    check('something that is not a note is nothing', updates.read_result(w), None)

# What the next start says. Its own version is the last word: the swap's
# note can say it worked and still leave the old build running.
def note(w, ok=None, pending=None):
    if ok is not None:
        with open(os.path.join(w, updates.RESULT_NAME), 'w', encoding='utf-8') as f:
            f.write('{"ok":%s,"version":"0.4.1","why":"%s"}'
                    % ('true' if ok else 'false', '' if ok else 'locked'))
    if pending:
        updates.mark_pending(w, pending)


with tempfile.TemporaryDirectory() as w:
    note(w, ok=True, pending='0.4.1')
    check('landed: the new version is running', updates.read_result(w, '0.4.1')['ok'], True)
    check('and both notes are gone', os.listdir(w), [])
    note(w, ok=True, pending='0.4.1')
    got = updates.read_result(w, '0.4.0')
    check('a swap that says ok but left the old build is a failure',
          (got['ok'], '0.4.0' in got['why'] and '0.4.1' in got['why']), (False, True))
    note(w, pending='0.4.1')
    got = updates.read_result(w, '0.4.0')
    check('started, no note, old build: the update did not run', got['ok'], False)
    check('and it says which', 'did not take' in got['why'], True)
    note(w, pending='0.4.1')
    check('no note but the new build is running is fine', updates.read_result(w, '0.4.1')['ok'], True)
    note(w, ok=False, pending='0.4.1')
    check('the swap\'s own reason is kept', updates.read_result(w, '0.4.0')['why'], 'locked')
    check('nothing pending, nothing said', updates.read_result(w, '0.4.0'), None)

# The swap's PowerShell. Started DETACHED it has no console, ends at once
# with status 0 and runs nothing, which is how every in-app update before
# 0.4.2 restarted on the old build.
check('the swap is never started detached', updates.SWAP_FLAGS & updates.DETACHED, 0)
check('it has a console nobody sees', bool(updates.SWAP_FLAGS & updates.CREATE_NO_WINDOW), True)
s = updates.swap_script('C:/w/new', 'C:/app', 4242, 'C:/w/swap.log', '0.4.1')
check('its first act is to say it is running',
      s.index(updates.STARTED_NAME) < s.index('Wait-Process'), True)

if os.name == 'nt':
    import shutil
    import subprocess
    import time
    print('the real swap, on this machine')
    with tempfile.TemporaryDirectory() as t:
        work, app, new = (os.path.join(t, n) for n in ('work', 'app', 'new'))
        for d in (work, os.path.join(app, '_internal'), os.path.join(new, '_internal')):
            os.makedirs(d)
        # A stand-in Relay.exe that only prints and leaves.
        who = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'whoami.exe')
        for d in (app, new):
            shutil.copy(who, os.path.join(d, 'Relay.exe'))
        # The same size and the same time, on purpose: robocopy skips such a
        # file unless told not to, and CI once left 0.4.0 in place that way.
        same = time.time() - 3600
        for d, v in ((app, '0.4.0'), (new, '0.4.1')):
            p = os.path.join(d, '_internal', 'version.txt')
            with open(p, 'w') as f:
                f.write(v)
            os.utime(p, (same, same))
        with open(os.path.join(app, '_internal', 'old-only.pyd'), 'w') as f:
            f.write('x')
        # The copy being replaced: something to wait for, gone in a moment.
        old = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(2)'])
        ok, said = updates.launch_swap(new, app, old.pid, work, '0.4.1')
        check('the swap says it started', (ok, said), (True, ''))
        old.wait()
        got = None
        for _ in range(150):
            got = updates.read_result(work, None) if os.path.exists(
                os.path.join(work, updates.RESULT_NAME)) else None
            if got:
                break
            time.sleep(0.2)
        check('and finished, saying it worked', got and got['ok'], True)
        with open(os.path.join(app, '_internal', 'version.txt')) as f:
            check('the app folder now holds the new version', f.read(), '0.4.1')
        check('nothing of the old build is left in _internal',
              os.path.exists(os.path.join(app, '_internal', 'old-only.pyd')), False)
        # Cleared after the result is written and Relay is started, so it is
        # waited for rather than looked at the moment the result appears.
        for _ in range(50):
            if not os.path.exists(new):
                break
            time.sleep(0.2)
        check('the unpacked download is cleared away', os.path.exists(new), False)
        # A script Windows never runs is caught before the app quits.
        real_spawn = updates._spawn
        updates._spawn = lambda args: subprocess.Popen(
            ['powershell', '-NoProfile', '-Command', 'exit 0'],
            creationflags=updates.CREATE_NO_WINDOW)
        os.makedirs(new)
        ok, said = updates.launch_swap(new, app, os.getpid(), work, '0.4.1', wait=5)
        updates._spawn = real_spawn
        check('a swap that never ran is not reported as started', ok, False)
        check('and nothing is left pending', os.path.exists(os.path.join(work, updates.PENDING_NAME)), False)

# The project has had two names; its pages are ours under either, and
# nothing else is.
check('the page under its new name', updates.is_ours('https://github.com/120hdd/ovpn-pin/releases/tag/x'), True)
check('the page under its old name', updates.is_ours('https://github.com/ERelay/ovpn-pin/releases'), True)
check('another repository is not',
      updates.is_ours('https://github.com/120hdd/ovpn-pin-evil/releases'), False)
check('nor another host', updates.is_ours('https://evil.example/https://github.com/120hdd/ovpn-pin'), False)
check('releases are asked for by the repository number',
      'repositories/1338867525/releases' in updates.RELEASES, True)

print()
print(', '.join(failed) + ' failed' if failed else 'all pass')
raise SystemExit(1 if failed else 0)
