"""Tests for firstloop/panel.py, the small web server behind the panel page.

Run from the repo root with any Python 3:
    python tests/test_panel.py
"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', 'firstloop'))
import panel as P  # noqa: E402
import settings as S  # noqa: E402


def start():
    tmp = tempfile.mkdtemp()
    server = P.PanelServer(0, os.path.join(tmp, 'settings.json'), os.path.join(tmp, 'status.json'))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, 'http://127.0.0.1:%d' % server.server_address[1]


def get(url):
    with urllib.request.urlopen(url) as r:
        return r.status, r.read()


def post(url, data, headers=None):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    req = urllib.request.Request(url, body, dict({'Content-Type': 'application/json'}, **(headers or {})))
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_live_state():
    assert P.live_state(None) == 'unknown'
    assert P.live_state({'running': True, 'time': time.time()}) == 'running'
    assert P.live_state({'running': True, 'time': time.time() - 60}) == 'unknown'
    assert P.live_state({'running': False, 'time': time.time()}) == 'stopped'


def test_page_and_state():
    server, url = start()
    try:
        code, page = get(url + '/')
        assert code == 200 and b'<title>FirstLoop</title>' in page
        code, icon = get(url + '/favicon.ico')
        assert code == 200 and icon[:4] == b'\x00\x00\x01\x00'      # an .ico
        state = json.loads(get(url + '/api/state')[1])
        assert state['live'] == 'unknown' and state['status'] is None
        assert state['settings'] == S.DEFAULTS and state['defaults'] == S.DEFAULTS
        S.write_json(server.status_path, {'running': True, 'time': time.time(), 'tempo': 120.0})
        state = json.loads(get(url + '/api/state')[1])
        assert state['live'] == 'running' and state['status']['tempo'] == 120.0
    finally:
        server.shutdown()


def test_a_second_panel_cannot_take_the_port():
    server, url = start()
    try:
        try:
            P.PanelServer(server.server_address[1])
        except OSError:
            pass
        else:
            raise AssertionError('a second panel bound the same port')
    finally:
        server.shutdown()


def test_saving_settings():
    server, url = start()
    try:
        cfg = dict(S.DEFAULTS, bars=8, pads={'16': 'loop', '14': 'redo'})
        code, state = post(url + '/api/settings', cfg)
        assert code == 200 and state['settings']['bars'] == 8
        with open(server.settings_path) as f:
            assert json.load(f) == {'bars': 8, 'pads': {'16': 'loop', '14': 'redo'}}

        code, body = post(url + '/api/settings', dict(cfg, bars='lots'))
        assert code == 400 and body['problems'] == ['bars must be a number']
        assert S.load(server.settings_path)[0]['bars'] == 8      # unchanged

        # another web site open in the browser may not change settings
        code, _ = post(url + '/api/settings', cfg, {'Origin': 'https://example.com'})
        assert code == 403
        code, _ = post(url + '/api/settings', b'bars=1', {'Content-Type': 'application/x-www-form-urlencoded'})
        assert code == 415
        code, _ = post(url + '/api/settings', cfg, {'Origin': url})
        assert code == 200
    finally:
        server.shutdown()


if __name__ == '__main__':
    tests = [f for name, f in sorted(globals().items()) if name.startswith('test_')]
    for t in tests:
        t()
        print('ok  ', t.__name__)
    print('%d tests passed' % len(tests))
