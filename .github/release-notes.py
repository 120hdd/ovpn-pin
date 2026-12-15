"""The release page's text for one release, from whatsnew.json.

    python .github/release-notes.py desktop desktop-v0.4.0
    python .github/release-notes.py android android-v0.4.0

Prints the entry's items as a list, or nothing when the list has no entry for
that exact version - the workflow then publishes with its fixed text alone.
The same list is what the apps show once after an update.
"""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def notes(platform, tag):
    version = re.sub(r'^(?:desktop|android)-', '', tag.strip()).lstrip('vV')
    with open(os.path.join(ROOT, 'whatsnew.json'), encoding='utf-8-sig') as f:
        entries = json.load(f)
    for e in entries:
        if e.get('platform') == platform and str(e.get('version')) == version:
            return '\n'.join('- ' + str(i).strip() for i in e.get('items') or [] if str(i).strip())
    return ''


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    sys.stdout.reconfigure(encoding='utf-8')
    print(notes(sys.argv[1], sys.argv[2]))
