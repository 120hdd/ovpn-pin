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
