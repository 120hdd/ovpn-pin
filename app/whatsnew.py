"""What changed, for the window that opens once after an update.

whatsnew.json at the top of the repository is the one list, written by hand
for each release: the desktop app, the phone app and the release page's text
all read it. Each entry is one release of one app:

    {"platform": "desktop", "version": "0.4.0", "date": "2026-12-16",
     "items": ["a sentence", "another"]}

The person opening a copy sees the entries newer than the last version this
copy showed them, up to the one they are running - so a copy that skipped a
release reads both, newest first - and never again after that.
"""

import json

import updates

PLATFORMS = ('desktop', 'android')
MAX_ITEMS = 12            # an entry that runs longer is a changelog, not news
MAX_LINE = 300
MAX_SHOWN = 3             # releases in one window; older ones are on GitHub


def load(path):
    """The list as it is on disk, with anything malformed left out. Never
    raises: a copy with no list, or a broken one, simply has nothing to say."""
    try:
        with open(path, encoding='utf-8-sig') as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    out = []
    for e in raw:
        if not isinstance(e, dict) or e.get('platform') not in PLATFORMS:
            continue
        version = str(e.get('version') or '').strip()
        if updates.parse(version) is None:
            continue
        items = [str(i).strip()[:MAX_LINE] for i in e.get('items') or []
                 if isinstance(i, str) and i.strip()][:MAX_ITEMS]
        if not items:
            continue
        out.append({'platform': e['platform'], 'version': version,
                    'date': str(e.get('date') or '')[:10], 'items': items})
    return out


def pick(entries, platform, seen, current, limit=MAX_SHOWN):
    """The releases this copy has not shown yet, newest first.

    `seen` is the version it last showed (or None); `current` is the one
    running. Nothing for a development copy, which has no version. An entry
    newer than the running copy is not news yet - the list ships ahead of
    the build that reads it."""
    now = updates.parse(current)
    if now is None:
        return []
    before = updates.parse(seen) if seen else (0, 0, 0, 0)
    if before is None:
        before = (0, 0, 0, 0)
    found = [e for e in entries
             if e['platform'] == platform
             and before < updates.parse(e['version']) <= now]
    found.sort(key=lambda e: updates.parse(e['version']), reverse=True)
    return found[:limit]
