#!/usr/bin/env python3
"""Pinning a provider's names here, at once (quickpin.py).

The resolvers are faked; the files written are read back with the engine's
own read_config, which is the reader that has to agree with them.
"""

import importlib.util
import os
import tempfile

import quickpin

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location(
    'ovpn_proxy', os.path.join(HERE, '..', 'core', 'ovpn-proxy.py'))
px = importlib.util.module_from_spec(spec)
spec.loader.exec_module(px)

# Two addresses a source, a different pair from each - what Surfshark's
# names did when measured.
ANSWERS = {
    'de-fra.prod.surfshark.com': {
        'cloudflare': ['1.1.1.10', '1.1.1.11'],
        'google': ['1.1.1.20', '1.1.1.21'],
        'google/ir': ['1.1.1.21', '1.1.1.30'],
    },
    'tr-ist.prod.surfshark.com': {'cloudflare': ['2.2.2.10', '2.2.2.11']},
}


def fake(asked):
    def ask(name, source, timeout, routes):
        asked.append((name, source[0]))
        return list(ANSWERS.get(name, {}).get(source[0], []))
    return ask


def test_one_source_is_enough_for_two():
    asked = []
    found, by = quickpin.resolve(ANSWERS, per_host=2, ask=fake(asked))
    assert found['de-fra.prod.surfshark.com'] == ['1.1.1.10', '1.1.1.11'], found
    assert {s for _n, s in asked} == {'cloudflare'}, asked
    assert by['tr-ist.prod.surfshark.com']['2.2.2.10'] == 'cloudflare'


def test_more_asks_only_the_names_still_short():
    asked = []
    found, _ = quickpin.resolve(ANSWERS, per_host=5, ask=fake(asked))
    assert found['de-fra.prod.surfshark.com'] == [
        '1.1.1.10', '1.1.1.11', '1.1.1.20', '1.1.1.21', '1.1.1.30'], found
    # Full after google/ir, so asked of nobody after that.
    later = [s for n, s in asked if n == 'de-fra.prod.surfshark.com']
    assert later == ['cloudflare', 'google', 'google/ir'], later
    # The other never fills, so it is asked of every source and keeps two.
    assert found['tr-ist.prod.surfshark.com'] == ['2.2.2.10', '2.2.2.11']


def test_a_name_that_is_gone_is_asked_once():
    asked = []

    def ask(name, source, timeout, routes):
        asked.append((name, source[0]))
        if name == 'gone.example':
            return []                    # answered: no such name
        if source[0] == 'cloudflare':
            return None                  # did not answer at all
        return ['3.3.3.3']
    found, _ = quickpin.resolve(['gone.example', 'busy.example'],
                                per_host=1, ask=ask)
    assert [s for n, s in asked if n == 'gone.example'] == ['cloudflare']
    assert found == {'gone.example': [], 'busy.example': ['3.3.3.3']}, found


def test_the_number_is_kept_in_bounds():
    assert quickpin.clean_per_host(None) == quickpin.PER_HOST
    assert quickpin.clean_per_host('0') == 1
    assert quickpin.clean_per_host(99) == quickpin.PER_HOST_MAX


def write(folder, name, host):
    with open(os.path.join(folder, name), 'w', encoding='utf-8') as f:
        f.write(f'client\ndev tun\nproto tcp\nremote {host} 1443\n'
                'remote-random\n<ca>\nX\n</ca>\n')


def test_pinned_files_are_the_scripts_shape_and_additive():
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, 'configs'), os.path.join(d, 'pinned')
        os.makedirs(src)
        os.makedirs(out)
        write(src, 'de-fra.prod.surfshark.com_tcp.ovpn',
              'de-fra.prod.surfshark.com')
        write(src, 'tr-ist.prod.surfshark.com_tcp.ovpn',
              'tr-ist.prod.surfshark.com')
        write(src, 'mine.ovpn', 'nobody.example')
        # Already pinned and timed by a sweep: kept, not written again.
        open(os.path.join(
            out, '02.0s-de-fra.prod.surfshark.com_tcp_1.1.1.10.ovpn'),
            'w').close()

        got = quickpin.pin_folder(src, out, per_host=2,
                                  keep=lambda f: '.prod.' in f, ask=fake([]))
        assert got['read'] == 2, got           # mine.ovpn is not Surfshark's
        assert got['written'] == 3 and got['kept'] == 1, got
        name = 'de-fra.prod.surfshark.com_tcp_1.1.1.11.ovpn'
        path = os.path.join(out, name)
        assert os.path.isfile(path), os.listdir(out)
        addr, host = px.read_config(path)
        assert (addr, host) == ('1.1.1.11', 'de-fra.prod.surfshark.com')
        text = open(path, encoding='utf-8').read()
        assert 'remote 1.1.1.11 1443\n' in text and '<ca>' in text, text
        assert 'remote-random' in text, 'the rest of the config is kept'

        # Again: nothing new.
        again = quickpin.pin_folder(src, out, per_host=2,
                                    keep=lambda f: '.prod.' in f, ask=fake([]))
        assert again['written'] == 0 and again['kept'] == 4, again


def test_no_answer_at_all_is_said():
    with tempfile.TemporaryDirectory() as d:
        write(d, 'de-fra.prod.surfshark.com_tcp.ovpn',
              'de-fra.prod.surfshark.com')
        try:
            quickpin.pin_folder(d, os.path.join(d, 'out'),
                                ask=lambda *a: [])
        except quickpin.NoAnswer:
            pass
        else:
            raise AssertionError('nothing looked up, and nothing said')
        assert not os.path.isdir(os.path.join(d, 'out'))


if __name__ == '__main__':
    for t in (test_one_source_is_enough_for_two,
              test_more_asks_only_the_names_still_short,
              test_a_name_that_is_gone_is_asked_once,
              test_the_number_is_kept_in_bounds,
              test_pinned_files_are_the_scripts_shape_and_additive,
              test_no_answer_at_all_is_said):
        t()
        print(f'ok {t.__name__}')
    print('all passed')
