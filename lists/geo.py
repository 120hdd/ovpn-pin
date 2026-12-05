"""Make the tables that geo spoofing falls back on.

  country-geo.txt   one line per country: code, its main time zone, and that
                    zone's principal city as latitude and longitude
  win-zones.txt     IANA time zone -> Windows time zone, tab separated

Geo spoofing asks a geolocation service, through the exit, where the exit
is: that is what "synced with the IP" means, and it gives the city. These
are for when that service does not answer - then the exit's country, which
Relay always knows, is placed at its main zone's city. Coarser, never wrong
about the country.

Both come from public records rather than anyone's guess:

  - zone.tab, from the tz database: every zone with the country it is in and
    its principal city's coordinates. A country's first zone there is its
    main one (America/New_York for the US, Europe/Paris for France).
  - windowsZones.xml, from Unicode CLDR: Windows names its time zones its
    own way ("Romance Standard Time"), and tzutil only takes those.

The phone needs only the first. Go embeds only what is inside its module, so
it is copied to mobile/core/lists as well, as update.py does for the Iran
lists.

    python lists/geo.py                          zone.tab from the tzdata
                                                 package, CLDR downloaded
    python lists/geo.py --cldr windowsZones.xml  CLDR already downloaded
"""

import argparse
import os
import shutil
import sys
import urllib.request
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GO_COPY = os.path.join(ROOT, 'mobile', 'core', 'lists')
CLDR = ('https://raw.githubusercontent.com/unicode-org/cldr/main/common/'
        'supplemental/windowsZones.xml')

# The app's own spelling of a country where it is not ISO's (app/countries.py
# CANON, the other way round).
CANON = {'gb': 'uk'}


def iso6709(text):
    """'+4852+00220' or '+404251-0740023' -> (lat, lon) in degrees."""
    cut = max(text.rfind('+'), text.rfind('-'))
    lat, lon = text[:cut], text[cut:]

    def one(s, deg):
        sign = -1 if s[0] == '-' else 1
        s = s[1:]
        d, rest = int(s[:deg]), s[deg:]
        m = int(rest[:2])
        sec = int(rest[2:4]) if len(rest) >= 4 else 0
        return sign * (d + m / 60 + sec / 3600)

    return round(one(lat, 2), 4), round(one(lon, 3), 4)


# Where zone.tab's order (it goes roughly east to west, or north to south)
# does not put the zone most people live in first.
MAIN = {
    'au': 'Australia/Sydney',
    'br': 'America/Sao_Paulo',
    'ca': 'America/Toronto',
    'ru': 'Europe/Moscow',
    'ua': 'Europe/Kyiv',
    'uz': 'Asia/Tashkent',
}


def countries(zone_tab):
    out = {}
    with open(zone_tab, encoding='utf-8') as f:
        for line in f:
            if line.startswith('#') or not line.strip():
                continue
            cc, coords, tz = line.split('\t')[:3]
            cc = CANON.get(cc.lower(), cc.lower())
            tz = tz.strip()
            if cc not in out or MAIN.get(cc) == tz:
                out[cc] = (tz, *iso6709(coords))
    return out


# Zones the tz database has renamed and CLDR still files under the old
# name, since a CLDR id never changes once given. The new name is the one
# zone.tab and every geolocation service use, so each gets the old one's
# Windows zone. (tz's "backward" file is where these come from.)
RENAMED = {
    'Africa/Asmara': 'Africa/Asmera',
    'America/Argentina/Buenos_Aires': 'America/Buenos_Aires',
    'America/Argentina/Catamarca': 'America/Catamarca',
    'America/Argentina/Cordoba': 'America/Cordoba',
    'America/Argentina/Jujuy': 'America/Jujuy',
    'America/Argentina/Mendoza': 'America/Mendoza',
    'America/Atikokan': 'America/Coral_Harbour',
    'America/Indiana/Indianapolis': 'America/Indianapolis',
    'America/Kentucky/Louisville': 'America/Louisville',
    'America/Nuuk': 'America/Godthab',
    'Asia/Ho_Chi_Minh': 'Asia/Saigon',
    'Asia/Kathmandu': 'Asia/Katmandu',
    'Asia/Kolkata': 'Asia/Calcutta',
    'Asia/Yangon': 'Asia/Rangoon',
    'Atlantic/Faroe': 'Atlantic/Faeroe',
    'Europe/Kyiv': 'Europe/Kiev',
    'Pacific/Chuuk': 'Pacific/Truk',
    'Pacific/Kanton': 'Pacific/Enderbury',
    'Pacific/Pohnpei': 'Pacific/Ponape',
}


def win_zones(xml_text):
    root = ET.fromstring(xml_text)
    out = {}
    for z in root.iter('mapZone'):
        win = z.get('other')
        for tz in (z.get('type') or '').split():
            # The world default (territory 001) first; any territory's
            # mapping is right for its own zones, so none is overwritten.
            out.setdefault(tz, win)
    for new, old in RENAMED.items():
        if old in out:
            out.setdefault(new, out[old])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--zone-tab', help='zone.tab (default: the tzdata package)')
    ap.add_argument('--cldr', help='windowsZones.xml already downloaded')
    a = ap.parse_args()

    zone_tab = a.zone_tab
    if not zone_tab:
        import tzdata
        zone_tab = os.path.join(os.path.dirname(tzdata.__file__), 'zoneinfo', 'zone.tab')
    geo = countries(zone_tab)

    if a.cldr:
        with open(a.cldr, encoding='utf-8') as f:
            xml_text = f.read()
    else:
        with urllib.request.urlopen(CLDR, timeout=60) as r:
            xml_text = r.read().decode('utf-8')
    win = win_zones(xml_text)

    missing = sorted({tz for tz, *_ in geo.values()} - set(win))
    if missing:
        sys.exit(f'no Windows zone for: {", ".join(missing)}')

    head = ('# Generated by lists/geo.py from the tz database zone.tab. '
            'code  zone  latitude  longitude\n')
    with open(os.path.join(HERE, 'country-geo.txt'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(head)
        for cc in sorted(geo):
            tz, lat, lon = geo[cc]
            f.write(f'{cc} {tz} {lat} {lon}\n')
    with open(os.path.join(HERE, 'win-zones.txt'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('# Generated by lists/geo.py from Unicode CLDR windowsZones.xml. '
                'IANA zone<TAB>Windows zone\n')
        for tz in sorted(win):
            f.write(f'{tz}\t{win[tz]}\n')
    shutil.copyfile(os.path.join(HERE, 'country-geo.txt'),
                    os.path.join(GO_COPY, 'country-geo.txt'))
    print(f'{len(geo)} countries, {len(win)} zones')


if __name__ == '__main__':
    main()
