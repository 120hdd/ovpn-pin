"""The window shown once after an update: which releases it names.

    python app/whatsnew-test.py
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import whatsnew                                              # noqa: E402

failed = []


def check(name, got, want):
    ok = got == want
    print(f'  {"ok  " if ok else "FAIL"}  {name}')
    if not ok:
        print(f'          got  {got!r}\n          want {want!r}')
        failed.append(name)


def entry(platform, version, *items):
    return {'platform': platform, 'version': version, 'date': '2026-12-16',
            'items': list(items) or ['x']}


E = [entry('desktop', '0.3.62'), entry('desktop', '0.4.0'),
     entry('desktop', '0.4.1'), entry('android', '0.4.0'),
     entry('desktop', '0.3.5')]


def versions(found):
    return [e['version'] for e in found]


print('which releases')
check('one release since the last seen, none after the running one',
      versions(whatsnew.pick(E, 'desktop', '0.3.62', '0.4.0')), ['0.4.0'])
check('a copy that skipped one reads both, newest first',
      versions(whatsnew.pick(E, 'desktop', '0.3.5', '0.4.1')), ['0.4.1', '0.4.0', '0.3.62'])
check('nothing once it has been shown',
      versions(whatsnew.pick(E, 'desktop', '0.4.0', '0.4.0')), [])
check('only this app\'s releases',
      versions(whatsnew.pick(E, 'android', '0.3.0', '0.4.1')), ['0.4.0'])
check('a list ahead of the build is not news yet',
      versions(whatsnew.pick(E, 'desktop', '0.3.62', '0.3.62')), [])
check('never seen anything: everything up to the running one, capped',
      versions(whatsnew.pick(E, 'desktop', None, '0.4.1', limit=2)), ['0.4.1', '0.4.0'])
check('a development copy has no version, so nothing',
      whatsnew.pick(E, 'desktop', None, 'dev'), [])
check('a build tag is not a version',
      whatsnew.pick(E, 'desktop', None, '0.0.0-dev'), [])
check('numbers, not text: 0.3.62 is after 0.3.7',
      versions(whatsnew.pick([entry('desktop', '0.3.62')], 'desktop', '0.3.7', '0.3.62')), ['0.3.62'])

print('the file')
with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, 'whatsnew.json')
    check('no file, nothing to say', whatsnew.load(path), [])
    with open(path, 'w', encoding='utf-8') as f:
        f.write('{"not": "a list"}')
    check('not a list, nothing', whatsnew.load(path), [])
    with open(path, 'w', encoding='utf-8-sig') as f:
        json.dump([
            entry('desktop', '0.4.0', '  a  ', '', 5, 'b'),
            entry('desktop', 'soon'),
            entry('windows', '0.4.0'),
            {'platform': 'desktop', 'version': '0.4.0', 'items': []},
            'junk',
            {'platform': 'desktop', 'version': '0.4.2',
             'items': [f'line {i}' for i in range(40)]},
        ], f)
    got = whatsnew.load(path)
    check('only well-formed entries, lines cleaned', [e['items'] for e in got][0], ['a', 'b'])
    check('a bad version, platform or empty entry is left out', versions(got), ['0.4.0', '0.4.2'])
    check('a long entry is cut, not shipped whole', len(got[1]['items']), whatsnew.MAX_ITEMS)

print('the real list')
real = whatsnew.load(os.path.join(os.path.dirname(HERE), 'whatsnew.json'))
check('the repository\'s own list loads', bool(real), True)

print()
print(', '.join(failed) + ' failed' if failed else 'all pass')
raise SystemExit(1 if failed else 0)
