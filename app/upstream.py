"""Which way this app's own requests leave the machine.

Not the traffic it carries for others - that is the worker's - but the
requests it makes for itself: signing in to a provider, fetching a server
list. Settings has one answer to "go out through what" (System, Proxy,
Direct), the same one pinning uses, and this is where the fetchers ask it.

The chosen route is tried first and the others after it. That is the order
both fetchers already had - the system proxy, then around it - with the
person's choice put in front: neither route has measured as the good one
(see windscribe._routes), so a choice that cannot answer must not be the end
of it.
"""

import urllib.request

ROUTES = ('system', 'proxy', 'direct')

# Around whatever proxy this machine is set to. An opener with an empty
# ProxyHandler is how urllib is told "not through that".
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))

_choice = {'route': 'system', 'port': None}


def choose(route, port=None):
    """What Settings says, kept for the next request."""
    _choice['route'] = route if route in ROUTES else 'system'
    _choice['port'] = int(port) if port else None


def _through(port):
    proxy = f'http://127.0.0.1:{port}'
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({'http': proxy, 'https': proxy})).open


def openers():
    """[(label, open)] best first, without repeats.

    `open` takes what urllib.request.urlopen takes. The label is for the
    message when every one of them failed, so it can say which way failed how.
    """
    found = urllib.request.getproxies()
    system = [('via the system proxy', urllib.request.urlopen)] \
        if found else []
    direct = [('direct', _DIRECT.open)]
    chosen = []
    if _choice['route'] == 'proxy' and _choice['port']:
        chosen = [(f"via 127.0.0.1:{_choice['port']}",
                   _through(_choice['port']))]
        # The same proxy twice is the same failure twice.
        if any(str(v).rstrip('/').endswith(f":{_choice['port']}")
               for v in found.values()):
            system = []
    elif _choice['route'] == 'direct':
        return direct + system
    return chosen + system + direct
