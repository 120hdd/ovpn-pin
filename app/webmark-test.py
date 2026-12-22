"""The download mark comes off Relay's files before .NET is loaded (issue #22).

Run: python app/webmark-test.py
"""

import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import webmark  # noqa: E402

MARK = '[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=https://github.com/\r\n'


def marked(path):
    try:
        with open(path + webmark.STREAM):
            return True
    except OSError:
        return False


def test_every_marked_file_is_unmarked_and_kept():
    root = tempfile.mkdtemp()
    try:
        runtime = os.path.join(root, '_internal', 'pythonnet', 'runtime')
        os.makedirs(runtime)
        files = [os.path.join(runtime, 'Python.Runtime.dll'),
                 os.path.join(root, 'Relay.exe'),
                 os.path.join(root, 'plain.txt')]
        for f in files:
            with open(f, 'wb') as out:
                out.write(b'body')
        for f in files[:2]:
            with open(f + webmark.STREAM, 'w') as out:
                out.write(MARK)
        assert marked(files[0]) and marked(files[1]) and not marked(files[2])

        assert webmark.strip(root) == 2
        for f in files:
            assert not marked(f), f
            with open(f, 'rb') as got:
                assert got.read() == b'body', f
        # Nothing left to take: a second start is a no-op.
        assert webmark.strip(root) == 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_a_missing_folder_is_not_an_error():
    assert webmark.strip(os.path.join(tempfile.gettempdir(), 'no-such-relay-dir')) == 0


def test_main_strips_before_pywebview_is_imported():
    with open(os.path.join(HERE, 'main.py'), encoding='utf-8') as f:
        src = f.read()
    assert 'webmark.strip(paths.APP_DIR)' in src
    assert src.index('webmark.strip(paths.APP_DIR)') < src.index('\nimport webview')


def main():
    if os.name != 'nt':
        print('webmark-test: Windows only, skipped')
        return
    tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
    for t in tests:
        t()
        print('ok', t.__name__)


if __name__ == '__main__':
    main()
