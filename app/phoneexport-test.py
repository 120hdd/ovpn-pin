"""phoneexport: the window's phone file is the command line's phone file.

    python app/phoneexport-test.py
"""
import importlib.util
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import phoneexport as pe                                       # noqa: E402

failed = []


def check(name, got, want):
    if got == want:
        print(f'  ok    {name}')
        return
    print(f'  FAIL  {name}\n          got  {got!r}\n          want {want!r}')
    failed.append(name)


def raises(name, fn):
    try:
        fn()
    except pe.Invalid:
        print(f'  ok    {name}')
        return
    print(f'  FAIL  {name}: no Invalid')
    failed.append(name)


def mobile():
    path = os.path.join(os.path.dirname(HERE), 'core', 'ovpn-mobile.py')
    spec = importlib.util.spec_from_file_location('ovpn_mobile', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    exits = [
        {'ip': '138.199.19.157', 'name': 'de-fra.prod.surfshark.com',
         'user': 'u1', 'password': 'p:1#'},
        {'ip': '81.19.209.124', 'name': 'nl-ams.prod.surfshark.com',
         'user': 'u1', 'password': 'p:1#'},
    ]
    got = pe.build(exits)

    # The same servers through core/ovpn-mobile.py must give the same file.
    m = mobile()
    triples = [(e['ip'], e['name'], pe.tag_for(e['name'], e['ip'])) for e in exits]
    want = m.build(triples, 'u1', 'p:1#', 443, '30m')
    check('same file as core/ovpn-mobile.py', got, want)

    # Each server keeps its own provider's login.
    mixed = exits[:1] + [{'ip': '1.2.3.4', 'name': 'x.windscribe.com',
                          'user': 'w', 'password': 'wp'}]
    outs = {o['tag']: o for o in pe.build(mixed)['outbounds']}
    check('windscribe keeps its own user', outs['x-1.2.3.4']['username'], 'w')
    check('surfshark keeps its own user', outs['de-fra-138.199.19.157']['username'], 'u1')
    check('the group lists both', outs['exit']['outbounds'],
          ['de-fra-138.199.19.157', 'x-1.2.3.4'])
    check('sni never sent', outs['x-1.2.3.4']['tls']['disable_sni'], True)

    # Through the person's relay: one plain Shadowsocks node per exit, each
    # a port on the server that leaves by that exit. No detour anywhere and
    # no relay node of its own - clients that import nodes drop a detour,
    # and a relay node is a way out in Iran.
    slots = [{'tag': 'de-fra-138.199.19.157', 'server': '46.29.34.53',
              'port': 8401, 'method': 'chacha20-ietf-poly1305', 'password': 'k'},
             {'tag': 'ch-zur-141.255.162.194', 'server': '46.29.34.53',
              'port': 8402, 'method': 'chacha20-ietf-poly1305', 'password': 'k'}]
    via = pe.build_slots(slots)
    outs = {o['tag']: o for o in via['outbounds']}
    check('each exit is a shadowsocks node on its own port',
          [(outs[t]['type'], outs[t]['server'], outs[t]['server_port'])
           for t in outs['exit']['outbounds']],
          [('shadowsocks', '46.29.34.53', 8401), ('shadowsocks', '46.29.34.53', 8402)])
    check('nothing detours', [o.get('detour') for o in via['outbounds']], [None, None, None])
    check('no relay node and no login', sorted(outs),
          ['ch-zur-141.255.162.194', 'de-fra-138.199.19.157', 'exit'])
    check('dns and routing are the straight file\'s', (via['dns'], via['route']),
          (got['dns'], got['route']))
    check('without a relay nothing detours',
          [o.get('detour') for o in got['outbounds'] if o['type'] == 'http'], [None, None])

    # The limit.
    twelve = [{'ip': f'10.0.0.{i}', 'name': f'h{i}.example', 'user': 'u',
               'password': 'p'} for i in range(12)]
    check('twelve is allowed', len(pe.build(twelve)['outbounds']), 13)
    raises('thirteen is not', lambda: pe.build(twelve + [twelve[0] | {'ip': '10.0.1.1'}]))
    raises('none is not', lambda: pe.build([]))

    # Names.
    check('a plain name', pe.clean_name('my phone'), 'my phone')
    check('.json is taken off', pe.clean_name('relay-de.json'), 'relay-de')
    raises('slashes are refused', lambda: pe.clean_name('a/b'))
    raises('empty is refused', lambda: pe.clean_name('  '))
    raises('a reserved name is refused', lambda: pe.clean_name('CON'))
    raises('a trailing dot is refused', lambda: pe.clean_name('name.'))

    # Written whole, and it is JSON.
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, 'x.json')
        pe.write(path, got)
        with open(path, encoding='utf-8') as f:
            check('written and read back', json.load(f), got)
        check('no temp file left', os.listdir(d), ['x.json'])

    print()
    if failed:
        print('failed: ' + ', '.join(failed))
        return 1
    print('all pass')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
